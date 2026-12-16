"""Settings, read from the environment and command line."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from faraday_harness.storage import preferences


@dataclass(frozen=True)
class Provider:
    name: str  # shown to people
    key_var: str
    base_url: str
    model: str
    model_var: str


PROVIDERS = {
    "groq": Provider(
        name="Groq",
        key_var="GROQ_MY_API_KEY",
        base_url="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        model_var="GROQ_MODEL",
    ),
    "ollama": Provider(
        name="Ollama Cloud",
        key_var="OLLAMA_API_KEY",
        base_url="https://ollama.com/v1",
        model="gpt-oss:120b",
        model_var="OLLAMA_MODEL",
    ),
}
REASONING_LEVELS = ("low", "medium", "high")


def _env_first(*names: str) -> str:
    for name in names:
        raw = os.environ.get(name, "").strip()
        if raw:
            return raw
    return ""


def _env_int(names: tuple[str, ...], default: int) -> int:
    for name in names:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError as e:
            raise ValueError(f"{name} must be an integer, got {raw!r}") from e
        if value <= 0:
            raise ValueError(f"{name} must be positive, got {value}")
        return value
    return default


def _validate_reasoning(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if normalized in ("off", "none"):
        return None
    if normalized not in REASONING_LEVELS:
        allowed = ", ".join(REASONING_LEVELS)
        raise ValueError(f"reasoning_effort must be one of {allowed} (or off), got {value!r}")
    return normalized


@dataclass
class Config:
    api_key: str = field(repr=False)
    root: Path  # paths outside this folder need approval
    provider: str = "groq"
    model: str = PROVIDERS["groq"].model
    base_url: str = PROVIDERS["groq"].base_url
    auto_approve: bool = False
    auto_edit: bool = False  # auto-approve file writes/edits inside root
    read_only: bool = False  # plan mode: disable mutating & shell tools
    reasoning_effort: str | None = None
    max_steps: int = 25  # model calls allowed per user message
    max_output: int = 8_000  # characters of each tool result sent to the model
    max_context_tokens: int = 64_000  # budget for automatic context compaction
    auto_compact: bool = True

    @classmethod
    def default_model(cls, provider: str = "groq") -> str:
        chosen = PROVIDERS[provider]
        return _env_first(chosen.model_var) or chosen.model

    @classmethod
    def from_env(
        cls,
        model: str | None = None,
        auto_approve: bool = False,
        *,
        provider: str | None = None,
        auto_edit: bool = False,
        read_only: bool = False,
        max_steps: int | None = None,
        max_output: int | None = None,
        max_context_tokens: int | None = None,
        auto_compact: bool = True,
        reasoning_effort: str | None = None,
    ) -> "Config":
        provider = (provider or _env_first("FARADAY_PROVIDER") or cls.provider).lower()
        if provider not in PROVIDERS:
            raise ValueError(f"The provider must be {' or '.join(PROVIDERS)}, got {provider!r}")
        chosen = PROVIDERS[provider]
        api_key = _env_first(chosen.key_var)
        if not api_key:
            raise ValueError(f"{chosen.key_var} is not set. Run: export {chosen.key_var}=...")
        base_url = chosen.base_url
        if provider == "groq":
            base_url = os.environ.get("GROQ_BASE_URL") or base_url
        resolved_steps = (
            max_steps
            if max_steps is not None
            else _env_int(("FARADAY_MAX_STEPS", "GROQ_MAX_STEPS"), cls.max_steps)
        )
        if resolved_steps <= 0:
            raise ValueError(f"max_steps must be positive, got {resolved_steps}")
        resolved_output = (
            max_output
            if max_output is not None
            else _env_int(("FARADAY_MAX_OUTPUT", "GROQ_MAX_OUTPUT"), cls.max_output)
        )
        if resolved_output <= 0:
            raise ValueError(f"max_output must be positive, got {resolved_output}")
        resolved_context = (
            max_context_tokens
            if max_context_tokens is not None
            else _env_int(
                ("FARADAY_MAX_CONTEXT", "GROQ_MAX_CONTEXT"), cls.max_context_tokens
            )
        )
        if resolved_context <= 0:
            raise ValueError(f"max_context_tokens must be positive, got {resolved_context}")
        resolved_reasoning = _validate_reasoning(
            reasoning_effort
            if reasoning_effort is not None
            else _env_first("FARADAY_REASONING_EFFORT", "GROQ_REASONING_EFFORT")
        )
        return cls(
            api_key=api_key,
            root=Path.cwd().resolve(),
            provider=provider,
            model=model or preferences.saved_model(provider) or cls.default_model(provider),
            base_url=base_url,
            auto_approve=auto_approve,
            auto_edit=auto_edit,
            read_only=read_only,
            reasoning_effort=resolved_reasoning,
            max_steps=resolved_steps,
            max_output=resolved_output,
            max_context_tokens=resolved_context,
            auto_compact=auto_compact,
        )
