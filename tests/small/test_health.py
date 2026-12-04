"""Health endpoint contract tests."""

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.config import Settings
from app.main import app, create_app


@pytest.fixture
def anyio_backend() -> str:
    """Run the ASGI contract in one asyncio event loop."""
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.small
async def test_health_returns_service_status() -> None:
    """The health endpoint reports availability without internal details."""
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
@pytest.mark.small
async def test_production_swagger_is_public() -> None:
    """Anonymous visitors can load Swagger UI and its API schema."""
    settings = Settings(
        environment="production",
        debug=False,
        database_url=SecretStr("mysql+pymysql://db/collector"),
    )
    production_app = create_app(settings)
    transport = ASGITransport(app=production_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        docs = await client.get("/docs")
        schema = await client.get("/openapi.json")

    assert docs.status_code == status.HTTP_200_OK
    assert "Swagger UI" in docs.text
    assert "/openapi.json" in docs.text
    assert schema.status_code == status.HTTP_200_OK
    assert "/health" in schema.json()["paths"]


@pytest.mark.anyio
@pytest.mark.small
async def test_production_controls_require_credentials() -> None:
    """Reject anonymous access before opening a database connection."""
    settings = Settings(
        environment="production",
        debug=False,
        database_url=SecretStr("mysql+pymysql://db/collector"),
    )
    async with AsyncClient(
        transport=ASGITransport(app=create_app(settings)),
        base_url="http://test",
    ) as client:
        response = await client.get("/collection-controls")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
