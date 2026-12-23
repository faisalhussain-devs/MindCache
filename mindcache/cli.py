"""Machine-readable, one-shot agent CLI backed by the existing MindCache SDK."""

import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import sys

from mindcache import MindCache
from mindcache.exceptions import MindCacheError


def _user_id(value):
    # IDs also form part of the legacy cache filenames; disallow path separators.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise argparse.ArgumentTypeError("Use 1-128 letters, numbers, underscores or hyphens.")
    return value


def _request(command):
    if command not in ("add", "search", "forget"):
        return {}
    try:
        if hasattr(sys.stdin, "buffer"):
            request = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        else:
            request = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        raise ValueError("Expected a JSON object on stdin.") from None
    if not isinstance(request, dict):
        raise ValueError("Expected a JSON object on stdin.")
    if command == "add":
        messages = request.get("messages")
        if not isinstance(messages, list) or not messages or any(
            not isinstance(m, dict)
            or not isinstance(m.get("role"), str)
            or not isinstance(m.get("content"), str)
            for m in messages
        ):
            raise ValueError("add requires a nonempty messages array of role/content strings.")
        return {"messages": messages}
    if command == "search":
        query = request.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("search requires a nonempty query string.")
        return {"query": query}
    memory_id = request.get("memory_id")
    if type(memory_id) is not int or memory_id <= 0:
        raise ValueError("forget requires a positive integer memory_id.")
    return {"memory_id": memory_id}


def _tree(tree):
    if isinstance(tree, dict):
        return tree
    if not hasattr(tree, "children_map"):
        raise ValueError("Unexpected topic tree representation.")
    def serialize(node_id):
        node = tree.topic_by_id.get(node_id)
        return {
            "id": node.id if node else None,
            "name": node.name if node else None,
            "children": [serialize(child.id) for child in tree.children_map.get(node_id, [])],
        }
    return serialize(None)


def _dispatch(client, args, request):
    user_id = args.user_id
    if args.command == "add":
        return {"job_id": client.add(**request, user_id=user_id)}
    if args.command == "process":
        return client.process(user_id=user_id)
    if args.command == "search":
        result = client.search(**request, user_id=user_id)
        return {k: getattr(result, k) for k in ("context", "system_hint", "query_type", "trace")}
    if args.command == "inspect":
        result = client.inspect(user_id=user_id, view=args.view, memory_type=args.memory_type)
        if args.view == "tree":
            return _tree(result)
        if args.view == "all":
            return {"tree": _tree(result["tree"]), "memories": result["memories"]}
        return result
    return {"forgotten": client.forget(**request, user_id=user_id)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", required=True, help="Local SQLite database path")
    parser.add_argument("--user-id", required=True, type=_user_id)
    parser.add_argument("--provider", default="gemini")
    parser.add_argument("--model-name", default=None)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("add", "process", "search", "forget"):
        commands.add_parser(name)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--view", choices=("memories", "tree", "all"), default="memories")
    inspect.add_argument("--memory-type", choices=("user", "knowledge", "episodic", "decision"))
    args = parser.parse_args(argv)
    try:
        request = _request(args.command)
        if "://" in args.db_path:
            raise ValueError("The one-shot CLI accepts local SQLite paths only; use the SDK for PostgreSQL.")
        db = Path(args.db_path).expanduser().resolve()
        # A CLI user may switch between databases. Do not reuse another database's
        # serialized retrieval cache (the SDK's legacy disk cache is user-scoped).
        cache = db.with_name(db.name + ".cache")
        cache.mkdir(mode=0o700, exist_ok=True)
        previous_cache = os.environ.get("MINDCACHE_CACHE_DIR")
        os.environ["MINDCACHE_CACHE_DIR"] = str(cache)
        try:
            # Keep stdout exclusively machine-readable even if a dependency prints.
            with redirect_stdout(sys.stderr):
                client = MindCache(db_path=str(db), provider=args.provider, model_name=args.model_name)
                result = _dispatch(client, args, request)
        finally:
            if previous_cache is None:
                os.environ.pop("MINDCACHE_CACHE_DIR", None)
            else:
                os.environ["MINDCACHE_CACHE_DIR"] = previous_cache
        print(json.dumps(result, allow_nan=False))
        return 0
    except (ValueError, OSError, MindCacheError) as exc:
        # Provider errors are deliberately redacted. Other SDK errors may include
        # content or paths; keep the machine-readable stdout empty on failure.
        print(f"MindCache CLI failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
