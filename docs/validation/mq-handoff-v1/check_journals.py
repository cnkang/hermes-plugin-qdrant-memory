"""Verify the historical snapshot and denominator handling without inference."""

import unittest
from pathlib import Path

from summarize import summarize

from scripts.evaluate_final_answers import parse_json


def journal(lane):
    """Load only the frozen synthetic journals."""
    path = Path(__file__).with_name(f"{lane}.jsonl")
    return [parse_json(line) for line in path.read_text().splitlines()]


class Checks(unittest.TestCase):
    """Protect reported scores from accidental mixups and missing cases."""

    def test_interruption(self):
        """An interrupted trial cannot reduce the denominator."""
        result = summarize("B", journal("B")[:4])
        self.assertEqual((result["scheduled"], result["complete"], result["wins"]), (12, 1, [1]))

    def test_substitution(self):
        """Reject a substituted package, duplicate position or flipped grade."""
        with self.assertRaises(ValueError):
            summarize("C", journal("B"))
        rows = journal("B")
        rows[4] = rows[3]
        with self.assertRaises(ValueError):
            summarize("B", rows)
        rows = journal("A")
        rows[1]["correct"] = not rows[1]["correct"]
        with self.assertRaises(ValueError):
            summarize("A", rows)


if __name__ == "__main__":
    unittest.main()
