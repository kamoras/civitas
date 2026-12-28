"""The method version behind the members' figures (re-exported by member_figures)."""

from app import scoring_revisions

# Bump when a figure's formula or its data inputs change in a way that moves
# it. Keep frontend/src/lib/scoreVersions.ts (the public changelog) in sync.
# What every ScoreSnapshot records is scoring_version(): this, followed by
# the count of refits the data refresh has installed under the acceptance
# rule since (app/scoring_revisions.py).
ALGORITHM_VERSION = "v6.39"


def scoring_version() -> str:
    """The version stored figures carry: ALGORITHM_VERSION and the accepted
    refits installed under it ("v6.38.1")."""
    return scoring_revisions.scoring_version(ALGORITHM_VERSION)
