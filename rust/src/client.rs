use super::*;
use config::Config;
use regex::Regex;
use std::{
    collections::{BTreeMap, HashMap},
    time::Duration,
};
#[derive(Default)]
pub struct Reply {
    pub text: String,
    pub calls: BTreeMap<usize, V>,
    pub input: usize,
    pub output: usize,
    pub finish: String,
}
impl Reply {
    fn merge(&mut self, chunk: &V, ui: &mut Ui, visible: bool) -> Result<()> {
        if !chunk["error"].is_null() {
            bail!(
                "Error from the model: {}",
                head(&chunk["error"].to_string(), 500)
            )
        }
        if let Some(u) = chunk
            .get("usage")
            .filter(|u| u.is_object())
            .or_else(|| chunk["x_groq"].get("usage"))
        {
            self.input = u["prompt_tokens"].as_u64().unwrap_or(0) as usize;
            self.output = u["completion_tokens"].as_u64().unwrap_or(0) as usize;
        }
        for choice in arr(&chunk["choices"]) {
            if let Some(t) = choice["finish_reason"].as_str() {
                self.finish = t.into()
            }
            let d = &choice["delta"];
            if visible && (!s(&d["reasoning"]).is_empty() || !s(&d["reasoning_content"]).is_empty())
            {
                ui.event("reasoning", "active")?
            }
            if let Some(t) = d["content"].as_str().filter(|t| !t.is_empty()) {
                self.text += t;
                if visible {
                    ui.event("write", t)?
                }
            }
            for (i, part) in arr(&d["tool_calls"]).iter().enumerate() {
                let index = part["index"].as_u64().map(|n| n as usize).unwrap_or(i);
                let call = self.calls.entry(index).or_insert_with(
                    || json!({"id":"","type":"function","function":{"name":"","arguments":""}}),
                );
                if !s(&part["id"]).is_empty() {
                    call["id"] = part["id"].clone()
                }
                let f = &part["function"];
                if !s(&f["name"]).is_empty() {
                    call["function"]["name"] = f["name"].clone()
                }
                if let V::String(a) = &mut call["function"]["arguments"] {
                    a.push_str(s(&f["arguments"]))
                }
            }
        }
        Ok(())
    }
}
async fn stream(
    mut res: reqwest::Response,
    ui: &mut Ui,
    r: &mut Reply,
    visible: bool,
) -> Result<()> {
    let mut buf = Vec::new();
    while let Some(chunk) = res.chunk().await? {
        for part in chunk.split_inclusive(|b| *b == b'\n') {
            buf.extend_from_slice(part);
            if buf.len() > 16_000_000 {
                bail!("Event too large")
            }
            if !buf.ends_with(b"\n") {
                continue;
            }
            if let Some(data) = buf.strip_prefix(b"data:") {
                if data.trim_ascii() == b"[DONE]" {
                    return Ok(());
                }
                r.merge(&serde_json::from_slice(data)?, ui, visible)?;
            }
            buf.clear()
        }
    }
    if let Some(last) = buf.strip_prefix(b"data:") {
        if last.trim_ascii() == b"[DONE]" {
            return Ok(());
        }
        r.merge(&serde_json::from_slice(last)?, ui, visible)?;
    }
    if r.finish.is_empty() {
        bail!("The stream ended early.")
    }
    Ok(())
}
pub fn overflow(t: &str) -> bool {
    let t = t.to_lowercase();
    t.starts_with("http 413:")
        || oversize(&t)
        || (!t.contains("rate limit")
            && [
                "context length",
                "context_length",
                "context-length",
                "maximum context",
                "too many tokens",
                "request too large",
                "context window",
                "context limit",
                "reduce the length",
            ]
            .iter()
            .any(|k| t.contains(k)))
}
fn field(t: &str, k: &str) -> Option<usize> {
    Regex::new(&format!(r"(?i)\b{k}[: ]+([\d,]+)"))
        .ok()?
        .captures(t)?[1]
        .replace(',', "")
        .parse()
        .ok()
}
fn quota(t: &str) -> bool {
    Regex::new(r"(?i)\b(per day|TPD|RPD|requests per (minute|hour|day)|RPM)\b")
        .unwrap()
        .is_match(t)
}
fn oversize(t: &str) -> bool {
    !quota(t) && matches!((field(t,"limit"),field(t,"requested")),(Some(l),Some(n)) if l>0&&n>l)
}
fn delay(t: &str, h: &reqwest::header::HeaderMap) -> Option<f64> {
    let header = |n: &str| h.get(n).and_then(|v| v.to_str().ok());
    let base = header("retry-after")
        .and_then(|v| v.parse::<f64>().ok())
        .filter(|n| n.is_finite())
        .map(|v| v.max(0.));
    let hint = Regex::new(r"(?i)try again in\s+((?:[0-9.]+(?:ms|[hms]))+)")
        .unwrap()
        .captures(t)
        .map(|c| c[1].to_string());
    let Some(raw) = hint
        .as_deref()
        .or_else(|| header("x-ratelimit-reset-tokens"))
        .or_else(|| header("x-ratelimit-reset-requests"))
    else {
        return base;
    };
    let mut secs = 0.;
    for m in Regex::new(r"([0-9.]+)(ms|[hms])")
        .unwrap()
        .captures_iter(raw)
    {
        secs += m[1].parse::<f64>().unwrap_or(0.)
            * match &m[2] {
                "ms" => 0.001,
                "m" => 60.,
                "h" => 3600.,
                _ => 1.,
            }
    }
    let w = base.unwrap_or(0.).max(secs);
    Some(
        if w <= 60. && (secs > base.unwrap_or(0.) || secs.fract() != 0.) {
            ((w + 0.3) * 100.).round().min(6000.) / 100.
        } else {
            w
        },
    )
}
pub struct Client {
    http: reqwest::Client,
    limits: HashMap<String, usize>,
}
impl Client {
    pub fn new() -> Result<Self> {
        Ok(Self {
            http: reqwest::Client::builder()
                .http1_title_case_headers()
                .user_agent("faraday-harness/0.4")
                .redirect(reqwest::redirect::Policy::none())
                .read_timeout(Duration::from_secs(120))
                .connect_timeout(Duration::from_secs(120))
                .build()?,
            limits: HashMap::new(),
        })
    }
    pub fn limit(&self, c: &Config) -> Option<usize> {
        self.limits.get(&c.model).copied()
    }
    pub fn budget(&self, c: &Config) -> usize {
        self.limit(c).map_or(c.context, |n| {
            c.context.min((n.saturating_mul(7) / 10).max(1000))
        })
    }
    pub async fn request(
        &mut self,
        c: &Config,
        ui: &mut Ui,
        msg: &[V],
        tools: &[V],
        visible: bool,
    ) -> Result<Reply> {
        let listing = msg.is_empty();
        let url = format!(
            "{}{}",
            c.base.trim_end_matches('/'),
            if listing {
                "/models"
            } else {
                "/chat/completions"
            }
        );
        let mut body = json!({"model":c.model,"messages":msg,"stream":true});
        if c.provider == "ollama" {
            body["stream_options"] = json!({"include_usage":true})
        }
        if !tools.is_empty() {
            body["tools"] = json!(tools)
        }
        if visible && !c.effort.is_empty() {
            body["reasoning_effort"] = json!(c.effort)
        }
        let quota_kind = Regex::new(
            r"(?i)\b(?:tokens|requests) per (?:minute|day|hour)\b|\b(?:TPM|RPM|TPD|RPD)\b",
        )
        .unwrap();
        let daily = Regex::new("(?i)per day|TPD|RPD").unwrap();
        for attempt in 0..=4 {
            let mut reply = Reply::default();
            let mut wait = None;
            let request = if listing {
                self.http.get(&url)
            } else {
                self.http.post(&url).json(&body)
            };
            let problem = match request.bearer_auth(&c.key).send().await {
                Err(e) => format!("Network error: {e}"),
                Ok(res) => {
                    let h = res.headers().clone();
                    let code = res.status().as_u16();
                    if !listing
                        && let Some(n) = h
                            .get("x-ratelimit-limit-tokens")
                            .and_then(|v| v.to_str().ok())
                            .and_then(|t| t.replace(',', "").parse().ok())
                            .filter(|n| *n > 0)
                    {
                        self.limits.insert(c.model.clone(), n);
                    }
                    if res.status().is_success() {
                        if listing {
                            let data = res.json::<V>().await?;
                            let mut models = arr(&data["data"])
                                .iter()
                                .filter_map(|v| v["id"].as_str())
                                .collect::<Vec<_>>();
                            models.sort();
                            reply.text = models.join("\n");
                            return Ok(reply);
                        }
                        match stream(res, ui, &mut reply, visible).await {
                            Ok(()) => return Ok(reply),
                            Err(e) if !reply.text.is_empty() => bail!("The reply was cut off. {e}"),
                            Err(e) => e.to_string(),
                        }
                    } else {
                        let t = res.text().await?;
                        wait = delay(&t, &h);
                        if !quota(&t)
                            && (code == 413
                                || t.to_lowercase().contains("tokens per minute")
                                || t.contains("TPM"))
                            && let Some(l) = field(&t, "Limit").filter(|n| *n > 0)
                        {
                            self.limits.insert(c.model.clone(), l);
                        }
                        if code == 429 {
                            let mut message = format!("HTTP 429: {} rate limit", c.label());
                            if let Some(q) = quota_kind.find(&t) {
                                message += &format!(" ({})", q.as_str())
                            }
                            for k in ["limit", "used", "requested"] {
                                if let Some(n) = field(&t, k) {
                                    message += &format!(", {k} {n}")
                                }
                            }
                            if oversize(&t) || (wait.is_none() && daily.is_match(&t)) {
                                bail!("{message}")
                            }
                            message
                        } else {
                            let m = format!("HTTP {code}: {}", head(&t, 500));
                            if code < 500 && !t.contains("tool_use_failed") {
                                bail!("{m}")
                            }
                            m
                        }
                    }
                }
            };
            let w = wait.unwrap_or((1 << attempt) as f64);
            if w > 60. && problem.starts_with("HTTP 429") {
                bail!("{problem}. Retry after {w}s.")
            }
            if attempt == 4 || w > 60. {
                bail!("{problem}")
            }
            ui.event(
                "note",
                &format!("retrying in {w}s: {}", head(&problem, 140)),
            )?;
            tokio::time::sleep(Duration::from_secs_f64(w)).await
        }
        unreachable!()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn interleaved_calls_and_usage() {
        let mut r = Reply::default();
        let mut ui = Ui::default();
        for part in [
            json!({"index":1,"id":"b","function":{"name":"read_file","arguments":"{"}}),
            json!({"index":0,"id":"a","function":{"name":"list_files","arguments":"{}"}}),
            json!({"index":1,"function":{"arguments":"}"}}),
        ] {
            r.merge(
                &json!({"choices":[{"delta":{"tool_calls":[part]}}]}),
                &mut ui,
                false,
            )
            .unwrap();
        }
        r.merge(
            &json!({"choices":[],"usage":{"prompt_tokens":9,"completion_tokens":7}}),
            &mut ui,
            false,
        )
        .unwrap();
        assert_eq!(r.calls[&0]["id"], "a");
        assert_eq!(r.calls[&1]["function"]["arguments"], "{}");
        assert_eq!((r.input, r.output), (9, 7));
    }
    #[test]
    fn fractional_resets() {
        let mut h = reqwest::header::HeaderMap::new();
        h.insert("retry-after", "1".parse().unwrap());
        assert_eq!(delay("Try again in 1.27s", &h), Some(1.57));
        assert_eq!(delay("Try again in 1m2s", &h), Some(62.));
    }
    #[test]
    fn overflow_excludes_request_quotas() {
        assert!(overflow("HTTP 413: request too large"));
        assert!(overflow(
            "HTTP 429: rate limit (TPM), limit 8,000, requested 9,000"
        ));
        assert!(!overflow(
            "HTTP 429: rate limit (RPD), limit 20, requested 25"
        ));
    }
}
