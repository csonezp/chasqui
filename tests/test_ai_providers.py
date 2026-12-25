import json
import sys

import httpx
import pytest
from conftest import evaluation

from chasqui.ai.providers import BINARIES, Executor
from chasqui.ai.schemas import SingleEvaluationOutput
from chasqui.config import PublicError, dump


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
