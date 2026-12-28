"""Names from outside, made harmless before a chat shows them.

A chat may turn text into links, mentions, commands or attachments, so a name keeps only what names need.
"""

import re
import textwrap
import unicodedata

NAME_LENGTH = 40
# In full, and only one that Altina has checked.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){1,4}")


def plain_name(text, length=NAME_LENGTH):
    """Letters, digits, spaces, and - ' ’ inside or a dot after a word. Everything else becomes a space."""
    if not isinstance(text, str):
        return ""
    kept, marks = [], 0
    for char in unicodedata.normalize("NFC", text[:1000]):
        kind = unicodedata.category(char)
        marks = marks + 1 if kind[0] == "M" else 0
        if marks > 2:
            continue  # a pile of accents that covers the lines around it
        kept.append(char if kind[0] in "LM" or kind == "Nd" or char in "-'’." else " ")
    # A dot between letters would make a link.
    name = " ".join(re.sub(r"\.(?=\S)", " ", "".join(kept)).split()).strip(" -'’")
    return name if len(name) <= length else name[:length].rstrip() + "…"


def account_line(account):
    """Whose account it is, and whether Altina gave both the name and the address (it leaves out one it hasn't
    checked). For example: the Altina account of “Sam R.” (sam@example.com). (None, False) for no answer."""
    if not isinstance(account, dict):
        return None, False
    name, email = plain_name(account.get("name")), account.get("email")
    if not isinstance(email, str) or not EMAIL.fullmatch(email):
        email = ""
    if name and email:
        return f"the Altina account of “{name}” ({email})", True
    if name or email:
        return "an Altina account, " + (f"“{name}”" if name else email), False
    return "an Altina account", False


# Hermes's iPhone app doesn't wrap what a command answers: what's wider than the screen is cut off. Only there: every
# other app wraps by itself, and a line that's broken twice reads badly on a phone's browser.
WIDTH = 36
_ADDRESS = re.compile(rf"(?:,? \(|,? )?({EMAIL.pattern})\)?[.,:]?[ ]*")


def short_lines(text):
    """The same words in lines that fit a phone. An email address stands on a line of its own, whole, however long it is."""
    apart = _ADDRESS.sub(r"\n\1\n", text)
    lines = []
    for line in apart.split("\n"):
        lines += textwrap.wrap(line, WIDTH, break_long_words=False, break_on_hyphens=False) or [""]
    # At most one empty line in a row.
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
