"""Offline subprocess and routing coverage for opt-in agent CLI providers."""

import json
import os
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mindcache.exceptions import ProviderError
from mindcache.Memory_extract.safe_ai import SafeAI
from mindcache.Memory_extract import cli_provider


SCHEMA = {
    "type": "object", "properties": {"answer": {"type": "string"}},
    "required": ["answer"], "additionalProperties": False,
}


@pytest.fixture
def fake_agent(tmp_path, monkeypatch):
    """Real subprocess, fake model. No auth/network calls or shell expansion."""
    if os.name != "posix":
        pytest.skip("Executable fixture uses POSIX shebang scripts.")
    script = r'''
import json, os, pathlib, sys, time
prompt = sys.stdin.read()
args = sys.argv[1:]
mode = os.environ.get("FAKE_AGENT_MODE", "ok")
if mode == "sleep":
    time.sleep(30)
if mode == "exit":
    print("private error body: " + prompt, file=sys.stderr)
    sys.exit(7)
if mode == "no-response":
    sys.exit(0)
if mode == "bad-envelope":
    print("not an envelope")
    sys.exit(0)
if mode == "error-envelope":
    print(json.dumps({"is_error": True, "result": "private error"}))
    sys.exit(0)
answer = os.environ.get("FAKE_AGENT_ANSWER", '{"answer":"ok"}')
if mode == "echo":
    answer = json.dumps({"answer": prompt.split("MINDCACHE TASK INPUT:\n", 1)[1]})
if "codex" in pathlib.Path(sys.argv[0]).name:
    output = pathlib.Path(args[args.index("--output-last-message")+1])
    output.write_text(answer, encoding="utf-8")
    print("unrelated CLI stdout")
else:
    print(json.dumps({"type": "result", "is_error": False, "result": answer}))
with open(os.environ["FAKE_AGENT_AUDIT"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps({"args": args, "cwd": os.getcwd(), "prompt": prompt}) + "\n")
'''
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("codex", "claude"):
        file = bin_dir / name
        file.write_text(f"#!{sys.executable}\n"+script, encoding="utf-8")
        file.chmod(0o700)
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_AGENT_AUDIT", str(audit))
    monkeypatch.setenv("MINDCACHE_CLI_TIMEOUT", "5")
    return audit


@pytest.mark.parametrize("provider", ["codex-cli", "claude-cli"])
def test_real_subprocess_structured_response(fake_agent, provider, monkeypatch):
    monkeypatch.setattr(SafeAI, "_load_keys", Mock(side_effect=AssertionError("API key access")))
    prompt = "Sensitive; $(touch SHOULD_NOT_EXIST)\nUnicode: naïve"
    ai = SafeAI(provider=provider, model_name="test-model")
    assert json.loads(ai.generate(prompt, "SYSTEM TASK", json_schema=SCHEMA)) == {"answer": "ok"}
    record = json.loads(fake_agent.read_text())
    assert prompt in record["prompt"]
    assert "SYSTEM TASK" in record["prompt"]
    assert "JSON Schema" in record["prompt"]
    assert prompt not in record["args"]
    assert "test-model" in record["args"]
    assert not Path(record["cwd"]).exists()
    if provider == "codex-cli":
        assert "--ephemeral" in record["args"]
        assert "--ignore-user-config" in record["args"]
        assert "read-only" in record["args"]
        assert "mcp_servers={}" in record["args"]
    else:
        assert "--no-session-persistence" in record["args"]
        assert "--strict-mcp-config" in record["args"]
        assert record["args"][record["args"].index("--tools")+1] == ""


@pytest.mark.parametrize("provider", ["codex-cli", "claude-cli"])
def test_default_model_not_gemini_and_plain_text(fake_agent, monkeypatch, provider):
    monkeypatch.setenv("FAKE_AGENT_ANSWER", "plain answer")
    ai = SafeAI(provider=provider)
    assert ai.model_name is None
    assert ai.generate("query") == "plain answer"
    assert "--model" not in json.loads(fake_agent.read_text())["args"]


def test_json_fence_and_array_unchanged(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_ANSWER", '```json\n[{"x":"literal ``` inside"}]\n```')
    assert json.loads(SafeAI(provider="codex-cli").generate("test")) == [{"x":"literal ``` inside"}]


@pytest.mark.parametrize("answer", ["not JSON", '{"wrong":"key"}', "", '{"answer":4}'])
def test_invalid_responses_fail_closed(fake_agent, monkeypatch, answer):
    monkeypatch.setenv("FAKE_AGENT_ANSWER", answer)
    with pytest.raises(ProviderError, match="empty|JSON schema"):
        SafeAI(provider="codex-cli").generate("private input", json_schema=SCHEMA)


@pytest.mark.parametrize("mode", ["bad-envelope", "error-envelope"])
def test_claude_envelope_errors(fake_agent, monkeypatch, mode):
    monkeypatch.setenv("FAKE_AGENT_MODE", mode)
    with pytest.raises(ProviderError) as error:
        SafeAI(provider="claude-cli").generate("private input")
    assert "private" not in str(error.value)


def test_missing_binary(monkeypatch):
    monkeypatch.setattr(cli_provider.shutil, "which", lambda _: None)
    with pytest.raises(ProviderError, match="not found on PATH"):
        SafeAI(provider="codex-cli").generate("test")


def test_nonzero_exit_redacts_and_does_not_retry(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "exit")
    with pytest.raises(ProviderError, match="status 7") as error:
        SafeAI(provider="codex-cli").generate("private prompt", retries=100)
    assert "private prompt" not in str(error.value)
    assert not fake_agent.exists()


def test_timeout(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "sleep")
    monkeypatch.setenv("MINDCACHE_CLI_TIMEOUT", "0.1")
    with pytest.raises(ProviderError, match="timed out"):
        SafeAI(provider="codex-cli").generate("test")


@pytest.mark.parametrize("timeout", ["zero", "0", "-5", "nan", "inf"])
def test_invalid_timeout(fake_agent, monkeypatch, timeout):
    monkeypatch.setenv("MINDCACHE_CLI_TIMEOUT", timeout)
    with pytest.raises(ProviderError, match="positive"):
        SafeAI(provider="codex-cli").generate("test")


def test_missing_output(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "no-response")
    with pytest.raises(ProviderError, match="readable final response"):
        SafeAI(provider="codex-cli").generate("test")


def test_concurrent_requests_have_separate_workdirs(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "echo")
    ai = SafeAI(provider="codex-cli")
    prompts = ["record A", "record B", "record C"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        outputs = list(pool.map(ai.generate, prompts))
    assert [json.loads(o)["answer"] for o in outputs] == prompts
    records = [json.loads(line) for line in fake_agent.read_text().splitlines()]
    assert len({r["cwd"] for r in records}) == 3
    assert all(not Path(r["cwd"]).exists() for r in records)


def test_existing_litellm_routing_unchanged(monkeypatch):
    import litellm
    completion = Mock(return_value=SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"answer":"ok"}'))]
    ))
    monkeypatch.setattr(litellm, "completion", completion)
    assert SafeAI(provider="openai", model_name="gpt-4o").generate(
        "test", system_prompt="system", retries=1
    ) == '{"answer":"ok"}'
    assert completion.call_args.kwargs["model"] == "gpt-4o"
    assert completion.call_args.kwargs["messages"] == [
        {"role":"system","content":"system"}, {"role":"user","content":"test"}
    ]


def test_existing_gemini_routing_unchanged(monkeypatch):
    monkeypatch.setattr(SafeAI, "_keys_loaded", ["test-key"])
    monkeypatch.setattr(SafeAI, "_active_keys", set())
    monkeypatch.setattr(SafeAI, "_exhausted_keys", set())
    from mindcache.Memory_extract import safe_ai
    response = Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts":[{"text":"ok"}]}}]}
    request = Mock(return_value=response)
    monkeypatch.setattr(safe_ai.requests, "post", request)
    assert SafeAI().generate("test", retries=1) == "ok"
    assert "gemini-2.5-flash:generateContent" in request.call_args.args[0]


def test_actual_sdk_add_process_search_inspect_forget(fake_agent, monkeypatch, tmp_path):
    """Exercise the real DB, extraction schema, persistence and retrieval.

    The model boundary is the fake subprocess; only embedding inference is
    replaced with deterministic vectors to keep the test offline.
    """
    import numpy as np
    from mindcache import MindCache
    from mindcache.Database import db_setup
    from mindcache.Database.embedder import EmbeddingManager
    from mindcache.retrieval import root_cache

    before = db_setup.Session.kw["bind"]
    old_engine = db_setup.engine._engine
    monkeypatch.setenv("MINDCACHE_CACHE_DIR", str(tmp_path/"cache"))
    unique_user = "cli_integration_user"
    extraction = {
        "reasoning": [],
        "topics_root": ["Development"],
        "memory": [{"topics_branch":["Python"], "user":["User prefers Python for backend development."]}],
    }
    monkeypatch.setenv("FAKE_AGENT_ANSWER", json.dumps(extraction))
    def fake_encode(self, texts, is_query=False):
        if isinstance(texts, str):
            texts = [texts]
        return np.full((len(texts), 768), 1/np.sqrt(768), dtype=np.float32)
    monkeypatch.setattr(EmbeddingManager, "encode", fake_encode)
    try:
        mc = MindCache(db_path=str(tmp_path/"real.db"), provider="codex-cli", enable_summarization=False)
        assert mc.provider == "codex-cli"
        assert mc.model_name is None
        mc.add([{"role":"user","content":"I prefer Python for backend development."}], user_id=unique_user)
        assert mc.process(user_id=unique_user) == {"success":1,"failed":0}
        memories = mc.inspect(user_id=unique_user)
        assert any("Python" in m["content"] for m in memories)
        assert mc.inspect(user_id="other_user") == []
        result = mc.search("Which language do I prefer for backend?", user_id=unique_user)
        assert "Python" in result.context
        assert mc.forget(memories[0]["id"], user_id="other_user") is False
        assert mc.forget(memories[0]["id"], user_id=unique_user) is True
        assert mc.inspect(user_id=unique_user) == []
        record = json.loads(fake_agent.read_text().splitlines()[0])
        assert "Python" in record["prompt"]
        assert "--model" not in record["args"]
    finally:
        root_cache.refresh_tree_cache(user_id=unique_user)
        db_setup.engine.set_engine(old_engine)
        db_setup.Session.configure(bind=before)
