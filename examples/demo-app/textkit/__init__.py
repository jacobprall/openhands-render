"""Small text utilities."""

import re

__all__ = ["slugify", "word_count"]


def word_count(text: str) -> int:
    """Count the words in text."""
    # Known bug (example issue 01): splits on every non-letter, so
    # "state-of-the-art" counts as four words and "don't" as two.
    return len([w for w in re.split(r"[^A-Za-z0-9]+", text) if w])


def slugify(text: str) -> str:
    """Turn a title into a URL slug."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
