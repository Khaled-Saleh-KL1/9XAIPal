"""The RS256 verifier used by both the Firebase and the Google checks."""

import time

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core import jwt_rs256
from fake_signin import _b64, sign_rs256

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def claims(**kw):
    return {"exp": int(time.time()) + 600, **kw}


def test_valid_token_returns_claims():
    token = sign_rs256(KEY, claims(sub="x"), "k1")
    assert jwt_rs256.verify(token, lambda kid: KEY.public_key())["sub"] == "x"


def test_wrong_key_is_refused():
    token = sign_rs256(OTHER, claims(), "k1")
    with pytest.raises(jwt_rs256.TokenError) as e:
        jwt_rs256.verify(token, lambda kid: KEY.public_key())
    assert e.value.code == "signature"


@pytest.mark.parametrize("alg", ["none", "HS256", "RS512", "rs256"])
def test_other_algorithms_are_refused_before_any_key_is_used(alg):
    token = sign_rs256(KEY, claims(), "k1", alg=alg)

    def never(kid):
        raise AssertionError("key lookup must not happen")

    with pytest.raises(jwt_rs256.TokenError) as e:
        jwt_rs256.verify(token, never)
    assert e.value.code == "alg"


def test_expired_and_missing_exp_are_refused():
    with pytest.raises(jwt_rs256.TokenError):
        jwt_rs256.verify(sign_rs256(KEY, {"exp": int(time.time()) - 3600}, "k1"), lambda k: KEY.public_key())
    with pytest.raises(jwt_rs256.TokenError):
        jwt_rs256.verify(sign_rs256(KEY, {"sub": "x"}, "k1"), lambda k: KEY.public_key())


@pytest.mark.parametrize("junk", ["", "a.b", "a.b.c.d", "x" * 20000, "....", "é.é.é"])
def test_malformed_tokens_are_refused(junk):
    with pytest.raises(jwt_rs256.TokenError):
        jwt_rs256.verify(junk, lambda k: KEY.public_key())


def test_tampered_payload_is_refused():
    token = sign_rs256(KEY, claims(sub="victim"), "k1")
    head, _body, sig = token.split(".")
    payload = _b64(b'{"sub":"attacker","exp":9999999999}')
    forged = f"{head}.{payload}.{sig}"
    with pytest.raises(jwt_rs256.TokenError):
        jwt_rs256.verify(forged, lambda k: KEY.public_key())
