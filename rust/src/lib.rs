mod diff;
mod digest;
mod discovery;
use anyhow::{Result, bail};
use serde_json::{Value as V, json};
use std::{
    env, fs,
    io::{BufRead, BufReader, IsTerminal, Write},
    os::fd::AsRawFd,
    os::unix::{fs::DirBuilderExt, net::UnixStream, process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command},
};
pub mod client;
pub mod config;
pub mod memory;
pub mod services;
pub mod tools;
pub fn get(name: &str) -> String {
    env::var(name).unwrap_or_default().trim().to_string()
}
pub fn s(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}
pub fn arr(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub fn head(t: &str, n: usize) -> String {
    t.chars().take(n).collect()
}
pub fn count(t: &str) -> usize {
    t.chars().count()
}
pub fn num(n: usize) -> String {
    let mut text = n.to_string();
    for i in (1..text.len())
        .rev()
        .filter(|i| (text.len() - i).is_multiple_of(3))
        .collect::<Vec<_>>()
    {
        text.insert(i, ',')
    }
    text
}
pub fn private_save(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path.parent().unwrap();
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(parent)?;
    let mut f = tempfile::NamedTempFile::new_in(parent)?;
    f.write_all(bytes)?;
    f.persist(path)?;
    Ok(())
}
pub fn clean(t: &str) -> String {
    let mut out = String::new();
    for c in t.chars() {
        match c as u32 {
            0..=8 | 11..=31 | 127..=159 | 0x202a..=0x202e | 0x2066..=0x2069 => {
                out += &format!("\\x{:02x}", c as u32)
            }
            _ => out.push(c),
        }
    }
    out
}
fn python() -> Command {
    let default = Path::new(env!("CARGO_MANIFEST_DIR")).join("../.venv/bin/python");
    let mut cmd = Command::new(env::var_os("FARADAY_PYTHON").unwrap_or_else(|| {
        if default.exists() {
            default.into_os_string()
        } else {
            "python3".into()
        }
    }));
    cmd.args(["-I", "-u"]);
    cmd
}
struct Bridge {
    io: BufReader<UnixStream>,
    child: Child,
}
impl Bridge {
    fn new() -> Result<Self> {
        let (a, b) = UnixStream::pair()?;
        let fd = b.as_raw_fd();
        let mut cmd = python();
        cmd.args(["-c", include_str!("adapter.py")])
            .env_remove("EXA_API_KEY")
            .env_remove("GROQ_MY_API_KEY")
            .env_remove("OLLAMA_API_KEY");
        // Pass only the private RPC socket. Leave the actual terminal on fd 0/1/2.
        unsafe {
            cmd.pre_exec(move || {
                if libc::dup2(fd, 3) < 0 || libc::fcntl(3, libc::F_SETFD, 0) < 0 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let child = cmd.spawn()?;
        Ok(Self {
            io: BufReader::new(a),
            child,
        })
    }
    fn send(&mut self, v: V) -> Result<V> {
        writeln!(self.io.get_mut(), "{v}")?;
        let mut line = String::new();
        if self.io.read_line(&mut line)? == 0 {
            bail!("Faraday compatibility adapter closed")
        }
        let r: V = serde_json::from_str(&line)?;
        if let Some(err) = r["error"].as_str() {
            bail!("{err}")
        }
        Ok(r["value"].clone())
    }
}
impl Drop for Bridge {
    fn drop(&mut self) {
        let _ = self.io.get_ref().shutdown(std::net::Shutdown::Both);
        let _ = self.child.wait();
    }
}
#[derive(Default)]
pub struct Ui {
    pub tty: bool,
    bridge: Option<Bridge>,
    replying: bool,
}
impl Ui {
    pub fn open(state: &Path) -> Result<Self> {
        let tty = std::io::stdin().is_terminal()
            && std::io::stdout().is_terminal()
            && get("TERM") != "dumb";
        let mut ui = Self {
            tty,
            ..Default::default()
        };
        if tty {
            ui.rpc(json!(["init", state]))?;
        }
        Ok(ui)
    }
    pub fn rpc(&mut self, v: V) -> Result<V> {
        if self.bridge.is_none() {
            self.bridge = Some(Bridge::new()?)
        }
        self.bridge.as_mut().unwrap().send(v)
    }
    pub fn event(&mut self, op: &str, text: &str) -> Result<()> {
        if self.tty {
            self.rpc(json!([op, text]))?;
        } else {
            let t = clean(text);
            match op {
                "write" => {
                    self.replying = true;
                    print!("{t}");
                    std::io::stdout().flush()?
                }
                "stop" if self.replying => {
                    println!();
                    self.replying = false
                }
                "error" => eprintln!("{t}"),
                "note" => eprintln!("[{t}]"),
                "info" => println!("{t}"),
                _ => {}
            }
        }
        Ok(())
    }
    pub fn input(&mut self, status: &str, words: &V) -> Result<Option<String>> {
        if self.tty {
            return Ok(self
                .rpc(json!(["read", status, words]))?
                .as_str()
                .map(String::from));
        }
        print!("\n> ");
        line()
    }
    pub fn approve(&mut self, name: &str, details: &str, always: bool) -> Result<(String, String)> {
        if self.tty {
            let r = self.rpc(json!(["approve", name, details, always]))?;
            return Ok((s(&r[0]).into(), s(&r[1]).into()));
        }
        println!("\n{} wants to run:", clean(name));
        for l in clean(details).lines() {
            println!("  {l}")
        }
        print!("Allow? {} ", if always { "[y/a/N]" } else { "[y/N]" });
        let a = line()?.unwrap_or_default();
        let a = a.trim();
        Ok(match a.to_lowercase().as_str() {
            "y" | "yes" => ("yes".into(), String::new()),
            "a" | "always" => ("always".into(), String::new()),
            "" | "n" | "no" => ("no".into(), String::new()),
            _ => ("no".into(), a.into()),
        })
    }
}
fn line() -> Result<Option<String>> {
    std::io::stdout().flush()?;
    let mut t = String::new();
    Ok((std::io::stdin().read_line(&mut t)? > 0).then_some(t))
}
pub fn state() -> PathBuf {
    let x = get("XDG_STATE_HOME");
    if x.is_empty() {
        PathBuf::from(get("HOME")).join(".local/state")
    } else {
        x.into()
    }
    .join("faraday-harness")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    #[test]
    fn file_permissions() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("sessions/test.json");
        private_save(&p, b"1").unwrap();
        private_save(&p, b"2").unwrap();
        assert_eq!(fs::read(&p).unwrap(), b"2");
        assert_eq!(p.metadata().unwrap().permissions().mode() & 0o777, 0o600);
        assert_eq!(
            p.parent().unwrap().metadata().unwrap().permissions().mode() & 0o777,
            0o700
        );
    }
    #[test]
    fn diff_matches_approval() {
        assert_eq!(
            diff::preview("a", "", "foo\n"),
            "--- a (now)\n+++ a (new)\n@@ -0,0 +1 @@\n+foo"
        );
        assert_eq!(
            diff::preview("a", "one\ntwo\nthree", "one\n2\nthree"),
            "--- a (now)\n+++ a (new)\n@@ -1,3 +1,3 @@\n one\n-two\n+2\n three"
        );
        assert_eq!(diff::preview("a", "same", "same\n"), "a: no visible change");
    }
    #[test]
    fn hidden_characters() {
        assert_eq!(clean("one\x1b[2J\r\u{202e}"), "one\\x1b[2J\\x0d\\x202e");
    }
    #[test]
    fn repeated_digest() {
        let mut m = vec![
            json!({"role":"user","content":"Save the first request"}),
            json!({"role":"assistant","tool_calls":[{"id":"a","function":{"name":"edit_file","arguments":"{\"path\":\"app.py\"}"}}]}),
            json!({"role":"tool","tool_call_id":"a","content":"Edited app.py"}),
        ];
        for n in 0..10 {
            let next = json!({"role":"user","content":format!("question {n}")});
            let record = digest::build(&m, std::slice::from_ref(&next), "", 4000);
            assert_eq!(record.matches("app.py").count(), 1);
            assert!(record.contains("Save the first request"));
            m = vec![json!({"role":"user","content":record}), next]
        }
    }
    #[test]
    fn prune_preserves_failure() {
        let mut messages = [
            json!({"role":"tool","content":format!("exit code 1\n{}\nFAILED test_first\nend","x".repeat(500))}),
        ];
        memory::prune(&mut messages, 0, 400);
        assert!(s(&messages[0]["content"]).contains("FAILED test_first"));
        let copy = messages.clone();
        memory::prune(&mut messages, 0, 10);
        assert_eq!(copy, messages);
    }
    #[test]
    fn unicode_truncation() {
        assert_eq!(
            tools::truncate("αβγδ".into(), 2, "web_search"),
            "αβ\n[truncated, 4 characters total]"
        );
        assert!(tools::truncate("1: foo\n2: bar".into(), 9, "read_file").contains("start_line=2"));
    }
}
