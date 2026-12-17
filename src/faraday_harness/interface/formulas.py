r"""LaTeX formulas as plain text, since a terminal cannot draw them: \frac{1}{6} is 1/6.

add_to() teaches the Markdown parser $...$, $$...$$, \(...\) and \[...\], so code is never
touched. Anything that cannot be converted is shown as it was written.
"""

import re

# fmt: off
SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ",
    "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "infty": "∞", "partial": "∂", "nabla": "∇", "forall": "∀", "exists": "∃", "nexists": "∄",
    "emptyset": "∅", "varnothing": "∅", "neg": "¬", "lnot": "¬", "ell": "ℓ", "hbar": "ℏ",
    "Re": "Re", "Im": "Im", "aleph": "ℵ", "angle": "∠", "degree": "°", "prime": "′", "top": "⊤",
    "bot": "⊥", "dagger": "†", "circ": "∘", "bullet": "•", "star": "⋆", "ast": "*",
    "ldots": "…", "dots": "…", "dotsc": "…", "cdots": "⋯", "dotsb": "⋯", "vdots": "⋮",
    "ddots": "⋱", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "langle": "⟨",
    "rangle": "⟩", "lvert": "|", "rvert": "|", "vert": "|", "lVert": "‖", "rVert": "‖",
    "Vert": "‖", "lbrace": "{", "rbrace": "}", "backslash": "\\", "blacksquare": "∎", "square": "□",
}
# Shown with a space on both sides.
OPERATORS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓", "le": "≤", "leq": "≤",
    "leqslant": "≤", "ge": "≥", "geq": "≥", "geqslant": "≥", "ne": "≠", "neq": "≠", "lt": "<",
    "gt": ">", "ll": "≪", "gg": "≫", "approx": "≈", "equiv": "≡", "sim": "~", "simeq": "≃",
    "cong": "≅", "propto": "∝", "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "setminus": "∖", "land": "∧",
    "wedge": "∧", "lor": "∨", "vee": "∨", "oplus": "⊕", "otimes": "⊗", "odot": "⊙", "to": "→",
    "rightarrow": "→", "longrightarrow": "→", "leftarrow": "←", "gets": "←", "mapsto": "↦",
    "leftrightarrow": "↔", "Rightarrow": "⇒", "Longrightarrow": "⇒", "implies": "⇒",
    "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "uparrow": "↑", "downarrow": "↓",
    "mid": "|", "parallel": "∥", "perp": "⊥", "models": "⊨", "vdash": "⊢", "therefore": "∴",
    "because": "∵", "bmod": "mod", "coloneqq": "≔",
}
BIG = {
    "sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "bigcup": "⋃", "bigcap": "⋂", "coprod": "∐",
}
FUNCTIONS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan", "sinh", "cosh",
    "tanh", "log", "ln", "lg", "exp", "lim", "limsup", "liminf", "max", "min", "sup", "inf",
    "arg", "det", "dim", "ker", "gcd", "lcm", "deg", "Pr",
}
SPACES = {
    " ": " ", ",": " ", ";": " ", ":": " ", ">": " ", "\n": " ", "!": "", "quad": "\u2003",
    "qquad": "\u2003", "enspace": " ", "thinspace": " ",
}
IGNORED = {
    "left", "right", "middle", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr",
    "biggl", "biggr", "Biggl", "Biggr", "limits", "nolimits", "displaystyle", "textstyle",
    "scriptstyle", "nonumber", "notag", "hline",
}
TEXT = {"text", "textrm", "textit", "textbf", "texttt", "mbox", "operatorname"}
STYLES = {
    "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "mathcal", "mathscr", "mathfrak",
    "boldsymbol", "bm", "boxed", "underbrace", "overbrace", "underline",
}
ACCENTS = {
    "hat": "\u0302", "widehat": "\u0302", "bar": "\u0304", "overline": "\u0304",
    "tilde": "\u0303", "widetilde": "\u0303", "vec": "\u20d7", "dot": "\u0307", "ddot": "\u0308",
}
# fmt: on
DOUBLE = dict(zip("CHNPQRZE1", "ℂℍℕℙℚℝℤ𝔼𝟙", strict=True))
SUPER = dict(
    zip(
        "0123456789+-=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVW′*°",
        "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ′*°",
        strict=True,
    )
) | {"∘": "°", "⊤": "ᵀ"}
SUB = dict(zip("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ", strict=True))

TOKEN = re.compile(r"\\[a-zA-Z]+\*?|\\.|\s+|.", re.DOTALL)
# Possible spaces, kept only where two names would otherwise run together.
LOOSE, TIGHT = "\ue000", "\ue001"  # LOOSE also separates "1/2 (a + b)"; TIGHT keeps "log(n)"
SCRIPTS = "".join({*SUPER.values(), *SUB.values()})
SIMPLE = re.compile(
    rf"\d[\d.,]*|[d∂Δ]?[^\W\d_][{re.escape(SCRIPTS)}]*!?|[^\W\d_]{{3,}}|[^\W\d_]*\([^()]*\)"
)


class _Unsupported(Exception):
    pass


def to_text(source: str) -> str:
    """Convert LaTeX to readable text, or return it unchanged if it is not understood."""
    try:
        parser = _Parser(source)
        text = parser.read()
        if parser.tokens:  # a stray } or \end
            return source.strip()
    except (_Unsupported, RecursionError):
        return source.strip()
    return "\n".join(line.strip() for line in text.replace("\u2003", "   ").split("\n")).strip()


def _tidy(text: str) -> str:
    text = re.sub(rf"(?<=[\w)\]}}!]){LOOSE}+(?=[\w(\[{{∑∏∫√⌊⌈])", " ", text)
    text = re.sub(rf"(?<=[\w)\]}}!]){TIGHT}+(?=[\w√])", " ", text)
    text = re.sub(f"[{LOOSE}{TIGHT}]", "", text)
    text = re.sub(r" *\u2003[ \u2003]*", "\u2003", re.sub(r" +", " ", text))
    return re.sub(r" +(?=[,;)\]])|(?<=[(\[]) +", "", text).strip(" ")


def _script(text: str, mark: str) -> str:
    """Raise or lower text, falling back to ^(...) and _(...) for what Unicode lacks."""
    if not re.search(r"[A-Za-z]{2}", text):
        text = text.replace(" ", "")
    letters = SUPER if mark == "^" else SUB
    if all(c in letters for c in text):
        return "".join(letters[c] for c in text)
    return mark + (text if len(text) == 1 else f"({text})")


def _fraction(top: str, bottom: str) -> str:
    # A product is clear above the line but not below it: 2a/3, but 3/(2a).
    if not SIMPLE.fullmatch(top) and re.search(r"[\s+\-/=,]", top):
        top = f"({top})"
    return f"{top}/{bottom if SIMPLE.fullmatch(bottom) else f'({bottom})'}"


class _Parser:
    def __init__(self, source: str):
        self.tokens = TOKEN.findall(source)[::-1]  # the next token is last

    def peek(self) -> str:
        return self.tokens[-1] if self.tokens else ""

    def skip_spaces(self) -> None:
        while self.peek().isspace():
            self.tokens.pop()

    def read(self, *ends: str) -> str:
        """Convert up to one of the end tokens, which is left in place."""
        parts = []
        while self.tokens and self.peek() not in ("}", r"\end", *ends):
            text, gap = self.atom()
            scripts = self.scripts()
            if scripts and " " in text.strip() and not text.startswith("("):
                text = f"({text.strip()})"
            parts += [gap, text, scripts, gap]
        return _tidy("".join(parts))

    def scripts(self) -> str:
        found = ""
        while True:
            spaces = len(self.tokens)
            while spaces and self.tokens[spaces - 1].isspace():
                spaces -= 1
            mark = self.tokens[spaces - 1] if spaces else ""
            if mark == "'":
                self.skip_spaces()
                self.tokens.pop()
                found += "′"
            elif mark in ("^", "_"):
                self.skip_spaces()
                self.tokens.pop()
                found += _script(self.argument(), mark)
            else:
                return found

    def argument(self) -> str:
        self.skip_spaces()
        if not self.tokens or self.peek() in ("}", r"\end", "&", r"\\"):
            raise _Unsupported
        return _tidy(self.atom()[0])

    def group(self) -> str:
        self.tokens.pop()
        text = self.read()
        if self.peek() != "}":
            raise _Unsupported
        self.tokens.pop()
        return text

    def option(self) -> str:
        """Read an optional [...] argument."""
        if self.peek() != "[":
            return ""
        self.tokens.pop()
        text = self.read("]")
        if not self.tokens or self.tokens.pop() != "]":
            raise _Unsupported
        return text

    def raw(self) -> str:
        """Read {...} word for word, as in \\text{if even}."""
        self.skip_spaces()
        if self.peek() != "{":
            raise _Unsupported
        self.tokens.pop()
        depth, text = 1, ""
        while self.tokens:
            token = self.tokens.pop()
            depth += (token == "{") - (token == "}")
            if not depth:
                return text
            text += token[1:] if token[0] == "\\" and not token[1:].isalpha() else token
        raise _Unsupported

    def atom(self) -> tuple[str, str]:
        """Convert the next item. Also return the possible space around it."""
        token = self.peek()
        if token == "{":
            return self.group(), ""
        self.tokens.pop()
        if token[0] == "\\" and len(token) > 1:
            return self.command(token[1:].rstrip("*") or "*")
        if token in "=<>":
            return f" {token} ", ""
        if token in "^_":  # a script with nothing before it
            return _script(self.argument(), token), ""
        return {"&": "", "~": " "}.get(token, " " if token.isspace() else token), ""

    def command(self, name: str) -> tuple[str, str]:
        if name in SYMBOLS:
            return SYMBOLS[name], ""
        if name in OPERATORS:
            return f" {OPERATORS[name]} ", ""
        if name in BIG:
            return BIG[name], LOOSE
        if name in FUNCTIONS:
            return name, TIGHT
        if name in SPACES:
            return SPACES[name], ""
        if name in IGNORED:
            if name in ("left", "right", "middle"):
                self.skip_spaces()
                if self.peek() == ".":  # an invisible bracket
                    self.tokens.pop()
            return "", ""
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            return _fraction(self.argument(), self.argument()), LOOSE
        if name in ("binom", "dbinom", "tbinom"):
            return f"C({self.argument()}, {self.argument()})", LOOSE
        if name == "sqrt":
            index, inside = self.option(), self.argument()
            inside = inside if SIMPLE.fullmatch(inside) else f"({inside})"
            return f"{_script(index, '^') if index else ''}√{inside}", LOOSE
        if name in TEXT:
            return self.raw(), TIGHT if name == "operatorname" else ""
        if name in STYLES:
            return self.argument(), ""
        if name == "mathbb":
            return "".join(DOUBLE.get(c, c) for c in self.argument()), ""
        if name in ACCENTS:
            inside = self.argument()
            if len(inside) == 1 or name == "overline":
                return "".join(c + ACCENTS[name] for c in inside), ""
            return f"{name.removeprefix('wide')}({inside})", ""
        if name == "not":
            return f" {self.argument()}\u0338 ", ""
        if name == "pmod":
            return f" (mod {self.argument()})", ""
        if name == "tag":
            return f"\u2003({self.raw()})", ""
        if name == "begin":
            return self.environment(self.raw()), LOOSE
        if name == "\\":
            self.option()  # extra row spacing
            return "\n", ""
        if name == "|":
            return "‖", ""
        if not name.isalpha():
            return name, ""  # \{ \} \% \$ and the like
        raise _Unsupported

    def environment(self, name: str) -> str:
        kind = name.rstrip("*")
        if kind in ("array", "alignedat", "alignat"):
            self.raw()  # column layout
        rows, cells = [], []
        while True:
            cells.append(self.read("&", r"\\"))
            end = self.tokens.pop() if self.tokens else ""
            if end == "&":
                continue
            if any(cells):
                rows.append(cells)
            cells = []
            if end == r"\\":
                self.option()
            elif end == r"\end" and self.raw() == name:
                break
            else:
                raise _Unsupported
        if kind == "cases":
            lines = (", ".join(cell.rstrip(",") for cell in row if cell) for row in rows)
            return "{ " + "; ".join(lines) + " }"
        if kind.endswith("matrix") or kind == "array":
            left, right = {"vmatrix": "||", "pmatrix": "()"}.get(kind, "[]")
            return left + "; ".join(", ".join(r) for r in rows) + right
        return "\n".join(_tidy(" ".join(r)) for r in rows)


# Markdown rules


def _looks_like_math(text: str) -> bool:
    """Tell $x$ from prices and shell variables in ordinary text."""
    return not re.search(r"\s", text) or bool(re.search(r"[\\^_=+\-*/<>(|]", text))


def _closing(source: str, mark: str, start: int, end: int) -> int:
    while (found := source.find(mark, start, end)) > 0:
        slashes = len(source[:found]) - len(source[:found].rstrip("\\"))
        if slashes % 2 == 0:
            return found
        start = found + 1
    return -1


def _inline(state, silent):
    source, start = state.src, state.pos
    for opening, closing in (("$$", "$$"), ("$", "$"), (r"\(", r"\)"), (r"\[", r"\]")):
        if source.startswith(opening, start):
            break
    else:
        return False
    begin = start + len(opening)
    end = _closing(source, closing, begin, state.posMax)
    content = source[begin:end] if end > 0 else ""
    if not content.strip():
        return False
    if opening == "$":
        after = source[end + 1 : end + 2]
        if content[0].isspace() or content[-1].isspace() or after.isalnum():
            return False
        if not _looks_like_math(content):
            return False
    if not silent:
        state.push("text", "", 0).content = to_text(content)
    state.pos = end + len(closing)
    return True


def _block(state, start_line, end_line, silent):
    first = state.src[state.bMarks[start_line] + state.tShift[start_line] : state.eMarks[start_line]]
    closing = {"$$": "$$", r"\[": r"\]"}.get(first[:2])
    if not closing or state.is_code_block(start_line):
        return False
    for line in range(start_line, end_line):
        if line > start_line and not state.isEmpty(line) and state.sCount[line] < state.blkIndent:
            return False
        text = state.getLines(start_line, line + 1, state.blkIndent, False).strip()[2:]
        if closing in text:
            break
    else:
        return False
    content, _, after = text.partition(closing)
    if not content.strip() or after.strip(" .,;"):
        return False  # words follow the formula, so it belongs to a paragraph
    if not silent:
        state.line = line + 1
        token = state.push("formula", "", 0)
        token.content, token.map = to_text(content) + after.strip(), [start_line, state.line]
    return True


def add_to(parser):
    parser.inline.ruler.before("escape", "formula", _inline)
    parser.block.ruler.before(
        "fence", "formula", _block, {"alt": ["paragraph", "reference", "blockquote", "list"]}
    )
    return parser
