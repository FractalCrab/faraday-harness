# Faraday for Rust

This is a side-by-side build for Unix terminals. Run the Rust executable from the directory you want Faraday to work in. It shares the Python version's configuration, saved conversations, model preferences and prompt history.

## Run

From the repository root, build with a current Rust toolchain and the existing Python environment.

```sh
uv sync --locked
cargo build --locked --release --manifest-path rust/Cargo.toml

rust/target/release/faraday-harness
rust/target/release/faraday-harness --plan "explain the project"
rust/target/release/faraday-harness --provider ollama -c
rust/target/release/faraday-search "Rust releases"
rust/target/release/faraday-weather London
```

Use `GROQ_MY_API_KEY` for Groq or `OLLAMA_API_KEY` for Ollama Cloud. The search and weather commands do not require model credentials. Run `--help` on any binary for its full argument list.

To use the Rust commands from other projects in the current shell, run this from the repository root.

```sh
export PATH="$PWD/rust/target/release:$PATH"
```

The regular `uv run faraday-harness` entry point still runs Python. Use it to switch back, including `uv run faraday-harness -c` to continue a saved conversation from the same directory. Avoid concurrent writers to the same chat. Set `XDG_STATE_HOME` to a temporary directory if you want isolated state while testing.

## Implementation boundary

Rust handles command parsing, all 13 slash commands, provider streaming, usage, retries, tool dispatch, approvals, workspace operations, shell cancellation, undo, saved sessions, digest and compaction, plain output, weather, Exa and SearXNG. The agent records each completed tool/result pair immediately. If a later call in a batch is interrupted, a previous file change still has a chat entry.

The interactive terminal uses the original Rich and prompt_toolkit implementation through [adapter.py](src/adapter.py). This preserves the logo, Markdown, math, keyboard behavior and normal scrollback. The same adapter handles DDGS, restricted public webpage fetching and the Python regex fallback for unsupported patterns. A private socket carries JSON requests and replies separately from terminal input and output. The helper starts on demand. The three API keys are removed from its environment.

These features still require the Python package and its dependencies. The executable looks for the build checkout's `.venv/bin/python`, then `python3`. To relocate the binaries, set `FARADAY_PYTHON` to an interpreter with this checkout installed. The helper uses isolated mode. A plain chat with ordinary local tools can run without Python.

## Verify

From the repository root after building all three binaries, run the following commands. The shared tests bind a local HTTP server and use synthetic replies.

```sh
cargo test --locked --manifest-path rust/Cargo.toml
cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
FARADAY_TEST_BINARY=rust/target/release/faraday-harness .venv/bin/python -m pytest -q
.venv/bin/ruff check
```

The launcher switch covers the CLI and pseudo-terminal tests. Python unit tests still exercise the reference code. [Port-specific tests](../tests/test_rust_port.py) check the schema, visible output fixtures, cross-version resume, interrupted batches, plan restrictions, symlinks and standalone utilities. Keep the [migration checklist](../docs/rust-port-plan.md) as the release gate for a standalone native version.
