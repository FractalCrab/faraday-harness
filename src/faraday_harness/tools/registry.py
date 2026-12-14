"""Tool registration, JSON schema generation, argument coercion, and execution."""

import inspect
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from faraday_harness.core.approvals import ApprovalPolicy
from faraday_harness.storage.history import EditHistory
from faraday_harness.tools.paths import resolve_path

TOOLS: dict[str, "Tool"] = {}

_LINE_PREFIX = re.compile(r"^(\d+): ", re.MULTILINE)


@dataclass
class Tool:
    function: Callable
    approval: bool
    category: str  # "read", "edit", or "shell"
    preview: Callable | None  # returns the text shown in the approval prompt
    truncate_mode: str  # "head", "head_tail", or "read"
    schema: dict


def _param_schema(param: inspect.Parameter, description: str, override: dict | None) -> dict:
    if override is not None:
        return {"description": description, **override}
    annotation = param.annotation
    if annotation is int:
        schema_type = "integer"
    elif annotation is bool:
        schema_type = "boolean"
    elif annotation is list:
        schema_type = "array"
    else:
        schema_type = "string"
    return {"type": schema_type, "description": description}


def tool(
    description: str,
    *,
    approval: bool = False,
    category: str = "read",
    preview: Callable | None = None,
    truncate: str = "head",
    param_schemas: dict[str, dict] | None = None,
    **params: str,
):
    """Register a tool callable with typed JSON Schema inferred from its signature."""

    def register(function):
        signature = list(inspect.signature(function).parameters.values())[1:]
        overrides = param_schemas or {}
        TOOLS[function.__name__] = Tool(
            function=function,
            approval=approval,
            category=category,
            preview=preview,
            truncate_mode=truncate,
            schema={
                "type": "function",
                "function": {
                    "name": function.__name__,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            p.name: _param_schema(p, params[p.name], overrides.get(p.name))
                            for p in signature
                        },
                        "required": [p.name for p in signature if p.default is p.empty],
                    },
                },
            },
        )
        return function

    return register


READ_ONLY_CATEGORIES = frozenset({"read", "web"})


def schemas(*, read_only: bool = False) -> list[dict]:
    """Return OpenAI/Groq tool schemas, optionally limited to read-only tools."""
    return [
        t.schema for t in TOOLS.values() if not read_only or t.category in READ_ONLY_CATEGORIES
    ]


def _coerce_value(param: inspect.Parameter, value):
    """Tolerate models that pass stringified ints, bools, or JSON arrays."""
    annotation = param.annotation
    if annotation is int and not isinstance(value, int) or (
        annotation is int and isinstance(value, bool)
    ):
        if isinstance(value, str):
            return int(value.strip())
        if isinstance(value, bool):
            raise TypeError(f"{param.name} must be an integer, not bool")
        return int(value)
    if annotation is bool and not isinstance(value, bool):
        if isinstance(value, str):
            lower = value.strip().lower()
            if lower in ("true", "1", "yes"):
                return True
            if lower in ("false", "0", "no", ""):
                return False
        raise ValueError(f"{param.name} must be a boolean, got {value!r}")
    if annotation is list and isinstance(value, str):
        parsed = json.loads(value)
        if not isinstance(parsed, list):
            raise TypeError(f"{param.name} must be a list")
        return parsed
    return value


def truncate(text: str, limit: int, mode: str = "head") -> str:
    """Trim long tool outputs to fit within the configured character budget."""
    if len(text) <= limit:
        return text
    if mode == "head_tail":
        head = max(limit // 3, 1)
        tail = max(limit - head, 1)
        omitted = len(text) - head - tail
        return f"{text[:head]}\n\n... [{omitted} characters omitted] ...\n\n{text[-tail:]}"
    if mode == "read":
        cut = text[:limit]
        # Prefer ending on a complete line boundary when multiple lines fit.
        if "\n" in cut:
            cut = cut.rsplit("\n", 1)[0]
        matches = _LINE_PREFIX.findall(cut)
        if matches:
            last_line = int(matches[-1])
            return (
                f"{cut}\n[truncated after line {last_line}, {len(text)} characters total; "
                f"pass start_line={last_line + 1} to read further]"
            )
    return f"{text[:limit]}\n[truncated, {len(text)} characters total]"


def _ask_approval(approve: Callable, name: str, details: str, allow_always: bool):
    """Call approve(), supporting both 2-arg (legacy/test) and 3-arg UI callbacks."""
    params = inspect.signature(approve).parameters
    if "allow_always" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        decision, message = approve(name, details, allow_always=allow_always)
    else:
        decision, message = approve(name, details)
    if decision is True or decision == "yes":
        return "yes", message
    if decision == "always":
        return "always", message
    return "no", message


def _expected_params(sig: inspect.Signature) -> str:
    params = list(sig.parameters.values())[1:]
    if not params:
        return "(none)"
    return ", ".join(
        f"{p.name} (required)" if p.default is p.empty else p.name for p in params
    )


def run(
    config,
    name: str,
    raw_args: str,
    approve: Callable,
    started: Callable,
    *,
    policy: ApprovalPolicy | None = None,
    history: EditHistory | None = None,
    max_output: int | None = None,
) -> str:
    """Run one tool call. Failures are returned as text so the model can react."""
    started(name, brief(raw_args))
    try:
        if name not in TOOLS:
            available = ", ".join(TOOLS)
            return f"Error: unknown tool {name}. Available tools: {available}"
        chosen = TOOLS[name]
        if getattr(config, "read_only", False) and chosen.category not in READ_ONLY_CATEGORIES:
            return (
                f"Error: {name} is disabled in plan (read-only) mode. "
                "Ask the user to run /plan to leave read-only mode."
            )

        parsed = json.loads(raw_args or "{}")
        if not isinstance(parsed, dict):
            return "Error: tool arguments must be a JSON object"
        sig = inspect.signature(chosen.function)
        try:
            call = sig.bind(config.root, **parsed)
        except TypeError as e:
            return (
                f"Error: invalid arguments for {name}: {e}. "
                f"Expected parameters: {_expected_params(sig)}"
            )
        call.apply_defaults()
        args = {}
        for param_name, value in list(call.arguments.items())[1:]:
            args[param_name] = _coerce_value(sig.parameters[param_name], value)

        outside = False
        if "path" in args:
            args["path"], outside = resolve_path(config.root, str(args["path"]))

        active_policy = policy or ApprovalPolicy.from_config(config)
        if active_policy.needs_approval(chosen.approval, chosen.category, args, outside):
            allow_always = active_policy.can_remember(chosen.category, outside)
            decision, message = _ask_approval(
                approve, name, describe(chosen, config.root, args, outside), allow_always
            )
            if decision == "no":
                said = f" They said: {message}" if message else ""
                return f"The user declined this tool call.{said}"
            if decision == "always":
                active_policy.remember(chosen.category, args, outside)

        if history is not None and chosen.category == "edit" and "path" in args:
            history.record(args["path"])

        result = chosen.function(config.root, **args)
    except Exception as e:  # noqa: BLE001
        return f"Error: {type(e).__name__}: {e}"
    output_limit = config.max_output if max_output is None else max_output
    return truncate(result, output_limit, chosen.truncate_mode)


def brief(raw_args: str) -> str:
    """Summarise arguments on one line as key=value pairs."""
    try:
        parsed = json.loads(raw_args)
    except (ValueError, TypeError):
        return " ".join(str(raw_args).split())
    if not isinstance(parsed, dict):
        return " ".join(str(raw_args).split())
    parts = []
    for key, value in parsed.items():
        text = json.dumps(value) if isinstance(value, (list, dict)) else str(value)
        compact = " ".join(text.split())
        if len(compact) > 60:
            compact = compact[:57] + "..."
        parts.append(f"{key}={compact}")
    return "  ".join(parts)


def describe(chosen: Tool, root, args: dict, outside: bool) -> str:
    """Write the text shown in the approval prompt."""
    details = "\n".join(f"{k}: {v}" for k, v in args.items() if not (outside and k == "path"))
    if chosen.preview:
        try:
            details = chosen.preview(root, **args)
        except Exception:
            # Outside the folder, an error could tell the model what a file contains
            # before the user has agreed, so it is only reported after approval.
            if not outside:
                raise
    if outside:
        contents = " and everything in it" if args["path"].is_dir() else ""
        details = f"OUTSIDE {root}: {args['path']}{contents}\n{details}"
    return details
