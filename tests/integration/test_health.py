from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


async def test_health_returns_200_when_database_is_available(test_app: FastAPI) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_returns_503_when_database_is_unavailable(
    unavailable_db_app: FastAPI,
) -> None:
    transport = ASGITransport(app=unavailable_db_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unavailable"}


async def test_healthz_returns_200_when_database_is_available(test_app: FastAPI) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_healthz_returns_503_when_database_is_unavailable(
    unavailable_db_app: FastAPI,
) -> None:
    transport = ASGITransport(app=unavailable_db_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"status": "error"}
