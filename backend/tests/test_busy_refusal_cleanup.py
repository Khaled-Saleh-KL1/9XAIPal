"""A busy refusal must not leave an empty note / user turn behind."""

import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api import deps


@contextlib.asynccontextmanager
async def _busy(_user):
    raise deps.AskBusy(429, "busy", 5)
    yield  # pragma: no cover


class _Session:
    commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def commit(self):
        _Session.commits += 1


async def _drain(response):
    return [chunk async for chunk in response.body_iterator]


@pytest.mark.asyncio
async def test_study_turn_is_deleted_when_busy(monkeypatch):
    from app.api.v1.endpoints import studies

    uid, turn_id = uuid4(), uuid4()
    monkeypatch.setattr(studies, "ask_slot", _busy)
    monkeypatch.setattr(studies, "_resolve_scope", AsyncMock(return_value=(None, [])))
    monkeypatch.setattr(studies, "resolve_requested_model", lambda m: None)
    for fn in ("list_turns",):
        monkeypatch.setattr(studies.study_repo, fn, AsyncMock(return_value=[]))
    monkeypatch.setattr(studies.study_repo, "latest_conversation_id", AsyncMock(return_value=None))
    monkeypatch.setattr(studies.study_repo, "add_turn", AsyncMock(return_value={"id": turn_id}))
    delete = AsyncMock()
    monkeypatch.setattr(studies.study_repo, "delete_turn", delete)
    monkeypatch.setattr(studies.sticky_repo, "list_stickies", AsyncMock(return_value=[]))
    monkeypatch.setattr(studies, "async_session_factory", lambda: _Session())
    db = SimpleNamespace(commit=AsyncMock())

    resp = await studies.chat_stream("library", studies.ChatRequest(question="hi"), db=db, current_user={"id": uid})
    out = "".join(await _drain(resp))

    assert '"type": "error"' in out and "busy" in out
    delete.assert_awaited_once()
    assert delete.await_args.args[1:] == (turn_id, uid)


@pytest.mark.asyncio
async def test_note_is_deleted_when_busy(monkeypatch):
    from app.api.v1.endpoints import notes

    uid, pid, note_id = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(notes, "ask_slot", _busy)
    monkeypatch.setattr(notes.doc_service, "get_document", AsyncMock(return_value={"id": pid}))
    monkeypatch.setattr(notes.chunk_repo, "get_chunk_by_sequence", AsyncMock(return_value=None))
    monkeypatch.setattr(notes, "resolve_requested_model", lambda m: None)
    monkeypatch.setattr(notes.note_repo, "create_note", AsyncMock(return_value={"id": note_id}))
    delete = AsyncMock()
    monkeypatch.setattr(notes.note_repo, "delete_note", delete)
    monkeypatch.setattr(notes, "async_session_factory", lambda: _Session())
    db = SimpleNamespace(commit=AsyncMock())
    payload = notes.NoteRequest(question="q", anchor=notes.NoteAnchor(kind="document", sequence_id=1))

    resp = await notes.create_note_stream(pid, payload, db=db, current_user={"id": uid})
    out = "".join(await _drain(resp))

    assert '"type": "error"' in out
    delete.assert_awaited_once()
    assert delete.await_args.args[1] == note_id
