"""Pin the frozen lesson evidence contract independently of the evaluator."""

import hashlib
from pathlib import Path


def test_frozen_lesson_contract():
    """A removed case or rewritten label cannot silently change the reported denominator."""
    fixture = Path(__file__).parent / "quality" / "lesson-evidence-v1.json"
    assert hashlib.sha256(fixture.read_text(encoding="utf-8").encode()).hexdigest() == (
        "7847fe4a814d0b340644eb6f3562912baa4ad4fbfebd71a0547499d742537c19"
    )
