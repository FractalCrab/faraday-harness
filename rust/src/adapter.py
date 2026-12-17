"""Compatibility boundary for Rich, prompt_toolkit and Python-specific conversions."""

import json
import signal
import socket
from pathlib import Path

channel = socket.socket(fileno=3)
channel.set_inheritable(False)
ui = None


def dispatch(op, *args):
    global ui
    if op == "init":
        from faraday_harness.interface.terminal import TerminalUI

        ui = TerminalUI(Path(args[0]) / "history", root=Path.cwd())
    elif op == "approve":
        return ui.approve(*args[:2], allow_always=args[2])
    elif op == "stop":
        ui.stop()
    elif op == "search_files":
        from faraday_harness.tools.search import search_files

        args[0]["path"] = Path(args[0]["path"])
        return search_files(Path.cwd(), **args[0])
    elif op == "fetch":
        from faraday_harness.integrations.web_fetch import fetch_page

        return fetch_page(**args[0])
    elif op == "ddgs":
        from faraday_harness.integrations.ddgs import search_web
        from faraday_harness.integrations.search_common import format_results

        return format_results(search_web(**args[0]))
    elif op in (
        "welcome",
        "read",
        "tool",
        "result",
        "replay",
        "busy",
        "write",
        "reasoning",
        "info",
        "note",
        "error",
    ):
        return getattr(ui, op)(*args)
    else:
        raise ValueError("Unknown adapter operation")


signal.signal(signal.SIGINT, signal.SIG_IGN)
for line in channel.makefile("rb"):
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        result = {"value": dispatch(*json.loads(line))}
    except EOFError:
        result = {"value": None}
    except KeyboardInterrupt:
        result = {"error": "Interrupted"}
    except Exception as error:  # noqa: BLE001 - report adapter failures to the Rust caller
        result = {"error": f"{type(error).__name__}: {error}"}
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    channel.sendall((json.dumps(result) + "\n").encode())
