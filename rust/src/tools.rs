use super::*;
use anyhow::ensure;
use config::Config;
use std::{
    collections::{BTreeMap, HashSet},
    path::Component,
    process::Stdio,
    time::Duration,
};
use tokio::io::AsyncReadExt;
pub fn edit(n: &str) -> bool {
    matches!(n, "write_file" | "edit_file" | "multi_edit")
}
pub fn schemas(plan: bool) -> Vec<V> {
    let mut tools: Vec<V> = serde_json::from_str(include_str!("schemas.json")).unwrap();
    if plan {
        tools.retain(|t| {
            let n = s(&t["function"]["name"]);
            !edit(n) && n != "run_shell"
        })
    }
    tools
}
fn args(name: &str, raw: &str) -> Result<V> {
    let schemas = schemas(false);
    let Some(tool) = schemas.iter().find(|t| t["function"]["name"] == name) else {
        bail!(
            "unknown tool {name}. Available tools: {}",
            schemas
                .iter()
                .map(|v| s(&v["function"]["name"]))
                .collect::<Vec<_>>()
                .join(", ")
        )
    };
    let params = &tool["function"]["parameters"];
    let props = &params["properties"];
    let parsed: V = serde_json::from_str(if raw.is_empty() { "{}" } else { raw })?;
    let input = parsed
        .as_object()
        .ok_or_else(|| anyhow::anyhow!("tool arguments must be a JSON object"))?;
    let expected = || {
        props
            .as_object()
            .unwrap()
            .keys()
            .map(|key| {
                if arr(&params["required"]).iter().any(|x| x == key) {
                    format!("{key} (required)")
                } else {
                    key.clone()
                }
            })
            .collect::<Vec<_>>()
            .join(", ")
    };
    for k in input.keys() {
        ensure!(
            props.get(k).is_some(),
            "invalid arguments for {name}: unexpected parameter '{k}'. Expected parameters: {}",
            expected()
        )
    }
    let mut out = json!({});
    for (k, p) in props.as_object().unwrap() {
        let value = if let Some(v) = input.get(k) {
            v.clone()
        } else {
            ensure!(
                !arr(&params["required"]).iter().any(|x| x == k),
                "invalid arguments for {name}: missing required parameter '{k}'. Expected parameters: {}",
                expected()
            );
            match k.as_str() {
                "path" => json!("."),
                "pattern" => json!("*"),
                "replace_all" | "ignore_case" => json!(false),
                "days" | "start_line" => json!(1),
                "end_line" | "context_lines" | "timeout" => json!(0),
                "limit" => json!(8),
                "max_chars" => json!(6000),
                "units" => json!("celsius"),
                _ => json!(""),
            }
        };
        out[k] = match s(&p["type"]) {
            "integer" => json!(
                value
                    .as_i64()
                    .or_else(|| s(&value).trim().parse().ok())
                    .ok_or_else(|| anyhow::anyhow!("{k} must be an integer"))?
            ),
            "boolean" => json!(match value.as_bool() {
                Some(b) => b,
                None if value.is_string() => match s(&value).trim().to_lowercase().as_str() {
                    "true" | "1" | "yes" => true,
                    "false" | "0" | "no" | "" => false,
                    _ => bail!("{k} must be a boolean"),
                },
                _ => bail!("{k} must be a boolean"),
            }),
            "array" => {
                let a = if value.is_string() {
                    serde_json::from_str(s(&value))?
                } else {
                    value
                };
                ensure!(a.is_array(), "{k} must be a list");
                a
            }
            _ => {
                ensure!(value.is_string(), "{k} must be a string");
                value
            }
        };
    }
    Ok(out)
}
pub fn brief(raw: &str) -> String {
    if let Ok(V::Object(o)) = serde_json::from_str(raw) {
        o.iter()
            .map(|(k, v)| {
                let mut t = v
                    .as_str()
                    .map(String::from)
                    .unwrap_or_else(|| v.to_string())
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                if count(&t) > 60 {
                    t = head(&t, 57) + "..."
                }
                format!("{k}={t}")
            })
            .collect::<Vec<_>>()
            .join("  ")
    } else {
        raw.split_whitespace().collect::<Vec<_>>().join(" ")
    }
}
fn resolve(root: &Path, t: &str) -> Result<PathBuf> {
    let mut p = if t == "~" || t.starts_with("~/") {
        PathBuf::from(get("HOME"))
    } else {
        root.into()
    };
    for part in Path::new(if t == "~" {
        ""
    } else {
        t.strip_prefix("~/").unwrap_or(t)
    })
    .components()
    {
        match part {
            Component::ParentDir => {
                p.pop();
            }
            Component::CurDir => (),
            _ => {
                p.push(part);
                match p.symlink_metadata() {
                    Ok(_) => p = p.canonicalize()?,
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.into()),
                }
            }
        }
    }
    Ok(p)
}
fn shown(root: &Path, p: &Path) -> String {
    let t = p.strip_prefix(root).unwrap_or(p).display().to_string();
    if t.is_empty() { ".".into() } else { t }
}
fn command_key(t: &str) -> String {
    if !t.contains([';', '&', '|', '\x60', '$', '>', '<', '\n', '\r'])
        && let Some(words) = shlex::split(t)
        && let Some(first) = words.first()
    {
        return format!("head:{first}");
    }
    format!("exact:{}", t.trim())
}
fn replace(text: &str, a: &V, name: &str) -> Result<(String, usize)> {
    let old = s(&a["old_text"]);
    let new = a["new_text"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("missing new_text"))?;
    ensure!(
        !old.is_empty(),
        "old_text must be non-empty when editing {name}"
    );
    let n = text.matches(old).count();
    if n == 0 {
        let first = old
            .lines()
            .map(str::trim)
            .find(|l| !l.is_empty())
            .unwrap_or(old);
        let mut near = text
            .lines()
            .enumerate()
            .filter(|(_, l)| l.trim() == first)
            .map(|(i, _)| (i + 1).to_string())
            .take(6)
            .collect::<Vec<_>>();
        if near.is_empty() {
            near = text
                .lines()
                .enumerate()
                .filter(|(_, l)| l.contains(first))
                .map(|(i, _)| (i + 1).to_string())
                .take(6)
                .collect()
        }
        let hint = if near.is_empty() {
            String::new()
        } else {
            format!(
                " (near match near line {}{}; check exact whitespace/indentation)",
                near[..near.len().min(5)].join(", "),
                if near.len() > 5 { "…" } else { "" }
            )
        };
        bail!("old_text must match exactly once in {name}, found 0 matches{hint}")
    }
    if n > 1 && a["replace_all"] != true {
        let lines = text
            .match_indices(old)
            .take(10)
            .map(|(i, _)| (1 + text[..i].matches('\n').count()).to_string())
            .collect::<Vec<_>>();
        bail!(
            "old_text must match exactly once in {name}, found {n} matches at lines {}; add surrounding context or pass replace_all=true",
            lines.join(", ")
        )
    }
    Ok((text.replace(old, new), n))
}
fn prepare(p: &Path, name: &str, a: &V) -> Result<(String, String, usize)> {
    let file = p.file_name().unwrap_or_default().to_string_lossy();
    if name == "write_file" {
        return Ok((
            if p.try_exists()? {
                String::from_utf8_lossy(&fs::read(p)?).into_owned()
            } else {
                String::new()
            },
            s(&a["content"]).into(),
            1,
        ));
    }
    let before = fs::read_to_string(p)?;
    if name == "edit_file" {
        let (after, n) = replace(&before, a, &file)?;
        return Ok((before, after, n));
    }
    let mut after = before.clone();
    let edits = arr(&a["edits"]);
    ensure!(
        !edits.is_empty(),
        "edits must be a non-empty list of {{old_text, new_text}} objects"
    );
    for (i, e) in edits.iter().enumerate() {
        after = replace(&after, e, &file)
            .map_err(|err| anyhow::anyhow!("edit #{} failed: {err}", i + 1))?
            .0
    }
    Ok((before, after, edits.len()))
}
pub fn truncate(t: String, n: usize, name: &str) -> String {
    let len = count(&t);
    if len <= n {
        return t;
    }
    if name == "run_shell" {
        let h = (n / 3).max(1);
        let tail = (n - h).max(1);
        return format!(
            "{}\n\n... [{} characters omitted] ...\n\n{}",
            head(&t, h),
            len - h - tail,
            t.chars().skip(len - tail).collect::<String>()
        );
    }
    let start = head(&t, n);
    if name == "read_file" {
        let cut = start.rsplit_once('\n').map_or(start.as_str(), |(a, _)| a);
        if let Some(last) = cut
            .lines()
            .last()
            .and_then(|l| l.split_once(": "))
            .and_then(|(n, _)| n.parse::<usize>().ok())
        {
            return format!(
                "{cut}\n[truncated after line {last}, {len} characters total; pass start_line={} to read further]",
                last + 1
            );
        }
    }
    format!("{start}\n[truncated, {len} characters total]")
}
struct Group(i32);
impl Drop for Group {
    fn drop(&mut self) {
        if self.0 > 0 {
            unsafe {
                libc::killpg(self.0, libc::SIGKILL);
            }
        }
    }
}
async fn shell(root: &Path, a: &V) -> Result<String> {
    let timeout = a["timeout"]
        .as_u64()
        .filter(|v| *v > 0)
        .unwrap_or(60)
        .min(600);
    let (reader, write) = UnixStream::pair()?;
    reader.set_nonblocking(true)?;
    let mut read = tokio::net::UnixStream::from_std(reader)?;
    let write = std::os::fd::OwnedFd::from(write);
    let mut cmd = tokio::process::Command::new("/bin/sh");
    cmd.arg("-c")
        .arg(s(&a["command"]))
        .current_dir(root)
        .stdin(Stdio::null())
        .stdout(write.try_clone()?)
        .stderr(write)
        .kill_on_drop(true);
    for k in ["GROQ_MY_API_KEY", "OLLAMA_API_KEY", "EXA_API_KEY"] {
        cmd.env_remove(k);
    }
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let mut child = cmd.spawn()?;
    drop(cmd);
    let mut group = Group(child.id().unwrap() as i32);
    let mut out = Vec::new();
    let complete = tokio::time::timeout(Duration::from_secs(timeout), async {
        read.read_to_end(&mut out).await?;
        child.wait().await
    })
    .await;
    let status = match complete {
        Ok(status) => {
            use std::os::unix::process::ExitStatusExt;
            let st = status?;
            group.0 = 0;
            format!(
                "exit code {}",
                st.code().unwrap_or_else(|| -st.signal().unwrap_or(1))
            )
        }
        Err(_) => {
            drop(group);
            child.wait().await?;
            format!("Stopped after {timeout}s")
        }
    };
    Ok(format!(
        "{status}\n{}",
        String::from_utf8_lossy(&out).replace("\r\n", "\n")
    ))
}
type Snapshot = BTreeMap<PathBuf, Option<Vec<u8>>>;
#[derive(Default)]
pub struct Tools {
    pub allowed: bool,
    commands: HashSet<String>,
    history: Vec<Snapshot>,
    pub fresh: bool,
}
impl Tools {
    pub fn undo(&mut self, c: &Config) -> Result<String> {
        let Some(turn) = self.history.last() else {
            return Ok("Nothing to undo.".into());
        };
        let mut names = vec![];
        for (p, data) in turn {
            ensure!(
                resolve(&c.root, &p.to_string_lossy())? == *p,
                "Path changed since edit"
            );
            if let Some(bytes) = data {
                fs::create_dir_all(p.parent().unwrap())?;
                fs::write(p, bytes)?
            } else if p.exists() {
                fs::remove_file(p)?
            }
            names.push(shown(&c.root, p))
        }
        self.history.pop();
        Ok(format!(
            "Reverted {} file(s): {}",
            names.len(),
            names.join(", ")
        ))
    }
    pub async fn run(&mut self, c: &Config, ui: &mut Ui, name: &str, raw: &str) -> Result<String> {
        let shell_call = name == "run_shell";
        let editing = edit(name);
        ensure!(
            !c.plan || !(editing || shell_call),
            "{name} is disabled in plan (read-only) mode. Ask the user to run /plan to leave read-only mode."
        );
        let mut a = args(name, raw)?;
        let p = resolve(&c.root, s(&a["path"]))?;
        let outside = !p.starts_with(&c.root);
        let display = shown(&c.root, &p);
        let key = command_key(s(&a["command"]));
        let ask = !c.yes
            && (outside
                || (editing && !(c.edit || self.allowed))
                || (shell_call && !self.commands.contains(&key)));
        let prepared = editing.then(|| prepare(&p, name, &a));
        if ask {
            let mut details = a
                .as_object()
                .unwrap()
                .iter()
                .filter(|(k, _)| *k != "path")
                .map(|(k, v)| {
                    format!(
                        "{k}: {}",
                        v.as_str()
                            .map(String::from)
                            .unwrap_or_else(|| v.to_string())
                    )
                })
                .collect::<Vec<_>>()
                .join("\n");
            if let Some(result) = &prepared {
                match result {
                    Ok((before, after, _)) => {
                        details = crate::diff::preview(&display, before, after)
                    }
                    Err(e) if !outside => bail!("ValueError: {e}"),
                    _ => (),
                }
            }
            if outside {
                details = format!(
                    "OUTSIDE {}: {}{}\n{details}",
                    c.root.display(),
                    p.display(),
                    if p.is_dir() {
                        " and everything in it"
                    } else {
                        ""
                    }
                )
            }
            let (decision, msg) =
                ui.approve(name, &details, !outside && (editing || shell_call))?;
            if decision == "no" {
                return Ok(format!(
                    "The user declined this tool call.{}",
                    if msg.is_empty() {
                        String::new()
                    } else {
                        format!(" They said: {msg}")
                    }
                ));
            }
            if decision == "always" && !outside {
                if editing {
                    self.allowed = true
                } else if shell_call {
                    self.commands.insert(key);
                }
            }
        }
        ensure!(
            resolve(&c.root, s(&a["path"]))? == p,
            "Path changed during approval"
        );
        if let Some(result) = prepared {
            let (before, after, n) = result?;
            let bytes = if p.try_exists()? {
                Some(fs::read(&p)?)
            } else {
                None
            };
            ensure!(
                String::from_utf8_lossy(bytes.as_deref().unwrap_or_default()) == before,
                "File changed during approval"
            );
            if self.fresh || self.history.is_empty() {
                self.history.push(BTreeMap::new());
                self.fresh = false
            }
            self.history
                .last_mut()
                .unwrap()
                .entry(p.clone())
                .or_insert(bytes);
            fs::create_dir_all(p.parent().unwrap())?;
            fs::write(p, &after)?;
            return Ok(match name {
                "write_file" => format!("Wrote {} characters to {display}", count(&after)),
                "multi_edit" => format!("Applied {n} edits to {display}"),
                _ if n > 1 => format!("Edited {display} ({n} replacements)"),
                _ => format!("Edited {display}"),
            });
        }
        match name {
            "run_shell" => shell(&c.root, &a).await,
            "list_files" => {
                let mut files = vec![];
                for en in fs::read_dir(p)? {
                    let en = en?;
                    files.push(format!(
                        "{}{}",
                        en.file_name().to_string_lossy(),
                        if en.path().is_dir() { "/" } else { "" }
                    ))
                }
                files.sort();
                Ok(if files.is_empty() {
                    "(empty)".into()
                } else {
                    files.join("\n")
                })
            }
            "read_file" => {
                let bytes = fs::read(p)?;
                let text = String::from_utf8_lossy(&bytes);
                let lines = text.lines().collect::<Vec<_>>();
                let from = a["start_line"].as_u64().unwrap_or(1).max(1) as usize;
                let stop = a["end_line"]
                    .as_u64()
                    .filter(|n| *n > 0)
                    .map_or(lines.len(), |n| n as usize);
                Ok(if lines.is_empty() {
                    "(empty file)".into()
                } else if from > lines.len() {
                    format!(
                        "(file has {} lines; start_line={from} is past end)",
                        lines.len()
                    )
                } else if stop < from {
                    format!("(empty range: start_line={from} > end_line={stop})")
                } else {
                    (from..=stop.min(lines.len()))
                        .map(|n| format!("{n}: {}", lines[n - 1]))
                        .collect::<Vec<_>>()
                        .join("\n")
                })
            }
            "find_files" => crate::discovery::find(&c.root, &p, &a),
            "search_files" => {
                a["path"] = json!(p);
                crate::discovery::search(&c.root, &p, &a, ui).await
            }
            "web_fetch" => Ok(s(&ui.rpc(json!(["fetch", a]))?).into()),
            "get_weather" => services::weather(&a).await,
            "web_search" => services::search(ui, a).await,
            _ => bail!("unknown tool {name}"),
        }
    }
}
