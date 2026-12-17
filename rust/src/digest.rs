use super::*;
const PREFIX: &str = "[Earlier conversation summary]";
const HINT: &str =
    "Older messages were removed to save space. Read files again if you need their contents.";
const CURRENT: &str = "== The user's current request, still in progress ==";
const SECTIONS: [&str; 6] = [
    "User requests",
    "Files changed",
    "Commands run",
    "Pages and searches",
    "Files read",
    "Answers given",
];
fn short(t: &str, n: usize) -> String {
    let t = t.split_whitespace().collect::<Vec<_>>().join(" ");
    if count(&t) > n {
        head(&t, n - 3) + "..."
    } else {
        t
    }
}
#[derive(Default)]
struct Facts {
    notes: String,
    current: String,
    items: [Vec<String>; 6],
}
impl Facts {
    fn add(&mut self, idx: usize, t: String) {
        let key = |s: &str| {
            if idx == 2 {
                s.rsplit_once("\x60 -> ").map_or(s, |(k, _)| k).to_owned()
            } else {
                s.to_owned()
            }
        };
        let k = key(&t);
        self.items[idx].retain(|v| key(v) != k);
        self.items[idx].push(t)
    }
    fn finish(&mut self) {
        if !self.current.is_empty() {
            self.add(0, short(&self.current, 400));
            self.current.clear()
        }
    }
    fn read(&mut self, t: &str) {
        let (body, current) = t.split_once(&format!("\n{CURRENT}\n")).unwrap_or((t, ""));
        self.current = current.into();
        let mut idx = None;
        let mut notes = vec![];
        for line in body.lines().skip(1) {
            if let Some(i) = SECTIONS.iter().position(|k| line == format!("== {k} ==")) {
                idx = Some(i)
            } else if let Some(i) = idx {
                if let Some(x) = line.strip_prefix("- ") {
                    self.add(i, x.into())
                }
            } else if line != HINT {
                notes.push(line)
            }
        }
        self.notes = notes.join("\n").trim().into()
    }
    fn record(&mut self, f: &V, t: &str) {
        let Ok(a) = serde_json::from_str::<V>(s(&f["arguments"])) else {
            return;
        };
        let name = s(&f["name"]);
        let declined = t.starts_with("The user declined");
        if name == "run_shell" {
            let result = if declined {
                "declined by the user".into()
            } else {
                let stub = if t.starts_with("[pruned earlier tool output (") {
                    t.to_owned()
                } else {
                    let mut m = [json!({"role":"tool","content":t})];
                    crate::memory::prune(&mut m, 0, 0);
                    s(&m[0]["content"]).into()
                };
                let result = stub
                    .split_once(" chars): ")
                    .map_or("", |(_, r)| r.strip_suffix(']').unwrap_or(r));
                let (code, key) = result.split_once(" ... ").unwrap_or((result, ""));
                if code == "exit code 0" {
                    "ok".into()
                } else if key.is_empty() {
                    code.to_owned()
                } else {
                    format!("{code}: {key}")
                }
            };
            self.add(
                2,
                format!(
                    "\x60{}\x60 -> {}",
                    short(s(&a["command"]), 160),
                    short(&result, 200)
                ),
            )
        } else if !declined && !t.starts_with("Error:") {
            match name {
                "read_file" => self.add(4, short(s(&a["path"]), 200)),
                "web_search" => self.add(3, short(s(&a["query"]), 200)),
                "web_fetch" => self.add(3, short(s(&a["url"]), 200)),
                _ if tools::edit(name) => self.add(1, short(s(&a["path"]), 200)),
                _ => (),
            }
        }
    }
    fn render(&self) -> String {
        let mut lines = vec![PREFIX.into(), HINT.into()];
        if !self.notes.is_empty() {
            lines.push(self.notes.clone())
        }
        for (k, items) in SECTIONS.iter().zip(&self.items) {
            if !items.is_empty() {
                lines.push(format!("== {k} =="));
                lines.extend(items.iter().map(|t| format!("- {t}")))
            }
        }
        if !self.current.is_empty() {
            lines.push(CURRENT.into());
            lines.push(self.current.clone())
        }
        lines.join("\n")
    }
    fn shrink(&mut self, n: usize) -> String {
        for (order, skip) in [
            (&[(4, 0), (3, 2), (5, 2), (2, 4)][..], 1),
            (&[(5, 0), (3, 0), (2, 1), (0, 1), (1, 5)][..], 0),
        ] {
            for &(idx, keep) in order {
                let first = usize::from(idx == 0);
                while self.items[idx].len() > first + keep && count(&self.render()) > n {
                    self.items[idx].remove(first);
                }
            }
            if count(&self.render()) > n {
                for item in self.items[0].iter_mut().skip(skip) {
                    *item = short(item, 120)
                }
            }
        }
        for notes in [true, false] {
            let extra = count(&self.render()).saturating_sub(n);
            let field = if notes {
                &mut self.notes
            } else {
                &mut self.current
            };
            if extra > 0 && !field.is_empty() {
                *field = head(field, count(field).saturating_sub(extra + 4).max(200)) + " ..."
            }
        }
        self.render()
    }
}
pub fn build(older: &[V], recent: &[V], notes: &str, n: usize) -> String {
    let mut facts = Facts::default();
    let mut calls = &[][..];
    for m in older {
        let t = s(&m["content"]);
        match s(&m["role"]) {
            "user" if t.starts_with(PREFIX) => facts.read(t),
            "user" => {
                facts.finish();
                facts.current = t.into()
            }
            "tool" => {
                if let Some(c) = calls.iter().find(|c: &&V| c["id"] == m["tool_call_id"]) {
                    facts.record(&c["function"], t)
                }
            }
            _ if m["tool_calls"].is_array() => calls = arr(&m["tool_calls"]),
            _ if !t.trim().is_empty() && t != "Understood. I have the context from earlier." => {
                facts.add(5, short(t, 250))
            }
            _ => (),
        }
    }
    if !notes.is_empty() {
        facts.notes = notes.into()
    }
    if recent
        .iter()
        .any(|m| m["role"] == "user" && !s(&m["content"]).starts_with(PREFIX))
    {
        facts.finish()
    }
    facts.shrink(n)
}
