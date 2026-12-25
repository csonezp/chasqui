"""Single-user optional web password authentication with scrypt & HMAC session cookies.

Design follows OWASP Session Management guidelines:
- Passwords hashed with stdlib hashlib.scrypt (16-byte random salt, N=16384, r=8, p=1)
- Stored in data/credentials/secrets.json (chmod 0600)
- Session cookie carries signed `<version>.<expires_epoch>.<hmac_hex>`
- Logout or password change immediately increments `session_version` (and rotates key on change),
  invalidating every previously issued cookie across all devices.
- Per-IP sliding-window rate limiter prevents brute-force password guessing.
"""

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict

from chasqui.config import PublicError

COOKIE_NAME = "chasqui_session"
SESSION_TTL_S = 30 * 86400
MAX_FAILURES = 5
LOCK_WINDOW_S = 900


def _scrypt_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)


class AuthManager:
    def __init__(self, files):
        self.files = files
        self._rate_lock = threading.Lock()
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _state(self) -> dict:
        return self.files.secret("web_auth") or {}

    def is_enabled(self) -> bool:
        return bool(self._state().get("enabled"))

    def check_rate_limit(self, client_ip: str):
        now_ts = time.monotonic()
        with self._rate_lock:
            recent = [ts for ts in self._failures.get(client_ip, []) if now_ts - ts < LOCK_WINDOW_S]
            self._failures[client_ip] = recent
            if len(recent) >= MAX_FAILURES:
                wait_min = max(1, int((LOCK_WINDOW_S - (now_ts - recent[0])) / 60) + 1)
                raise PublicError(f"连续登录失败次数过多，请在约 {wait_min} 分钟后重试", 429)

    def record_failure(self, client_ip: str):
        with self._rate_lock:
            self._failures[client_ip].append(time.monotonic())

    def clear_failures(self, client_ip: str):
        with self._rate_lock:
            self._failures.pop(client_ip, None)

    def verify_password(self, password: str) -> bool:
        state = self._state()
        if not state.get("enabled"):
            return True
        try:
            salt = base64.b64decode(state["salt_b64"])
            expected = base64.b64decode(state["hash_b64"])
        except (KeyError, ValueError):
            return False
        actual = _scrypt_hash(password, salt)
        return hmac.compare_digest(actual, expected)

    def set_password(self, new_password: str, current_password: str | None = None):
        cleaned = new_password.strip()
        if len(cleaned) < 8:
            raise PublicError("访问密码长度不能少于 8 位", 422)
        if len(cleaned) > 128:
            raise PublicError("访问密码长度不能超过 128 位", 422)
        with self.files.lock:
            state = self._state()
            if state.get("enabled") and (not current_password or not self.verify_password(current_password)):
                raise PublicError("当前访问密码不正确", 403)
            salt = secrets.token_bytes(16)
            digest = _scrypt_hash(cleaned, salt)
            next_version = int(state.get("session_version", 0)) + 1
            self.files.save_secret(
                "web_auth",
                {
                    "enabled": True,
                    "salt_b64": base64.b64encode(salt).decode("ascii"),
                    "hash_b64": base64.b64encode(digest).decode("ascii"),
                    "session_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
                    "session_version": next_version,
                },
            )

    def disable_password(self, current_password: str):
        with self.files.lock:
            state = self._state()
            if not state.get("enabled"):
                return
            if not current_password or not self.verify_password(current_password):
                raise PublicError("当前访问密码不正确", 403)
            next_version = int(state.get("session_version", 0)) + 1
            self.files.save_secret(
                "web_auth",
                {
                    "enabled": False,
                    "session_version": next_version,
                },
            )

    def issue_cookie(self, ttl_s: int = SESSION_TTL_S) -> str:
        state = self._state()
        if not state.get("enabled"):
            return ""
        key = base64.b64decode(state["session_key_b64"])
        version = int(state.get("session_version", 1))
        exp = int(time.time()) + ttl_s
        payload = f"{version}.{exp}"
        sig = hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_cookie(self, token: str | None) -> bool:
        state = self._state()
        if not state.get("enabled"):
            return True
        if not token:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        ver_s, exp_s, sig = parts
        try:
            version = int(ver_s)
            exp = int(exp_s)
            key = base64.b64decode(state["session_key_b64"])
        except (ValueError, KeyError):
            return False
        if version != int(state.get("session_version", 0)) or exp <= time.time():
            return False
        expected = hmac.new(key, f"{ver_s}.{exp_s}".encode("ascii"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def logout(self):
        """Increment session_version to immediately invalidate all existing cookies."""
        with self.files.lock:
            state = self._state()
            if not state.get("enabled"):
                return
            state["session_version"] = int(state.get("session_version", 0)) + 1
            self.files.save_secret("web_auth", state)
