import json
import logging
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.integrations.llm import (
    FakeLLMProvider,
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
    OpenRouterProvider,
    create_llm_provider,
)
from app.repositories.chats import CitationWithFile
from app.schemas.search import SearchHit
from app.services.chat import (
    SEARCH_DOCUMENTS_TOOL,
    VerifiedCitation,
    make_chat_title,
    render_chat_answer_html,
    verify_and_clean_citations,
)
from app.services.viewer import sanitize_html


def _sse_bytes(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n\n").encode("utf-8")


async def test_openrouter_sse_parses_comments_split_tool_calls_and_usage() -> None:
    sse_payload = _sse_bytes(
        [
            ": OPENROUTER PROCESSING",
            "",
            "data: "
            + json.dumps(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_abc",
                                        "type": "function",
                                        "function": {"name": "search_doc", "arguments": '{"que'},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            ": keep-alive comment",
            "data: "
            + json.dumps(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {
                                            "name": "uments",
                                            "arguments": 'ry": "срок оплаты"}',
                                        },
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                }
            ),
            "data: "
            + json.dumps(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 123, "completion_tokens": 45},
                }
            ),
            "data: [DONE]",
        ]
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        assert body["model"] == "model-a"
        assert request.headers["Authorization"] == "Bearer sk-or-test-secret"
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_payload,
        )

    provider = OpenRouterProvider(
        api_key="sk-or-test-secret",
        models=["model-a"],
        transport=httpx.MockTransport(_handler),
    )

    events = [
        ev
        async for ev in provider.stream_chat(
            [{"role": "user", "content": "Какой срок оплаты?"}],
            tools=[{"type": "function", "function": {"name": "search_documents"}}],
        )
    ]

    tool_calls = [ev for ev in events if isinstance(ev, LLMToolCall)]
    usages = [ev for ev in events if isinstance(ev, LLMUsageEvent)]
    dones = [ev for ev in events if isinstance(ev, LLMDone)]

    assert len(tool_calls) == 1
    assert tool_calls[0].call_id == "call_abc"
    assert tool_calls[0].name == "search_documents"
    assert tool_calls[0].arguments == {"query": "срок оплаты"}

    assert len(usages) == 1
    assert usages[0].prompt_tokens == 123
    assert usages[0].completion_tokens == 45
    assert usages[0].model == "model-a"

    assert len(dones) == 1
    assert dones[0].model == "model-a"
    assert dones[0].finish_reason == "tool_calls"


async def test_openrouter_fallback_on_429_with_60s_cooldown_and_all_failed_error() -> None:
    now = [100.0]
    called_models: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        called_models.append(model)
        if model == "model-1":
            return httpx.Response(status_code=429, json={"error": {"message": "rate limited"}})
        sse = _sse_bytes(
            [
                "data: "
                + json.dumps(
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "Ответ второй модели."},
                                "finish_reason": "stop",
                            }
                        ]
                    }
                ),
                "data: "
                + json.dumps(
                    {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
                ),
                "data: [DONE]",
            ]
        )
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "text/event-stream"},
            content=sse,
        )

    provider = OpenRouterProvider(
        api_key="sk-secret-key",
        models=["model-1", "model-2"],
        cooldown_seconds=60.0,
        clock=lambda: now[0],
        transport=httpx.MockTransport(_handler),
    )

    # First call: model-1 returns 429 -> falls back to model-2
    events1 = [ev async for ev in provider.stream_chat([{"role": "user", "content": "hi"}])]
    assert called_models == ["model-1", "model-2"]
    assert (
        "".join(ev.text for ev in events1 if isinstance(ev, LLMTextDelta)) == "Ответ второй модели."
    )

    # Second call 30s later: model-1 is still in 60s cooldown -> skipped directly to model-2
    called_models.clear()
    now[0] += 30.0
    events2 = [ev async for ev in provider.stream_chat([{"role": "user", "content": "hi2"}])]
    assert called_models == ["model-2"]
    assert (
        "".join(ev.text for ev in events2 if isinstance(ev, LLMTextDelta)) == "Ответ второй модели."
    )

    # Third call after 61s: cooldown expired -> model-1 is attempted again
    called_models.clear()
    now[0] += 31.0
    _ = [ev async for ev in provider.stream_chat([{"role": "user", "content": "hi3"}])]
    assert called_models == ["model-1", "model-2"]

    # When all models fail -> raises MODELS_OVERLOADED
    def _all_fail(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=503, json={"error": {"message": "down"}})

    overloaded = OpenRouterProvider(
        api_key="sk-secret-key",
        models=["m1", "m2"],
        transport=httpx.MockTransport(_all_fail),
    )
    with pytest.raises(LLMError) as exc_info:
        async for _ in overloaded.stream_chat([{"role": "user", "content": "hi"}]):
            pass
    assert exc_info.value.code == LLMErrorCode.MODELS_OVERLOADED


async def test_openrouter_stream_break_after_text_does_not_switch_model() -> None:
    called_models: list[str] = []

    class _BrokenAfterTextStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_bytes(
                [
                    "data: "
                    + json.dumps(
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": "Начало ответа..."},
                                    "finish_reason": None,
                                }
                            ]
                        }
                    )
                ]
            )
            raise httpx.ReadError("connection reset mid-stream")

        async def aclose(self) -> None:
            pass

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        called_models.append(body["model"])
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "text/event-stream"},
            stream=_BrokenAfterTextStream(),
        )

    provider = OpenRouterProvider(
        api_key="sk-secret-midstream",
        models=["model-first", "model-second"],
        transport=httpx.MockTransport(_handler),
    )

    received: list[str] = []
    with pytest.raises(LLMError) as exc_info:
        async for ev in provider.stream_chat([{"role": "user", "content": "test"}]):
            if isinstance(ev, LLMTextDelta):
                received.append(ev.text)

    assert received == ["Начало ответа..."]
    assert exc_info.value.code == LLMErrorCode.STREAM_INTERRUPTED
    # Second model must NOT be called once text streaming began.
    assert called_models == ["model-first"]


async def test_openrouter_never_logs_api_key_or_user_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_key = "sk-or-v1-SUPER-SECRET-TOKEN-999999"
    secret_question = "Секретный вопрос с паспортными данными 4512 889900"

    def _failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"connection failed with key {secret_key}",
            request=request,
        )

    provider = OpenRouterProvider(
        api_key=secret_key,
        models=["model-x"],
        transport=httpx.MockTransport(_failing_handler),
    )

    llm_logger = logging.getLogger("app.integrations.llm.openrouter")
    llm_logger.disabled = False
    with caplog.at_level(logging.DEBUG, logger="app.integrations.llm.openrouter"):
        with pytest.raises(LLMError) as exc_info:
            async for _ in provider.stream_chat([{"role": "user", "content": secret_question}]):
                pass

    assert secret_key not in str(exc_info.value)
    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in all_logs
    assert secret_question not in all_logs
    assert "model-x" in all_logs


def test_verify_and_clean_citations_keeps_valid_strips_fake_and_previous_answer_refs() -> None:
    hit1 = SearchHit(
        chunk_id=uuid4(),
        file_id=uuid4(),
        file_title="Договор.pdf",
        file_format="pdf",
        content="Оплата 10 дней",
        locator={"kind": "pdf", "page_from": 12},
        rank=0.9,
        label="Договор.pdf, стр. 12",
    )
    hit2 = SearchHit(
        chunk_id=uuid4(),
        file_id=uuid4(),
        file_title="Сотрудники.xlsx",
        file_format="xlsx",
        content="Иванов С. П.",
        locator={"kind": "sheet", "sheet": "Октябрь", "range": "A14:F14"},
        rank=0.8,
        label="Сотрудники.xlsx, лист Октябрь, A14:F14",
    )

    # Valid [2] and [1], plus hallucinated [9] and [0]
    cleaned, citations = verify_and_clean_citations(
        "Ответственный — Иванов [2]. Срок оплаты 10 дней [1], штраф не указан [9] [0]. Повтор [2].",
        {1: hit1, 2: hit2},
    )
    assert (
        cleaned
        == "Ответственный — Иванов [1]. Срок оплаты 10 дней [2], штраф не указан. Повтор [1]."
    )
    assert len(citations) == 2
    assert citations[0].position == 1
    assert citations[0].chunk_id == hit2.chunk_id
    assert citations[0].label == hit2.label
    assert citations[1].position == 2
    assert citations[1].chunk_id == hit1.chunk_id

    # Next turn with empty search results: reference [1] from previous turn is stripped
    cleaned_turn2, citations_turn2 = verify_and_clean_citations(
        "Как упоминалось ранее [1], оплата 10 дней [2].",
        {},
    )
    assert cleaned_turn2 == "Как упоминалось ранее, оплата 10 дней."
    assert citations_turn2 == []


def test_make_chat_title_truncates_by_word_and_production_forbids_fake_llm() -> None:
    short = make_chat_title("  Срок   оплаты  по договору  ")
    assert short == "Срок оплаты по договору"

    long_q = "Найди все условия поставки оборудования и штрафы за просрочку по договору номер 45"
    title = make_chat_title(long_q)
    assert len(title) <= 60
    assert not title.endswith(" ")
    assert title.startswith("Найди все условия поставки оборудования")

    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="x" * 32,
    )
    assert isinstance(create_llm_provider(prod_settings), OpenRouterProvider)

    fake_in_prod = prod_settings.model_copy(update={"LLM_PROVIDER": "fake"})
    with pytest.raises(ValueError, match="forbidden"):
        create_llm_provider(fake_in_prod)


async def test_openrouter_fallback_on_402_404_5xx_timeout_and_pre_text_disconnect() -> None:
    called: list[str] = []

    class _PreTextBrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b": OPENROUTER PROCESSING\n\n"
            raise httpx.ReadError("disconnected before first token")

        async def aclose(self) -> None:
            pass

    def _handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content.decode("utf-8"))["model"]
        called.append(model)
        if model == "m-402":
            return httpx.Response(status_code=402)
        if model == "m-404":
            return httpx.Response(status_code=404)
        if model == "m-500":
            return httpx.Response(status_code=500)
        if model == "m-timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if model == "m-pre-break":
            return httpx.Response(
                status_code=200,
                headers={"Content-Type": "text/event-stream"},
                stream=_PreTextBrokenStream(),
            )
        sse = _sse_bytes(
            [
                "data: "
                + json.dumps(
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "Финальная модель"},
                                "finish_reason": "stop",
                            }
                        ]
                    }
                ),
                "data: "
                + json.dumps(
                    {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}
                ),
                "data: [DONE]",
            ]
        )
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "text/event-stream"},
            content=sse,
        )

    provider = OpenRouterProvider(
        api_key="sk-test-fallback",
        models=["m-402", "m-404", "m-500", "m-timeout", "m-pre-break", "m-ok"],
        transport=httpx.MockTransport(_handler),
    )
    events = [ev async for ev in provider.stream_chat([{"role": "user", "content": "ping"}])]
    assert called == ["m-402", "m-404", "m-500", "m-timeout", "m-pre-break", "m-ok"]
    assert "".join(ev.text for ev in events if isinstance(ev, LLMTextDelta)) == "Финальная модель"


async def test_openrouter_all_models_failed_raises_models_overloaded() -> None:
    def _all_429(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=429)

    provider = OpenRouterProvider(
        api_key="sk-test-all-fail",
        models=["m1", "m2"],
        transport=httpx.MockTransport(_all_429),
    )
    with pytest.raises(LLMError) as exc_info:
        async for _ in provider.stream_chat([{"role": "user", "content": "ping"}]):
            pass
    assert exc_info.value.code == LLMErrorCode.MODELS_OVERLOADED


def test_verify_citations_handles_multi_refs_and_rejects_previous_turn_numbers() -> None:
    hit = SearchHit(
        chunk_id=uuid4(),
        file_id=uuid4(),
        file_title="Устав.doc",
        file_format="doc",
        content="Статья 1",
        locator={"kind": "section", "heading": "Статья 1"},
        rank=0.9,
        label="Устав.doc, раздел «Статья 1»",
    )
    # Only [1] was returned in this answer; [2] (earlier turn) and [7] must be dropped.
    cleaned, cits = verify_and_clean_citations("Согласно уставу [1, 2] и [7].", {1: hit})
    assert cleaned == "Согласно уставу [1] и."
    assert len(cits) == 1
    assert cits[0].chunk_id == hit.chunk_id
    assert cits[0].position == 1


def test_render_chat_answer_html_strips_xss_and_unsafe_links() -> None:
    malicious = (
        "Ответ <script>alert(1)</script> "
        '<img src="x" onerror="alert(2)"> '
        "[js](javascript:alert(3)) "
        "[data](data:text/html,<script>alert(4)</script>) "
        "[safe](https://example.com/doc)"
    )
    rendered = render_chat_answer_html(malicious, [], lang="ru")
    lowered = rendered.lower()
    assert "<script" not in lowered
    assert "<img" not in lowered
    assert 'href="javascript:' not in lowered
    assert 'href="data:' not in lowered
    assert 'href="https://example.com/doc"' in rendered
    assert 'target="_blank"' in rendered
    assert "noopener" in rendered
    assert "noreferrer" in rendered
    assert "nofollow" in rendered

    # Also verify the nh3 sanitizer layer directly rejects raw HTML XSS payloads.
    raw_sanitized = sanitize_html(
        '<p>ok</p><script>alert(1)</script><img src="x" onerror="alert(2)">'
        '<a href="javascript:alert(3)">js</a><a href="data:text/html,hi">data</a>'
    ).lower()
    assert "<script" not in raw_sanitized
    assert "onerror" not in raw_sanitized
    assert "javascript:" not in raw_sanitized
    assert "data:text/html" not in raw_sanitized


def test_render_chat_answer_html_turns_only_existing_citations_into_buttons() -> None:
    verified = [
        VerifiedCitation(
            position=1,
            chunk_id=uuid4(),
            file_id=uuid4(),
            label="Договор.pdf, стр. 2",
        ),
    ]
    rendered = render_chat_answer_html("Факт один [1], несуществующий [2] и `[1]`.", verified)
    assert '<button type="button" class="ref" data-citation-pos="1"' in rendered
    assert 'data-citation-pos="2"' not in rendered
    assert "[2]" in rendered
    assert "<code>[1]</code>" in rendered

    unavailable_cit = CitationWithFile(
        message_id=uuid4(),
        position=1,
        chunk_id=None,
        file_id=None,
        label="Удалённый.pdf",
    )
    rendered_unavail = render_chat_answer_html("См. [1].", [unavailable_cit], lang="ru")
    assert 'data-unavailable="true"' in rendered_unavail
    assert "disabled" in rendered_unavail


async def test_fake_llm_search_mode_calls_search_and_handles_hits_and_empty() -> None:
    provider = FakeLLMProvider(mode="search")

    # 1. User message triggers search_documents tool call using question keywords.
    step1_events = [
        ev
        async for ev in provider.stream_chat(
            [
                {"role": "system", "content": "В ваших файлах этого нет."},
                {"role": "user", "content": "Что написано про администратора поддержки?"},
            ],
            tools=[SEARCH_DOCUMENTS_TOOL],
        )
    ]
    tool_calls = [ev for ev in step1_events if isinstance(ev, LLMToolCall)]
    assert len(tool_calls) == 1
    assert tool_calls[0].name == "search_documents"
    assert "администратора" in str(tool_calls[0].arguments.get("query", "")).lower()

    # 2. Tool hit produces chunked text with [1].
    step2_events = [
        ev
        async for ev in provider.stream_chat(
            [
                {"role": "system", "content": "В ваших файлах этого нет."},
                {"role": "user", "content": "Контакты поддержки"},
                {
                    "role": "tool",
                    "tool_call_id": "fake_search_1",
                    "content": "[1] sample_utf8.txt\nОбратитесь к администратору.",
                },
            ],
            tools=[SEARCH_DOCUMENTS_TOOL],
        )
    ]
    deltas = [ev.text for ev in step2_events if isinstance(ev, LLMTextDelta)]
    assert len(deltas) >= 2
    assert "[1]" in "".join(deltas)

    # 3. Empty tool result produces "В ваших файлах этого нет."
    step3_events = [
        ev
        async for ev in provider.stream_chat(
            [
                {"role": "system", "content": "В ваших файлах этого нет."},
                {"role": "user", "content": "Несуществующая тема"},
                {
                    "role": "tool",
                    "tool_call_id": "fake_search_1",
                    "content": "Ничего не найдено.",
                },
            ],
            tools=[SEARCH_DOCUMENTS_TOOL],
        )
    ]
    assert "".join(ev.text for ev in step3_events if isinstance(ev, LLMTextDelta)) == (
        "В ваших файлах этого нет."
    )


def test_fake_llm_search_mode_forbidden_in_production() -> None:
    with pytest.raises(ValidationError):
        Settings(
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="openrouter",
            FAKE_LLM_MODE="search",
            SECRET_KEY="a" * 40,
        )


def test_system_prompt_and_chat_tools_include_list_files_and_concise_rules() -> None:
    from app.services.chat import CHAT_TOOLS, LIST_FILES_TOOL, build_system_prompt

    tool_names = [item["function"]["name"] for item in CHAT_TOOLS]
    assert "list_files" in tool_names
    assert LIST_FILES_TOOL in CHAT_TOOLS

    ru_prompt = build_system_prompt("ru")
    en_prompt = build_system_prompt("en")
    assert "list_files" in ru_prompt
    assert "В ваших файлах этого нет." in ru_prompt
    assert "Без вступлений" in ru_prompt
    assert "list_files" in en_prompt
    assert "This is not in your files." in en_prompt


def test_low_relevance_hits_trigger_no_relevant_excerpts_guard() -> None:
    from app.schemas.search import SearchResult
    from app.services.chat.prompts import build_no_relevant_fragments_notice
    from app.services.chat.service import should_inject_no_relevant_notice
    from app.services.chat.tools import CitationKey, _format_search_result
    from app.services.search import MIN_RELEVANT_HIT_SCORE

    weak_hit = SearchHit(
        chunk_id=uuid4(),
        file_id=uuid4(),
        file_title="Случайный.txt",
        file_format="txt",
        content="Случайное совпадение префикса",
        locator={"kind": "section", "heading": ""},
        rank=MIN_RELEVANT_HIT_SCORE * 0.5,
        label="Случайный.txt",
    )
    found_by_num: dict[int, SearchHit] = {}
    chunk_to_num: dict[CitationKey, int] = {}

    out_ru = _format_search_result(
        SearchResult(hits=[weak_hit], total_found=1, shown=1, mode="relaxed_fuzzy"),
        found_by_num,
        chunk_to_num,
        lang="ru",
    )
    assert "[РЕЛЕВАНТНЫХ ФРАГМЕНТОВ НЕ НАЙДЕНО]" in out_ru
    assert "В ваших файлах этого нет." in out_ru
    assert found_by_num == {}

    strong_hit = weak_hit.model_copy(update={"rank": MIN_RELEVANT_HIT_SCORE * 2.0})
    out_ok = _format_search_result(
        SearchResult(hits=[strong_hit], total_found=1, shown=1, mode="hybrid"),
        found_by_num,
        chunk_to_num,
        lang="ru",
    )
    assert "[1] Случайный.txt" in out_ok
    assert 1 in found_by_num

    # Decision helper for injecting the final context notice
    assert (
        should_inject_no_relevant_notice(
            found_hits_count=0,
            distinct_searches_count=3,
            tool_calls_used=3,
            list_files_used=False,
            table_query_used=False,
        )
        is True
    )
    assert (
        should_inject_no_relevant_notice(
            found_hits_count=0,
            distinct_searches_count=1,
            tool_calls_used=1,
            list_files_used=False,
            table_query_used=False,
        )
        is False
    )
    assert (
        should_inject_no_relevant_notice(
            found_hits_count=0,
            distinct_searches_count=3,
            tool_calls_used=3,
            list_files_used=True,
            table_query_used=False,
        )
        is False
    )
    assert (
        should_inject_no_relevant_notice(
            found_hits_count=1,
            distinct_searches_count=3,
            tool_calls_used=3,
            list_files_used=False,
            table_query_used=False,
        )
        is False
    )
    assert "В ваших файлах этого нет." in build_no_relevant_fragments_notice("ru")
    assert "This is not in your files." in build_no_relevant_fragments_notice("en")


def test_list_files_tool_formatting_and_status_event() -> None:
    from datetime import UTC, datetime

    from app.db.models.file import File
    from app.repositories.files import RecentFileRow
    from app.services.chat.tools import (
        _format_list_files_result,
        _tool_signature,
        build_tool_status_event,
    )

    tc = LLMToolCall(call_id="c1", name="list_files", arguments={})
    assert _tool_signature(tc) == ("list_files", "")
    status_ru = build_tool_status_event(tc, lang="ru")
    assert status_ru is not None
    assert "список файлов" in status_ru["text"].lower()

    assert "нет готовых файлов" in _format_list_files_result([], lang="ru")
    assert "No ready files" in _format_list_files_result([], lang="en")

    uid = uuid4()
    col_id = uuid4()
    f1 = File(
        id=uuid4(),
        user_id=uid,
        collection_id=col_id,
        title="Договор_2026.pdf",
        format="pdf",
        size_bytes=12000,
        status="ready",
        created_at=datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
    )
    f2 = File(
        id=uuid4(),
        user_id=uid,
        collection_id=col_id,
        title="Студенты.xlsx",
        format="xlsx",
        size_bytes=45000,
        status="ready",
        created_at=datetime(2026, 12, 12, 14, 0, tzinfo=UTC),
    )
    rows = [
        RecentFileRow(file=f1, collection_name="Договоры", collection_is_default=False),
        RecentFileRow(file=f2, collection_name="Личное", collection_is_default=True),
    ]

    formatted_ru = _format_list_files_result(rows, lang="ru")
    assert "Всего готовых файлов: 2." in formatted_ru
    assert (
        "1. Договор_2026.pdf | тип: PDF | загружен: 2026-12-10 | коллекция: Договоры"
        in formatted_ru
    )
    assert "2. Студенты.xlsx | тип: XLSX | загружен: 2026-12-12 | коллекция: Личное" in formatted_ru

    formatted_en = _format_list_files_result(rows, lang="en")
    assert "Total ready files: 2." in formatted_en
    assert "collection: Personal" in formatted_en
