"""The reader's HTTP client: the same request the MinerU 3.4.5 command line sends, the same files out, and a
non-zero exit with the reason on stderr whenever the command line would have failed."""
import io
import json
import subprocess
import sys
import threading
import zipfile
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.config import settings
from app.extraction import mineru_client, reader_http

# build_request_form_data() of mineru 3.4.5 for `-m auto -b pipeline -l en -s 8 -e 15`.
FORM = {
    "lang_list": "en", "backend": "pipeline", "effort": "medium", "parse_method": "auto",
    "formula_enable": "true", "table_enable": "true", "image_analysis": "true", "return_md": "true",
    "return_middle_json": "true", "return_model_output": "true", "return_content_list": "true",
    "return_images": "true", "response_format_zip": "true", "return_original_file": "true",
    "client_side_output_generation": "false", "start_page_id": "8", "end_page_id": "15",
}


def _zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class Reader:
    def __init__(self):
        self.health = (200, {"status": "healthy"})
        self.accept = 202
        self.statuses = ["pending", "processing", "completed"]
        self.result = (200, "application/zip", _zip({"doc/auto/doc.md": "# Title", "doc/auto/images/a.jpg": b"j"}))
        self.form, self.uploaded, self.polls = {}, None, 0


@pytest.fixture
def reader():
    state = Reader()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            base = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/health":
                self.send(*state.health)
            elif self.path == "/tasks/t1":
                status = state.statuses[min(state.polls, len(state.statuses) - 1)]
                state.polls += 1
                self.send(200, {"status": status, "error": "boom" if status == "failed" else None})
            else:
                assert self.path == "/tasks/t1/result", base
                code, kind, data = state.result
                self.send(code, data, kind)

        def do_POST(self):
            assert self.path == "/tasks"
            body = self.rfile.read(int(self.headers["Content-Length"]))
            message = BytesParser(policy=default).parsebytes(
                b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if part.get_filename():
                    state.uploaded = (name, part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
                else:
                    state.form[name] = part.get_content().strip()
            base = f"http://127.0.0.1:{self.server.server_port}"
            self.send(state.accept, {"task_id": "t1", "status_url": f"{base}/tasks/t1",
                                     "result_url": f"{base}/tasks/t1/result"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.4 test")
    return path


def _run(reader, pdf, out, *extra):
    return reader_http.main(["-p", str(pdf), "-o", str(out), "-l", "en", "--api-url", reader.url, *extra])


def test_it_sends_the_command_lines_request_and_writes_its_files(reader, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(reader_http, "POLL_SECONDS", 0.01)
    out = tmp_path / "out"

    assert _run(reader, pdf, out, "-s", "8", "-e", "15") == 0

    assert reader.form == FORM
    assert reader.uploaded == ("files", "doc.pdf", "application/pdf", b"%PDF-1.4 test")
    assert reader.polls == 3
    assert (out / "doc/auto/doc.md").read_text() == "# Title"
    assert (out / "doc/auto/images/a.jpg").read_bytes() == b"j"


def test_the_whole_document_is_asked_for_as_the_command_line_does(reader, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(reader_http, "POLL_SECONDS", 0.01)
    assert _run(reader, pdf, tmp_path / "out") == 0
    assert (reader.form["start_page_id"], reader.form["end_page_id"]) == ("0", "99999")


@pytest.mark.parametrize("broken,reason", [
    (dict(health=(503, {"status": "unhealthy"})), "503"),
    (dict(health=(200, {"status": "starting"})), "starting"),
    (dict(accept=500), "500"),
    (dict(statuses=["failed"]), "boom"),
    (dict(statuses=["processing"]), "Timed out"),
    (dict(result=(409, "application/json", b'{"detail": "not ready"}')), "409"),
    (dict(result=(200, "application/json", b"{}")), "ZIP"),
    (dict(result=(200, "application/zip", _zip({"../outside.md": "x"}))), "unsafe"),
])
def test_it_fails_where_the_command_line_fails(reader, pdf, tmp_path, monkeypatch, capsys, broken, reason):
    monkeypatch.setattr(reader_http, "POLL_SECONDS", 0.01)
    monkeypatch.setenv("MINERU_TASK_RESULT_TIMEOUT_SECONDS", "1")
    for name, value in broken.items():
        setattr(reader, name, value)

    assert _run(reader, pdf, tmp_path / "out") == 1

    assert reason in capsys.readouterr().err
    assert not (tmp_path / "outside.md").exists()


def test_timeouts_are_those_of_the_patched_command_line():
    """Dockerfile.mineru raises the CLI's HTTP timeouts for long books; this client keeps them."""
    patched = (Path(__file__).resolve().parents[1] / "Dockerfile.mineru").read_text()
    assert "httpx.Timeout(connect=10, read=1800, write=600, pool=60)" in patched
    assert reader_http.TIMEOUT.as_dict() == {"connect": 10, "read": 1800, "write": 600, "pool": 60}


def test_the_worker_runs_it_as_a_child_under_the_same_limit(reader, pdf, tmp_path, monkeypatch):
    """A real process: supervision, the timeout and the kill work on it as they did on the command line."""
    seen = {}
    real = subprocess.run

    def spy(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        return real(cmd, **kwargs)

    monkeypatch.setattr(mineru_client.subprocess, "run", spy)
    out = tmp_path / "out"

    mineru_client._run_reader(pdf, out, reader.url, None, (8, 15))

    assert seen["cmd"][:2] == [sys.executable, str(Path(reader_http.__file__))]
    assert seen["timeout"] == settings.mineru_timeout_sec
    assert reader.form["parse_method"] == "auto" and reader.form["start_page_id"] == "8"
    assert (out / "doc/auto/doc.md").exists()

    reader.statuses, reader.polls = ["failed"], 0
    with pytest.raises(mineru_client.MinerUError, match="boom"):
        mineru_client._run_reader(pdf, out, reader.url, None, None)
    reader.statuses, reader.polls = ["processing"], 0
    with pytest.raises(subprocess.TimeoutExpired):
        mineru_client._run_reader(pdf, out, reader.url, None, None, timeout=1.5)


@pytest.mark.parametrize("value,seconds", [("0", 3600.0), ("junk", 3600.0), ("5", 5.0)])
def test_a_useless_time_limit_means_the_default_as_in_the_command_line(monkeypatch, value, seconds):
    monkeypatch.setenv("MINERU_TASK_RESULT_TIMEOUT_SECONDS", value)
    assert reader_http._seconds("MINERU_TASK_RESULT_TIMEOUT_SECONDS", 3600.0) == seconds
