"""MINERU_API_URL: use the shared always-on MinerU server when it is healthy,
otherwise the old per-extraction local subprocess. Network and subprocess are
mocked; no real MinerU runs."""

from unittest.mock import MagicMock

import pytest

from app.core.config import settings
from app.extraction import mineru_client

SHARED = "http://mineru-shared:8000"
LOCAL = "http://127.0.0.1:1"


class _Resp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = {"status": "healthy"} if body is None else body

    def json(self):
        return self._body


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Drive extract_pdf_sync with fakes; returns a callable with a .state dict."""
    monkeypatch.setattr(mineru_client, "extracted_dir", lambda: tmp_path)
    monkeypatch.setattr(mineru_client.shutil, "which", lambda _b: "/usr/bin/mineru")
    monkeypatch.setattr(mineru_client, "get_page_count", lambda _p: 16)
    monkeypatch.setattr(mineru_client, "_build_mineru_env", lambda: {})
    monkeypatch.setattr(settings, "allow_pymupdf_fallback", False)
    monkeypatch.setattr(mineru_client, "_merge_batch_outputs", lambda *a, **k: None)
    md = tmp_path / "doc" / "x.md"
    md.parent.mkdir()
    md.write_text("# md")
    monkeypatch.setattr(mineru_client, "find_markdown_output", lambda _d: md)

    state = {"started": 0, "stopped": 0}
    proc = MagicMock()

    def start(env):
        state["started"] += 1
        return LOCAL, proc, tmp_path / "log", tmp_path / "scratch"

    monkeypatch.setattr(mineru_client, "_start_mineru_api_server", start)
    monkeypatch.setattr(
        mineru_client, "_stop_mineru_api_server",
        lambda *a, **k: state.__setitem__("stopped", state["stopped"] + 1),
    )
    pdf = tmp_path / "doc.pdf"
    pdf.write_text("x")

    def go(batch_size="8"):
        monkeypatch.setenv("MINERU_PAGE_BATCH_SIZE", batch_size)
        mineru_client.extract_pdf_sync(pdf, "doc")
        return state

    go.state = state
    return go


def _cli_urls(monkeypatch, fail_on_shared_after=None):
    """Replace _run_mineru_cli and record api_url per call. Optionally make
    shared-URL calls fail once more than N of them have happened."""
    urls = []

    def fake(binary, pdf, out, api_url, env, page_range):
        urls.append(api_url)
        if (
            fail_on_shared_after is not None
            and api_url == SHARED
            and urls.count(SHARED) > fail_on_shared_after
        ):
            raise mineru_client.MinerUError("mineru failed (exit 1): shared died")

    monkeypatch.setattr(mineru_client, "_run_mineru_cli", fake)
    return urls


def test_healthy_shared_server_gets_the_cli_and_no_subprocess_starts(run, monkeypatch):
    monkeypatch.setenv("MINERU_API_URL", SHARED + "/")
    monkeypatch.setattr(mineru_client.httpx, "get", lambda url, timeout: _Resp())
    urls = _cli_urls(monkeypatch)
    state = run()
    assert urls == [SHARED, SHARED]
    assert state["started"] == 0


def test_unhealthy_shared_server_falls_back_to_the_local_subprocess(run, monkeypatch):
    monkeypatch.setenv("MINERU_API_URL", SHARED)
    monkeypatch.setattr(
        mineru_client.httpx, "get", lambda url, timeout: _Resp(503, {"status": "starting"})
    )
    urls = _cli_urls(monkeypatch)
    state = run()
    assert urls == [LOCAL, LOCAL]
    assert state["started"] == 1 and state["stopped"] == 1


def test_unreachable_shared_server_falls_back_to_the_local_subprocess(run, monkeypatch):
    monkeypatch.setenv("MINERU_API_URL", SHARED)

    def boom(url, timeout):
        raise OSError("name resolution failed")

    monkeypatch.setattr(mineru_client.httpx, "get", boom)
    urls = _cli_urls(monkeypatch)
    state = run()
    assert urls == [LOCAL, LOCAL]
    assert state["started"] == 1


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_or_empty_setting_uses_the_local_subprocess_without_any_health_call(
    run, monkeypatch, value
):
    if value is None:
        monkeypatch.delenv("MINERU_API_URL", raising=False)
    else:
        monkeypatch.setenv("MINERU_API_URL", value)

    def no_network(url, timeout):
        raise AssertionError("health check must not run when the setting is empty")

    monkeypatch.setattr(mineru_client.httpx, "get", no_network)
    urls = _cli_urls(monkeypatch)
    state = run()
    assert urls == [LOCAL, LOCAL]
    assert state["started"] == 1


def test_shared_server_dying_mid_document_finishes_the_rest_locally(run, monkeypatch):
    monkeypatch.setenv("MINERU_API_URL", SHARED)
    monkeypatch.setattr(mineru_client.httpx, "get", lambda url, timeout: _Resp())
    urls = _cli_urls(monkeypatch, fail_on_shared_after=1)  # batch 1 ok, batch 2 fails
    state = run()
    # batch 1 shared; batch 2 tried shared, failed, retried locally
    assert urls == [SHARED, SHARED, LOCAL]
    assert state["started"] == 1 and state["stopped"] == 1


def test_local_failure_is_not_retried(run, monkeypatch):
    monkeypatch.setenv("MINERU_API_URL", "")
    urls = []

    def fake(binary, pdf, out, api_url, env, page_range):
        urls.append(api_url)
        raise mineru_client.MinerUError("mineru failed (exit 1): bad pdf")

    monkeypatch.setattr(mineru_client, "_run_mineru_cli", fake)
    with pytest.raises(mineru_client.MinerUError):
        run()
    assert urls == [LOCAL]
    assert run.state["started"] == 1


def test_prod_compose_wires_the_shared_server_and_dev_compose_is_untouched():
    import yaml
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    prod = yaml.safe_load((root / "docker-compose.prod.yml").read_text())
    worker = prod["services"]["celery_worker"]
    assert worker["environment"]["MINERU_API_URL"] == "${MINERU_API_URL-http://mineru-shared:8000}"
    assert set(worker["networks"]) == {"default", "mineru_9xaipal"}
    assert prod["networks"]["mineru_9xaipal"] == {"external": True}
    dev = yaml.safe_load((root / "docker-compose.yml").read_text())
    assert "MINERU_API_URL" not in dev["services"]["celery_worker"]["environment"]
