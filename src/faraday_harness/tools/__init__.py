"""Tools the model can call, organized by responsibility.

Submodules:
- registry.py: @tool decorator, typed JSON schemas, dispatch, truncation
- paths.py:    path resolution, root-boundary checks, .gitignore-aware walking
- files.py:    list_files, read_file, find_files
- search.py:   search_files (ripgrep + Python fallback)
- editing.py:  write_file, edit_file, multi_edit
- shell.py:    run_shell
- weather.py:  get_weather (wraps standalone faraday_harness.integrations.weather)
- web_search.py: web_search via Exa, DDGS or SearXNG
- web_fetch.py: read public pages as Markdown
"""

from faraday_harness.tools import editing, files, search, shell, weather
from faraday_harness.tools.editing import diff, edit_file, multi_edit, write_file
from faraday_harness.tools.files import find_files, list_files, read_file
from faraday_harness.tools.paths import SKIP_DIRS, list_workspace_files, shown, walk_files
from faraday_harness.tools.registry import (
    TOOLS,
    Tool,
    brief,
    describe,
    run,
    schemas,
    tool,
    truncate,
)
from faraday_harness.tools.search import MAX_MATCHES, search_files
from faraday_harness.tools.shell import MAX_SHELL_TIMEOUT, SHELL_TIMEOUT, run_shell
from faraday_harness.tools.weather import get_weather
from faraday_harness.tools.web_fetch import web_fetch
from faraday_harness.tools.web_search import web_search

__all__ = [
    "MAX_MATCHES",
    "MAX_SHELL_TIMEOUT",
    "SHELL_TIMEOUT",
    "SKIP_DIRS",
    "TOOLS",
    "Tool",
    "brief",
    "describe",
    "diff",
    "edit_file",
    "editing",
    "files",
    "find_files",
    "get_weather",
    "list_files",
    "list_workspace_files",
    "multi_edit",
    "read_file",
    "run",
    "run_shell",
    "schemas",
    "search",
    "search_files",
    "shell",
    "shown",
    "tool",
    "truncate",
    "walk_files",
    "weather",
    "web_fetch",
    "web_search",
    "write_file",
]
