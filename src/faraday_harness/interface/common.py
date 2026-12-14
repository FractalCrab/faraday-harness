import re

from faraday_harness.core.approvals import parse_decision

# Control characters could hide part of a command in an approval prompt.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def printable(text: str) -> str:
    """Make control characters visible instead of letting the terminal act on them."""
    return CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", text)


def parse_answer(answer: str) -> tuple[str, str]:
    """Turn a reply to an approval prompt into (decision, message for the model)."""
    return parse_decision(answer)
