"""/ask accepts at most MAX_ASK_IMAGES attached images."""

import pytest
from pydantic import ValidationError

from app.api.v1.endpoints import ask


def test_four_images_are_accepted():
    ask.AskPayload(query="q", images_b64=["a"] * 4)


def test_five_images_are_rejected():
    with pytest.raises(ValidationError):
        ask.AskPayload(query="q", images_b64=["a"] * 5)


def test_no_images_is_fine():
    ask.AskPayload(query="q")
