import httpx
import pytest

from app.llm.http import model_http_client, model_http_pool


@pytest.mark.asyncio
async def test_pool_reuses_client_without_sharing_provider_cookies(monkeypatch):
    seen = []

    def provider(request):
        seen.append((request.headers["authorization"], request.headers.get("cookie")))
        return httpx.Response(200, headers={"Set-Cookie": "provider_session=first; Path=/"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(provider), **kw),
    )
    async with model_http_pool():
        async with model_http_client() as first:
            await first.get("https://provider.test/v1/chat", headers={"Authorization": "Bearer one"})
        async with model_http_client() as second:
            assert second is first
            await second.get("https://provider.test/v1/chat", headers={"Authorization": "Bearer two"})

    assert seen == [("Bearer one", None), ("Bearer two", None)]
    assert first.is_closed
    async with model_http_client() as standalone:
        assert standalone is not first
        assert not standalone.is_closed
    assert standalone.is_closed
