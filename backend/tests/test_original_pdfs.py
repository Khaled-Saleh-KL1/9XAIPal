import io
from contextlib import closing
from uuid import uuid4

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from pydantic import SecretStr

from app.services import original_pdfs


@pytest.fixture
def r2(monkeypatch, tmp_path):
    endpoint = "https://example.r2.cloudflarestorage.com"
    settings = original_pdfs.settings
    monkeypatch.setattr(settings, "r2_bucket", "papers")
    monkeypatch.setattr(settings, "r2_endpoint_url", endpoint)
    monkeypatch.setattr(settings, "r2_access_key_id", SecretStr("test-key"))
    monkeypatch.setattr(settings, "r2_secret_access_key", SecretStr("test-secret"))
    monkeypatch.setattr(original_pdfs, "documents_dir", lambda: tmp_path)
    with Stubber(original_pdfs._client(endpoint, "test-key", "test-secret")) as stub:
        yield stub
        stub.assert_no_pending_responses()


def test_legacy_pdf_preferred(r2, tmp_path):
    legacy = tmp_path / "legacy.pdf"
    legacy.write_bytes(b"%PDF-legacy")
    with original_pdfs.local_copy(uuid4(), legacy) as path:
        assert path == legacy
    assert legacy.exists()


def test_worker_borrows_a_temporary_pdf(r2):
    doc = uuid4()
    pdf = b"%PDF-remote"
    r2.add_response("get_object", {
        "Body": StreamingBody(io.BytesIO(pdf), len(pdf)), "ContentLength": len(pdf),
    }, {"Bucket": "papers", "Key": f"original-pdfs/{doc}.pdf"})
    with original_pdfs.local_copy(doc) as path:
        assert path.read_bytes() == pdf
    assert not path.exists()


def test_range_response_and_missing_object(r2):
    doc = uuid4()
    params = {"Bucket": "papers", "Key": f"original-pdfs/{doc}.pdf"}
    r2.add_response("get_object", {
        "Body": StreamingBody(io.BytesIO(b"PDF"), 3), "ContentLength": 3, "ContentRange": "bytes 1-3/7",
    }, {**params, "Range": "bytes=1-3"})
    result = original_pdfs.download(doc, "bytes=1-3")
    with closing(result["Body"]) as body:
        assert body.read() == b"PDF"
    assert result["ContentRange"] == "bytes 1-3/7"
    r2.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404, expected_params=params)
    assert original_pdfs.download(doc) is None


def test_access_failure_is_a_storage_outage(r2):
    doc = uuid4()
    r2.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403,
                        expected_params={"Bucket": "papers", "Key": f"original-pdfs/{doc}.pdf"})
    with pytest.raises(original_pdfs.StorageUnavailable):
        original_pdfs.download(doc)
