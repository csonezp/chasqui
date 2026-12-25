import base64
import json
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from chasqui.config import PublicError
from chasqui.db.repositories import enqueue_card
from chasqui.garmin.zip_importer import MAX_FIT

BASE = "https://personal.connectapi.garmin.cn"
TOKEN = "/personalapitoken-service/personal-api/personal-api-key/token"
LIST = "/activitylist-service/activities/search/activities"
DOWNLOAD = "/download-service/files/activity/"


def activity_page_params(start, limit, start_date=None, end_date=None):
    params = {"start": start, "limit": limit, "activityType": "running"}
    if start_date:
        params["startDate"] = start_date
    if end_date:
        params["endDate"] = end_date
    return params


def check_gate(store):
    state = store.get("garmin_gate", {})
    if state.get("until", 0) > time.time():
        raise PublicError("佳明限流冷却中，请稍后再试", 429)
    if state.get("invalid"):
        raise PublicError("佳明授权无效，请重新授权", 403)


def trip(store, status, retry_after=None):
    state = store.get("garmin_gate", {})
    if status == 429:
        try:
            wait = max(1, int(retry_after))
        except (TypeError, ValueError):
            try:
                wait = max(1, parsedate_to_datetime(retry_after).timestamp() - time.time())
            except (TypeError, ValueError, AttributeError, OverflowError):
                wait = min(86400, 21600 * 2 ** min(2, state.get("strikes", 0)))
        state.update(until=time.time() + wait, strikes=state.get("strikes", 0) + 1)
    else:
        state["invalid"] = True
    store.put("garmin_gate", state)
    mode = store.settings("feishu")["mode"]
    text = "佳明限流，已停止拉取" if status == 429 else "佳明授权失效，请在同步中心重新授权"
    with store.write() as conn:
        recent = conn.execute(
            """SELECT 1 FROM notification_outbox WHERE card_type='ops_alert'
            AND biz_key LIKE ? AND unixepoch(created_at)>unixepoch('now')-86400""",
            (f"garmin:{status}:%",),
        ).fetchone()
        if not recent:
            enqueue_card(conn, f"garmin:{status}:{int(time.time())}", "ops_alert", mode, {"title": text})
    raise PublicError(text, status)


class PersonalAPI:
    def __init__(self, store, transport=None):
        self.store = store
        self.transport = transport

    def request(self, method, path, auth, params=None, binary=False):
        check_gate(self.store)
        try:
            with (
                httpx.Client(base_url=BASE, timeout=90, transport=self.transport) as client,
                client.stream(method, path, headers={"Authorization": auth}, params=params) as response,
            ):
                if response.status_code in (401, 403, 429):
                    trip(self.store, response.status_code, response.headers.get("Retry-After"))
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes(65536):
                    content.extend(chunk)
                    if len(content) > (MAX_FIT if binary else 8 * 1024**2):
                        raise PublicError("佳明响应超过大小限制")
                return bytes(content)
        except httpx.HTTPError:
            raise PublicError("佳明网络请求失败", 502) from None

    def bearer(self):
        with self.store.files.lock:
            cached = self.store.files.secret("garmin_bearer") or {}
            if cached.get("expires", 0) > time.time() + 1800:
                return cached["token"]
            key = self.store.files.secret("garmin_key")
            if not key:
                raise PublicError("尚未配置佳明 Personal API Key")
            token = self.request("POST", TOKEN, f"ApiKey {key}").decode().strip()
            expires = time.time() + 86400
            try:
                part = token.split(".")[1]
                expires = min(
                    expires, float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
                )
            except (IndexError, ValueError, KeyError, TypeError):
                pass
            if not token or any(ch.isspace() for ch in token):
                raise PublicError("佳明返回了无效的令牌格式")
            self.store.files.save_secret("garmin_bearer", {"token": token, "expires": expires})
            self.store.put("garmin_last_auth", datetime.now(UTC).isoformat())
            return token

    def page(self, start, limit=50, *, start_date=None, end_date=None):
        data = json.loads(
            self.request(
                "GET",
                LIST,
                "Bearer " + self.bearer(),
                activity_page_params(start, limit, start_date, end_date),
            )
        )
        if not isinstance(data, list):
            raise PublicError("佳明活动列表格式不受支持")
        return data

    def download(self, activity_id):
        if not activity_id.isdecimal():
            raise PublicError("无效活动编号")
        return self.request("GET", DOWNLOAD + activity_id, "Bearer " + self.bearer(), binary=True)

    def summary(self, activity_id):
        if not activity_id.isdecimal():
            raise PublicError("无效活动编号")
        payload = json.loads(
            self.request("GET", "/activity-service/activity/" + activity_id, "Bearer " + self.bearer())
        )
        if not isinstance(payload, dict):
            raise PublicError("佳明活动摘要格式不受支持")
        return payload
