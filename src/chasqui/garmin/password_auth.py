import shutil
import tempfile
import threading
import time
from uuid import uuid4

from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

from chasqui.config import PublicError, now
from chasqui.garmin.personal_api import activity_page_params, check_gate, trip


class PasswordAuth:
    def __init__(self, store):
        self.store = store
        self.directory = store.files.root / "credentials" / "garmin_session"
        self.pending = {}
        self.lock = threading.RLock()

    def call(self, function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            chain = exc
            while chain is not None:
                response = getattr(chain, "response", None)
                status = getattr(response, "status_code", None) or getattr(chain, "status_code", None)
                if status in (401, 403, 429):
                    trip(self.store, status, getattr(response, "headers", {}).get("Retry-After"))
                chain = chain.__cause__
            if isinstance(exc, GarminConnectTooManyRequestsError):
                trip(self.store, 429)
            if isinstance(exc, GarminConnectAuthenticationError):
                trip(self.store, 401)
            raise PublicError("佳明会话请求失败，请检查授权或网络", 502) from None

    def persist(self, client):
        self.directory.mkdir(exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        client.client.dump(str(self.directory))
        for entry in self.directory.iterdir():
            if entry.is_file() and not entry.is_symlink():
                entry.chmod(0o600)
        self.store.put("garmin_last_auth", now())
        return {"status": "authorized"}

    def login(self, email, password):
        with self.lock:
            client = Garmin(
                email, password, is_cn=True, return_on_mfa=True, retry_attempts=0, verify_login=False
            )
            with tempfile.TemporaryDirectory(dir=self.store.files.root / "credentials") as empty:
                state, challenge = self.call(client.login, empty)
            self.pending.clear()
            if state == "needs_mfa":
                ticket = uuid4().hex
                self.pending[ticket] = (time.monotonic() + 300, challenge)
                return {"status": "needs_mfa", "session_id": ticket}
            return self.persist(client)

    def mfa(self, ticket, code):
        with self.lock:
            expires, challenge = self.pending.pop(ticket, (0, None))
            if expires < time.monotonic():
                raise PublicError("验证码会话已过期")
            client = Garmin(is_cn=True, return_on_mfa=True, retry_attempts=0, verify_login=False)
            self.call(client.resume_login, challenge, code)
            return self.persist(client)

    def session(self):
        check_gate(self.store)
        if not self.directory.is_dir():
            raise PublicError("请先在网页授权佳明账号", 401)
        client = Garmin(is_cn=True, retry_attempts=0)
        self.call(client.client.load, str(self.directory))
        return client

    def page(self, start, limit=50, *, start_date=None, end_date=None):
        with self.lock:
            client = self.session()
            if start_date or end_date:
                params = activity_page_params(start, limit, start_date, end_date)
                page = self.call(client.connectapi, client.garmin_connect_activities, params=params)
                return [] if page is None else page
            return self.call(client.get_activities, start, limit, "running")

    def download(self, activity_id):
        with self.lock:
            client = self.session()
            return self.call(client.download_activity, activity_id, client.ActivityDownloadFormat.ORIGINAL)

    def summary(self, activity_id):
        with self.lock:
            return self.call(self.session().get_activity, activity_id)

    def logout(self):
        with self.lock:
            self.pending.clear()
            if self.directory.exists():
                shutil.rmtree(self.directory)
