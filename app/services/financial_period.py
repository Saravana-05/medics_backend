"""Canonical period labels. Book codes remain independent storage identifiers."""
import re

_PERIOD = re.compile(
    r"([0-9]{4})\s*[-–]\s*([0-9]{4}|[0-9]{2})"
    r"(?:\s*(?:·\s*.+|[.\-]\s*[0-9]{2}-[0-9]{2}-[0-9]{3,}))?"
)


def normalize_period(value):
    match = _PERIOD.fullmatch((value or "").strip())
    if match:
        start, end = match.groups()
        following = str(int(start) + 1).zfill(4)
        if 0 < int(start) < 9999 and end in (following, following[-2:]):
            return f"{start} -{following[-2:]}"
    raise ValueError("Enter consecutive financial years, e.g. 2026 -27")


def period_record(row):
    return {**dict(row), "financial_year": normalize_period(row["financial_year"])}


def history_label(value):
    # Whole-registry backups store a count, not a single year.
    if not value or re.fullmatch(r"\d+ Periods?", value):
        return value or ""
    return normalize_period(value)
