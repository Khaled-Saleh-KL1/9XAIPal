"""Stand-ins for Firebase Authentication and Google sign-in, plus shared fixtures.

``FakeFirebase`` speaks the Identity Toolkit REST calls the app makes (signUp,
signInWithPassword, sendOobCode, lookup) and publishes an RSA key as an X.509
certificate the way Google's securetoken endpoint does. Knobs a test turns:

* ``fail_next[action_fragment] = "CODE"``: the next call whose path contains the
  fragment answers that Firebase error.   * ``unreachable = True``: every call fails.
* ``mutate(claims)``: change the claims of the next minted ID token.
* ``add_user(...)``: an account made OUTSIDE our routes (what an attacker would do).
* ``reset_password(email, new)``: what using the reset link does.
* ``sent``: every mail Firebase "sent" as (kind, email).  ``calls``: every (action, body).

``FakeGoogle`` serves the JWKS and the token endpoint; ``grant(...)`` prepares a code.
"""

from __future__ import annotations

import base64
import datetime
import json
import secrets
import time
from urllib.parse import parse_qs, urlparse

from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from app.core import firebase, google_oidc, turnstile
from app.core.config import settings
from app.main import app

REAL_REQUIRE_HUMAN = turnstile.require_human   # tests that are about the human check put this back (see test_firebase_signin.enforce_turnstile)

API_KEY = "test-web-api-key"
PROJECT_ID = "test-project"
GOOGLE_CLIENT_ID = "test-google-client.apps.example"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_rs256(key, claims: dict, kid: str, alg: str = "RS256") -> str:
    head = _b64(json.dumps({"alg": alg, "typ": "JWT", "kid": kid}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


class FakeFirebase:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "fb-key-1"
        self.users: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}
        self.sent: list[tuple[str, str]] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_next: dict[str, str] = {}
        self.mutate = None
        self.unreachable = False
        self.cert_calls = 0
        self._clock = 0

    def _tick(self) -> int:
        """Strictly increasing milliseconds, so 'later than the baseline' is never a coin toss."""
        self._clock = max(self._clock + 1000, int(time.time() * 1000))
        return self._clock

    # helpers for tests
    def add_user(self, email, password="correct horse battery", *, verified=False) -> str:
        uid = "fb-" + secrets.token_hex(8)
        ms = self._tick()
        self.users[uid] = {"uid": uid, "email": email.lower(), "password": password, "verified": verified,
                           "password_ms": ms, "disabled": False}
        return uid

    def by_email(self, email):
        return next((u for u in self.users.values() if u["email"] == email.lower()), None)

    def reset_password(self, email, new_password) -> None:
        user = self.by_email(email)
        user["verified"] = True
        user["password"] = new_password
        user["password_ms"] = self._tick()

    def change_email(self, old, new) -> None:
        self.by_email(old)["email"] = new

    def mails(self, kind="PASSWORD_RESET"):
        return [e for k, e in self.sent if k == kind]

    def cert_pem(self) -> str:
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "securetoken.test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(self.key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
                .sign(self.key, hashes.SHA256()))
        return cert.public_bytes(serialization.Encoding.PEM).decode()

    def mint(self, uid: str, **override) -> str:
        user = self.users[uid]
        now = int(time.time())
        claims = {"iss": f"https://securetoken.google.com/{PROJECT_ID}", "aud": PROJECT_ID, "sub": uid,
                  "iat": now, "exp": now + 3600, "auth_time": now, "email": user["email"],
                  "email_verified": user["verified"],
                  "firebase": {"sign_in_provider": "password", "identities": {"email": [user["email"]]}}}
        claims.update(override)
        if self.mutate:
            claims = self.mutate(claims) or claims
        token = sign_rs256(self.key, claims, self.kid)
        self.tokens[token] = uid
        return token

    @staticmethod
    def _error(message, status=400):
        return httpx.Response(status, json={"error": {"code": status, "message": message}})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("down")
        path = request.url.path
        text = request.content.decode() if request.content else ""
        if "securetoken@system" in path:
            self.cert_calls += 1
            return httpx.Response(200, json={self.kid: self.cert_pem()}, headers={"cache-control": "public, max-age=19000"})
        action = path.rsplit("/", 1)[-1]
        self.calls.append((action, text))
        if request.url.params.get("key") != API_KEY:
            return self._error("API key not valid.")
        for fragment, code in list(self.fail_next.items()):
            if fragment in action:
                del self.fail_next[fragment]
                return self._error(code)
        body = json.loads(text) if text else {}
        if action == "accounts:signUp":
            if self.by_email(body["email"]):
                return self._error("EMAIL_EXISTS")
            if len(body["password"]) < 6:
                return self._error("WEAK_PASSWORD : Password should be at least 6 characters")
            uid = self.add_user(body["email"], body["password"])
            return httpx.Response(200, json={"idToken": self.mint(uid), "localId": uid, "email": body["email"]})
        if action == "accounts:signInWithPassword":
            user = self.by_email(body["email"])
            if user is None or user["password"] != body["password"]:
                return self._error("INVALID_LOGIN_CREDENTIALS")
            if user["disabled"]:
                return self._error("USER_DISABLED")
            return httpx.Response(200, json={"idToken": self.mint(user["uid"]), "localId": user["uid"]})
        if action == "accounts:sendOobCode":
            if not self.by_email(body["email"]):
                return self._error("EMAIL_NOT_FOUND")
            self.sent.append((body["requestType"], body["email"].lower()))
            return httpx.Response(200, json={"email": body["email"]})
        if action == "accounts:lookup":
            uid = self.tokens.get(body.get("idToken", ""))
            if uid is None:
                return self._error("INVALID_ID_TOKEN")
            user = self.users[uid]
            return httpx.Response(200, json={"users": [{
                "localId": uid, "email": user["email"], "emailVerified": user["verified"],
                "passwordUpdatedAt": user["password_ms"]}]})
        return httpx.Response(404, json={"error": {"message": "NOT_FOUND"}})

    def transport(self):
        return httpx.MockTransport(self.handle)


class FakeGoogle:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "g-key-1"
        self.codes: dict[str, dict] = {}
        self.token_requests: list[dict] = []

    def jwks(self) -> dict:
        n = self.key.public_key().public_numbers()
        enc = lambda i: _b64(i.to_bytes((i.bit_length() + 7) // 8, "big"))
        return {"keys": [{"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig", "n": enc(n.n), "e": enc(n.e)}]}

    def grant(self, *, nonce, sub="g-123", email="person@example.com", verified=True, name="Pat Person", **override) -> str:
        """A code the token endpoint will redeem for an ID token with these claims."""
        now = int(time.time())
        claims = {"iss": "https://accounts.google.com", "aud": GOOGLE_CLIENT_ID, "sub": sub, "iat": now,
                  "exp": now + 3600, "nonce": nonce, "email": email, "email_verified": verified, "name": name}
        claims.update(override)
        code = "code-" + secrets.token_hex(6)
        self.codes[code] = claims
        return code

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/v3/certs":
            return httpx.Response(200, json=self.jwks())
        if request.url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            claims = self.codes.pop(form.get("code", ""), None)
            if claims is None or form.get("client_id") != GOOGLE_CLIENT_ID or not form.get("code_verifier"):
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": sign_rs256(self.key, claims, self.kid), "access_token": "x"})
        return httpx.Response(404)

    def transport(self):
        return httpx.MockTransport(self.handle)


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=False)
async def fresh_redis():
    import app.core.redis as redis_module
    redis_module._client = None
    r = redis_module.get_redis()
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()
    redis_module._client = None


@pytest.fixture
def visitor_ip():
    """A visitor address of this test's own (the ASGI peer is loopback, a trusted proxy, so X-Real-IP is believed).
    Keeps the app-wide in-memory request limiter from counting one test's traffic against the next test's."""
    n = secrets.randbits(24)
    return f"10.{n >> 16}.{(n >> 8) & 255}.{n & 255}"


@pytest.fixture
async def signin_client(fresh_redis, visitor_ip):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Real-IP": visitor_ip}) as c:
        yield c


@pytest.fixture
def new_client(fresh_redis, visitor_ip):
    """Make another browser (its own cookie jar, same visitor address) against the same app."""
    def make():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-Real-IP": visitor_ip})

    yield make


@pytest.fixture
def fb(monkeypatch):
    """Firebase mode ON against the fake."""
    fake = FakeFirebase()
    monkeypatch.setattr(settings, "firebase_api_key", API_KEY)
    monkeypatch.setattr(settings, "firebase_project_id", PROJECT_ID)
    monkeypatch.setattr(settings, "firebase_auth_mode", "on")
    # Firebase mode needs Turnstile to be configured (settings.firebase_enabled). Most tests are not about the
    # human check, so it is configured but waved through; enforce_turnstile() puts the real check back.
    monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")
    monkeypatch.setattr(turnstile, "require_human", AsyncMock(return_value=None))
    monkeypatch.setattr(firebase, "_transport", fake.transport())
    # Refused sign-ins are padded to a time floor in production; tests that are not about timing skip the wait.
    from app.services import signin as signin_service
    monkeypatch.setattr(signin_service, "FAIL_FLOOR_SECONDS", 0.0)
    monkeypatch.setattr(signin_service, "FAIL_JITTER_SECONDS", 0.0)
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "LOGIN_SLOW_STEP", 0.0)   # the slow-down past the failure threshold is tested on its own
    firebase.reset_key_cache()
    yield fake
    firebase.reset_key_cache()


@pytest.fixture
def goog(monkeypatch):
    """Google sign-in configured against the fake."""
    fake = FakeGoogle()
    monkeypatch.setattr(settings, "google_oauth_client_id", GOOGLE_CLIENT_ID)
    monkeypatch.setattr(settings, "google_oauth_client_secret", "test-google-secret")
    monkeypatch.setattr(settings, "public_url", "https://pal.example.test")
    monkeypatch.setattr(google_oidc, "_transport", fake.transport())
    monkeypatch.setattr(google_oidc, "JWKS_URL", "https://google.test/oauth2/v3/certs")
    monkeypatch.setattr(google_oidc, "TOKEN_URL", "https://google.test/token")
    google_oidc.reset_key_cache()
    yield fake
    google_oidc.reset_key_cache()


async def all_pending_tasks_done():
    """Background work (the setup mail) runs inside the ASGI call under httpx, so nothing to await."""
    return None


async def user_row(email):
    from sqlalchemy import text
    from app.database.connection import async_session_factory
    async with async_session_factory() as db:
        row = (await db.execute(text("SELECT * FROM users WHERE LOWER(email)=LOWER(:e)"), {"e": email})).mappings().first()
        return dict(row) if row else None


async def records_for(email):
    from sqlalchemy import text
    from app.database.connection import async_session_factory
    async with async_session_factory() as db:
        rows = (await db.execute(text(
            "SELECT p.* FROM password_accounts p JOIN users u ON u.id=p.user_id WHERE LOWER(u.email)=LOWER(:e) ORDER BY p.created_at"
        ), {"e": email})).mappings().all()
        return [dict(r) for r in rows]


async def make_local_user(email="alice@example.com", password="correct horse battery", name="Alice"):
    """An existing account made the old way (local Argon2 hash)."""
    from app.core.auth import hash_password
    from app.database.connection import async_session_factory
    from app.database.repositories import users as user_repo
    async with async_session_factory() as db:
        user = await user_repo.create_user(db, email=email.lower(), password_hash=hash_password(password), display_name=name)
        await db.commit()
        return user


def parse_start(location: str) -> tuple[str, str, dict]:
    q = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    return q["state"], q["nonce"], q
