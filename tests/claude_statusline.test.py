#!/usr/bin/env python3
"""Status line layout: an absent 5-hour limit leaves no trace, and the clock is never cut."""

import json
import os
import re
import subprocess
import tempfile
import unicodedata
import unittest
from collections.abc import Mapping
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "files" / "claude_statusline.sh"
COLUMNS = 180
# Claude Code draws the status line inside a 2-column margin on each side and cuts the rest.
USABLE = COLUMNS - 4
FIVE_HOUR = {"used_percentage": 27, "resets_at": 1799143200}
SEVEN_DAY = {"used_percentage": 11, "resets_at": 1799143200}


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def render(limits: Mapping[str, object], project: str = "demo") -> str:
    payload = {
        "model": {"display_name": "Opus 5.6"},
        "effort": {"level": "high"},
        "context_window": {"used_percentage": 42},
        "rate_limits": limits,
        "workspace": {"project_dir": f"/srv/{project}"},
    }
    with tempfile.TemporaryDirectory() as home:
        out = subprocess.run(
            [str(SCRIPT)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            env={
                "PATH": os.environ["PATH"],
                "HOME": home,
                "LANG": "C.UTF-8",
                "COLUMNS": str(COLUMNS),
            },
        ).stdout
    return re.sub(r"\033\[[0-9;]*m", "", out).rstrip("\n")


class StatusLineLayout(unittest.TestCase):
    def test_five_hour_segment_shown_when_the_limit_exists(self):
        self.assertRegex(
            render({"five_hour": FIVE_HOUR, "seven_day": SEVEN_DAY}),
            r"\(42%\)  5H \[██░{8}\]\(27%\)→\d\d:\d\d  1W ",
        )

    def test_five_hour_segment_disappears_with_its_gap(self):
        line = render({"seven_day": SEVEN_DAY})
        self.assertNotIn("5H", line)
        self.assertRegex(line, r"\(42%\)  1W \[█░{9}\]\(11%\)→")

    def test_clock_ends_at_the_usable_edge_for_every_mix_of_parts(self):
        mixes = {
            "both": {"five_hour": FIVE_HOUR, "seven_day": SEVEN_DAY},
            "weekly only": {"seven_day": SEVEN_DAY},
            "five-hour only": {"five_hour": FIVE_HOUR},
            "none": {},
        }
        for name, limits in mixes.items():
            for project in ("demo", "日本語の名前"):
                with self.subTest(limits=name, project=project):
                    line = render(limits, project)
                    self.assertRegex(line, r"  \d{4}/\d\d/\d\d \d\d:\d\d$")
                    self.assertEqual(width(line), USABLE)


if __name__ == "__main__":
    unittest.main()
