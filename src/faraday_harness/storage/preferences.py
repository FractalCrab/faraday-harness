"""User preferences shared across workspaces."""

from pathlib import Path
from tempfile import TemporaryDirectory

from faraday_harness.storage import sessions


def _model_path(provider: str) -> Path:
    name = "model" if provider == "groq" else f"model-{provider}"
    return sessions.folder().parent / name


def saved_model(provider: str = "groq") -> str:
    try:
        return _model_path(provider).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def save_model(model: str | None, provider: str = "groq") -> None:
    path = _model_path(provider)
    if model is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        temp = Path(directory) / "model"
        temp.write_text(model + "\n", encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(path)
