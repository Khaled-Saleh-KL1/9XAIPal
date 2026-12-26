"""One reader run over HTTP, as a small child process of the worker.

It sends what the ``mineru`` 3.4.5 command line sends to ``--api-url`` (POST /tasks, poll, download the result ZIP)
and unpacks the same files, without that command's start-up and its drawings of layout boxes, which nothing here
reads. A process of its own so that the worker's time limit, its lease on the job and its kill work on it as they did
on the command line. Run by file path: it imports nothing from the app."""
from __future__ import annotations

import argparse
import mimetypes
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

import httpx

POLL_SECONDS = 1.0
# The command line's timeouts, as Dockerfile.mineru patches them for long books.
TIMEOUT = httpx.Timeout(connect=10, read=1800, write=600, pool=60)


class ReaderError(Exception):
    pass


def _seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ[name])
    except (KeyError, ValueError):
        return default
    return value if value >= 1.0 else default           # as the command line: under a second is ignored


def _detail(response: httpx.Response) -> str:
    return f"{response.status_code} {response.text[:1000]}"


def _form(args: argparse.Namespace) -> dict:
    return {
        "lang_list": [args.lang], "backend": "pipeline", "effort": "medium", "parse_method": "auto",
        "formula_enable": "true", "table_enable": "true", "image_analysis": "true", "return_md": "true",
        "return_middle_json": "true", "return_model_output": "true", "return_content_list": "true",
        "return_images": "true", "response_format_zip": "true", "return_original_file": "true",
        "client_side_output_generation": "false", "start_page_id": str(args.start), "end_page_id": str(args.end),
    }


def _unpack(archive_path: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir.resolve()
    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            name = PurePosixPath(member.filename)
            target = (root / Path(*name.parts)).resolve()
            if name.is_absolute() or ".." in name.parts or (target != root and root not in target.parents):
                raise ReaderError(f"Refusing to extract unsafe ZIP entry: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, open(target, "wb") as handle:
                handle.write(source.read())


def _wait(client: httpx.Client, status_url: str) -> None:
    deadline = time.monotonic() + _seconds("MINERU_TASK_RESULT_TIMEOUT_SECONDS", 3600.0)
    while time.monotonic() < deadline:
        try:
            response = client.get(status_url)
        except httpx.ReadTimeout:
            time.sleep(POLL_SECONDS)
            continue
        if response.status_code != 200:
            raise ReaderError(f"Failed to query task status: {_detail(response)}")
        status = response.json().get("status")
        if status == "completed":
            return
        if status not in ("pending", "processing"):
            raise ReaderError(f"Task failed: {response.text[:1000]}")
        time.sleep(POLL_SECONDS)
    raise ReaderError("Timed out waiting for the result of the task")


def _download(client: httpx.Client, result_url: str, target) -> None:
    patience = httpx.Timeout(
        connect=10, read=_seconds("MINERU_TASK_RESULT_DOWNLOAD_TIMEOUT_SECONDS", 600.0), write=300, pool=30)
    with client.stream("GET", result_url, timeout=patience) as response:
        if response.status_code != 200:
            response.read()
            raise ReaderError(f"Failed to download the result ZIP: {_detail(response)}")
        if "application/zip" not in response.headers.get("content-type", ""):
            raise ReaderError(f"Expected a ZIP result, got {response.headers.get('content-type') or 'unknown'}")
        for chunk in response.iter_bytes():
            target.write(chunk)


def _run(args: argparse.Namespace) -> None:
    base = args.api_url.rstrip("/")
    pdf = Path(args.path)
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
        health = client.get(f"{base}/health")
        if health.status_code != 200 or health.json().get("status") != "healthy":
            raise ReaderError(f"The reader is not healthy: {_detail(health)}")
        with open(pdf, "rb") as handle:
            kind = mimetypes.guess_type(pdf.name)[0] or "application/octet-stream"
            response = client.post(f"{base}/tasks", data=_form(args), files=[("files", (pdf.name, handle, kind))])
        if response.status_code != 202:
            raise ReaderError(f"Failed to submit the parsing task: {_detail(response)}")
        task = response.json()
        if not all(isinstance(task.get(key), str) for key in ("status_url", "result_url")):
            raise ReaderError("The reader returned an invalid task payload")
        _wait(client, task["status_url"])
        with tempfile.NamedTemporaryFile(suffix=".zip", prefix="reader_result_") as result:
            _download(client, task["result_url"], result)
            result.flush()
            _unpack(Path(result.name), Path(args.out))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-p", dest="path", required=True)
    parser.add_argument("-o", dest="out", required=True)
    parser.add_argument("-l", dest="lang", required=True)
    parser.add_argument("-s", dest="start", type=int, default=0)
    parser.add_argument("-e", dest="end", type=int, default=99999)
    parser.add_argument("--api-url", required=True)
    try:
        _run(parser.parse_args(argv))
    except (ReaderError, httpx.HTTPError, OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
