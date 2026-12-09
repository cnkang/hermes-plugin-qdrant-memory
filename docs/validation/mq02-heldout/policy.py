"""Frozen experimental MCP caller policy; takes only visible turns, never labels."""

import re

HANDLE = re.compile(r"`([A-Za-z][A-Za-z0-9_.-]{1,48})`")
FOLLOW = re.compile(r"\b(it|its|that|there|this project|the same)\b|它|这个项目|该项目", re.I)
SWITCH = re.compile(r"switch|instead|another project|另外|换个|换一个|另一个", re.I)
SPLIT = re.compile(r"\s*;\s*|；")


def variants(current, previous):
    """A is available everywhere. B/D can only run where caller sees its own context."""
    previous_ids = set(HANDLE.findall(previous))
    current_ids = set(HANDLE.findall(current))
    anchor = None
    if not current_ids and FOLLOW.search(current) and not SWITCH.search(current):
        if len(previous_ids) == 1:
            anchor = next(iter(previous_ids))
    focused = f"{anchor}: {current}" if anchor else current
    parts = SPLIT.split(current)
    multi = [focused]
    if len(parts) == 2 and all(part.strip() for part in parts):
        tag = anchor or (next(iter(current_ids)) if len(current_ids) == 1 else None)
        if tag:
            multi = [f"{tag}: {p}" for p in parts]
    return {"A": [current], "B": [focused], "D": multi}


def merge(rankings):
    """Equal-weight RRF, stable ties by first appearance, never >8 unique results."""
    scores = {}
    for ids in rankings:
        for rank, item in enumerate(ids, start=1):
            scores[item] = scores.get(item, 0) + 1 / (60 + rank)
    return sorted(scores, key=scores.get, reverse=True)[:8]
