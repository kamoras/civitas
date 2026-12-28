"""Regenerate app/data/funding_reference.json, the bundled pre-first-run
small-gift reference.

A campaign's share of money from small gifts is stated beside what its seat
predicts: for a senator, what a state of that size is expected to raise; for
a representative, the House median. The pipeline measures both from the
chamber's members on every run (member_figures.compute_funding_reference) and
writes /data/funding_reference.json, which takes precedence; this bundled
file only matters before a deployment's first run. It uses the SAME
compute_funding_reference the pipeline does, so the two can't differ. Per
AGENTS.md §3a it writes the JSON directly; nothing is pasted into code.

Pulls live funding from the public API, as fetch_state_small_donor_baseline.py
does, so it can run from any machine with network access.

Run from the repo (network required), then commit the regenerated file:
    cd backend && PYTHONPATH=. python3 scripts/calibrate_funding_reference.py
"""

import datetime
import json
import pathlib
import urllib.request

from app.contact import USER_AGENT
from app.site_url import SITE_URL
from app.pipeline.analyze.member_figures import compute_funding_reference

API_BASE = f"{SITE_URL}/api"
UA = {"User-Agent": USER_AGENT}
OUT = pathlib.Path(__file__).resolve().parent.parent / "app" / "data" / "funding_reference.json"


def _fetch_json(url: str):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def fetch_fundings(branch: str) -> tuple[list[dict], list[str]]:
    """(each current member's funding, their states), aligned."""
    listing = _fetch_json(f"{API_BASE}/politicians?branch={branch}")
    # Current members only, the population the pipeline measures; the
    # listing also has departed members inside the removal grace window.
    ids = [d["id"] for d in listing if d.get("hasScorecard") and d.get("isCurrent") is not False]
    cards = [_fetch_json(f"{API_BASE}/politicians/{pid}").get("scorecard") or {} for pid in ids]
    return (
        [c.get("funding") or {} for c in cards],
        [c.get("state") or "" for c in cards],
    )


def main() -> None:
    existing = json.loads(OUT.read_text()) if OUT.exists() else {}
    out = {
        "_as_of": datetime.date.today().isoformat(),
        "_source": (
            "Pre-first-run fallback only: the pipeline recomputes this per chamber every run "
            "(member_figures.compute_funding_reference) and writes /data/funding_reference.json, "
            f"which takes precedence. Measured from {API_BASE} by backend/scripts/calibrate_funding_reference.py."
        ),
    }
    for branch in ("senate", "house"):
        fundings, states = fetch_fundings(branch)
        # The Senate's small-gift share is fitted by state population; the House is compared with its own median.
        ref = compute_funding_reference(fundings, states if branch == "senate" else None)
        if ref is None:
            print(f"{branch}: too few funded members; left unchanged")
            out[branch] = existing.get(branch)
            continue
        out[branch] = ref
        print(f"{branch}: {ref}")
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
