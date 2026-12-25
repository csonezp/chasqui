import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn
from conftest import evaluation
from fastapi.responses import PlainTextResponse

from chasqui.server.app import create_app


class SampleModel(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        packet = json.loads(request["messages"][-1]["content"])
        data = packet.get("data", packet)
        if data.get("task") == "历史初始化基线报告":
            result = {"headline": "浏览器样例基线", "summary": "已完成端到端验证", "recommendations": []}
        elif data.get("task") == "周期训练复盘报告":
            result = {
                "headline": "浏览器样例周报",
                "summary": "本周训练结构稳定，有氧打底扎实。",
                "highlights": ["跑量稳步推进", "有氧控制良好"],
                "fatigue_and_risk": "负荷适中，恢复良好。",
                "next_period_focus": ["下周保持 80% 低强度轻松跑"],
                "markdown_body": "# 浏览器样例周报\n\n## 训练总结\n\n本周已完成端到端周期复盘验证。",
            }
        else:
            result = evaluation(data.get("prior"))
        content = json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(prefix="chasqui-browser-") as directory,
        ThreadingHTTPServer(
            ("127.0.0.1", int(os.getenv("CHASQUI_TEST_MODEL_PORT", "18743"))), SampleModel
        ) as mock,
    ):
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        app = create_app(directory, Path(__file__).resolve().parents[1] / "web" / "dist")
        if nonce := os.getenv("CHASQUI_TEST_NONCE"):

            @app.middleware("http")
            async def fixture_identity(request, call_next):
                if request.url.path == "/__fixture_identity__":
                    return PlainTextResponse(nonce)
                return await call_next(request)

        try:
            uvicorn.run(
                app,
                host="127.0.0.1",
                port=int(os.getenv("CHASQUI_TEST_PORT", "18742")),
                log_level="warning",
                access_log=False,
            )
        finally:
            mock.shutdown()
