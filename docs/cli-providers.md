# Agent CLI providers and the one-shot CLI

MindCache uses the existing SDK, extraction schemas, storage, hierarchical tree,
decision lifecycle, incremental summaries and retrieval. The opt-in agent CLI
provider is a replacement **only** for LLM text generation:

```text
Host agent (skill / MCP / Python)
          |
    MindCache SDK
          |
        SafeAI
      /    |       \
Gemini REST |     Independent CLI adapter
         LiteLLM      |          |
                    Codex      Claude Code
                 fresh headless execution
```

## Installation

The CLI integration is installable from a GitHub checkout without a new PyPI
release. Create a Python 3.10+ virtual environment and install the checkout:

```sh
python -m pip install -e .
# To also use MCP:
python -m pip install -e '.[mcp]'
python -m spacy download en_core_web_sm
```

Authenticate the chosen CLI using its own official login flow first. It must be
on PATH. For Codex, use a version supporting `codex exec --ephemeral`,
`--ignore-user-config` and `--output-last-message`. Claude Code requires
`--print`, `--no-session-persistence`, `--safe-mode`, `--tools` and
`--strict-mcp-config`. Check the installed CLI's help if a flag is unavailable.
Do not disable sandboxing or approval restrictions as a workaround.

## Python and MCP

```python
from mindcache import MindCache

mc = MindCache(db_path="memory.db", provider="codex-cli")
# Alternatively provider="claude-cli"; optional model_name overrides CLI default.
```

Omitting the model lets the agent CLI choose its default. The existing Gemini
and LiteLLM defaults and explicit model overrides still work. No Gemini API
key is required when using an authenticated agent CLI. Your CLI account's
authentication, quota and billing terms still apply. The agent skill is not
an LLM service or a way to obtain free model usage.

```sh
mindcache-mcp --db-path /absolute/path/memory.db --provider codex-cli
```

The six MCP tools are unchanged. The provider applies throughout ingestion,
decision analysis, summarization and tree maintenance. Search is local hybrid
retrieval, not an extra LLM call. First use may download embedding assets.

## One-shot CLI for agents without MCP

Use an explicit local SQLite database and a stable user ID (letters, numbers,
hyphens or underscores). Create its parent directory before use. Supply request
data on stdin so memory contents are not command-line arguments.

```sh
# POSIX shell examples; use your platform's equivalent stdin mechanism.
printf '%s' '{"messages":[{"role":"user","content":"Use Python for backend work."}]}' |
  mindcache-cli --db-path ./memory.db --user-id alice --provider codex-cli add

mindcache-cli --db-path ./memory.db --user-id alice --provider codex-cli process

printf '%s' '{"query":"Preferred backend language?"}' |
  mindcache-cli --db-path ./memory.db --user-id alice --provider codex-cli search

mindcache-cli --db-path ./memory.db --user-id alice --provider codex-cli   inspect --view all

# Only when the user authorizes deleting this specific memory:
printf '%s' '{"memory_id":42}' |
  mindcache-cli --db-path ./memory.db --user-id alice --provider codex-cli forget
```

Each call emits one JSON value on stdout; errors go to stderr with a nonzero
exit status. Ingestion may return a nonzero `failed` count even when the CLI
itself succeeds: check the actual result before claiming a memory was saved.
The CLI is intentionally local-SQLite-only; use the SDK/MCP for PostgreSQL.

The one-shot CLI scopes its disk cache to `<db-path>.cache` to avoid selecting
a cache from a different database. When mixing interfaces on the same DB,
configure `MINDCACHE_CACHE_DIR` to that same absolute directory for SDK/MCP
processes, and serialize operations. Multiple simultaneously active SDK
clients targeting different databases are not supported by the existing
global DB routing architecture. Do not share a cache directory with untrusted
users or load someone else's serialized cache.

## CLI adapter behavior and limitations

- Every generation starts a fresh subprocess, uses a private temporary working
  directory and sends the prompt on stdin. It never resumes the host agent's
  session. Codex gets read-only sandboxing, disabled shell/tool features,
  disabled MCP/apps/hooks/plugins, no approvals and ephemeral execution.
  Claude uses non-persistent print mode, tools disabled and an empty MCP config.
- The adapter reads only the final response, checks any requested JSON schema
  against the original schema, and rejects malformed/empty output. Stderr is
  not echoed because it can contain sensitive content.
- A missing executable, nonzero exit, timeout or invalid result raises
  `ProviderError`. Each generation has one attempt; ingestion retains its
  existing job retry mechanism. Set `MINDCACHE_CLI_TIMEOUT` (seconds, default
  300) to bound each invocation.
- CLIs control their own model sampling and maximum output tokens; SafeAI's
  API-only temperature and max-token options are not forwarded. Separate
  headless invocations add startup/model latency. On POSIX a timeout kills
  the subprocess group; Windows terminates the immediate subprocess.
- CLI flags and authentication are version-dependent. This is session and
  tool isolation, not a hardened security sandbox: a trusted installed CLI
  still has its normal account/environment access and managed configuration.
  Do not submit secrets, credentials or private conversations without explicit
  approval. Content sent to the selected model is subject to its terms.
- For repeatable API workflows, choose the original Gemini or LiteLLM provider.
  There is no automatic fallback to another model/provider after a CLI error.

## Testing

The test suite uses local fake CLI executables to exercise real process
launch, stdin, temporary-directory isolation, JSON schema checks, timeouts,
parallel calls, legacy API routing, SDK ingestion/retrieval and MCP delegation.
Live model behavior depends on an installed, authenticated CLI and a writable
CLI runtime. Test a synthetic request locally before sending real memories.
