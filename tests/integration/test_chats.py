import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models.chat import LLMUsage
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm import FakeLLMProvider, FakeLLMStep, LLMErrorCode, LLMToolCall
from app.services.files import AsyncFileProcessor

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"


def _parse_sse(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    current_event = "message"
    data_lines: list[str] = []

    for line in raw_body.splitlines():
        if line == "":
            if data_lines:
                payload = json.loads("\n".join(data_lines))
                events.append((current_event, payload))
                current_event = "message"
                data_lines = []
            continue
        if line.startswith("event:"):
            current_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())

    if data_lines:
        events.append((current_event, json.loads("\n".join(data_lines))))
    return events


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    return {CSRF_HEADER_NAME: csrf_token}


async def _login_user(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    email: str,
) -> tuple[UUID, dict[str, str]]:
    user = fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Анна",
        last_name="Петрова",
        profession="Юрист",
    )
    csrf_headers = await _fetch_csrf_headers(client)
    resp = await client.post(
        "/auth/login",
        headers=csrf_headers,
        json={"email": email, "password": "password123"},
    )
    assert resp.status_code == 200
    return user.user_id, csrf_headers


async def test_chat_search_sse_order_citations_usage_and_unavailable_after_file_delete(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    pdf_bytes = (FILES_DIR / "sample_3pages_with_image.pdf").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_user(client, fake_auth, "chat1@example.com")

            # CSRF required on POST /api/chats/messages
            no_csrf = await client.post("/api/chats/messages", json={"text": "Привет"})
            assert no_csrf.status_code == 403

            # Upload PDF and wait for chunks
            up = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("Договор поставки №45.pdf", pdf_bytes, "application/pdf")},
            )
            assert up.status_code == 202
            file_id = up.json()["id"]
            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # Script LLM: tool call -> streamed answer with valid [1] and bogus [99]
            fake_llm.set_steps(
                [
                    FakeLLMStep(
                        tool_calls=(
                            LLMToolCall(
                                call_id="c1",
                                name="search_documents",
                                arguments={"query": "договор поставки"},
                            ),
                        ),
                        prompt_tokens=100,
                        completion_tokens=20,
                        model="model-search",
                    ),
                    FakeLLMStep(
                        text_chunks=("Условия поставки ", "согласованы [1] и [99]."),
                        prompt_tokens=250,
                        completion_tokens=40,
                        model="model-final",
                    ),
                ]
            )

            resp = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Какие условия поставки по договору?"},
            )
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers["content-type"]

            events = _parse_sse(resp.text)
            event_names = [name for name, _ in events]
            assert event_names == ["chat", "status", "delta", "delta", "done"]

            chat_ev = events[0][1]
            status_ev = events[1][1]
            done_ev = events[-1][1]
            chat_id = chat_ev["chat_id"]
            assert chat_ev["is_new"] is True
            assert status_ev["query"] == "договор поставки"
            # Bogus [99] removed, valid [1] preserved
            assert done_ev["content"] == "Условия поставки согласованы [1] и."
            assert len(done_ev["citations"]) == 1
            assert done_ev["citations"][0]["position"] == 1
            assert done_ev["citations"][0]["file_id"] == file_id
            assert done_ev["citations"][0]["unavailable"] is False
            assert "Договор поставки №45.pdf" in done_ev["citations"][0]["label"]

            # Verify llm_usage sums tokens across both calls and records final model
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                usage_rows = (await session.execute(select(LLMUsage))).scalars().all()
                assert len(usage_rows) == 1
                assert usage_rows[0].prompt_tokens == 350
                assert usage_rows[0].completion_tokens == 60
                assert usage_rows[0].calls == 2
                assert usage_rows[0].model == "model-final"
                assert str(usage_rows[0].message_id) == done_ev["message_id"]

            # Verify GET /api/chats/{id} returns saved messages and citations
            detail = (await client.get(f"/api/chats/{chat_id}")).json()
            assert len(detail["messages"]) == 2
            assert detail["messages"][0]["role"] == "user"
            assert detail["messages"][1]["role"] == "assistant"
            assert detail["messages"][1]["citations"][0]["unavailable"] is False

            # Delete source file -> citation becomes unavailable=True (chunk_id=None)
            del_file = await client.delete(f"/api/files/{file_id}", headers=csrf_headers)
            assert del_file.status_code == 204

            detail_after = (await client.get(f"/api/chats/{chat_id}")).json()
            cit_after = detail_after["messages"][1]["citations"][0]
            assert cit_after["chunk_id"] is None
            assert cit_after["file_id"] is None
            assert cit_after["unavailable"] is True


async def test_chat_max_6_tool_calls_and_max_6_history_messages(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "chat_limits@example.com")

            # 1. Model attempts 7 tool calls -> capped at 6 steps, 7th call has tools=None
            fake_llm.reset()
            fake_llm.set_steps(
                [
                    FakeLLMStep(tool_calls=(LLMToolCall("t1", "get_file_structure", {}),)),
                    FakeLLMStep(
                        tool_calls=(LLMToolCall("t2", "search_documents", {"query": "поиск один"}),)
                    ),
                    FakeLLMStep(
                        tool_calls=(LLMToolCall("t3", "search_documents", {"query": "поиск два"}),)
                    ),
                    FakeLLMStep(
                        tool_calls=(LLMToolCall("t4", "search_documents", {"query": "поиск три"}),)
                    ),
                    FakeLLMStep(
                        tool_calls=(
                            LLMToolCall("t5", "search_documents", {"query": "поиск четыре"}),
                        )
                    ),
                    FakeLLMStep(
                        tool_calls=(LLMToolCall("t6", "search_documents", {"query": "поиск пять"}),)
                    ),
                    FakeLLMStep(
                        text_chunks=("В ваших файлах этого нет.",),
                    ),
                ]
            )
            r1 = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Первый вопрос"},
            )
            assert r1.status_code == 200
            evs = _parse_sse(r1.text)
            statuses = [p for n, p in evs if n == "status"]
            assert len(statuses) == 6
            assert len(fake_llm.recorded_calls) == 7
            assert fake_llm.recorded_calls[0].tools is not None
            assert fake_llm.recorded_calls[5].tools is not None
            assert fake_llm.recorded_calls[6].tools is None

            chat_id = evs[0][1]["chat_id"]

            # 2. Add 4 more Q&A pairs (total 10 messages in chat), then send 6th question
            for idx in range(2, 6):
                fake_llm.set_steps([FakeLLMStep(text_chunks=(f"Ответ {idx}",))])
                r = await client.post(
                    "/api/chats/messages",
                    headers=csrf_headers,
                    json={"chat_id": chat_id, "text": f"Вопрос {idx}"},
                )
                assert r.status_code == 200

            fake_llm.reset()
            fake_llm.set_steps([FakeLLMStep(text_chunks=("Финальный ответ",))])
            r_last = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": chat_id, "text": "Шестой вопрос"},
            )
            assert r_last.status_code == 200

            # Context must have: 1 system + 6 prior messages + 1 new user question = 8 messages
            sent_messages = fake_llm.recorded_calls[0].messages
            assert len(sent_messages) == 8
            assert sent_messages[0]["role"] == "system"
            assert sent_messages[-1] == {"role": "user", "content": "Шестой вопрос"}
            history_contents = [m["content"] for m in sent_messages[1:-1]]
            assert history_contents == [
                "Вопрос 3",
                "Ответ 3",
                "Вопрос 4",
                "Ответ 4",
                "Вопрос 5",
                "Ответ 5",
            ]


async def test_chat_15th_deletes_oldest_isolation_error_rollback_and_concurrency_409(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    txt_bytes = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as client_a,
            AsyncClient(transport=transport, base_url="http://test") as client_b,
        ):
            _, csrf_a = await _login_user(client_a, fake_auth, "iso_chat_a@example.com")
            _, csrf_b = await _login_user(client_b, fake_auth, "iso_chat_b@example.com")

            # Upload a file for User A
            up_a = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("secret_memo.txt", txt_bytes, "text/plain")},
            )
            assert up_a.status_code == 202
            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # 1. Create 15 chats for User A -> oldest (chat 1) gets rotated out
            created_ids: list[str] = []
            for idx in range(1, 16):
                fake_llm.set_steps([FakeLLMStep(text_chunks=(f"Ответ {idx}",))])
                resp = await client_a.post(
                    "/api/chats/messages",
                    headers=csrf_a,
                    json={"chat_id": None, "text": f"Чат номер {idx}"},
                )
                assert resp.status_code == 200
                evs = _parse_sse(resp.text)
                created_ids.append(evs[0][1]["chat_id"])

            chats_list = (await client_a.get("/api/chats")).json()
            assert chats_list["total"] == 14
            listed_ids = [item["id"] for item in chats_list["items"]]
            assert created_ids[0] not in listed_ids
            assert listed_ids[0] == created_ids[-1]  # newest updated_at first

            # 2. User B cannot access/delete/post to User A's chat (404), nor search User A's files
            target_chat_a = created_ids[-1]
            assert (await client_b.get(f"/api/chats/{target_chat_a}")).status_code == 404
            assert (
                await client_b.delete(f"/api/chats/{target_chat_a}", headers=csrf_b)
            ).status_code == 404
            assert (
                await client_b.post(
                    "/api/chats/messages",
                    headers=csrf_b,
                    json={"chat_id": target_chat_a, "text": "Взлом"},
                )
            ).status_code == 404

            # User B searches for text from User A's file -> 0 hits, citation [1] stripped
            fake_llm.set_steps(
                [
                    FakeLLMStep(
                        tool_calls=(LLMToolCall("sb1", "search_documents", {"query": "памятка"}),)
                    ),
                    FakeLLMStep(text_chunks=("Попытка ссылки [1].",)),
                ]
            )
            resp_b = await client_b.post(
                "/api/chats/messages",
                headers=csrf_b,
                json={"chat_id": None, "text": "Найди памятку"},
            )
            assert resp_b.status_code == 200
            done_b = [p for n, p in _parse_sse(resp_b.text) if n == "done"][0]
            assert done_b["citations"] == []
            assert "[1]" not in done_b["content"]

            # 3. Model error deletes saved question and does NOT spend quota
            quota_before = (await client_b.get("/api/chats/quota")).json()["used"]
            fake_llm.set_steps([FakeLLMStep(error_code=LLMErrorCode.MODELS_OVERLOADED)])
            err_resp = await client_b.post(
                "/api/chats/messages",
                headers=csrf_b,
                json={"chat_id": None, "text": "Вопрос с ошибкой"},
            )
            assert err_resp.status_code == 200
            err_events = _parse_sse(err_resp.text)
            assert any(n == "error" for n, _ in err_events)
            failed_chat_id = err_events[0][1]["chat_id"]
            assert (await client_b.get(f"/api/chats/{failed_chat_id}")).status_code == 404
            assert (await client_b.get("/api/chats/quota")).json()["used"] == quota_before

            # 4. Concurrent request by same user gets 409
            started = asyncio.Event()
            release = asyncio.Event()
            fake_llm.set_steps(
                [
                    FakeLLMStep(
                        text_chunks=("Долгий ответ",),
                        started_event=started,
                        wait_event=release,
                    )
                ]
            )
            first_task = asyncio.create_task(
                client_b.post(
                    "/api/chats/messages",
                    headers=csrf_b,
                    json={"chat_id": None, "text": "Первый параллельный"},
                )
            )
            async with asyncio.timeout(5.0):
                await started.wait()

            second_resp = await client_b.post(
                "/api/chats/messages",
                headers=csrf_b,
                json={"chat_id": None, "text": "Второй параллельный"},
            )
            assert second_resp.status_code == 409
            assert second_resp.json()["code"] == "chat_in_progress"

            release.set()
            first_resp = await first_task
            assert first_resp.status_code == 200


async def test_daily_quota_30_limit_and_delete_chat_does_not_reset_quota(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_user(client, fake_auth, "quota@example.com")

            # Initial quota
            q0 = (await client.get("/api/chats/quota")).json()
            assert q0["used"] == 0
            assert q0["limit"] == 30
            assert q0["free_tier"] is True
            assert q0["resets_at"]

            # Send 1 real chat message (uses 1 of 30)
            fake_llm.set_steps([FakeLLMStep(text_chunks=("Ответ 1",))])
            r1 = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Первый вопрос"},
            )
            assert r1.status_code == 200
            chat_id = _parse_sse(r1.text)[0][1]["chat_id"]

            # Seed 29 more usage rows for today -> total 30
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                session.add_all(
                    [
                        LLMUsage(
                            user_id=user_id,
                            message_id=None,
                            model="fake/model",
                            prompt_tokens=10,
                            completion_tokens=5,
                            calls=1,
                        )
                        for _ in range(29)
                    ]
                )

            q30 = (await client.get("/api/chats/quota")).json()
            assert q30["used"] == 30
            assert q30["limit"] == 30

            # 31st question -> 429 with localized message
            over = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "31-й вопрос"},
            )
            assert over.status_code == 429
            assert over.json()["code"] == "daily_limit_exceeded"
            assert "Лимит на сегодня исчерпан, приходите завтра" in over.json()["detail"]

            # Delete chat -> quota STILL 30/30, 31st still 429
            del_resp = await client.delete(f"/api/chats/{chat_id}", headers=csrf_headers)
            assert del_resp.status_code == 204
            assert (await client.get("/api/chats/quota")).json()["used"] == 30

            still_over = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "После удаления чата"},
            )
            assert still_over.status_code == 429


async def test_chat_midstream_error_on_existing_chat_rolls_back_only_new_question(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "midstream_err@example.com")

            # First turn succeeds -> chat has 2 messages, quota=1
            fake_llm.set_steps([FakeLLMStep(text_chunks=("Первый ответ.",))])
            r1 = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Первый вопрос"},
            )
            assert r1.status_code == 200
            chat_id = _parse_sse(r1.text)[0][1]["chat_id"]
            assert (await client.get("/api/chats/quota")).json()["used"] == 1

            # Second turn breaks mid-stream after emitting partial text
            fake_llm.set_steps(
                [
                    FakeLLMStep(
                        text_chunks=("Начало второго...",),
                        error_code=LLMErrorCode.STREAM_INTERRUPTED,
                        fail_after_chunks=True,
                    )
                ]
            )
            r2 = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": chat_id, "text": "Второй вопрос с обрывом"},
            )
            assert r2.status_code == 200
            evs = _parse_sse(r2.text)
            assert [name for name, _ in evs] == ["chat", "delta", "error"]
            assert evs[-1][1]["code"] == "stream_interrupted"

            # Existing chat still exists with ONLY the first Q&A pair; failed question deleted
            detail = (await client.get(f"/api/chats/{chat_id}")).json()
            assert [m["content"] for m in detail["messages"]] == ["Первый вопрос", "Первый ответ."]
            # Quota still 1 (failed turn did not consume daily quota)
            assert (await client.get("/api/chats/quota")).json()["used"] == 1


async def test_chat_client_disconnect_cancels_llm_rolls_back_and_releases_lock(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    chat_guard = test_app.state.chat_guard

    from app.services.chat import ChatService

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_user(client, fake_auth, "disconnect@example.com")

            service = ChatService()
            assert chat_guard.try_acquire(user_id)
            async with session_factory() as session:
                prepared = await service.prepare_turn(
                    session,
                    user_id,
                    chat_id=None,
                    text="Вопрос с разрывом клиента",
                    daily_limit=30,
                )

            disconnected = [False]

            async def _is_disconnected() -> bool:
                return disconnected[0]

            fake_llm.set_steps([FakeLLMStep(text_chunks=("Часть 1", "Часть 2"))])
            stream = service.stream_turn(
                session_factory=session_factory,
                llm_provider=fake_llm,
                concurrency_guard=chat_guard,
                user_id=user_id,
                prepared=prepared,
                lang="ru",
                is_disconnected=_is_disconnected,
            )

            # Read chat event, then simulate client disconnect before first delta completes
            first_event = await anext(stream)
            assert first_event.startswith("event: chat")
            disconnected[0] = True
            try:
                async for _ in stream:
                    pass
            except asyncio.CancelledError:
                pass

            # Unanswered question & empty new chat rolled back, quota untouched, lock released
            assert (await client.get(f"/api/chats/{prepared.chat_id}")).status_code == 404
            assert (await client.get("/api/chats/quota")).json()["used"] == 0

            # Concurrency lock was released: a subsequent request succeeds cleanly
            fake_llm.set_steps([FakeLLMStep(text_chunks=("Новый ответ",))])
            next_resp = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "После разрыва"},
            )
            assert next_resp.status_code == 200


async def test_chat_new_message_updates_updated_at_and_validation_and_delete_csrf(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "ordering@example.com")

            # Empty and >2000-char questions return 422
            for bad_text in ("   ", "x" * 2001):
                bad = await client.post(
                    "/api/chats/messages",
                    headers=csrf_headers,
                    json={"chat_id": None, "text": bad_text},
                )
                assert bad.status_code == 422
                assert bad.json()["code"] == "message_invalid"

            # Create chat 1, then chat 2 -> chat 2 is on top
            fake_llm.set_steps([FakeLLMStep(text_chunks=("A1",))])
            c1 = _parse_sse(
                (
                    await client.post(
                        "/api/chats/messages",
                        headers=csrf_headers,
                        json={"chat_id": None, "text": "Чат 1"},
                    )
                ).text
            )[0][1]["chat_id"]
            await asyncio.sleep(0.02)

            fake_llm.set_steps([FakeLLMStep(text_chunks=("A2",))])
            c2 = _parse_sse(
                (
                    await client.post(
                        "/api/chats/messages",
                        headers=csrf_headers,
                        json={"chat_id": None, "text": "Чат 2"},
                    )
                ).text
            )[0][1]["chat_id"]
            assert [c["id"] for c in (await client.get("/api/chats")).json()["items"]] == [c2, c1]

            # Send new message to chat 1 -> updated_at refreshes and chat 1 moves to top
            await asyncio.sleep(0.02)
            fake_llm.set_steps([FakeLLMStep(text_chunks=("A1-2",))])
            r_up = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": c1, "text": "Обновление чата 1"},
            )
            assert r_up.status_code == 200
            assert [c["id"] for c in (await client.get("/api/chats")).json()["items"]] == [c1, c2]

            # DELETE without CSRF returns 403
            assert (await client.delete(f"/api/chats/{c1}")).status_code == 403


async def test_sse_delta_events_stream_before_answer_completes(
    test_app: FastAPI,
) -> None:
    """Verify server yields each delta immediately across ASGI middleware without buffering."""
    from collections.abc import AsyncIterator, Sequence

    from app.core.cookies import ACCESS_COOKIE_NAME
    from app.integrations.llm import LLMDone, LLMEvent, LLMProvider, LLMTextDelta

    gate = asyncio.Event()

    class _GatedStreamingLLM(LLMProvider):
        async def stream_chat(
            self,
            messages: Sequence[dict[str, Any]],
            tools: Sequence[dict[str, Any]] | None = None,
        ) -> AsyncIterator[LLMEvent]:
            _ = (messages, tools)
            yield LLMTextDelta(text="Первая часть ответа ")
            await gate.wait()
            yield LLMTextDelta(text="и вторая часть.")
            yield LLMDone(model="fake/gated")

    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    test_app.state.llm_provider = _GatedStreamingLLM()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "stream-gate@example.com")
            access_cookie = client.cookies.get(ACCESS_COOKIE_NAME)
            csrf_cookie = client.cookies.get(CSRF_COOKIE_NAME)
            assert access_cookie and csrf_cookie

        body_bytes = json.dumps({"chat_id": None, "text": "Проверка потока"}).encode("utf-8")
        cookie_header = f"{ACCESS_COOKIE_NAME}={access_cookie}; {CSRF_COOKIE_NAME}={csrf_cookie}"
        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/chats/messages",
            "raw_path": b"/api/chats/messages",
            "query_string": b"",
            "headers": [
                (b"host", b"test"),
                (b"content-type", b"application/json"),
                (b"accept", b"text/event-stream"),
                (b"x-csrf-token", csrf_headers[CSRF_HEADER_NAME].encode("ascii")),
                (b"cookie", cookie_header.encode("ascii")),
                (b"content-length", str(len(body_bytes)).encode("ascii")),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        }

        request_sent = False

        async def _receive() -> dict[str, Any]:
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            await asyncio.sleep(60)
            return {"type": "http.disconnect"}

        response_headers: dict[str, str] = {}
        received_first_delta_before_gate = False
        saw_second_delta = False
        saw_done = False

        async def _send(message: dict[str, Any]) -> None:
            nonlocal received_first_delta_before_gate, saw_second_delta, saw_done
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                for k, v in message["headers"]:
                    response_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif message["type"] == "http.response.body":
                text_chunk = message.get("body", b"").decode("utf-8", errors="ignore")
                if "event: delta" in text_chunk and "Первая часть ответа " in text_chunk:
                    assert not gate.is_set()
                    received_first_delta_before_gate = True
                    gate.set()
                if "event: delta" in text_chunk and "и вторая часть." in text_chunk:
                    saw_second_delta = True
                if "event: done" in text_chunk:
                    saw_done = True

        async with asyncio.timeout(5.0):
            await test_app(scope, _receive, _send)

        assert "text/event-stream" in response_headers["content-type"]
        assert "no-cache" in response_headers["cache-control"]
        assert response_headers["x-accel-buffering"] == "no"
        assert "content-encoding" not in response_headers
        assert received_first_delta_before_gate is True
        assert saw_second_delta is True
        assert saw_done is True


async def test_chat_finds_unpaid_students_via_structure_and_query_table_with_citations(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    processor: AsyncFileProcessor = test_app.state.file_processor

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "unpaid_chat@example.com")

            up = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={
                    "file": (
                        "Студенты_оплата.xlsx",
                        (FILES_DIR / "sample_students_2000.xlsx").read_bytes(),
                        "application/octet-stream",
                    )
                },
            )
            assert up.status_code == 202
            file_id = up.json()["id"]
            async with asyncio.timeout(30.0):
                await processor.wait_idle()

            fake_llm.reset()
            fake_llm.set_steps(
                [
                    FakeLLMStep(tool_calls=(LLMToolCall("s1", "get_file_structure", {}),)),
                    FakeLLMStep(
                        tool_calls=(
                            LLMToolCall(
                                "t2",
                                "query_table",
                                {
                                    "file": "Студенты_оплата.xlsx",
                                    "filters": [
                                        {
                                            "column": "Статус оплаты",
                                            "op": "neq",
                                            "value": "Оплачено",
                                        }
                                    ],
                                },
                            ),
                        )
                    ),
                    FakeLLMStep(
                        text_chunks=(
                            "Найдено 5 студентов без оплаты:\n\n"
                            "| ФИО | Группа | Статус | Источник |\n"
                            "| --- | --- | --- | --- |\n"
                            "| Шарипов Рустам Каримович | ИС-24 | Не оплачено | [1] |\n"
                            "| Гулова Тахмина Саидовна | ЭК-19 | — | [2] |\n"
                            "| Одинаев Фирдавс Бобоевич | ПИ-11 | нет | [3] |\n"
                            "| Сафарова Манижа Азизовна | ЮР-08 | Қарздор | [4] |\n"
                            "| Бобоев Джамшед Носирович | ФК-03 | Не оплачен | [5] |",
                        )
                    ),
                ]
            )

            resp = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Кто из студентов не оплатил договор?"},
            )
            assert resp.status_code == 200
            events = _parse_sse(resp.text)
            done = [p for n, p in events if n == "done"][0]

            # Verify tool outputs received by the LLM included structure + exact count 5 of 2000
            struct_tool_msg = fake_llm.recorded_calls[1].messages[-1]["content"]
            assert "Студенты_оплата.xlsx" in struct_tool_msg
            assert "строк=2000" in struct_tool_msg

            table_tool_msg = fake_llm.recorded_calls[2].messages[-1]["content"]
            assert "Всего строк в таблице: 2000 | Найдено: 5, показано: 5" in table_tool_msg
            assert "Шарипов Рустам Каримович" in table_tool_msg
            assert "Бобоев Джамшед Носирович" in table_tool_msg

            # Verify 5 real clickable citations and rendered Markdown table in HTML
            assert len(done["citations"]) == 5
            assert all(c["file_id"] == file_id and not c["unavailable"] for c in done["citations"])
            assert "<table>" in done["html"]
            assert 'data-citation-pos="1"' in done["html"]
            assert 'data-citation-pos="5"' in done["html"]

            # Opening the first citation opens the viewer cleanly with highlight
            first_cid = done["citations"][0]["chunk_id"]
            viewer_resp = await client.get(f"/files/{file_id}", params={"chunk": first_cid})
            assert viewer_resp.status_code == 200
            assert "Шарипов Рустам Каримович" in viewer_resp.text


async def test_chat_no_results_prevents_premature_not_found_after_single_search(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    processor: AsyncFileProcessor = test_app.state.file_processor

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "no_premature@example.com")

            up = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={
                    "file": (
                        "Низомнома.txt",
                        (FILES_DIR / "sample_tajik.txt").read_bytes(),
                        "text/plain",
                    )
                },
            )
            assert up.status_code == 202
            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # Model tries to give up after ONLY 1 search -> server intercepts and nudges it
            # to run at least 3 distinct searches before giving an honest summary.
            fake_llm.reset()
            fake_llm.set_steps(
                [
                    FakeLLMStep(
                        tool_calls=(
                            LLMToolCall("s1", "search_documents", {"query": "квантовый реактор"}),
                        )
                    ),
                    FakeLLMStep(
                        text_chunks=("В ваших файлах этого нет.",),
                    ),
                    FakeLLMStep(
                        tool_calls=(
                            LLMToolCall("s2", "get_file_structure", {}),
                            LLMToolCall("s3", "search_documents", {"query": "реактор атомный"}),
                        )
                    ),
                    FakeLLMStep(
                        text_chunks=(
                            "В ваших файлах этого нет. Я проверил структуру файла «Низомнома.txt» "
                            "и искал по запросам «квантовый реактор» и «реактор атомный». "
                            "Уточните, пожалуйста, в каком документе искать.",
                        )
                    ),
                ]
            )

            resp = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Где инструкция к квантовому реактору?"},
            )
            assert resp.status_code == 200
            events = _parse_sse(resp.text)

            # Must have executed 3 distinct tool calls (NOT stopped after 1!)
            status_events = [p for n, p in events if n == "status"]
            assert len(status_events) == 3
            assert len(fake_llm.recorded_calls) == 4

            # Premature short refusal was NOT streamed as a duplicate delta before final answer
            streamed_text = "".join(p["text"] for n, p in events if n == "delta")
            assert streamed_text.count("В ваших файлах этого нет.") == 1

            done = [p for n, p in events if n == "done"][0]
            assert "Низомнома.txt" in done["content"]
            assert "квантовый реактор" in done["content"]
