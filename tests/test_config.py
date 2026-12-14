
import pytest

from faraday_harness.config import Config


def test_config_env_validation(monkeypatch):
    monkeypatch.setenv("GROQ_MY_API_KEY", "k")
    monkeypatch.setenv("GROQ_MAX_STEPS", "40")
    monkeypatch.setenv("FARADAY_MAX_CONTEXT", "32000")
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "high")
    cfg = Config.from_env()
    assert cfg.max_steps == 40 and cfg.max_context_tokens == 32000 and cfg.reasoning_effort == "high"

    with pytest.raises(ValueError, match="reasoning_effort"):
        Config.from_env(reasoning_effort="ultra")
    with pytest.raises(ValueError, match="max_steps"):
        Config.from_env(max_steps=0)
    with pytest.raises(ValueError, match="max_context_tokens"):
        Config.from_env(max_context_tokens=0)


def test_saved_model_overrides_environment_until_reset(tmp_path, monkeypatch):
    from faraday_harness.storage import preferences

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("GROQ_MY_API_KEY", "k")
    monkeypatch.setenv("GROQ_MODEL", "environment")
    preferences.save_model("chosen")
    assert Config.from_env().model == "chosen"
    preferences.save_model(None)
    assert Config.from_env().model == "environment"
