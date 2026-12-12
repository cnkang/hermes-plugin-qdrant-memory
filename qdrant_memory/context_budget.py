"""Character limits for already-rendered host context, measured in Unicode code points."""

MIXED_CONTEXT_CHARS = 4000
PRIVATE_MIXED_CHARS = 2000


def fit_records(records, *, max_chars, separator, prefix="", suffix=""):
    """Keep complete rendered records in rank order, skipping those that cannot fit."""
    remaining = max_chars - len(prefix) - len(suffix)
    selected = []
    for record in records:
        cost = len(record) + (len(separator) if selected else 0)
        if cost <= remaining:
            selected.append(record)
            remaining -= cost
    return prefix + separator.join(selected) + suffix if selected else ""
