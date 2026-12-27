"""Private on-disk record of one model invocation, including unsuccessful attempts."""

import os
import shutil
import tempfile
import time
from uuid import uuid4

from chasqui.config import PublicError, atomic_write, dump, now


def call_context(purpose, *, task_id=None, activity_ids=(), scoring_run_id=None, report_id=None, attempt=1):
    return {
        "call_id": uuid4().hex,
        "started_at": now(),
        "purpose": purpose,
        "task_id": task_id,
        "activity_ids": list(activity_ids),
        "scoring_run_id": scoring_run_id,
        "report_id": report_id,
        "attempt": attempt,
    }


class CallLog:
    def __init__(self, files, context, provider, config, schema):
        self.directory = files.llm_log_dir(context)
        self.meta = {
            **context,
            "provider": provider,
            "model": config.get("model") or None,
            "reasoning_effort": config.get("reasoning_effort") or None,
            "schema": schema.__name__,
            "timeout_s": config["timeout_s"],
        }
        self.started = time.monotonic()
        self.transport_status = {}

    def request(self, content):
        atomic_write(self.directory / "request.json", dump({**self.meta, "request": content}).encode())

    def response(self, stream):
        # Stream even oversized/invalid CLI replies to disk before imposing parser limits.
        with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as tmp:
            try:
                shutil.copyfileobj(stream, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.directory / "response.raw")
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        result = {
            "call_id": self.meta["call_id"],
            "finished_at": now(),
            "elapsed_s": round(time.monotonic() - self.started, 3),
            "status": "error" if exc else "parsed",
            **self.transport_status,
        }
        if exc:
            result["error_type"] = exc_type.__name__
            if isinstance(exc, PublicError):
                result["error"] = str(exc)
        atomic_write(self.directory / "result.json", dump(result).encode())
