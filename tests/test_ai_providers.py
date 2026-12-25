import json
import sys

import httpx
import pytest
from conftest import FakeExecutor, evaluation, seed

from chasqui.ai.providers import BINARIES, Executor
from chasqui.ai.schemas import BaselineReportOutput, SingleEvaluationOutput, WindowBatchEvaluationOutput
from chasqui.config import PublicError, dump
from chasqui.scoring.engine import Engine
from chasqui.server.task_manager import Context, TaskManager


@pytest.mark.parametrize("name", list(BINARIES))
def test_noninteractive_cli(store, tmp_path, monkeypatch, name):
    binary = tmp_path / BINARIES[name]
    log = tmp_path / "invocation"
    payload = evaluation()
    binary.write_text(
        f"#!{sys.executable}\nimport sys,json,os\nfrom pathlib import Path\n"
        f"Path({str(log)!r}).write_text(json.dumps([sys.argv[1:],os.getcwd(),sys.stdin.read()]))\n"
        f"value={dump(payload)!r}\n"
        "if '-o' in sys.argv: Path(sys.argv[sys.argv.index('-o')+1]).write_text(value)\n"
        "else: print(json.dumps({'structured_output':json.loads(value)}))\n"
    )
    binary.chmod(0o700)
    monkeypatch.setenv("CHASQUI_" + name.upper() + "_BIN", str(binary))
    executor = Executor(store)
    config = store.settings("ai")["providers"][name]
    assert executor.probe(name, config)["available"]
    assert executor.call(name, config, "合成样例", SingleEvaluationOutput).single_scores.quality_score == 85
    argv, cwd, prompt = json.loads(log.read_bytes())
    assert cwd == str(store.files.root / "ai_workdir") and "合成样例" in prompt
    request_path, = (store.files.root / "logs/llm").rglob("request.json")
    logged = json.loads(request_path.read_bytes())
    assert logged["request"]["stdin"] == prompt
    assert logged["request"]["output_schema"] == SingleEvaluationOutput.model_json_schema()
    raw = (request_path.parent / "response.raw").read_text()
    actual = json.loads(raw)
    assert (actual["structured_output"] if name == "antigravity" else actual) == payload
    assert "--sandbox" in argv
    if name == "antigravity":
        assert "--print" in argv and "--json-schema" in argv
    else:
        assert argv[0] == "exec" and argv[-1] == "-" and "read-only" in argv and "--output-schema" in argv
    with pytest.raises(PublicError):
        executor.call(name, {**config, "executable": "/bin/echo"}, "x", SingleEvaluationOutput)


def test_llm_http_schema(store):
    def handle(request):
        payload = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions" and payload["model"] == "test"
        assert payload["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json={"choices": [{"message": {"content": dump(evaluation())}}]})

    result = Executor(store, httpx.MockTransport(handle)).call(
        "llm_api", store.settings("ai")["providers"]["llm_api"], "sample", SingleEvaluationOutput
    )
    assert result.overall_scores_update.road_ability_score == 60


def test_window_retry_and_baseline_record_actual_io(store, tmp_path):
    ids = seed(store, tmp_path, 3)
    store.update("ai", {"providers": {"llm_api": {"retries": 2, "cooldown_s": 0}}})
    sent = []
    replies = []
    fake = FakeExecutor()

    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        prompt = body["messages"][1]["content"]
        schema = WindowBatchEvaluationOutput if "ordered_activities" in json.loads(prompt)["data"] else BaselineReportOutput
        if len(sent) == 1:
            content = "not JSON"
        else:
            value = fake.call("llm_api", {}, prompt, schema)
            if len(sent) == 2:
                value.items.reverse()  # Parsed successfully, then rejected by the scoring guard.
            content = value.model_dump_json(by_alias=True)
        raw = dump({"choices": [{"message": {"content": content}}]}).encode()
        replies.append(raw)
        return httpx.Response(200, content=raw)

    engine = Engine(store, Executor(store, httpx.MockTransport(respond)))
    manager = TaskManager(store, None, None, engine)
    task_id = manager.submit("zip")["task_id"]
    engine.score(Context(manager, task_id), "zip", ids, {"granularity": "window_batch", "window_size": 5})
    index = [json.loads(line) for line in (store.files.root / "logs/ai.jsonl").read_text().splitlines()]
    assert [(x["attempt"], x["status"]) for x in index] == [
        (1, "invalid_output"), (2, "invalid_output"), (3, "valid"), (1, "valid"),
    ]
    assert len({x["call_id"] for x in index}) == 4
    run = store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (task_id,))["scoring_run_id"]
    for n, entry in enumerate(index):
        directory = store.files.llm_log_dir(entry)
        request = json.loads((directory / "request.json").read_bytes())
        assert request["request"] == sent[n] and (directory / "response.raw").read_bytes() == replies[n]
        assert request["activity_ids"] == ids and request["task_id"] == task_id and request["scoring_run_id"] == run
        assert request["purpose"] == ("baseline" if n == 3 else "zip")
        assert json.loads((directory / "validation.json").read_bytes())["status"] == entry["status"]
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in directory.iterdir())
    assert "update_reasoning" not in json.loads(sent[-1]["messages"][1]["content"])["data"]["latest"]


def test_http_failure_logs_error_response_without_authentication_data(store):
    secret = "private-test-credential"
    store.files.save_secret("sample_key", secret)
    config = {**store.settings("ai")["providers"]["llm_api"], "api_key": "sample_key"}
    transport = httpx.MockTransport(lambda request: httpx.Response(401, text=f"invalid key: {secret}"))
    with pytest.raises(httpx.HTTPStatusError):
        Executor(store, transport).call("llm_api", config, "sample", SingleEvaluationOutput)
    req, = (store.files.root / "logs/llm").rglob("request.json")
    assert all(secret.encode() not in p.read_bytes() for p in req.parent.iterdir())
    assert "invalid key" in (req.parent / "response.raw").read_text()
    assert json.loads((req.parent / "result.json").read_bytes())["http_status"] == 401
