"""Agent CLI delegates to the SDK; real local database operations where possible."""

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mindcache import cli
from mindcache.retrieval.structs import RetrievalResult


@pytest.fixture
def sdk(monkeypatch):
    client = MagicMock()
    factory = MagicMock(return_value=client)
    monkeypatch.setattr(cli, "MindCache", factory)
    return client, factory


def invoke(tmp_path, command, monkeypatch, payload=None, extra=()):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    return cli.main([
        "--db-path", str(tmp_path/"memory.db"), "--user-id", "alice",
        "--provider", "codex-cli", *extra, *command
    ])


def test_add_routes_and_json_stdout(tmp_path, monkeypatch, capsys, sdk):
    client, factory = sdk
    messages = [{"role":"user","content":"Prefer Python"}]
    client.add.return_value = 3
    assert invoke(tmp_path, ["add"], monkeypatch, {"messages":messages}) == 0
    assert json.loads(capsys.readouterr().out) == {"job_id":3}
    client.add.assert_called_once_with(messages=messages, user_id="alice")
    factory.assert_called_once_with(db_path=str(tmp_path/"memory.db"), provider="codex-cli", model_name=None)


def test_search_routes(tmp_path, monkeypatch, capsys, sdk):
    client, _ = sdk
    client.search.return_value = RetrievalResult(context="Prefers Python", query_type="preference")
    assert invoke(tmp_path, ["search"], monkeypatch, {"query":"language?"}, ["--model-name","test-model"]) == 0
    assert json.loads(capsys.readouterr().out)["context"] == "Prefers Python"
    client.search.assert_called_once_with(query="language?", user_id="alice")


def test_process_inspect_forget(tmp_path, monkeypatch, capsys, sdk):
    client, _ = sdk
    client.process.return_value = {"success":1,"failed":0}
    client.inspect.return_value = [{"id":8}]
    client.forget.return_value = True
    assert invoke(tmp_path, ["process"], monkeypatch) == 0
    assert json.loads(capsys.readouterr().out) == {"success":1,"failed":0}
    assert invoke(tmp_path, ["inspect","--memory-type","user"], monkeypatch) == 0
    assert json.loads(capsys.readouterr().out) == [{"id":8}]
    client.inspect.assert_called_once_with(user_id="alice", view="memories", memory_type="user")
    assert invoke(tmp_path, ["forget"], monkeypatch, {"memory_id":8}) == 0
    assert json.loads(capsys.readouterr().out) == {"forgotten":True}
    client.forget.assert_called_once_with(memory_id=8,user_id="alice")


@pytest.mark.parametrize("command,payload", [
    ("add", {"messages":[]}), ("add", {"messages":[{"role":"user"}]}),
    ("search", {"query":""}), ("forget", {"memory_id":True}),
    ("forget", {"memory_id":-1}), ("search", ["not object"])
])
def test_invalid_stdin_does_not_start_sdk(tmp_path, capsys, monkeypatch, sdk, command, payload):
    _, factory = sdk
    assert invoke(tmp_path, [command], monkeypatch, payload) == 1
    assert not capsys.readouterr().out
    factory.assert_not_called()


def test_cache_paths_scoped_and_restored(tmp_path, monkeypatch, sdk):
    client, _ = sdk
    from mindcache.retrieval.root_cache import CollapsedTreeCache
    import os
    monkeypatch.setenv("MINDCACHE_CACHE_DIR", str(tmp_path/"original"))
    paths = []
    def inspect(**kwargs):
        paths.append(CollapsedTreeCache("alice").cache_file)
        return []
    client.inspect.side_effect = inspect
    for db in ["first.db", "second.db"]:
        assert cli.main(["--db-path",str(tmp_path/db),"--user-id","alice","inspect"]) == 0
    assert paths[0].parent == tmp_path/"first.db.cache"
    assert paths[1].parent == tmp_path/"second.db.cache"
    assert os.environ["MINDCACHE_CACHE_DIR"] == str(tmp_path/"original")


def test_path_traversal_user_rejected(tmp_path, sdk):
    _, factory = sdk
    with pytest.raises(SystemExit):
        cli.main(["--db-path",str(tmp_path/"test.db"),"--user-id","../escape","inspect"])
    factory.assert_not_called()
def test_unicode_request_and_response_ignore_windows_code_page(tmp_path, monkeypatch, capsys, sdk):
    client, _ = sdk
    messages = [{"role": "user", "content": "東京"}]
    client.add.return_value = 1
    request = json.dumps({"messages": messages}, ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(request), encoding="cp1252"))
    args = ["--db-path", str(tmp_path / "memory.db"), "--user-id", "alice"]
    assert cli.main([*args, "add"]) == 0
    client.add.assert_called_once_with(messages=messages, user_id="alice")
    capsys.readouterr()

    client.inspect.return_value = [{"content": "東京"}]
    assert cli.main([*args, "inspect"]) == 0
    output = capsys.readouterr().out
    assert output.isascii()
    assert json.loads(output) == [{"content": "東京"}]
