use super::*;
use anyhow::ensure;
use glob::Pattern;
use std::collections::BTreeSet;
const SKIP: [&str; 7] = [
    "node_modules",
    "__pycache__",
    "venv",
    ".venv",
    "dist",
    "build",
    "target",
];
fn matches(t: &str, pat: &str) -> bool {
    Pattern::new(pat).is_ok_and(|p| p.matches(t))
}
fn glob(path: &Path, pat: &str) -> bool {
    let t = path.to_string_lossy();
    pat.is_empty()
        || matches(
            if pat.contains('/') {
                &t
            } else {
                t.rsplit('/').next().unwrap_or_default()
            },
            pat,
        )
        || pat.strip_prefix("**/").is_some_and(|p| matches(&t, p))
}
struct Walk<'a> {
    root: &'a Path,
    start: &'a Path,
    limit: &'a Path,
    patterns: Vec<String>,
}
impl<'a> Walk<'a> {
    fn new(root: &'a Path, start: &'a Path) -> Self {
        let limit = if start.starts_with(root) { root } else { start };
        let ignore = limit.join(".gitignore");
        let patterns =
            if ignore.is_file() && ignore.canonicalize().is_ok_and(|p| p.starts_with(limit)) {
                fs::read_to_string(ignore)
                    .unwrap_or_default()
                    .lines()
                    .map(str::trim)
                    .filter(|l| !l.is_empty() && !l.starts_with('#'))
                    .map(String::from)
                    .collect()
            } else {
                vec![]
            };
        Self {
            root,
            start,
            limit,
            patterns,
        }
    }
    fn ignored(&self, path: &Path, is_dir: bool) -> bool {
        let t = path
            .strip_prefix(self.start)
            .unwrap_or(path)
            .to_string_lossy();
        let mut skip = false;
        for rule in &self.patterns {
            let pat = rule.trim_start_matches('!');
            if pat.ends_with('/') && !is_dir {
                continue;
            }
            let rel = if pat.trim_end_matches('/').contains('/') {
                &t
            } else {
                t.rsplit('/').next().unwrap_or_default()
            };
            if matches(rel, pat.trim_matches('/')) {
                skip = !rule.starts_with('!')
            }
        }
        skip
    }
    fn visit(&self, path: &Path, cb: &mut impl FnMut(&Path) -> bool) -> bool {
        if path.is_file() {
            return cb(path);
        }
        let mut entries = fs::read_dir(path)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .collect::<Vec<_>>();
        entries.sort();
        let mut dirs = vec![];
        for p in entries {
            let name = p.file_name().unwrap().to_string_lossy();
            if !p.canonicalize().is_ok_and(|f| f.starts_with(self.limit)) {
                continue;
            }
            if p.is_dir() {
                if !p.is_symlink()
                    && !name.starts_with('.')
                    && !SKIP.contains(&name.as_ref())
                    && !self.ignored(&p, true)
                {
                    dirs.push(p)
                }
            } else if p.is_file() && !self.ignored(&p, false) && !cb(&p) {
                return false;
            }
        }
        dirs.iter().all(|p| self.visit(p, cb))
    }
    fn display(&self, p: &Path) -> String {
        p.strip_prefix(self.root)
            .unwrap_or(p)
            .to_string_lossy()
            .into_owned()
    }
}
pub fn find(root: &Path, p: &Path, a: &V) -> Result<String> {
    ensure!(p.exists(), "FileNotFoundError: {}", p.display());
    let walk = Walk::new(root, p);
    let mut out = vec![];
    walk.visit(p, &mut |file| {
        if file == p || glob(file.strip_prefix(p).unwrap(), s(&a["pattern"])) {
            out.push(walk.display(file))
        }
        out.len() < 200
    });
    if out.len() == 200 {
        out.push("[stopped at 200 files]".into())
    }
    Ok(if out.is_empty() {
        "No matching files".into()
    } else {
        out.join("\n")
    })
}
pub async fn search(root: &Path, p: &Path, a: &V, ui: &mut Ui) -> Result<String> {
    ensure!(p.exists(), "FileNotFoundError: {}", p.display());
    let walk = Walk::new(root, p);
    let pattern = s(&a["pattern"]);
    let filter = s(&a["glob"]);
    let context = a["context_lines"].as_i64().unwrap_or(0).clamp(0, 5) as usize;
    if p.is_dir() {
        let mut cmd = tokio::process::Command::new("rg");
        cmd.current_dir(p).kill_on_drop(true).args([
            "--no-follow",
            "--line-number",
            "--no-heading",
            "--with-filename",
            "--color=never",
            "--no-require-git",
            "--max-columns=200",
            "--max-columns-preview",
        ]);
        for name in SKIP {
            cmd.arg("-g").arg(format!("!{name}/"));
        }
        if a["ignore_case"] == true {
            cmd.arg("-i");
        }
        if !filter.is_empty() {
            cmd.args(["-g", filter]);
        }
        if context > 0 {
            cmd.arg("-C").arg(context.to_string());
        }
        cmd.args(["--", pattern]).arg(p);
        if let Ok(Ok(output)) =
            tokio::time::timeout(std::time::Duration::from_secs(15), cmd.output()).await
        {
            if output.status.code() == Some(1) {
                return Ok("No matches".into());
            }
            if output.status.success() {
                let mut out = vec![];
                let mut hits = 0;
                let re = regex::Regex::new(r"^(.*?)([:-])(\d+)([:-])(.*)$")?;
                for line in String::from_utf8_lossy(&output.stdout).lines() {
                    if line == "--" && !out.is_empty() {
                        out.push("--".to_owned());
                        continue;
                    }
                    let Some(m) = re.captures(line) else { continue };
                    if m[2] != m[4] {
                        continue;
                    }
                    let Ok(file) = p.join(&m[1]).canonicalize() else {
                        continue;
                    };
                    if !file.starts_with(walk.limit) || walk.ignored(&file, false) {
                        continue;
                    }
                    out.push(format!(
                        "{}:{}{} {}",
                        walk.display(&file),
                        &m[3],
                        &m[2],
                        head(m[5].trim(), 200)
                    ));
                    if &m[2] == ":" {
                        hits += 1;
                        if hits == 200 {
                            out.push("[stopped at 200 matches]".into());
                            break;
                        }
                    }
                }
                while out.last().is_some_and(|t| t == "--") {
                    out.pop();
                }
                return Ok(if out.is_empty() {
                    "No matches".into()
                } else {
                    out.join("\n")
                });
            }
        }
    }
    let Ok(re) = regex::RegexBuilder::new(pattern)
        .case_insensitive(a["ignore_case"] == true)
        .build()
    else {
        return Ok(s(&ui.rpc(json!(["search_files", a]))?).into());
    };
    let mut out = vec![];
    let mut hits = 0;
    walk.visit(p, &mut |file| {
        if file != p && !glob(file.strip_prefix(p).unwrap(), filter) {
            return true;
        }
        let Ok(t) = fs::read_to_string(file) else {
            return true;
        };
        let lines = t.lines().collect::<Vec<_>>();
        let mut emitted = BTreeSet::new();
        for (i, line) in lines.iter().enumerate() {
            if !re.is_match(line) {
                continue;
            }
            let start = i.saturating_sub(context);
            if context > 0 && emitted.last().is_some_and(|&last| start > last + 1) {
                out.push("--".to_owned())
            }
            for (j, l) in lines.iter().enumerate().take(i + context + 1).skip(start) {
                if emitted.insert(j) {
                    out.push(format!(
                        "{}:{}{} {}",
                        walk.display(file),
                        j + 1,
                        if re.is_match(l) { ":" } else { "-" },
                        head(l.trim(), 200)
                    ))
                }
            }
            hits += 1;
            if hits == 200 {
                out.push("[stopped at 200 matches]".into());
                return false;
            }
        }
        true
    });
    Ok(if out.is_empty() {
        "No matches".into()
    } else {
        out.join("\n")
    })
}
