"""Single source of truth for all dynamic enums, and categories.

The frontend fetches these from GET /api/config so it never needs to
hardcode industry codes, category labels, or policy areas.
Backend modules import from here instead of defining their own copies.
"""

from enum import StrEnum


# Nobody is scored. Members' and presidents' weighted 0-100 scores were
# removed (docs/methodology/member-score/, docs/methodology/weights.md), and
# justices never got a sound one (docs/research/justice-scores.md): pages
# state measured figures instead.

INDUSTRIES: dict[str, dict] = {
    "PHARMA":          {"name": "Pharmaceuticals",          "color": "#ff4444"},
    "INSURANCE":       {"name": "Insurance",                "color": "#ff6600"},
    "OIL_GAS":         {"name": "Oil & Gas",                "color": "#8b4513"},
    "DEFENSE":         {"name": "Defense",                  "color": "#556b2f"},
    "FINANCE":         {"name": "Finance / Wall St.",       "color": "#ffd700"},
    "REAL_ESTATE":     {"name": "Real Estate",              "color": "#daa520"},
    "TECH":            {"name": "Technology",               "color": "#00bfff"},
    "TELECOM":         {"name": "Telecom",                  "color": "#1e90ff"},
    "AGRIBUSINESS":    {"name": "Agribusiness",             "color": "#adff2f"},
    "ENERGY":          {"name": "Energy",                   "color": "#ff8c00"},
    "CONSTRUCTION":    {"name": "Construction",             "color": "#cd853f"},
    "TRANSPORT":       {"name": "Transportation",           "color": "#708090"},
    "LAWYERS":         {"name": "Lawyers",                  "color": "#9370db"},
    "LOBBYISTS":       {"name": "Lobbyists",                "color": "#dc143c"},
    "GAMBLING":        {"name": "Gambling",                 "color": "#ff1493"},
    "GUNS":            {"name": "Firearms",                 "color": "#b22222"},
    "TOBACCO":         {"name": "Tobacco",                  "color": "#a0522d"},
    "CRYPTO":          {"name": "Crypto",                   "color": "#f7931a"},
    "PRIVATE_PRISON":  {"name": "Private Prisons",          "color": "#696969"},
    "POLITICAL":       {"name": "Party / Political PACs",   "color": "#cc44ff"},
    "LABOR_UNIONS":    {"name": "Labor Unions",             "color": "#e74c3c"},
    "EDUCATION":       {"name": "Education",                "color": "#3498db"},
    "MEDIA":           {"name": "Media / Entertainment",    "color": "#e67e22"},
    "RETAIL":          {"name": "Retail / Consumer Goods",  "color": "#2ecc71"},
    "MANUFACTURING":   {"name": "Manufacturing",            "color": "#95a5a6"},
    "HEALTHCARE":      {"name": "Healthcare / Hospitals",   "color": "#ff6b81"},
    "OTHER":           {"name": "Other (Unclassified)",     "color": "#444444"},
    # The FEC's unitemized individual contributions: donors who gave $200
    # or less in the cycle. Small gifts a conduit itemizes (ActBlue,
    # WinRed itemize every gift) are not in it.
    "SMALL_DONORS":    {"name": "Small Donors (unitemized)", "color": "#00ff41"},
    "LARGE_INDIVIDUAL":{"name": "Large Individual Donors",  "color": "#39ff14"},
    "UNCLASSIFIED":    {"name": "Other Sources",            "color": "#666666"},
    # The candidate's own money: loans to and contributions from the
    # candidate (FEC totals). In the shares' denominator by design, never an
    # industry, never outside money (v6.32).
    "CANDIDATE_FUNDS": {"name": "Candidate's Own Money",    "color": "#8a7f6e"},
}

PLATFORM_CATEGORIES: dict[str, str] = {
    "healthcare":      "HEALTHCARE",
    "economy":         "ECONOMY",
    "defense":         "DEFENSE",
    "environment":     "ENVIRONMENT",
    "immigration":     "IMMIGRATION",
    "education":       "EDUCATION",
    "labor":           "LABOR",
    "justice":         "JUSTICE",
    "guns":            "GUNS",
    "tech":            "TECH",
    "finance":         "FINANCE",
    "energy":          "ENERGY",
    "trade":           "TRADE",
    "welfare":         "WELFARE",
    "infrastructure":  "INFRASTRUCTURE",
    "civil_rights":    "CIVIL RIGHTS",
    "foreign_policy":  "FOREIGN POLICY",
    "other":           "OTHER",
}

POLICY_AREAS: list[str] = [
    "LABOR", "DEFENSE", "FOREIGN_POLICY", "GUNS", "HEALTHCARE", "ENVIRONMENT", "TAXES",
    "IMMIGRATION", "EDUCATION", "FINANCIAL", "ENERGY", "TECH", "JUSTICE",
    "TRADE", "WELFARE", "ABORTION", "PROCEDURAL",
]

VALID_INDUSTRIES = set(INDUSTRIES.keys())

# Asset-holding categories for the scorecard's holdings breakdown (annual
# financial disclosures). Each chamber's own asset-type vocabulary is mapped
# onto these in pipeline/fetch/fd_common.py. The frontend never hardcodes
# them: every holdings response carries each category's label and color.
# The breakdown lists categories largest first; this order is the tie-break
# and the order the colors were validated in. Display-only — exempt from the
# analysis-code fingerprint (senate_pipeline._DISPLAY_ONLY_NAMES). Colors are a fixed categorical order validated for
# colorblind separation and >= 3:1 contrast against the site's dark surface;
# OTHER is deliberately a neutral gray, not a ninth hue. Color follows the
# category, so a member without some category never repaints the rest.
HOLDING_CATEGORIES: dict[str, dict[str, str]] = {
    "STOCKS":      {"label": "Stocks",                "color": "#3987e5"},
    "FUNDS":       {"label": "Mutual funds & ETFs",   "color": "#d95926"},
    "BONDS":       {"label": "Bonds & Treasuries",    "color": "#199e70"},
    "CASH":        {"label": "Bank & cash",           "color": "#c98500"},
    "RETIREMENT":  {"label": "Retirement & pensions", "color": "#d55181"},
    "REAL_ESTATE": {"label": "Real estate",           "color": "#008300"},
    "BUSINESS":    {"label": "Business interests",    "color": "#9085e9"},
    "CRYPTO":      {"label": "Crypto",                "color": "#e66767"},
    "OTHER":       {"label": "Other",                 "color": "#8a857d"},
    # A form with no asset-type column (the president's 278e): its
    # securities are listed with no type, and none is given one from its
    # name. A second neutral, lighter than OTHER's.
    "UNSTATED":    {"label": "Type not stated",       "color": "#b8b1a6"},
}

# Legislative pipeline stages for the "bills currently moving through
# Congress" view. `order` drives the left-to-right position in the
# process-flow visualization. Codes are produced by
# app.pipeline.analyze.bill_stage.classify_bill_stage_from_actions.
BILL_STAGES: dict[str, dict] = {
    "INTRODUCED":       {"name": "Introduced",        "color": "#6b7280", "order": 1},
    # 2026-07 fix: split out from IN_COMMITTEE. Automatic referral is the
    # default first step for virtually every bill (see bill_stage.py's
    # module docstring) — it isn't evidence anyone did anything with it,
    # and collapsing it into the same bucket as a genuine hearing/markup
    # made "in committee" (and, downstream, Legislative Effectiveness's
    # stage-2 credit) mean almost nothing: live audit found one senator's
    # sponsored-bills summary reading "135 bills, 123 advancing" purely
    # because nearly all of them simply hadn't died yet.
    "REFERRED":         {"name": "Referred to Committee", "color": "#60a5fa", "order": 2},
    "IN_COMMITTEE":     {"name": "In Committee",       "color": "#3b82f6", "order": 3},
    # 2026-09: a bill reported out of committee and under floor debate
    # (motion to proceed, cloture, "considered by Senate") had no stage of
    # its own, so it read "In Committee" through a week of floor votes
    # (S. 4668, 119th Congress). Volden & Wiseman call this step "action
    # beyond committee".
    # v6.17: reported out of committee (or discharged, or placed on a
    # calendar) is V&W's "action beyond committee", apart from the hearings
    # and markups IN_COMMITTEE now means ("action in committee").
    "REPORTED":         {"name": "Reported by Committee", "color": "#e5e7eb", "order": 4},
    "ON_FLOOR":         {"name": "On the Floor",       "color": "#ff8a3d", "order": 5},
    "PASSED_CHAMBER":   {"name": "Passed Chamber",     "color": "#8b5cf6", "order": 6},
    "IN_OTHER_CHAMBER": {"name": "In Other Chamber",   "color": "#f59e0b", "order": 7},
    # 2026-10: a bill the second chamber had passed read "In Other Chamber"
    # until it was presented to the President: 21 House bills the Senate
    # passed in the week of 2026-09-28 among them. Passed both is passed
    # both, whether or not an amendment still has to be agreed.
    "PASSED_BOTH":      {"name": "Passed Both Chambers", "color": "#4de3e8", "order": 8},
    "TO_PRESIDENT":     {"name": "To President",       "color": "#ec4899", "order": 9},
    "ENACTED":          {"name": "Enacted",            "color": "#00ff41", "order": 10},
    "VETOED":           {"name": "Vetoed",             "color": "#ef4444", "order": 11},
}

# Derived from BILL_STAGES's keys rather than listed separately, so a code
# (bill_stage.py, bill_service.py) can compare/assign `BillStage.ENACTED`
# instead of a bare string, with zero risk of the two lists drifting apart.
BillStage = StrEnum("BillStage", {stage: stage for stage in BILL_STAGES})


# ── Explore search ranking ───────────────────────────────────────
#
# The explore index is queried by two retrieval channels whose scores are
# not comparable to each other — cosine distance from a sentence encoder
# and Okapi BM25 from an inverted index live on unrelated scales, and the
# usual fix (min-max normalise each, then add) makes the blend depend on
# whatever the best and worst scores happened to be for that one query.
# Reciprocal rank fusion (Cormack, Clarke & Büttcher, SIGIR 2009) instead
# throws the scores away and fuses the *rankings*:
#
#     score(d) = Σ_r  weight_r / (K + rank_r(d))
#
# A ranker that didn't return a document contributes nothing for it. That
# same property is what lets the two query-independent priors sit in the
# sum as additional voters: freshness ranks every candidate, while
# authority ranks only documents the corpus actually cites, so a document
# with no way to earn a citation is passed over rather than penalised
# (see pipeline/analyze/document_authority.py).
#
# ONE published constant lives here. Everything else about this ranking —
# K included — is generated data, loaded from
# app/data/explore_ranking.json and produced by
# scripts/calibrate_explore_ranking.py against the live corpus — the same
# pattern as district_pvi.json and state_population.json (principle 3a).
# Do not hand-edit the JSON; re-run the script.

# K is not the K = 60 Cormack et al. published: that value was chosen for
# TREC runs a thousand documents deep, and against this corpus it buried
# one channel's top hit under documents both channels ranked middling —
# on the known-item harness fusion missed 17% of targets, keyword alone 4-5%.
# K is the retrievers' measured resolution instead (explore_ranking.rrf_k).

# The two retrieval channels carry equal weight, which is unweighted RRF
# exactly as published — there is no prior reason to trust the encoder over
# the inverted index or the reverse, and the calibration measures their
# disagreement rather than presuming one is better.
EXPLORE_RETRIEVAL_WEIGHT: float = 1.0

# Everything else about this ranking — BM25F field weights, the two prior
# weights, RRF's K, candidate pool depth, the diversity cap, fingerprint
# lengths, snippet width — is generated data, not a constant. It is measured
# against the live corpus by pipeline/calibrate_ranking.py on every
# explore pipeline run and read through pipeline/explore_ranking.py.
# There is deliberately nothing to hand-edit here.


# ── Expected break rate: what the reference is measured on ──────────────────
# Kept here, not in member_figures, because population_reference needs them
# to stamp CONSTITUENT_REFERENCE at construction (it can't import that module).

# Fewest party-line votes a break rate is stated from (party_break_rate).
CONSTITUENT_MIN_VOTES = 3

# Fewest party-line votes a member's rate needs before the expectation is
# fitted on it (constituent_reference_inputs). A volume count, the same for
# every member.
CONSTITUENT_REFERENCE_MIN_VOTES = 20

# What the reference is measured on: the unweighted break rate over the whole
# Congress, each measure once, breaks toward the other party only
# (party_break_rate), over records with at least
# CONSTITUENT_REFERENCE_MIN_VOTES, its expectation a fractional-logit fit, its
# kink term kept only on held-out evidence (member_figures.select_opposed_kink).
# CONSTITUENT_REFERENCE accepts only stored entries carrying it, so one
# measured under another rule is never compared against. The "party-residual"
# and "q=0.9" parts name a scale the removed vote score read; they stay so
# references already stored are still read.
CONSTITUENT_REFERENCE_STATISTIC = (
    f"congress-centerward-per-measure-break-rate/logit/party-residual/n>={CONSTITUENT_REFERENCE_MIN_VOTES}/q=0.9"
    "/kink=loo-1se"
)


# ── The homepage's recent-issues feed ─────────────────────────────
# Its largest page, and how many rows per slot it reads before duplicates
# are set aside (a near-identical cluster can run 3-4 rows deep: the
# beef-tariff incident). The hourly refresh marks duplicates over exactly
# this pool (action_center.mark_recent_duplicates) and the API reads it
# (app/api/action.py), so the two share these numbers.
RECENT_FEED_MAX_LIMIT = 30
RECENT_FEED_POOL_MULTIPLIER = 3

