"""The tracked nginx config: big bodies only on the upload routes."""

import re
from pathlib import Path

CONF = (Path(__file__).resolve().parents[1] / "nginx" / "9xaipal.conf").read_text()


def test_default_body_limit_is_small():
    assert re.search(r"^    client_max_body_size 50m;", CONF, re.M)
    assert "500m" not in CONF


def test_upload_routes_allow_310m_and_come_before_the_general_api_block():
    upload = CONF.index("location ~ ^/api/v1/(papers|documents)/upload$")
    general = CONF.index("location ~ ^/api/ {")
    assert upload < general
    block = CONF[upload:general]
    assert "client_max_body_size 310m;" in block
    assert "proxy_pass http://127.0.0.1:8000;" in block


def test_default_limit_fits_the_chat_image_cap():
    from app.api.v1.endpoints.ask import MAX_ASK_IMAGES

    default_mb = int(re.search(r"^    client_max_body_size (\d+)m;", CONF, re.M).group(1))
    assert MAX_ASK_IMAGES * 10.7 + 2 <= default_mb
