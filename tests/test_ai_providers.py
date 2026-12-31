import json
import sys

import httpx
import pytest
from conftest import evaluation, seed

from chasqui.ai.providers import BINARIES, Executor
from chasqui.ai.schemas import BaselineReportOutput, SingleEvaluationOutput, WindowBatchReviewOnlyOutput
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
    store.update("ai", {"collaboration_mode": "algo_score_ai_review", "providers": {"llm_api": {"retries": 2, "cooldown_s": 0}}})
    sent = []
    replies = []

    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        prompt = body["messages"][1]["content"]
        items = json.loads(prompt)["data"].get("ordered_activities")
        if len(sent) == 1:
            content = "not JSON"
        else:
            if items:
                value = WindowBatchReviewOnlyOutput.model_validate({"items": [
                    {"activity_id": item["activity_id"], "ai_review": evaluation()["ai_review"]} for item in items
                ]})
            else:
                value = BaselineReportOutput(headline="基线", summary="完成初始化", recommendations=["保持规律"])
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
    ai_tasks = manager.drain_ai()
    assert len(ai_tasks) == 1
    ai_task_id = ai_tasks[0]
    index = [
        entry
        for line in (store.files.root / "logs/ai.jsonl").read_text().splitlines()
        if (entry := json.loads(line))["provider"] != "local_algo"
    ]
    assert [(x["attempt"], x["status"]) for x in index] == [
        (1, "invalid_output"), (2, "invalid_output"), (3, "valid"), (1, "valid"),
    ]
    assert len({x["call_id"] for x in index}) == 4
    run = store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (ai_task_id,))["scoring_run_id"]
    for n, entry in enumerate(index):
        directory = store.files.llm_log_dir(entry)
        request = json.loads((directory / "request.json").read_bytes())
        assert request["request"] == sent[n] and (directory / "response.raw").read_bytes() == replies[n]
        assert request["activity_ids"] == ids and request["task_id"] == ai_task_id and request["scoring_run_id"] == run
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


@pytest.mark.parametrize(
    ("name", "effort", "expected_pair"),
    [
        ("antigravity", "high", ("--effort", "high")),
        ("codex", "xhigh", ("-c", "model_reasoning_effort=xhigh")),
        ("traecli", "medium", ("-c", "model_reasoning_effort=medium")),
    ],
)
def test_cli_reasoning_effort_passed_and_deduplicated(store, tmp_path, monkeypatch, name, effort, expected_pair):
    binary = tmp_path / BINARIES[name]
    log = tmp_path / "invocation"
    payload = evaluation()
    binary.write_text(
        f"#!{sys.executable}\nimport sys,json\nfrom pathlib import Path\n"
        f"Path({str(log)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        f"value={dump(payload)!r}\n"
        "if '-o' in sys.argv: Path(sys.argv[sys.argv.index('-o')+1]).write_text(value)\n"
        "else: print(json.dumps({'structured_output':json.loads(value)}))\n"
    )
    binary.chmod(0o700)
    monkeypatch.setenv("CHASQUI_" + name.upper() + "_BIN", str(binary))

    extra = ["--effort", "low"] if name == "antigravity" else []
    store.update("ai", {"providers": {name: {"reasoning_effort": effort, "extra_args": extra}}})
    config = store.settings("ai")["providers"][name]
    Executor(store).call(name, config, "样例", SingleEvaluationOutput)

    argv = json.loads(log.read_bytes())
    idx = argv.index(expected_pair[0])
    assert argv[idx + 1] == expected_pair[1]
    if name == "antigravity":
        assert argv.count("--effort") == 1


def test_http_reasoning_effort_and_validation(store):
    captured = []

    def handle(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": dump(evaluation())}}]})

    store.update("ai", {"providers": {"llm_api": {"reasoning_effort": "high"}}})
    Executor(store, httpx.MockTransport(handle)).call(
        "llm_api", store.settings("ai")["providers"]["llm_api"], "sample", SingleEvaluationOutput
    )
    assert captured[0]["reasoning_effort"] == "high"

    with pytest.raises(PublicError):
        store.update("ai", {"providers": {"antigravity": {"reasoning_effort": "ultra"}}})
    with pytest.raises(PublicError):
        store.update("ai", {"providers": {"local_algo": {"reasoning_effort": "low"}}})


def test_discover_capabilities_for_all_clis_and_http(store, tmp_path, monkeypatch):
    # 1. Antigravity: spinner CR/ANSI output + --help effort parsing
    agy = tmp_path / "agy"
    agy.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "if '--help' in sys.argv:\n"
        "  print('  --effort  Reasoning effort (low|medium|high|xhigh|max)')\n"
        "elif len(sys.argv) > 1 and sys.argv[1] == 'models':\n"
        "  print('\\r⠋ Fetching available models...\\rgemini-4-neon-high            Gemini Neon (High)')\n"
        "  print('claude-opus-5-5-medium        Claude Opus 5.5 (Medium)')\n"
    )
    agy.chmod(0o700)
    monkeypatch.setenv("CHASQUI_ANTIGRAVITY_BIN", str(agy))

    # 2. TraeCLI: JSON output with allowed/denied filtering + traecli.toml defaults
    trae_home = tmp_path / "trae_home"
    trae_home.mkdir()
    (trae_home / "traecli.toml").write_text(
        'model = "GPT-6-Astra"\nmodel_reasoning_effort = "high"\n[profiles.fast]\nmodel = "Seed-2.1-Turbo"\n'
    )
    monkeypatch.setenv("TRAE_HOME", str(trae_home))
    trae = tmp_path / "traecli"
    trae.write_text(
        f"#!{sys.executable}\nimport sys, json\n"
        "if sys.argv[1:3] == ['models', '--json']:\n"
        "  print(json.dumps([\n"
        "    {'name': 'GPT-6-Astra', 'description': 'reasoning', 'context_window': 272000, '_meta': {'trae': {'access': {'assessment': {'type': 'allowed'}}}}},\n"
        "    {'name': 'Denied-Model', '_meta': {'trae': {'access': {'assessment': {'type': 'denied'}}}}}\n"
        "  ]))\n"
    )
    trae.chmod(0o700)
    monkeypatch.setenv("CHASQUI_TRAECLI_BIN", str(trae))

    # 3. Codex: local catalog JSON with per-model supported_reasoning_levels
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    catalog = codex_home / "config.models.json"
    catalog.write_text(
        json.dumps({
            "models": [
                {
                    "slug": "glm-5.4",
                    "display_name": "GLM 5.4",
                    "visibility": "list",
                    "default_reasoning_level": "max",
                    "supported_reasoning_levels": [
                        {"effort": "low", "description": "Fast"},
                        {"effort": "high", "description": "Deep"},
                        {"effort": "max", "description": "Max"},
                    ],
                },
                {
                    "slug": "hidden-internal",
                    "display_name": "Hidden",
                    "visibility": "hide",
                    "supported_reasoning_levels": [{"effort": "ultra"}],
                },
            ]
        })
    )
    (codex_home / "config.toml").write_text(
        f'model = "glm-5.4"\nmodel_reasoning_effort = "high"\nmodel_catalog_json = "{catalog}"\n'
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex = tmp_path / "codex"
    codex.write_text(f"#!{sys.executable}\n")
    codex.chmod(0o700)
    monkeypatch.setenv("CHASQUI_CODEX_BIN", str(codex))

    # 4. LLM API: zero network calls unless fetch_remote=True
    http_calls = []

    def handle_http(request):
        http_calls.append(request.url.path)
        return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}, {"id": "gpt-4.1-mini"}]})

    executor = Executor(store, httpx.MockTransport(handle_http))
    ai = store.settings("ai")["providers"]

    agy_caps = executor.discover_capabilities("antigravity", ai["antigravity"])
    assert [m["id"] for m in agy_caps["models"]] == ["gemini-4-neon-high", "claude-opus-5-5-medium"]
    assert agy_caps["models"][0]["default_effort"] == "high"
    assert agy_caps["efforts"] == ["low", "medium", "high", "xhigh", "max"]

    trae_caps = executor.discover_capabilities("traecli", ai["traecli"])
    assert [m["id"] for m in trae_caps["models"]] == ["GPT-6-Astra"]
    assert trae_caps["default_model"] == "GPT-6-Astra"
    assert trae_caps["default_effort"] == "high"
    assert trae_caps["profiles"] == ["fast"]

    codex_caps = executor.discover_capabilities("codex", ai["codex"])
    assert [m["id"] for m in codex_caps["models"]] == ["glm-5.4"]
    assert codex_caps["models"][0]["efforts"] == ["low", "high", "max"]
    assert codex_caps["models"][0]["effort_descriptions"]["high"] == "Deep"
    assert codex_caps["default_model"] == "glm-5.4"
    assert codex_caps["default_effort"] == "high"

    llm_cached = executor.discover_capabilities("llm_api", ai["llm_api"], fetch_remote=False)
    assert llm_cached["models"] == [] and http_calls == []
    llm_live = executor.discover_capabilities("llm_api", ai["llm_api"], fetch_remote=True)
    assert [m["id"] for m in llm_live["models"]] == ["deepseek-chat", "gpt-4.1-mini"]
    assert http_calls == ["/v1/models"]


def test_capabilities_endpoint_caching(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from chasqui.server.app import create_app

    counter = tmp_path / "calls.txt"
    agy = tmp_path / "agy"
    agy.write_text(
        f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'models':\n"
        "  p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')\n"
        "  print('gemini-4-neon-high            Gemini Neon (High)')\n"
        "else:\n"
        "  print('  --effort (low|medium|high|xhigh|max)')\n"
    )
    agy.chmod(0o700)
    monkeypatch.setenv("CHASQUI_ANTIGRAVITY_BIN", str(agy))

    with TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1") as client:
        r1 = client.get("/api/v1/ai/providers/antigravity/capabilities")
        assert r1.status_code == 200
        assert r1.json()["cached"] is False
        assert r1.json()["models"][0]["id"] == "gemini-4-neon-high"
        assert counter.read_text() == "1"

        r2 = client.get("/api/v1/ai/providers/antigravity/capabilities")
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert counter.read_text() == "1"

        r3 = client.get("/api/v1/ai/providers/antigravity/capabilities?refresh=true")
        assert r3.status_code == 200
        assert r3.json()["cached"] is False
        assert counter.read_text() == "2"


def test_traecli_receives_strict_output_schema_and_accepts_null_category_scores(store, tmp_path, monkeypatch):
    binary = tmp_path / "traecli"
    captured = tmp_path / "schema_seen.json"
    payload = evaluation()
    payload["overall_scores_update"]["itra_index"] = {
        "score": 480,
        "range_low": 460,
        "range_high": 500,
        "tier_label_zh": "进阶",
        "model_score": 480,
        "source": "model_only",
        "category_scores": {"20k": 490, "30k": 480, "50k": None, "100k": None},
    }
    binary.write_text(
        f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
        f"Path({str(captured)!r}).write_bytes(Path(sys.argv[sys.argv.index('--output-schema')+1]).read_bytes())\n"
        f"Path(sys.argv[sys.argv.index('-o')+1]).write_text({dump(payload)!r})\n"
    )
    binary.chmod(0o700)
    monkeypatch.setenv("CHASQUI_TRAECLI_BIN", str(binary))

    config = store.settings("ai")["providers"]["traecli"]
    result = Executor(store).call("traecli", config, "合成样例", SingleEvaluationOutput)
    assert result.overall_scores_update.itra_index.category_scores == {"20k": 490, "30k": 480}

    schema_seen = json.loads(captured.read_bytes())

    def check_strict(node):
        if isinstance(node, list):
            for item in node:
                check_strict(item)
        elif isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert "properties" in node
                assert set(node.get("required") or []) == set(node["properties"].keys())
            for value in node.values():
                check_strict(value)

    check_strict(schema_seen)


def test_cli_failure_records_stderr_tail(store, tmp_path, monkeypatch):
    binary = tmp_path / "traecli"
    binary.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "sys.stderr.write('ERROR Trae chat error: Invalid parameter (4061)\\n')\n"
        "sys.exit(1)\n"
    )
    binary.chmod(0o700)
    monkeypatch.setenv("CHASQUI_TRAECLI_BIN", str(binary))

    config = store.settings("ai")["providers"]["traecli"]
    with pytest.raises(PublicError):
        Executor(store).call("traecli", config, "合成样例", SingleEvaluationOutput)
    result_path, = (store.files.root / "logs/llm").rglob("result.json")
    result = json.loads(result_path.read_bytes())
    assert result["exit_code"] == 1
    assert "4061" in result["stderr_tail"]
