# faraday-harness

A small coding agent for the terminal, running on Groq or Ollama Cloud. It can read, find, search, and edit
files, run shell commands, inspect diffs, undo edits, and manage context cleanly.

<p align="center">
  <img src="docs/images/first-run.png" alt="Faraday on first run: the logo, current model, project folder, and an empty prompt" width="820">
</p>

```sh
export GROQ_MY_API_KEY="..."
uv run faraday-harness                     # chat
uv run faraday-harness "explain cli.py"    # one answer, then exit
uv run faraday-harness -c                  # carry on the last chat from this folder
uv run faraday-harness --auto-edit         # auto-approve file edits inside this folder
uv run faraday-harness --plan              # read-only planning mode
```

It works on the folder you start it in. To use it from any folder:

```sh
uv tool install --editable ~/faraday-harness
```

### Rust preview

Build and run the [Rust version](rust/README.md) alongside the Python CLI. Both versions share chat history and settings. The preview uses the existing Python terminal renderer and selected integrations.

```sh
uv sync --locked
cargo build --release --locked --manifest-path rust/Cargo.toml
rust/target/release/faraday-harness
```

### Ollama Cloud

Faraday uses Groq unless you choose Ollama Cloud. Nothing needs installing, but it is billed per
token. Create a key at https://ollama.com/settings/keys.

```sh
export OLLAMA_API_KEY="..."
uv run faraday-harness --provider ollama            # gpt-oss:120b by default
uv run faraday-harness --provider ollama --models   # list the cloud models
export FARADAY_PROVIDER=ollama                      # make it the default
```

Each provider keeps its own saved `/model`.

### Example

Asking for a small Streamlit app outside the starting folder. Faraday searches the web, shows
the diff and asks before writing the file, then waits and retries when it hits Groq's rate limit.

<p align="center">
  <img src="docs/images/example-streamlit.png" alt="Faraday building a Streamlit app: web searches, an approval prompt with a diff for app.py, rate-limit retries, and a closing summary" width="820">
</p>

### Using the chat

In a chat, Enter sends, Alt-Enter adds a line, Up recalls earlier messages, and Tab completes
`/` commands and `@path` workspace files. Ctrl-C stops the current answer and Ctrl-D quits.
At an approval prompt you can answer `y` (once), `a` (always this session for workspace edits
or simple commands), Enter/`n` (no), or type what to do instead.

`/help` lists commands: `/model`, `/models`, `/usage`, `/compact`, `/diff`, `/undo`, `/plan`,
`/reasoning`, `/sessions`, `/clear`, `/logo`, `/help`, `/exit`.

Project instructions in `AGENTS.md`, `CLAUDE.md`, or `.faraday-harness.md` at the workspace root
are loaded into the system prompt automatically.

Use `/model <id>` to save your default across projects and restarts. Run `/model` to see
the active model. The `-m` flag overrides the saved choice for one run. Use `/model reset`
to clear the saved choice and return to `GROQ_MODEL` (or `OLLAMA_MODEL`) or the built-in default.

Settings can be configured via flags (`-m`, `--provider`, `--auto-edit`, `--plan`, `--max-steps`,
`--max-context`, `--no-auto-compact`, `--reasoning`, `--yes`) or environment variables
(`FARADAY_PROVIDER`, `GROQ_MODEL`, `OLLAMA_MODEL`, `FARADAY_MAX_STEPS`, `FARADAY_MAX_OUTPUT`, `FARADAY_MAX_CONTEXT`,
`FARADAY_REASONING_EFFORT`, `FARADAY_SEARCH_PROVIDER`, `EXA_API_KEY`,
`SEARXNG_URL`).

### Web search

Both `web_search` and `faraday-search` use [Exa](https://exa.ai) when `EXA_API_KEY` is set, and
DDGS otherwise. DDGS needs no key, but it reads public search engines, which often answer
automated requests with a captcha. Exa is an API, so it avoids this.

```sh
export EXA_API_KEY="..."                   # create one at https://dashboard.exa.ai
```

Each Exa search uses credits from your account. Queries are sent to whichever provider is used.
Set `FARADAY_SEARCH_PROVIDER` to `exa`, `ddgs` or `searxng` to choose one yourself.
Use general search or news and optionally filter by day, month or year.

```sh
uv run faraday-search "Python release notes" -n 5
uv run faraday-search "Python" -c news -t month
uv run faraday-search --provider searxng "Python" -c it
```

To use SearXNG for all searches, set `FARADAY_SEARCH_PROVIDER=searxng`.
Setting `SEARXNG_URL` alone does not switch providers. The CLI option `--url`
selects SearXNG unless a provider is explicitly chosen. Language, engine and
additional category filters require SearXNG. Enable JSON in `search.formats`
in the instance's `settings.yml`. The default endpoint is `http://localhost:8080`.


Context compaction runs automatically when a session approaches `--max-context` (pruning
old tool outputs first, then summarizing earlier turns, and recovering if an API overflow
occurs). Your requests, the files changed and command results are recorded without a model
call, so they survive even when older messages are dropped. You can also trigger it manually at any time with `/compact` or `/compact <focus>`.

### Reading webpages

Faraday can use `web_fetch` in chat and plan mode without shell approval. It sends a GET
request to the public URL, including its query string. Avoid URLs containing secrets.
It accepts HTML, plain text and Markdown up to 2 MB on standard HTTP(S) ports.
It does not run JavaScript. Output defaults to 6,000 body characters (maximum 12,000).
Use `section` to select a heading and its subsections, for example `section="Release highlights"`.

## Safety

- File changes, shell commands, and any access outside the starting folder need your
  approval. `--auto-edit` skips approval for file edits inside the working directory only;
  `--yes` turns all approvals off.
- Files inside the starting folder are read and sent to Groq or Ollama Cloud without asking, so avoid
  starting it in a folder with secrets, such as your home folder.
- Chats, including file contents, are saved unencrypted (`0600`) in
  `~/.local/state/faraday-harness/sessions`, and prompt history in
  `~/.local/state/faraday-harness/history`.

## Code

| Module | Job |
|---|---|
| `cli.py` | CLI flags, startup wiring, chat REPL loop |
| `interface/commands.py` | Interactive `/` slash commands |
| `core/agent.py` | The loop: call the model, run tools, auto-compact, commit completed steps |
| `core/context.py` | System prompt, repo/git overview, project instructions, git diff |
| `core/compaction.py` | Token estimation, tool-output pruning, LLM summary compaction, overflow recovery |
| `core/digest.py` | Factual record of older messages (requests, files changed, command results) kept by compaction |
| `core/client.py` | Groq and Ollama Cloud APIs, streaming (including reasoning deltas), retries |
| `core/approvals.py` | Approval policy and session-scoped permission grants |
| `storage/history.py` | Per-turn file snapshots for `/undo` |
| `storage/sessions.py` | Saving, listing, and resuming chats |
| `tools/registry.py` | `@tool` decorator, typed JSON schemas, dispatch, truncation |
| `tools/paths.py` | Path boundary checks and `.gitignore`-aware walking |
| `tools/files.py` | `list_files`, `read_file`, `find_files` |
| `tools/search.py` | `search_files` (ripgrep + Python fallback) |
| `tools/editing.py` | `write_file`, `edit_file`, `multi_edit`, diff previews |
| `tools/shell.py` | `run_shell` with timeout and process-group cleanup |
| `tools/weather.py` | `get_weather` harness adapter |
| `integrations/weather.py` | Standalone, cross-platform Open-Meteo weather client & CLI (`faraday-weather`) |
| `tools/web_fetch.py` | Read public webpages in chat and plan mode |
| `integrations/web_fetch.py` | HTTP fetching, Markdown conversion and heading selection |
| `tools/web_search.py` | `web_search` harness adapter |
| `integrations/search.py` | Provider selection and `faraday-search` CLI |
| `integrations/search_common.py` | Shared result types and formatting |
| `integrations/exa.py` | Text and news search with an Exa key |
| `integrations/ddgs.py` | Text and news search without a key |
| `integrations/searxng.py` | Optional SearXNG client |
| `interface/logo.py` | Animated startup logo and spinner (`FARADAY_ANIMATION=off` disables the startup animation) |
| `interface/terminal.py` | Terminal UI (Rich live Markdown, `@file` & `/` completion) |
| `interface/formulas.py` | Shows LaTeX formulas in answers as readable text |
| `interface/common.py` | Shared output escaping and approval parsing |
| `interface/plain.py` | Plain output, for pipes and scripts |
| `config.py` | Settings and validation |

```sh
uv run pytest
uv run ruff check
```
