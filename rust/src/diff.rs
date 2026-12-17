//! Unified hunks using the same longest contiguous match strategy as difflib.
use std::collections::HashMap;
fn range(start: usize, n: usize) -> String {
    match n {
        0 => format!("{start},0"),
        1 => (start + 1).to_string(),
        _ => format!("{},{n}", start + 1),
    }
}
pub fn preview(path: &str, before: &str, after: &str) -> String {
    let a = before.lines().collect::<Vec<_>>();
    let b = after.lines().collect::<Vec<_>>();
    if a == b {
        return format!("{path}: no visible change");
    }
    let mut table = HashMap::new();
    for (i, &t) in b.iter().enumerate() {
        table.entry(t).or_insert_with(Vec::new).push(i)
    }
    if b.len() >= 200 {
        table.retain(|_, v| v.len() <= b.len() / 100 + 1)
    }
    let mut stack = vec![(0, a.len(), 0, b.len())];
    let mut blocks = vec![];
    while let Some((lo, hi, left, right)) = stack.pop() {
        let (mut x, mut y, mut best) = (lo, left, 0);
        let mut prev = HashMap::new();
        for (i, t) in a.iter().enumerate().take(hi).skip(lo) {
            let mut row = HashMap::new();
            if let Some(indices) = table.get(t) {
                for &j in indices {
                    if j < left {
                        continue;
                    }
                    if j >= right {
                        break;
                    }
                    let n = 1 + prev.get(&j).copied().unwrap_or(0);
                    row.insert(j + 1, n);
                    if n > best {
                        best = n;
                        x = i + 1 - n;
                        y = j + 1 - n
                    }
                }
            }
            prev = row;
        }
        while x > lo && y > left && a[x - 1] == b[y - 1] {
            x -= 1;
            y -= 1;
            best += 1
        }
        while x + best < hi && y + best < right && a[x + best] == b[y + best] {
            best += 1
        }
        if best == 0 {
            continue;
        }
        blocks.push((x, y, best));
        if x > lo && y > left {
            stack.push((lo, x, left, y))
        }
        if x + best < hi && y + best < right {
            stack.push((x + best, hi, y + best, right))
        }
    }
    blocks.sort_unstable();
    blocks.push((a.len(), b.len(), 0));
    let mut out = vec![format!("--- {path} (now)"), format!("+++ {path} (new)")];
    let mut body = vec![];
    let (mut i, mut j, mut from, mut to) = (0, 0, 0, 0);
    for (x, y, n) in blocks {
        body.extend(a[i..x].iter().map(|t| format!("-{t}")));
        body.extend(b[j..y].iter().map(|t| format!("+{t}")));
        let last = x + n == a.len() && y + n == b.len();
        if n > 6 || last || x == 0 && y == 0 {
            if x != 0 || y != 0 {
                let k = n.min(3);
                body.extend(a[x..x + k].iter().map(|t| format!(" {t}")));
                if !body.is_empty() {
                    out.push(format!(
                        "@@ -{} +{} @@",
                        range(from, x + k - from),
                        range(to, y + k - to)
                    ));
                    out.append(&mut body);
                }
            }
            if last {
                break;
            }
            from = x + n - n.min(3);
            to = y + n - n.min(3);
            body.extend(a[from..x + n].iter().map(|t| format!(" {t}")));
        } else {
            body.extend(a[x..x + n].iter().map(|t| format!(" {t}")))
        }
        i = x + n;
        j = y + n;
    }
    out.join("\n")
}
