"""One pinned endpoint means readers are offered exactly its model."""

from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.llm import availability, catalog, resolver


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "custom")
    monkeypatch.setattr(settings, "llm_base_url", "https://gateway.example/v1")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "chat_model", "gemma-4-26b")
    monkeypatch.setattr(settings, "nvidia_api_key", "nv")


@pytest.mark.asyncio
async def test_catalog_offers_only_the_pinned_model(pinned, monkeypatch):
    # Ollama answering and an NVIDIA key being present must not add models.
    monkeypatch.setattr(resolver, "ollama_reachable", AsyncMock(return_value=True))
    monkeypatch.setattr(
        availability, "get_model_availability", AsyncMock(return_value={})
    )

    result = await catalog.list_chat_models()

    assert [m["name"] for m in result["models"]] == ["gemma-4-26b"]
    assert result["default"] == "gemma-4-26b"


@pytest.mark.parametrize("remembered", ["gemma4:31b", "meta/muse-glimmer-30b"])
def test_a_remembered_model_choice_falls_back_to_the_default(pinned, remembered):
    assert catalog.resolve_requested_model(remembered) is None
    assert catalog.resolve_requested_model("gemma-4-26b") == "gemma-4-26b"


def test_the_pinned_model_is_sent_to_the_pinned_endpoint(pinned):
    [target] = resolver.targets_for_sync("gemma-4-26b")

    assert (target.provider, target.base_url, target.api_key) == (
        "custom", "https://gateway.example/v1", "k",
    )


def test_auto_keeps_every_choice(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "auto")

    assert resolver.exclusive_model() is None
    assert catalog.resolve_requested_model("gemma4:31b") == "gemma4:31b"
