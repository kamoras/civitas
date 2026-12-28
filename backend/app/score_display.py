"""Figures as the site shows them: whole numbers rounded half up, as the
browser rounds them (lib/formatting.ts), and a share's words.

Outside app/pipeline/ on purpose: a display rule must not move the
analysis-code fingerprint (senate_pipeline._compute_analysis_code_hash).
"""

import math

# The parts of a member's record the page states figures for, as
# score_confidence and score_breakdown key them.
MEASURED_DIMENSIONS = ("fundingIndependence", "constituentAlignment", "legislativeEffectiveness")


def half_up(value: float) -> int:
    """Math.round's rounding. Python's round() rounds half to even, so 56.5
    would read 56 here and 57 on the page."""
    return math.floor(value + 0.5)


def shown_share(share: float) -> str:
    """A 0-1 share as every surface states it: a whole percent rounded half
    up (as half_up, so a share reads the same in Python and in the
    browser), and "under 1%" for a share above zero that would round to
    0%, which would be a false claim. The findings sentences, the peer
    strips, compare, the race money bars and the scorecard all take a
    share's words from here."""
    if 0 < share < 0.005:
        return "under 1%"
    # Rounded first so 0.195 * 100 (19.499999...) reads 20%, as 19.5 does.
    return f"{half_up(round(share * 100, 9))}%"


def thin_dimensions(confidence: dict | None) -> list[str]:
    """The dimensions whose data grade (member_figures.calculate_confidence)
    is "low": too little record behind the figure to say much."""
    return [k for k in MEASURED_DIMENSIONS if (confidence or {}).get(k) == "low"]
