"""Remove anything that looks like a credential from text that will be shown to visitors."""
import re

PATTERNS = [
    re.compile(r"fw_[A-Za-z0-9]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?i)(bearer|token)\s+[A-Za-z0-9._\-]{24,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
]


def redact(text, extra=()):
    """Replace key-shaped strings (and any exact strings in `extra`) with a marker."""
    for s in extra:
        if s and len(s) >= 8:
            text = text.replace(s, "[redacted]")
    for p in PATTERNS:
        text = p.sub("[redacted]", text)
    return text
