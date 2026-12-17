use super::*;
use anyhow::ensure;
use config::first;
use std::{collections::HashSet, time::Duration};
fn client(agent: &str) -> Result<reqwest::Client> {
    Ok(reqwest::Client::builder()
        .user_agent(agent)
        .timeout(Duration::from_secs(15))
        .redirect(reqwest::redirect::Policy::none())
        .build()?)
}
fn tidy(t: &str) -> String {
    t.split_whitespace().collect::<Vec<_>>().join(" ")
}
fn text(v: &V) -> String {
    if v.is_null() {
        String::new()
    } else {
        v.as_str()
            .map(String::from)
            .unwrap_or_else(|| v.to_string())
    }
}
pub async fn weather(a: &V) -> Result<String> {
    let location = s(&a["location"]).trim();
    ensure!(!location.is_empty(), "Location must not be empty.");
    let units = s(&a["units"]).trim().to_lowercase();
    let (temp, wind, tu, wu) = match units.as_str() {
        "c" | "metric" | "celsius" => ("celsius", "kmh", "°C", "km/h"),
        "f" | "imperial" | "fahrenheit" => ("fahrenheit", "mph", "°F", "mph"),
        _ => bail!("Units must be 'celsius' (metric) or 'fahrenheit' (imperial), got '{units}'"),
    };
    let days = a["days"].as_i64().unwrap_or(1).clamp(1, 7) as usize;
    let http = client("weather-tool/1.0")?;
    let coords = location
        .split_once(',')
        .and_then(|(x, y)| Some((x.trim().parse::<f64>().ok()?, y.trim().parse::<f64>().ok()?)));
    let (label, lat, lon) = if let Some((x, y)) = coords {
        ensure!(
            x.abs() <= 90. && y.abs() <= 180.,
            "Coordinates out of range: {x:?}, {y:?}"
        );
        (format!("{x:.4}, {y:.4}"), x, y)
    } else {
        let v = http
            .get(first(
                &["WEATHER_GEOCODE_URL"],
                "https://geocoding-api.open-meteo.com/v1/search",
            ))
            .query(&[
                ("name", location),
                ("count", "1"),
                ("language", "en"),
                ("format", "json"),
            ])
            .send()
            .await?
            .error_for_status()?
            .json::<V>()
            .await?;
        let top = &v["results"][0];
        let (Some(x), Some(y)) = (top["latitude"].as_f64(), top["longitude"].as_f64()) else {
            bail!("Location not found: '{location}'")
        };
        let name = top["name"].as_str().unwrap_or(location);
        let mut label = name.to_owned();
        for k in ["admin1", "country"] {
            let part = s(&top[k]);
            if !part.is_empty() && part != name {
                label += ", ";
                label += part
            }
        }
        (label, x, y)
    };
    let endpoint = first(
        &["WEATHER_FORECAST_URL"],
        "https://api.open-meteo.com/v1/forecast",
    );
    let current = "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m";
    let daily = "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max";
    let data = http
        .get(endpoint)
        .query(&[
            ("latitude", lat.to_string()),
            ("longitude", lon.to_string()),
            ("current", current.into()),
            ("daily", daily.into()),
            ("temperature_unit", temp.into()),
            ("wind_speed_unit", wind.into()),
            ("timezone", "auto".into()),
            ("forecast_days", days.to_string()),
        ])
        .send()
        .await?
        .error_for_status()?
        .json::<V>()
        .await?;
    let c = &data["current"];
    let u = &data["current_units"];
    let d = &data["daily"];
    let Some(t) = c["temperature_2m"].as_f64() else {
        bail!("Weather service response did not include current conditions.")
    };
    let tu = u["temperature_2m"].as_str().unwrap_or(tu);
    let codes: V = serde_json::from_str(include_str!("wmo.json"))?;
    let condition = |v: &V| {
        if v.is_null() {
            "Unknown".into()
        } else {
            codes[text(v)]
                .as_str()
                .map(String::from)
                .unwrap_or_else(|| format!("Unknown (WMO {v})"))
        }
    };
    let mut lines = vec![
        format!(
            "Weather for {label} ({}):",
            data["timezone"].as_str().unwrap_or("UTC")
        ),
        format!("  Condition:   {}", condition(&c["weather_code"])),
        format!(
            "  Temperature: {t:.1}{tu} (feels like {:.1}{tu})",
            c["apparent_temperature"].as_f64().unwrap_or(t)
        ),
    ];
    if !c["relative_humidity_2m"].is_null() {
        lines.push(format!("  Humidity:    {}%", c["relative_humidity_2m"]))
    }
    if let Some(n) = c["wind_speed_10m"].as_f64() {
        lines.push(format!(
            "  Wind:        {n:.1} {}",
            u["wind_speed_10m"].as_str().unwrap_or(wu)
        ))
    }
    if let Some(n) = c["precipitation"].as_f64() {
        lines.push(format!(
            "  Precip:      {n:.1} {}",
            u["precipitation"].as_str().unwrap_or("mm")
        ))
    }
    if !s(&c["time"]).is_empty() {
        lines.push(format!("  Observed:    {}", s(&c["time"])))
    }
    for (i, date) in arr(&d["time"]).iter().take(days).enumerate() {
        if i == 0 {
            lines.push("Forecast:".into())
        }
        let range = match (
            d["temperature_2m_min"][i].as_f64(),
            d["temperature_2m_max"][i].as_f64(),
        ) {
            (Some(l), Some(h)) => format!("{l:.1}..{h:.1}{tu}"),
            _ => "n/a".into(),
        };
        let rain = &d["precipitation_probability_max"][i];
        lines.push(format!(
            "  {}: {}, {range}{}",
            s(date),
            condition(&d["weather_code"][i]),
            if rain.is_null() {
                String::new()
            } else {
                format!(", precip {rain}%")
            }
        ))
    }
    Ok(lines.join("\n"))
}
pub async fn search(ui: &mut Ui, a: V) -> Result<String> {
    let q = s(&a["query"]).trim();
    ensure!(!q.is_empty(), "Search query must not be empty.");
    let url = s(&a["url"]);
    let key = get("EXA_API_KEY");
    let provider = a["provider"]
        .as_str()
        .map(String::from)
        .unwrap_or_else(|| {
            if url.is_empty() {
                first(
                    &["FARADAY_SEARCH_PROVIDER"],
                    if key.is_empty() { "ddgs" } else { "exa" },
                )
            } else {
                "searxng".into()
            }
        })
        .to_lowercase();
    let searx = provider == "searxng";
    ensure!(
        searx || provider == "ddgs" || provider == "exa",
        "FARADAY_SEARCH_PROVIDER must be exa, ddgs or searxng."
    );
    ensure!(
        searx
            || ["language", "engines", "url"]
                .iter()
                .all(|k| s(&a[*k]).is_empty()),
        "--language, --engines and --url require --provider searxng."
    );
    let limit = a["limit"].as_i64().unwrap_or(8).clamp(1, 20) as usize;
    let cat = s(&a["categories"]).trim();
    let range = s(&a["time_range"]).trim().to_lowercase();
    if provider == "ddgs" {
        return Ok(s(&ui.rpc(
            json!(["ddgs",{"query":q,"limit":limit,"categories":cat,"time_range":range}]),
        )?)
        .into());
    }
    let days = match range.as_str() {
        "" => 0,
        "day" => 1,
        "month" => 31,
        "year" => 365,
        _ => bail!("time_range must be day, month or year."),
    };
    let http = client("faraday-search/1.0")?;
    let data = if searx {
        let mut endpoint = if url.is_empty() {
            first(
                &["SEARXNG_URL", "FARADAY_SEARXNG_URL"],
                "http://localhost:8080",
            )
        } else {
            url.into()
        }
        .trim_end_matches('/')
        .to_owned();
        if !endpoint.ends_with("/search") {
            endpoint += "/search"
        }
        let mut params = vec![("q", q), ("format", "json")];
        for k in ["categories", "time_range", "language", "engines"] {
            let v = s(&a[k]).trim();
            if !v.is_empty() {
                params.push((k, v))
            }
        }
        let res = http.get(&endpoint).query(&params).send().await?;
        if res.status() == 403 {
            bail!(
                "SearXNG returned HTTP 403 at {endpoint}. Make sure 'json' is enabled under search.formats in your SearXNG settings.yml."
            )
        }
        res.error_for_status()?.json::<V>().await?
    } else {
        ensure!(
            matches!(cat.to_lowercase().as_str(), "" | "general" | "news"),
            "Exa search supports general or news."
        );
        ensure!(
            !key.is_empty(),
            "EXA_API_KEY is not set. Create a key at https://dashboard.exa.ai."
        );
        let mut body = json!({"query":q,"type":"lite","numResults":limit,"contents":{"highlights":{"maxCharacters":300}}});
        if cat.eq_ignore_ascii_case("news") {
            body["category"] = json!("news")
        }
        if days > 0 {
            body["startPublishedDate"] = json!(
                (chrono::Utc::now() - chrono::Duration::days(days))
                    .format("%Y-%m-%dT%H:%M:%SZ")
                    .to_string()
            )
        }
        let res = http
            .post("https://api.exa.ai/search")
            .header("x-api-key", key)
            .json(&body)
            .send()
            .await?;
        match res.status().as_u16() {
            401 => bail!("EXA_API_KEY was rejected by Exa. Check the key."),
            402 => bail!(
                "Exa is out of credits. Set FARADAY_SEARCH_PROVIDER=ddgs to search without it."
            ),
            429 | 503 => bail!("Exa is busy or rate limited. Try again shortly."),
            _ => (),
        }
        res.error_for_status()?.json::<V>().await?
    };
    let mut seen = HashSet::new();
    let mut items = vec![];
    let mut lines = vec![];
    for v in arr(&data["answers"]) {
        let answer = tidy(
            v.as_str()
                .or_else(|| v["answer"].as_str())
                .unwrap_or(s(&v["content"])),
        );
        if !answer.is_empty() {
            if lines.is_empty() {
                lines.push("Answers:".into())
            }
            lines.push(format!("  - {answer}"))
        }
    }
    for v in arr(&data["results"]) {
        let url = s(&v["url"]).trim();
        if url.is_empty()
            || (!searx && !url.starts_with("https://") && !url.starts_with("http://"))
            || !seen.insert(url)
        {
            continue;
        }
        let title = tidy(s(&v["title"]));
        let mut date = tidy(s(&v["publishedDate"]));
        if !searx {
            date = head(&date, 10)
        }
        let engines = if v["engines"].is_array() {
            arr(&v["engines"])
                .iter()
                .map(s)
                .collect::<Vec<_>>()
                .join(", ")
        } else {
            s(&v["engine"]).into()
        };
        let meta = [date, engines]
            .into_iter()
            .filter(|v| !v.is_empty())
            .collect::<Vec<_>>()
            .join(" | ");
        let body = if searx {
            tidy(s(&v["content"]))
        } else {
            arr(&v["highlights"])
                .iter()
                .map(|h| tidy(s(h)))
                .collect::<Vec<_>>()
                .join(" ... ")
        };
        items.push(format!(
            "{}. {}{}\n   URL: {url}{}",
            seen.len(),
            if title.is_empty() { url } else { &title },
            if meta.is_empty() {
                String::new()
            } else {
                format!(" [{meta}]")
            },
            if body.is_empty() {
                String::new()
            } else {
                format!("\n   {body}")
            }
        ));
        if items.len() == limit {
            break;
        }
    }
    let query = if q.contains('\'') && !q.contains('"') {
        format!("\"{q}\"")
    } else {
        format!("'{}'", q.replace('\'', "\\'"))
    };
    if items.is_empty() {
        lines.push(format!("No results found for {query}."));
        let suggestions = arr(&data["suggestions"])
            .iter()
            .take(5)
            .map(s)
            .collect::<Vec<_>>();
        if !suggestions.is_empty() {
            lines.push(format!("Suggestions: {}", suggestions.join(", ")))
        }
    } else {
        lines.push(format!(
            "Search results for {query} ({} shown):",
            items.len()
        ));
        lines.extend(items)
    }
    Ok(lines.join("\n"))
}
pub async fn cli(weather_mode: bool) -> Result<String> {
    use clap::{Arg, Command};
    let mut cmd = Command::new(if weather_mode {
        "weather"
    } else {
        "faraday-search"
    })
    .override_help(if weather_mode {
        include_str!("weather-help.txt")
    } else {
        include_str!("search-help.txt")
    })
    .arg(Arg::new("input").required(true).num_args(1..));
    if weather_mode {
        cmd = cmd
            .arg(
                Arg::new("units")
                    .long("units")
                    .short('u')
                    .default_value("celsius")
                    .value_parser(["celsius", "fahrenheit", "metric", "imperial"]),
            )
            .arg(
                Arg::new("days")
                    .short('d')
                    .long("days")
                    .default_value("1")
                    .value_parser(clap::value_parser!(i64)),
            )
    } else {
        for (k, ch) in [
            ("categories", 'c'),
            ("time-range", 't'),
            ("language", 'l'),
            ("engines", 'e'),
        ] {
            cmd = cmd.arg(Arg::new(k).long(k).short(ch))
        }
        cmd = cmd
            .arg(
                Arg::new("provider")
                    .long("provider")
                    .value_parser(["ddgs", "exa", "searxng"]),
            )
            .arg(Arg::new("url").long("url"))
            .arg(
                Arg::new("limit")
                    .long("limit")
                    .short('n')
                    .default_value("8")
                    .value_parser(clap::value_parser!(i64)),
            )
    }
    let m = cmd.get_matches();
    let input = m
        .get_many::<String>("input")
        .unwrap()
        .cloned()
        .collect::<Vec<_>>()
        .join(" ");
    if weather_mode {
        weather(&json!({"location":input,"units":m.get_one::<String>("units"),"days":m.get_one::<i64>("days")})).await
    } else {
        let mut a = json!({"query":input,"limit":m.get_one::<i64>("limit")});
        for k in [
            "provider",
            "url",
            "categories",
            "time-range",
            "language",
            "engines",
        ] {
            a[k.replace('-', "_")] = json!(m.get_one::<String>(k))
        }
        search(&mut Ui::default(), a).await
    }
}
