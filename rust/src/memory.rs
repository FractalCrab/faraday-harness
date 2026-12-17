use super::*;
use client::{Client, overflow};
use config::Config;
pub fn estimate(msg: &[V]) -> usize {
    msg.iter()
        .map(|m| {
            let n = count(s(&m["content"]))
                + arr(&m["tool_calls"])
                    .iter()
                    .map(|call| {
                        let f = &call["function"];
                        20 + count(s(&f["name"])) + count(s(&f["arguments"]))
                    })
                    .sum::<usize>();
            4 + n.div_ceil(4)
        })
        .sum()
}
fn clip(t: &str, n: usize, transcript: bool) -> String {
    let len = count(t);
    if len <= n {
        return t.into();
    }
    let (h, gap) = if transcript {
        (n / 3, "\n\n")
    } else {
        (n / 2, "\n")
    };
    format!(
        "{}{gap}[... {} characters omitted ...]{gap}{}",
        head(t, h),
        len - n,
        t.chars().skip(len - n + h).collect::<String>()
    )
}
fn transcript(msg: &[V], budget: usize) -> String {
    let mut lines = Vec::new();
    for m in msg {
        let mut t = s(&m["content"]).trim().to_owned();
        let calls = arr(&m["tool_calls"])
            .iter()
            .map(|c| {
                let f = &c["function"];
                format!("{}({})", s(&f["name"]), head(s(&f["arguments"]), 80))
            })
            .collect::<Vec<_>>();
        if !calls.is_empty() {
            t = format!("{t}\n[called tools: {}]", calls.join(", "))
                .trim()
                .into()
        }
        if !t.is_empty() {
            if !t.starts_with("[Earlier conversation summary]") {
                t = clip(&t, 2000, false)
            }
            lines.push(format!("{}: {t}", s(&m["role"]).to_uppercase()))
        }
    }
    clip(
        &lines.join("\n\n"),
        ((budget as f64 * 2.2) as usize).clamp(2000, 24000),
        true,
    )
}
pub(crate) fn prune(msg: &mut [V], keep: usize, n: usize) {
    let cutoff = msg.len().saturating_sub(keep);
    let problem = regex::Regex::new(r"\bFAILED\b|\b\w*(?:Error|Exception)\b|\berror:").unwrap();
    for m in &mut msg[..cutoff] {
        let text = s(&m["content"]);
        let len = count(text);
        if m["role"] != "tool" || len <= n || text.starts_with("[pruned earlier tool output (") {
            continue;
        }
        let lines = text
            .lines()
            .filter(|l| !l.trim().is_empty())
            .collect::<Vec<_>>();
        let short = |x: &str| {
            let t = x.split_whitespace().collect::<Vec<_>>().join(" ");
            if count(&t) > 120 {
                head(&t, 117) + "..."
            } else {
                t
            }
        };
        let mut out = String::new();
        if let Some(first) = lines.first() {
            out = short(first);
            let i = lines
                .iter()
                .rposition(|l| problem.is_match(l))
                .unwrap_or(lines.len() - 1);
            if i > 0 {
                out += " ... ";
                out += &short(lines[i])
            }
        }
        m["content"] = json!(format!("[pruned earlier tool output ({len} chars): {out}]"))
    }
}
fn cut(msg: &[V], keep: usize) -> usize {
    let end = msg.len().saturating_sub(keep);
    for role in ["user", "assistant"] {
        if let Some(i) = (1..=end).rev().find(|&i| msg[i]["role"] == role) {
            return i;
        }
    }
    0
}
fn record(
    _ui: &mut Ui,
    older: &[V],
    recent: &[V],
    notes: &str,
    target: Option<usize>,
) -> Result<Vec<V>> {
    let size = older
        .iter()
        .map(|m| {
            if m["role"] == "user" && s(&m["content"]).starts_with("[Earlier conversation summary]")
            {
                count(s(&m["content"]))
            } else {
                estimate(std::slice::from_ref(m)) * 2
            }
        })
        .sum::<usize>();
    let size = size
        .min(target.map_or(4000, |n| (n as f64 * 1.4) as usize))
        .clamp(300, 4000)
        + count(notes);
    let text = crate::digest::build(older, recent, notes, size);
    let mut out = vec![json!({"role":"user","content":text})];
    if recent.first().is_none_or(|m| m["role"] != "assistant") {
        out.push(
            json!({"role":"assistant","content":"Understood. I have the context from earlier."}),
        )
    }
    out.extend_from_slice(recent);
    Ok(out)
}
fn trim(ui: &mut Ui, mut m: Vec<V>, target: usize) -> Result<Vec<V>> {
    prune(&mut m, 2, 250);
    let start = cut(&m, 2);
    if start == 0 {
        return Ok(m);
    }
    let mut result = vec![];
    for i in start..m.len() {
        if !matches!(s(&m[i]["role"]), "user" | "assistant") {
            continue;
        }
        if i > start {
            let keep = m.len() - i;
            prune(&mut m, keep, 250)
        }
        result = record(ui, &m[..i], &m[i..], "", Some(target))?;
        if estimate(&result) <= target {
            break;
        }
    }
    Ok(result)
}
pub struct Memory {
    pub messages: Vec<V>,
    pub last: usize,
    pub overhead: usize,
}
impl Memory {
    pub async fn compact(
        &mut self,
        c: &Config,
        ui: &mut Ui,
        client: &mut Client,
        focus: Option<&str>,
        force: bool,
    ) -> Result<bool> {
        let manual = focus.is_some();
        let budget = client.budget(c);
        let m = &self.messages;
        let before = estimate(m);
        let initial = before + self.overhead;
        let threshold = (budget as f64 * 0.8) as usize;
        if !manual
            && (!c.compact
                || m.is_empty()
                || (!force && initial.max(self.last) < (budget as f64 * 0.65) as usize))
        {
            return Ok(false);
        }
        ui.event(
            "busy",
            if manual {
                "Compacting"
            } else {
                "Compacting context"
            },
        )?;
        let mut work = m.clone();
        let target = threshold.saturating_sub(self.overhead).max(200);
        let mut kind = "compacted";
        let i = cut(m, 4);
        if !manual {
            prune(&mut work, 3, 400);
            if (force || estimate(&work) + self.overhead >= threshold)
                && m.last().is_some_and(|l| l["role"] == "user")
            {
                prune(&mut work, 1, 250)
            }
            let after = estimate(&work) + self.overhead;
            if after < threshold && (!force || (work != *m && after * 100 <= initial * 80)) {
                kind = "pruned"
            } else if client.limit(c).is_some_and(|l| l <= 16000) {
                kind = "trimmed";
                work = trim(ui, work, target)?
            }
        }
        if kind == "compacted" {
            if i == 0 {
                work = m.clone();
                prune(&mut work, 2, 400);
                if manual {
                    kind = "pruned"
                } else if force && work == *m {
                    kind = "trimmed";
                    work = trim(ui, work, target)?
                }
            } else {
                let mut prompt = include_str!("summary.txt").trim_end().to_owned();
                if let Some(f) = focus.filter(|f| !f.is_empty()) {
                    prompt += &format!("\n\nExtra focus requested by the user: {f}")
                }
                let req = [
                    json!({"role":"system","content":prompt}),
                    json!({"role":"user","content":transcript(&m[..i],budget)}),
                ];
                match client.request(c, ui, &req, &[], false).await {
                    Ok(r) => {
                        let notes = r.text.trim();
                        work = record(
                            ui,
                            &m[..i],
                            &work[i..],
                            if notes.is_empty() {
                                "(empty summary)"
                            } else {
                                notes
                            },
                            (!manual).then_some(target),
                        )?
                    }
                    Err(e) if !manual && overflow(&e.to_string()) => {
                        kind = "trimmed";
                        work = trim(ui, work, target)?
                    }
                    Err(e) => return Err(e),
                }
            }
            if !manual && kind == "compacted" {
                if estimate(&work) * 100 > before * 95 {
                    work = m.clone()
                } else if estimate(&work) > target {
                    work = trim(ui, work, target)?
                }
            }
        }
        ui.event("stop", "")?;
        if work == *m {
            if manual {
                ui.event(
                    "info",
                    if m.is_empty() {
                        "Nothing to compact."
                    } else {
                        "Conversation is already short; nothing to compact."
                    },
                )?;
                self.last = 0
            }
            return Ok(false);
        }
        let after = estimate(&work);
        let change = format!("(~{} -> ~{} tokens)", num(before), num(after));
        let note = match (manual, kind) {
            (true, "pruned") => format!("Pruned large tool outputs {change}."),
            (false, "pruned") => format!(
                "auto-pruned earlier tool outputs (~{} -> ~{} tokens)",
                num(initial),
                num(after + self.overhead)
            ),
            (_, "trimmed") => format!(
                "auto-trimmed context locally ({} -> {} messages, ~{} -> ~{} tokens)",
                m.len(),
                work.len(),
                num(initial),
                num(after + self.overhead)
            ),
            _ => format!(
                "{}Compacted {} messages down to {} {change}.",
                if manual { "" } else { "auto-compacted: " },
                m.len(),
                work.len()
            ),
        };
        self.messages = work;
        self.last = 0;
        ui.event(if manual { "info" } else { "note" }, &note)?;
        Ok(true)
    }
}
