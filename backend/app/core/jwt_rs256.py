"""A small, strict RS256 JSON Web Token verifier.

Both the Firebase ID-token check (app/core/firebase.py) and the Google ID-token
check (app/core/google_oidc.py) need exactly one thing: "was this token signed
by one of the provider's published RSA keys". The `cryptography` package that
is already in the image does that in a few lines, so no JWT library is added.
(`cryptography` arrives through google-auth, a dependency of the google-genai
client; if that ever changes, declare it in pyproject.toml and regenerate the
lock with the project's pinned uv.)

What this module does and does not do:

* Only `alg: RS256` is accepted. `none`, HS256 (the classic key-confusion
  attack) and every other algorithm are refused before any key is touched.
* The signature is checked with PKCS#1 v1.5 / SHA-256 against the key the
  caller picked by the header's `kid`.
* Claims are returned as a dict and NOT judged here, except that `exp` must be
  present and in the future. Issuer, audience, nonce, subject and the rest are
  each caller's job (they differ per provider).
"""

from __future__ import annotations

import base64
import json
import time
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

LEEWAY_SECONDS = 30
_MAX_TOKEN_LENGTH = 16384


class TokenError(Exception):
    """A token that must not be trusted. `code` is a short reason for logs."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _b64url(segment: str) -> bytes:
    if not segment or not segment.isascii():
        raise TokenError("malformed")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (ValueError, TypeError):
        raise TokenError("malformed") from None


def _json_object(segment: str) -> dict:
    try:
        value = json.loads(_b64url(segment))
    except (ValueError, UnicodeDecodeError):
        raise TokenError("malformed") from None
    if not isinstance(value, dict):
        raise TokenError("malformed")
    return value


def unverified_header(token: str) -> dict:
    """The token's header, for choosing a key. Never trust anything in it beyond that."""
    if not isinstance(token, str) or len(token) > _MAX_TOKEN_LENGTH:
        raise TokenError("malformed")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("malformed")
    return _json_object(parts[0])


def verify(
    token: str,
    key_for_kid: Callable[[str], "rsa.RSAPublicKey"],
    *,
    now: Callable[[], float] = time.time,
) -> dict:
    """Return the claims of an RS256 token signed by the key `key_for_kid(kid)` hands back."""
    header = unverified_header(token)
    if header.get("alg") != "RS256":
        raise TokenError("alg")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise TokenError("kid")
    key = key_for_kid(kid)
    head, body, sig = token.split(".")
    try:
        key.verify(_b64url(sig), f"{head}.{body}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise TokenError("signature") from None
    claims = _json_object(body)
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise TokenError("exp")
    if exp + LEEWAY_SECONDS < now():
        raise TokenError("expired")
    nbf = claims.get("nbf")
    if isinstance(nbf, (int, float)) and not isinstance(nbf, bool) and nbf - LEEWAY_SECONDS > now():
        raise TokenError("not_yet_valid")
    return claims


def rsa_key_from_jwk(jwk: dict) -> "rsa.RSAPublicKey":
    """An RSA public key from a JSON Web Key (Google's JWKS)."""
    if jwk.get("kty") != "RSA":
        raise TokenError("jwk")
    n, e = _b64url(str(jwk.get("n", ""))), _b64url(str(jwk.get("e", "")))
    return rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key()
