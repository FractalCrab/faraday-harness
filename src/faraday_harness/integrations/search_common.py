from dataclasses import dataclass, field

EXA_KEY_VAR = "EXA_API_KEY"
DEFAULT_TIMEOUT = 15
DEFAULT_LIMIT = 8
MAX_LIMIT = 20
VALID_TIME_RANGES = ("day", "month", "year")


@dataclass
class SearchResult:
    title: str
    url: str
    content: str = ""
    engines: list[str] = field(default_factory=list)
    published_date: str = ""
    category: str = ""


@dataclass
class SearchReport:
    query: str
    results: list[SearchResult] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    number_of_results: int | None = None


def format_results(report: SearchReport) -> str:
    """Format a SearchReport as concise, human- and LLM-readable text."""
    lines: list[str] = []
    if report.answers:
        lines.append("Answers:")
        for answer in report.answers:
            lines.append(f"  - {answer}")

    if not report.results:
        lines.append(f"No results found for {report.query!r}.")
        if report.suggestions:
            lines.append(f"Suggestions: {', '.join(report.suggestions[:5])}")
        return "\n".join(lines)

    lines.append(f"Search results for {report.query!r} ({len(report.results)} shown):")
    for idx, item in enumerate(report.results, start=1):
        meta_parts: list[str] = []
        if item.published_date:
            meta_parts.append(item.published_date)
        if item.engines:
            meta_parts.append(", ".join(item.engines))
        meta = f" [{' | '.join(meta_parts)}]" if meta_parts else ""
        lines.append(f"{idx}. {item.title}{meta}")
        lines.append(f"   URL: {item.url}")
        if item.content:
            lines.append(f"   {item.content}")
    return "\n".join(lines)
