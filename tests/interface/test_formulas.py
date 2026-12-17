"""LaTeX in answers is shown as readable text."""

from io import StringIO

import pytest
from rich.console import Console

from faraday_harness.interface.formulas import to_text
from faraday_harness.interface.terminal import TerminalUI, render


def shown(markdown, width=100):
    console = Console(file=StringIO(), width=width)
    console.print(render(markdown))
    return "\n".join(line.rstrip() for line in console.file.getvalue().splitlines()).strip("\n")


@pytest.mark.parametrize(
    ("latex", "text"),
    [
        (
            r"p_k = \frac{1}{6}\sum_{j=1}^{6} p_{k-j}, \qquad p_0 = 1,\ p_{k<0}=0",
            "pₖ = 1/6 ∑ⱼ₌₁⁶ pₖ₋ⱼ,   p₀ = 1, p_(k<0) = 0",
        ),
        (r"x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a}", "x = (-b ± √(b² - 4ac))/(2a)"),
        (r"\frac12mv^2", "1/2 mv²"),
        (r"\frac{a}{\frac{b}{c}}", "a/(b/c)"),
        (r"P(A \mid B) = \frac{P(B \mid A)P(A)}{P(B)}", "P(A | B) = (P(B | A)P(A))/P(B)"),
        (r"\frac{dy}{dx} = \frac{\text{wins}}{\text{total}}", "dy/dx = wins/total"),
        (r"e^{-x^2/2} \cdot 2^{n+1}", "e^(-x²/2) · 2ⁿ⁺¹"),
        (r"O(n \log n), \log_2(n), \sin^2\theta", "O(n log n), log₂(n), sin² θ"),
        (r"\lim_{x \to 0} \frac{\sin x}{x} = 1", "lim_(x→0) (sin x)/x = 1"),
        (r"\int_0^\infty e^{-x}\,dx", "∫₀^∞ e⁻ˣ dx"),
        (r"\left(\frac{1}{2}\right)^3 = \frac{1}{8}", "(1/2)³ = 1/8"),
        (r"\binom{n}{k}, \sqrt[3]{x}, \hat{y}, x \in \mathbb{R}", "C(n, k), ³√x, y\u0302, x ∈ ℝ"),
        (r"f(x) = \begin{cases} 1 & x > 0 \\ 0 & \text{if not} \end{cases}",
         "f(x) = { 1, x > 0; 0, if not }"),
        (r"\begin{pmatrix} a & b \\ c & d \end{pmatrix}", "(a, b; c, d)"),
        (r"\begin{aligned} a &= b \\ &= c \end{aligned}", "a = b\n= c"),
        (r"50\% \text{ of } A^T, f'(x), 90^\circ", "50% of Aᵀ, f′(x), 90°"),
    ],
)  # fmt: skip
def test_converts(latex, text):
    assert to_text(latex) == text


@pytest.mark.parametrize(
    "latex", [r"\frac{1}{", r"\madeup{x}", "a}b", "x^", r"\begin{cases} 1", "{" * 5000]
)
def test_shows_the_source_when_it_cannot_convert(latex):
    assert to_text(latex) == latex


def test_all_four_kinds_of_delimiter():
    for text in (r"so $x^2$ ok", r"so $$x^2$$ ok", r"so \(x^2\) ok", r"so \[x^2\] ok"):
        assert shown(text) == "so x² ok"
    for text in ("is:\n$$\nx^2\n$$\nok", "is:\n\\[\nx^2\n\\]\nok"):
        assert [line.strip() for line in shown(text).split("\n") if line] == ["is:", "x²", "ok"]
    assert "x²" in shown("- item:\n\n  $$x^2$$") and "$" not in shown("- item:\n\n  $$x^2$$")


@pytest.mark.parametrize(
    "text",
    [
        "It costs $5 and $10.",
        "From $5-$10, or $5 to 10$ each",
        "Set $HOME and $PATH, or $HOME/$USER/bin",
        "an unfinished $$x^2",
    ],
)
def test_prices_and_variables_are_left_alone(text):
    assert shown(text) == text


def test_code_is_left_alone():
    assert shown(r"Use `$x^2$` here") == "Use $x^2$ here"
    assert shown("```sh\necho $a_1 $$ \\(x\\)\n```") == r"echo $a_1 $$ \(x\)"


def test_streamed_formula_is_readable():
    ui = TerminalUI(None, Console(file=StringIO(), width=100))
    for piece in ("Sum:\n\n$$p_k = \\fr", "ac{1}{6}\n\n\\sum_{j=1}^{6} p_{k-j}", "$$\n\nDone"):
        ui.write(piece)
    ui.stop()
    out = ui.console.file.getvalue()
    assert "pₖ = 1/6 ∑ⱼ₌₁⁶ pₖ₋ⱼ" in out and "frac" not in out
