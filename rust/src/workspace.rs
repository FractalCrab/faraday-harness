use super::*;
async fn git(args: &[&str]) -> Option<String> {
    let output = tokio::time::timeout(
        std::time::Duration::from_secs(2),
        tokio::process::Command::new("git")
            .args(args)
            .kill_on_drop(true)
            .output(),
    )
    .await
    .ok()?
    .ok()?;
    output
        .status
        .success()
        .then(|| String::from_utf8_lossy(&output.stdout).into_owned())
}
pub async fn diff() -> String {
    let Some(status) = git(&["status", "--short"]).await else {
        return "Not a git repository.".into();
    };
    let mut parts = vec![];
    for (name, t) in [
        ("Status", status),
        (
            "Staged diff",
            git(&["diff", "--cached"]).await.unwrap_or_default(),
        ),
        ("Unstaged diff", git(&["diff"]).await.unwrap_or_default()),
    ] {
        if !t.trim().is_empty() {
            parts.push(format!("{name}:\n{}", t.trim()))
        }
    }
    if parts.is_empty() {
        "Working tree is clean (no uncommitted changes).".into()
    } else {
        parts.join("\n\n")
    }
}
pub async fn system(c: &Config) -> String {
    let mut info = String::new();
    if let Some(status) = git(&["status", "--porcelain=v1", "-b"]).await
        && let Some(branch) = status.lines().next()
    {
        let dirty = status.lines().count() - 1;
        info += &format!(
            "Git: {} ({})\n",
            branch.trim_start_matches("## "),
            if dirty == 0 {
                "clean".into()
            } else {
                format!("{dirty} modified/untracked")
            }
        )
    }
    let mut names = fs::read_dir(&c.root)
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| {
            format!(
                "{}{}",
                e.file_name().to_string_lossy(),
                if e.path().is_dir() { "/" } else { "" }
            )
        })
        .filter(|t| !t.starts_with('.'))
        .collect::<Vec<_>>();
    names.sort();
    if !names.is_empty() {
        info += &format!(
            "Top-level entries: {}{}\n",
            names[..names.len().min(30)].join(", "),
            if names.len() > 30 {
                format!(", … (+{} more)", names.len() - 30)
            } else {
                String::new()
            }
        )
    }
    let platform = if cfg!(target_os = "macos") {
        "Darwin"
    } else {
        "Linux"
    };
    let arch = if cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        "arm64"
    } else {
        std::env::consts::ARCH
    };
    let mut prompt = include_str!("system.txt")
        .trim_end()
        .replace("{platform}", &format!("{platform} {arch}"))
        .replace("{today}", &Local::now().format("%A %Y-%m-%d").to_string())
        .replace("{provider}", c.label())
        .replace("{model}", &c.model)
        .replace("{root}", &c.root.display().to_string())
        .replace("{workspace_info}", &info);
    if c.plan {
        prompt += "\nPLAN MODE (READ-ONLY): File-modifying and shell tools are currently disabled. Focus on exploring the codebase and proposing a clear plan."
    }
    let mut sections = vec![];
    let mut left = 12000;
    for file in ["AGENTS.md", "CLAUDE.md", ".faraday-harness.md"] {
        let path = c.root.join(file);
        if left == 0
            || !path.is_file()
            || !path.canonicalize().is_ok_and(|p| p.starts_with(&c.root))
        {
            continue;
        }
        if let Ok(bytes) = fs::read(path) {
            let t = String::from_utf8_lossy(&bytes);
            let t = t.trim();
            if !t.is_empty() {
                let mut body = head(t, left);
                if count(t) > left {
                    body += "\n[truncated]"
                }
                left = left.saturating_sub(count(&body));
                sections.push(format!("### {file}\n{body}"))
            }
        }
    }
    if !sections.is_empty() {
        prompt += "\n\nProject instructions:\n";
        prompt += &sections.join("\n\n")
    }
    prompt
}
