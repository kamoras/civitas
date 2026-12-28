# Figures

What each figure on a member's, president's or justice's page is measured
from, and what it is compared with. The longer account is in
[scoring.md](../methodology/scoring.md). Nobody is scored or ranked, no model
output enters any figure, and missing data is left out rather than filled in.

## Members of Congress

The same functions for every senator and representative. What a figure is
compared with is measured from that member's own chamber every run.

```mermaid
flowchart LR
    FEC["FEC totals<br/>most recent completed election"] --> FF["<b>Money</b><br/>share from PACs<br/>share from gifts of $200 or less"]
    RC["Roll calls this Congress"] --> AF["<b>Votes</b><br/>breaks on party-line votes<br/>(flank breaks listed apart)"]
    CG["Congress.gov bills this Congress"] --> BF["<b>Bills</b><br/>furthest stage each reached"]

    REF["References, measured each run<br/>small-gift share by state size<br/>break rate by party and seat lean"]
    FF --> REF
    AF --> REF

    FF --> STORE[("score_breakdown<br/>ScoreSnapshot.facts")]
    AF --> STORE
    BF --> STORE
    REF -->|"expected values"| STORE

    STORE --> PEERS["<b>Peers</b><br/>figure, expected figure, every peer's figure,<br/>a word from a fixed percentile rule"]
    STORE --> FIND["<b>Finding</b><br/>one template sentence per column"]
```

| Shown besides | Technique |
|---|---|
| Leadership label | PageRank on the cosponsorship graph, weighted by tenure |
| Ideology label | SVD on the cosponsorship matrix (2nd singular vector) |
| Partisan depth | Yea/Nay on D- vs R-leaning bills per area, SVD ideology as a prior while votes are few; label = tercile within own party |

## Presidents

```mermaid
flowchart LR
    AP["UCSB approval polls, Truman onward<br/>election margins before"] --> APF["average approval and its change,<br/>beside past presidencies"]
    EC["MeasuringWorth GDP · Maddison/World Bank peers<br/>BLS jobs · FRED unemployment and prices"] --> ECF["growth, jobs, unemployment, inflation,<br/>beside presidencies they can be compared with"]
    CS["C-SPAN Presidential Historians Survey"] --> HF["the historians' own points and rank,<br/>attributed and dated"]
    APF --> STRIPS["Strips among the other presidencies<br/>(president_peers.py)"]
    ECF --> STRIPS
    HF --> STRIPS
```

GDP growth is compared within its era: before 1947 with other presidencies
before 1947, and from 1947 on with 13 peer economies, with catch-up growth set
aside.

## Supreme Court justices

```mermaid
flowchart LR
    SCDB["Supreme Court Database<br/>votes in federal-government cases"] --> FIT["per-justice fit:<br/>for the government ~ appointer in office<br/>+ government petitioner (HC1)"]
    FJC["FJC nominations<br/>+ presidents' terms"] --> FIT
    FIT --> EST["<b>Appointer estimate</b><br/>estimate ± 1.96 SE"]
```

The appointing president's effect (Epstein & Posner 2016) is each justice's
own unshrunk estimate, shown with its 95% confidence interval and unranked: a
placebo study found that windows of the same length later in a career
reproduce most of the differences between justices
([justice-scores.md](../research/justice-scores.md)).

## Source map

| Concern | Code |
|---|---|
| A member's figures and how much record is behind them | `analyze/member_figures.py` |
| What they are compared with | `live_references.py`, `analyze/population_reference.py` |
| Peers and the words | `app/peer_comparison.py`, `app/measures.py` |
| The one-sentence findings | `services/score_findings.py` |
| A president's figures | `analyze/president_figures.py`, `app/president_peers.py` |
| Justice appointer estimate | `analyze/justice_loyalty.py`, `services/justice_service.py` |
| A member's breakdown | `GET /api/{senators|representatives}/{id}/score-breakdown`, rendered by `frontend/src/components/scorecard/` |
| Method history | `frontend/src/lib/scoreVersions.ts` → `/changelog` |
