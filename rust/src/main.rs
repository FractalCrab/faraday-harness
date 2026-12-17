use anyhow::{Result, bail};
use chrono::Local;
use faraday_harness::{
    client::{Client, overflow},
    config::Config,
    memory::Memory,
    tools::Tools,
    *,
};
use serde_json::{Value as V, json};
use std::{collections::HashMap, fs, path::PathBuf};
use tokio::signal::unix::{SignalKind, signal};
mod workspace;
fn new_path() -> PathBuf {
    state()
        .join("sessions")
        .join(format!("{}.json", Local::now().format("%Y%m%d-%H%M%S-%6f")))
}
fn sessions(c: &Config) -> Vec<(PathBuf, Vec<V>)> {
    let mut paths = fs::read_dir(state().join("sessions"))
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "json"))
        .collect::<Vec<_>>();
    paths.sort();
    paths
        .into_iter()
        .rev()
        .filter_map(|p| {
            let v: V = serde_json::from_slice(&fs::read(&p).ok()?).ok()?;
            if v["root"] != json!(c.root) {
                return None;
            }
            Some((p, v["messages"].as_array()?.clone()))
        })
        .take(10)
        .collect()
}
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
async fn interrupted(flag: Arc<AtomicBool>) {
    while !flag.load(Ordering::SeqCst) {
        tokio::time::sleep(std::time::Duration::from_millis(15)).await
    }
}
struct App {
    interrupt: Arc<AtomicBool>,
    c: Config,
    client: Client,
    ui: Ui,
    tools: Tools,
    mem: Memory,
    path: PathBuf,
    input: usize,
    output: usize,
    words: V,
    completed: bool,
}
impl App {
    fn usage(&self) -> String {
        let mut usage = format!("{} tokens in, {} out", num(self.input), num(self.output));
        let budget = self.client.budget(&self.c);
        let n = self.mem.last;
        if n > 0 {
            usage += &format!(
                " (ctx {}/{}, {}%)",
                num(n),
                num(budget),
                (n as f64 * 100. / budget as f64)
                    .round_ties_even()
                    .min(100.)
            )
        }
        usage
    }
    fn status(&self) -> String {
        let c = &self.c;
        let mut parts = vec![];
        if c.yes {
            parts.push("APPROVALS OFF (--yes)".into())
        } else if c.edit || self.tools.allowed {
            parts.push("AUTO-EDIT".into())
        }
        if c.plan {
            parts.push("PLAN".into())
        }
        parts.push(if c.effort.is_empty() {
            c.model.clone()
        } else {
            format!("{} ({})", c.model, c.effort)
        });
        parts.push(self.usage());
        parts.push(c.folder());
        parts.join("  ·  ")
    }
    fn save(&mut self) -> Result<()> {
        if let Err(e) = private_save(
            &self.path,
            &serde_json::to_vec(&json!({"root":self.c.root,"messages":self.mem.messages}))?,
        ) {
            self.ui
                .event("error", &format!("Could not save the chat: {e}"))?
        }
        Ok(())
    }
    fn welcome(&mut self, repeat: bool) -> Result<()> {
        if self.ui.tty {
            self.ui
                .rpc(json!(["welcome", self.c.model, self.c.root, repeat]))?;
        } else {
            println!(
                "{} in {}\n/help lists commands",
                self.c.model,
                self.c.root.display()
            )
        }
        Ok(())
    }
    async fn models(&mut self) -> Result<bool> {
        let text = self
            .client
            .request(&self.c, &mut self.ui, &[], &[], false)
            .await?
            .text;
        self.ui.event("info", &text)?;
        if !text.is_empty() {
            self.words
                .as_object_mut()
                .unwrap()
                .retain(|k, _| !k.starts_with("/model ") && !k.starts_with("/reasoning "));
            for model in text.lines() {
                self.words[format!("/model {model}")] = json!("")
            }
            levels(&mut self.words)
        }
        Ok(!text.is_empty())
    }
    async fn turn(&mut self) -> Result<()> {
        let sys = workspace::system(&self.c).await;
        let schema = tools::schemas(self.c.plan);
        self.mem.overhead =
            count(&sys).div_ceil(4) + serde_json::to_string(&schema)?.len().div_ceil(4);
        let system = json!({"role":"system","content":sys});
        let mut failed = 0;
        let mut errors = HashMap::new();
        for _ in 0..self.c.steps {
            self.mem
                .compact(&self.c, &mut self.ui, &mut self.client, None, false)
                .await?;
            let mut tried = false;
            let reply = loop {
                self.ui.event("busy", "Thinking")?;
                let mut messages = vec![system.clone()];
                messages.extend_from_slice(&self.mem.messages);
                let answer = self
                    .client
                    .request(&self.c, &mut self.ui, &messages, &schema, true)
                    .await;
                self.ui.event("stop", "")?;
                match answer {
                    Ok(r) => break r,
                    Err(e) => {
                        if tried
                            || !overflow(&e.to_string())
                            || !self
                                .mem
                                .compact(&self.c, &mut self.ui, &mut self.client, None, true)
                                .await?
                        {
                            return Err(e);
                        }
                        self.ui
                            .event("note", "context limit hit; compacted and retrying")?;
                        tried = true
                    }
                }
            };
            self.input = self.input.saturating_add(reply.input);
            self.output = self.output.saturating_add(reply.output);
            if reply.input > 0 {
                self.mem.last = reply.input
            }
            if reply.finish == "length" {
                self.ui
                    .event("note", "the reply hit the model's length limit")?
            }
            let mut assistant = json!({"role":"assistant","content":reply.text});
            if reply.calls.is_empty() {
                self.mem.messages.push(assistant);
                return Ok(());
            }
            let index = self.mem.messages.len();
            for mut call in reply.calls.into_values() {
                let name = s(&call["function"]["name"]);
                let args = s(&call["function"]["arguments"]);
                let summary = tools::brief(args);
                if self.ui.tty {
                    self.ui.rpc(json!(["tool", name, summary]))?;
                } else {
                    self.ui
                        .event("note", &format!("{name} {}", head(&summary, 120)))?
                }
                let blocked = name == "run_shell" && failed >= 3;
                let limit = self
                    .client
                    .limit(&self.c)
                    .map_or(self.c.output, |l| self.c.output.min((l / 2).max(2000)));
                let mut output = if blocked {
                    format!(
                        "Error: run_shell is off for this turn after {failed} failed commands in a row. Tell the user what you tried and why it failed."
                    )
                } else {
                    match self.tools.run(&self.c, &mut self.ui, name, args).await {
                        Ok(t) => tools::truncate(t, limit, name),
                        Err(e) if e.to_string() == "Interrupted" => return Err(e),
                        Err(e) => format!("Error: {e}"),
                    }
                };
                let mut parsed = serde_json::from_str::<V>(args).unwrap_or_default();
                if !blocked {
                    if output.starts_with("Error:") {
                        parsed.sort_all_objects();
                        let key = (
                            name.to_owned(),
                            if parsed.is_object() {
                                parsed.to_string()
                            } else {
                                args.into()
                            },
                        );
                        let times = errors.entry(key).or_insert(0);
                        *times += 1;
                        if *times >= 2 {
                            output += "\n[Note: This exact call already failed. Fix the parameter names/values or answer the user directly instead of repeating it.]"
                        }
                    }
                    if !output.starts_with("The user declined") {
                        if name == "run_shell" {
                            if output.starts_with("exit code 0\n") {
                                failed = 0
                            } else {
                                failed += 1;
                                match failed {
                                    2 => {
                                        output += "\n[Note: 2 commands in a row have failed. Do not guess another variation. Work out the cause first, or tell the user what is wrong.]"
                                    }
                                    3 => {
                                        output += "\n[Note: 3 commands in a row have failed, so run_shell is off for this turn. Tell the user what you tried and why it failed.]"
                                    }
                                    _ => (),
                                }
                            }
                        } else if tools::edit(name) && !output.starts_with("Error:") {
                            failed = 0
                        }
                    }
                }

                if !parsed.is_object() {
                    call["function"]["arguments"] = json!("{}")
                }
                let result = json!({"role":"tool","tool_call_id":call["id"],"content":output});
                // Keep a complete call/result pair even if a later call in this batch is cancelled.
                if self.mem.messages.len() == index {
                    assistant["tool_calls"] = json!([]);
                    self.mem.messages.push(assistant.clone());
                }

                self.mem.messages[index]["tool_calls"]
                    .as_array_mut()
                    .unwrap()
                    .push(call);
                self.mem.messages.push(result);
                self.completed = true;
                self.ui.event("stop", "")?;
                self.ui.event("result", &output)?;
            }
        }
        self.ui.event(
            "note",
            &format!(
                "stopped after {} steps; say 'continue' to go on",
                self.c.steps
            ),
        )
    }
    async fn ask(&mut self, t: &str) -> Result<bool> {
        let before = self.mem.messages.clone();
        self.tools.fresh = true;
        self.completed = false;
        self.mem.messages.push(json!({"role":"user","content":t}));
        let flag = self.interrupt.clone();
        flag.store(false, Ordering::SeqCst);
        let outcome = tokio::select! {r=self.turn()=>r,_=interrupted(flag)=>Err(anyhow::anyhow!("Interrupted"))};
        self.ui.event("stop", "")?;
        if let Err(ref e) = outcome {
            if self.completed {
                self.mem.messages.push(json!({"role":"assistant","content":"(This request was stopped before I could finish it.)"}))
            } else {
                self.mem.messages = before.clone()
            }
            let msg = if e.to_string() == "Interrupted" {
                if self.completed {
                    "Interrupted. Earlier completed tool steps were kept in the chat.".into()
                } else {
                    "Interrupted. That message was dropped from the chat.".into()
                }
            } else {
                e.to_string()
            };
            self.ui.event("error", &msg)?
        }
        if self.mem.messages != before {
            self.save()?
        }
        Ok(outcome.is_ok())
    }
    async fn handle(&mut self, t: &str) -> Result<()> {
        let (cmd, arg) = t.split_once(' ').map_or((t, ""), |(k, v)| (k, v.trim()));
        let msg = match cmd {
            "/help" => commands()
                .as_object()
                .unwrap()
                .iter()
                .map(|(k, v)| format!("{k:<11} {}", s(v)))
                .collect::<Vec<_>>()
                .join("\n"),
            "/models" => {
                self.models().await?;
                return Ok(());
            }
            "/usage" => self.usage(),
            "/logo" => return self.welcome(true),
            "/clear" => {
                self.mem.messages.clear();
                self.mem.last = 0;
                self.path = new_path();
                "Started a new chat.".into()
            }
            "/plan" => {
                self.c.plan = !self.c.plan;
                format!(
                    "Plan mode: {}",
                    if self.c.plan {
                        "ON (read-only: edits and shell disabled)"
                    } else {
                        "OFF"
                    }
                )
            }
            "/model" if arg.is_empty() => self.c.model.clone(),
            "/model" => {
                self.c.model = if arg == "reset" {
                    self.c.default.clone()
                } else {
                    arg.into()
                };
                let p = &self.c.pref;
                let result = if arg == "reset" {
                    if p.exists() {
                        fs::remove_file(p).map_err(Into::into)
                    } else {
                        Ok(())
                    }
                } else {
                    private_save(p, format!("{arg}\n").as_bytes())
                };
                if let Err(e) = result {
                    bail!(
                        "Using {} for this session only. Could not save model: {e}",
                        self.c.model
                    )
                }
                format!("Default model: {}", self.c.model)
            }
            "/reasoning" => {
                match arg.to_lowercase().as_str() {
                    "" => (),
                    "none" | "off" | "default" => self.c.effort.clear(),
                    x @ ("low" | "medium" | "high") => self.c.effort = x.into(),
                    _ => bail!("Choose one of: low, medium, high, or off."),
                }
                format!(
                    "Reasoning effort: {}",
                    if self.c.effort.is_empty() {
                        "default"
                    } else {
                        &self.c.effort
                    }
                )
            }
            "/compact" => {
                self.mem
                    .compact(&self.c, &mut self.ui, &mut self.client, Some(arg), false)
                    .await?;
                return self.save();
            }
            "/diff" => workspace::diff().await,
            "/undo" => self.tools.undo(&self.c)?,
            "/sessions" => {
                let found = sessions(&self.c);
                if found.is_empty() {
                    "No saved chats for this folder.".into()
                } else if arg.is_empty() {
                    found
                        .iter()
                        .enumerate()
                        .map(|(i, (p, m))| {
                            let q = m
                                .iter()
                                .find(|m| m["role"] == "user")
                                .map_or("", |v| s(&v["content"]))
                                .split_whitespace()
                                .collect::<Vec<_>>()
                                .join(" ");
                            format!(
                                "{}. {}  ({} msgs)  {}",
                                i + 1,
                                p.file_stem().unwrap().to_string_lossy(),
                                m.len(),
                                if q.is_empty() {
                                    "(empty)".into()
                                } else {
                                    head(&q, 60)
                                }
                            )
                        })
                        .collect::<Vec<_>>()
                        .join("\n")
                } else {
                    let Some((path, msg)) = arg
                        .parse::<usize>()
                        .ok()
                        .and_then(|n| n.checked_sub(1))
                        .and_then(|i| found.get(i))
                    else {
                        bail!("Invalid session number '{arg}'. Run /sessions to see options.")
                    };
                    self.mem.messages = msg.clone();
                    self.mem.last = 0;
                    self.path = path.clone();
                    format!(
                        "Loaded session {} ({} messages).",
                        path.file_stem().unwrap().to_string_lossy(),
                        msg.len()
                    )
                }
            }
            _ if cmd.starts_with('/') && !cmd[1..].contains('/') => {
                bail!("Unknown command {cmd}. /help lists commands.")
            }
            _ => {
                self.ask(t).await?;
                return Ok(());
            }
        };
        self.ui.event("info", &msg)
    }
    async fn run(&mut self) -> Result<bool> {
        if self.c.models {
            return self.models().await;
        }
        if self.c.resume {
            if let Some((p, m)) = sessions(&self.c).into_iter().next() {
                self.path = p;
                self.mem.messages = m;
                self.ui.event(
                    "note",
                    &format!(
                        "continuing a chat with {} messages",
                        self.mem.messages.len()
                    ),
                )?
            } else {
                self.ui
                    .event("note", "no earlier chat in this folder, starting a new one")?
            }
        }
        if !self.c.prompt.is_empty() {
            return self.ask(&self.c.prompt.clone()).await;
        }
        self.welcome(false)?;
        if self.ui.tty
            && let Some(last) = self.mem.messages.last()
        {
            let q = self
                .mem
                .messages
                .iter()
                .rev()
                .find(|v| v["role"] == "user")
                .map_or("", |v| s(&v["content"]));
            self.ui.rpc(json!(["replay", q, s(&last["content"])]))?;
        }
        loop {
            let input = match self.ui.input(&self.status(), &self.words) {
                Ok(Some(t)) => t,
                Ok(None) => break,
                Err(e) if e.to_string() == "Interrupted" => {
                    self.ui.event("note", "Ctrl-D or /exit quits")?;
                    continue;
                }
                Err(e) => return Err(e),
            };
            let t = input.trim();
            if t.is_empty() {
                continue;
            }
            if t.split(' ').next() == Some("/exit") {
                break;
            }
            let result = if t
                .split(' ')
                .next()
                .is_some_and(|cmd| matches!(cmd, "/models" | "/compact" | "/diff"))
            {
                let flag = self.interrupt.clone();
                flag.store(false, Ordering::SeqCst);
                tokio::select! { r=self.handle(t)=>r, _=interrupted(flag)=>Err(anyhow::anyhow!("Interrupted")) }
            } else {
                self.handle(t).await
            };
            if let Err(e) = result {
                self.ui.event("stop", "")?;
                self.ui.event("error", &e.to_string())?
            }
        }
        Ok(true)
    }
}
fn commands() -> V {
    serde_json::from_str(include_str!("commands.json")).unwrap()
}
fn levels(words: &mut V) {
    for x in ["low", "medium", "high", "off"] {
        words[format!("/reasoning {x}")] = json!("")
    }
}
async fn start() -> Result<bool> {
    let c = Config::parse()?;
    let mut words = commands();
    levels(&mut words);
    let interrupt = Arc::new(AtomicBool::new(false));
    signal_hook::flag::register(libc::SIGINT, interrupt.clone())?;
    let mut app = App {
        interrupt,
        c,
        client: Client::new()?,
        ui: Ui::open(&state())?,
        tools: Tools::default(),
        mem: Memory {
            messages: vec![],
            last: 0,
            overhead: 0,
        },
        input: 0,
        output: 0,
        path: new_path(),
        words,
        completed: false,
    };
    let mut hup = signal(SignalKind::hangup())?;
    let mut term = signal(SignalKind::terminate())?;
    tokio::select! {r=app.run()=>r,_=hup.recv()=>Ok(false),_=term.recv()=>Ok(false)}
}
#[tokio::main(flavor = "current_thread")]
async fn main() -> std::process::ExitCode {
    match start().await {
        Ok(true) => 0.into(),
        Ok(false) => 1.into(),
        Err(e) => {
            eprintln!("{}", clean(&e.to_string()));
            1.into()
        }
    }
}
