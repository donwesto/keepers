"""The stops of the event clean-up's "Moments split after" slider (static/js/event.js)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

EVENT_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "event.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_slider_runs_from_a_minute_to_an_hour_finer_at_the_short_end():
    block = re.search(r"^const GAP_STOPS.*?(?=^// end of the gap slider's stops)",
                      EVENT_JS.read_text(encoding="utf-8"), re.M | re.S).group(0)
    script = block + """
    console.log(JSON.stringify({
        stops: GAP_STOPS,
        kept: [60, 120, 300, 900, 3600].map((s) => GAP_STOPS[gapStop(s)]),
        nearest: [5, 310, 86400].map((s) => GAP_STOPS[gapStop(s)]),
        labels: [60, 90, 600, 3600].map(gapLabel),
    }));"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)

    stops = out["stops"]
    assert stops[0] == 60 and stops[-1] == 3600
    steps = [b - a for a, b in zip(stops, stops[1:])]
    assert all(step > 0 for step in steps) and steps == sorted(steps)
    assert all(b - a == 30 for a, b in zip(stops, stops[1:]) if b <= 600)
    # Values the old dropdown could have remembered are stops themselves.
    assert out["kept"] == [60, 120, 300, 900, 3600]
    assert out["nearest"] == [60, 300, 3600]
    assert out["labels"] == ["1 min", "1 min 30 s", "10 min", "1 hour"]
