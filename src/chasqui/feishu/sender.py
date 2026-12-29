import base64
import hashlib
import hmac
import io
import json
import logging
import threading
import time
from uuid import NAMESPACE_URL, uuid5

import httpx

from chasqui.config import PublicError, dump, now
from chasqui.feishu.cards import make_card
from chasqui.feishu.render import render_card_png

logger = logging.getLogger(__name__)


def _api_failure(response):
    details = []
    message = getattr(response, "msg", None)
    if message:
        details.append(str(message)[:600])
    log_id = response.get_log_id() if hasattr(response, "get_log_id") else None
    if log_id:
        details.append("log_id=" + str(log_id))
    suffix = "：" + "；".join(details) if details else ""
    return PublicError("飞书拒绝请求，错误码 " + str(response.code) + suffix)


class Outbox:
    def __init__(self, store, transport=None):
        self.store, self.transport = store, transport
        self.stop_event = threading.Event()

    def start(self):
        self.stop_event.clear()
        with self.store.write() as conn:
            conn.execute(
                "UPDATE notification_outbox SET status='uncertain',last_error='发送中断，待确认' WHERE status='sending'"
            )
        self.thread = threading.Thread(target=self.work, daemon=True, name="chasqui-outbox")
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if hasattr(self, "thread") and self.thread.is_alive():
            self.thread.join(timeout=5)

    def work(self):
        while not self.stop_event.is_set():
            if not self.send_one():
                self.stop_event.wait(1)

    def send_one(self):
        with self.store.write() as conn:
            row = conn.execute(
                """SELECT * FROM notification_outbox WHERE status='pending' OR
                (status='failed' AND attempt_count<3 AND retry_at>0 AND retry_at<=?) ORDER BY id LIMIT 1""",
                (time.time(),),
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE notification_outbox SET status='sending',attempt_count=attempt_count+1 WHERE id=?",
                (row["id"],),
            )
        status, error, retry = "sent", None, 0
        try:
            config = self.store.settings("feishu")
            if config["mode"] != row["channel_mode"]:
                raise PublicError("通知渠道已变更，请核对后重发")
            payload = json.loads(row["payload_json"])
            if row["channel_mode"] == "webhook":
                url = self.store.files.secret(config["webhook"])
                if not url:
                    raise PublicError("未配置 Webhook")
                body = {
                    "msg_type": "interactive",
                    "card": make_card(row["card_type"], payload, config["dashboard_url"]),
                }
                secret = self.store.files.secret(config["signing_secret"])
                if secret:
                    timestamp = str(int(time.time()))
                    body.update(
                        timestamp=timestamp,
                        sign=base64.b64encode(
                            hmac.new((timestamp + "\n" + secret).encode(), b"", hashlib.sha256).digest()
                        ).decode(),
                    )
                with httpx.Client(transport=self.transport, timeout=15) as client:
                    response = client.post(url, json=body)
                    response.raise_for_status()
                    try:
                        receipt = response.json()
                    except ValueError:
                        raise httpx.ReadError("unrecognized delivery receipt") from None
                    if not isinstance(receipt, dict) or not ({"code", "StatusCode"} & receipt.keys()):
                        raise httpx.ReadError("unknown delivery receipt")
                    if receipt.get("code", receipt.get("StatusCode")) != 0:
                        raise PublicError("飞书未接受卡片，请检查配置")
            else:
                self.send_app(config, row, payload)
        except (httpx.ReadTimeout, httpx.ReadError, httpx.WriteTimeout, httpx.RemoteProtocolError):
            status, error = "uncertain", "服务端可能已收到，请人工确认"
        except PublicError as exc:
            status, error = "failed", str(exc)
        except Exception as exc:
            status, error, retry = (
                "failed",
                "投递失败：" + type(exc).__name__,
                time.time() + 60 * 2 ** row["attempt_count"],
            )
        with self.store.write() as conn:
            conn.execute(
                "UPDATE notification_outbox SET status=?,last_error=?,sent_at=?,retry_at=? WHERE id=?",
                (status, error, now() if status == "sent" else None, retry, row["id"]),
            )
        return True

    def _load_series_points(self, activity_id):
        if not activity_id:
            return None
        try:
            row = self.store.one(
                "SELECT parsed_series_path, run_subtype, calibrated_distance_m, moving_duration_s FROM activities WHERE activity_id=?",
                (activity_id,),
            )
            if not row or not row["parsed_series_path"]:
                return None
            path = self.store.files.root / row["parsed_series_path"]
            if not path.is_file():
                return None
            points = json.loads(path.read_bytes())
            if points and row["run_subtype"] == "treadmill_run" and (row["calibrated_distance_m"] or 0) > 0:
                from chasqui.fit.calibration import reconcile_treadmill_stream

                reconcile_treadmill_stream(
                    points,
                    row["calibrated_distance_m"],
                    duration_s=row["moving_duration_s"],
                )
            return points
        except Exception:
            return None

    def _upload_card_image(self, client, card_type, payload, activity_id=None):
        """Render HD PNG report and upload via im.v1.image.create; returns None on fallback."""
        try:
            series_points = self._load_series_points(activity_id) if card_type == "single_run" else None
            png_bytes = render_card_png(card_type, payload, series_points=series_points)
            if not png_bytes:
                return None
            from lark_oapi.api.im.v1 import CreateImageRequest, CreateImageRequestBody

            req = (
                CreateImageRequest.builder()
                .request_body(
                    CreateImageRequestBody.builder()
                    .image_type("message")
                    .image(io.BytesIO(png_bytes))
                    .build()
                )
                .build()
            )
            resp = client.im.v1.image.create(req)
            if resp.success() and resp.data and resp.data.image_key:
                return resp.data.image_key
            logger.warning(
                "Feishu image upload failed (code=%s); falling back to text Card 2.0",
                getattr(resp, "code", None),
            )
        except Exception as exc:
            logger.warning("Feishu image render/upload skipped (%s); falling back to text Card 2.0", type(exc).__name__)
        return None

    def send_app(self, config, row, payload):
        import lark_oapi as lark
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest,
            CreateMessageRequestBody,
            ReplyMessageRequest,
            ReplyMessageRequestBody,
        )

        secret = self.store.files.secret(config["app_secret"])
        if not config["app_id"] or not secret:
            raise PublicError("自建应用凭据未配置")
        client = (
            lark.Client.builder()
            .app_id(config["app_id"])
            .app_secret(secret)
            .timeout(15)
            .log_level(lark.LogLevel.ERROR)
            .build()
        )
        token = str(uuid5(NAMESPACE_URL, row["biz_key"]))
        if row["card_type"] == "reply":
            request = (
                ReplyMessageRequest.builder()
                .message_id(payload["message_id"])
                .request_body(
                    ReplyMessageRequestBody.builder()
                    .msg_type("text")
                    .content(dump({"text": payload["text"]}))
                    .uuid(token)
                    .build()
                )
                .build()
            )
            response = client.im.v1.message.reply(request)
        else:
            image_key = self._upload_card_image(client, row["card_type"], payload, row["activity_id"])
            card_obj = make_card(row["card_type"], payload, config["dashboard_url"], image_key=image_key)
            request = (
                CreateMessageRequest.builder()
                .receive_id_type("open_id")
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(config["open_id"])
                    .msg_type("interactive")
                    .content(dump(card_obj))
                    .uuid(token)
                    .build()
                )
                .build()
            )
            response = client.im.v1.message.create(request)
        if not response.success():
            raise _api_failure(response)
