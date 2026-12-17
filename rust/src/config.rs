use super::*;
use clap::{Arg, ArgAction, Command};
pub struct Config {
    pub model: String,
    pub provider: String,
    pub key: String,
    pub base: String,
    pub effort: String,
    pub plan: bool,
    pub yes: bool,
    pub edit: bool,
    pub compact: bool,
    pub steps: usize,
    pub output: usize,
    pub context: usize,
    pub prompt: String,
    pub resume: bool,
    pub models: bool,
    pub root: PathBuf,
    pub pref: PathBuf,
    pub default: String,
}
pub fn first(names: &[&str], default: &str) -> String {
    names
        .iter()
        .map(|n| get(n))
        .find(|v| !v.is_empty())
        .unwrap_or_else(|| default.into())
}
impl Config {
    pub fn parse() -> Result<Self> {
        let mut cmd = Command::new("faraday-harness").override_help(include_str!("help.txt"));
        for name in [
            "model",
            "provider",
            "reasoning",
            "max-context",
            "max-steps",
            "yes",
            "auto-edit",
            "continue",
            "models",
            "plan",
            "no-auto-compact",
        ] {
            let mut a = Arg::new(name).long(name);
            a = match name {
                "model" => a.short('m'),
                "provider" => a.value_parser(["groq", "ollama"]),
                "reasoning" => a.value_parser(["low", "medium", "high", "off"]),
                "max-context" | "max-steps" => a,
                "continue" => a.short('c').action(ArgAction::SetTrue),
                _ => a.action(ArgAction::SetTrue),
            };
            cmd = cmd.arg(a);
        }
        let m = cmd.arg(Arg::new("prompt").num_args(0..)).get_matches();
        let val = |k: &str| m.get_one::<String>(k).cloned();
        let provider = val("provider")
            .unwrap_or_else(|| first(&["FARADAY_PROVIDER"], "groq"))
            .to_lowercase();
        let (key, base, default, file) = match provider.as_str() {
            "groq" => (
                "GROQ_MY_API_KEY",
                first(&["GROQ_BASE_URL"], "https://api.groq.com/openai/v1"),
                first(&["GROQ_MODEL"], "openai/gpt-oss-120b"),
                "model",
            ),
            "ollama" => (
                "OLLAMA_API_KEY",
                "https://ollama.com/v1".into(),
                first(&["OLLAMA_MODEL"], "gpt-oss:120b"),
                "model-ollama",
            ),
            _ => bail!("The provider must be groq or ollama, got '{provider}'"),
        };
        if get(key).is_empty() {
            bail!("{key} is not set. Run: export {key}=...")
        }
        let pref = state().join(file);
        let model = val("model")
            .or_else(|| {
                fs::read_to_string(&pref)
                    .ok()
                    .map(|t| t.trim().to_owned())
                    .filter(|t| !t.is_empty())
            })
            .unwrap_or_else(|| default.clone());
        let mut effort = val("reasoning")
            .unwrap_or_else(|| first(&["FARADAY_REASONING_EFFORT", "GROQ_REASONING_EFFORT"], ""))
            .to_lowercase();
        match effort.as_str() {
            "off" | "none" => effort.clear(),
            "" | "low" | "medium" | "high" => (),
            _ => {
                bail!("reasoning_effort must be one of low, medium, high (or off), got '{effort}'")
            }
        }
        let limit = |arg: &str, name: &str, default: usize| -> Result<usize> {
            let t = if arg.is_empty() { None } else { val(arg) }.unwrap_or_else(|| {
                first(
                    &[&format!("FARADAY_{name}"), &format!("GROQ_{name}")],
                    &default.to_string(),
                )
            });
            t.parse::<usize>()
                .ok()
                .filter(|v| *v > 0)
                .ok_or_else(|| anyhow::anyhow!("{name} must be a positive integer, got {t}"))
        };
        Ok(Self {
            provider,
            model,
            key: get(key),
            base,
            default,
            pref,
            effort,
            plan: m.get_flag("plan"),
            yes: m.get_flag("yes"),
            edit: m.get_flag("auto-edit"),
            compact: !m.get_flag("no-auto-compact"),
            resume: m.get_flag("continue"),
            models: m.get_flag("models"),
            steps: limit("max-steps", "MAX_STEPS", 25)?,
            context: limit("max-context", "MAX_CONTEXT", 64000)?,
            output: limit("", "MAX_OUTPUT", 8000)?,
            root: env::current_dir()?.canonicalize()?,
            prompt: m
                .get_many::<String>("prompt")
                .into_iter()
                .flatten()
                .cloned()
                .collect::<Vec<_>>()
                .join(" "),
        })
    }
    pub fn label(&self) -> &str {
        if self.provider == "groq" {
            "Groq"
        } else {
            "Ollama Cloud"
        }
    }
    pub fn folder(&self) -> String {
        self.root
            .display()
            .to_string()
            .replacen(&get("HOME"), "~", 1)
    }
}
