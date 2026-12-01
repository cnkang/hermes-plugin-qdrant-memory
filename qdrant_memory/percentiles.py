"""Nearest-rank percentiles for operational and evaluation reports."""


def nearest_rank(ordered, percentile):
    """Return an integer-percentile observation from a sorted, nonempty series."""
    return ordered[(percentile * len(ordered) + 99) // 100 - 1]
