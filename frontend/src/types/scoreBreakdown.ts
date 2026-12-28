import type { VoteRollCall } from "./senator";

// Shapes returned by the /{entityType}/{id}/score-breakdown endpoints: the
// figures behind a member's or president's page. The three share a shape; a
// justice's page reads its figures off the justice itself.

export interface ScoreBreakdownDimension {
  /** The numbers the page's sentences state, worked out by the backend
   *  (member_figures, president_figures). Absent when there was no data. */
  facts?: Record<string, unknown> | null;
  /** Senators and representatives: one plain sentence saying what the
   *  figures show, a template around `facts` (services/score_findings.py).
   *  Null when the facts can't support one. */
  finding?: string | null;
  /** "scored": the figures the member's last run stored. "recomputed":
   *  worked out now, for a member with none stored. */
  basis?: "scored" | "recomputed";
}

/** Senator/representative: fundingIndependence, constituentAlignment, legislativeEffectiveness. */
export type MemberBreakdown = Record<string, ScoreBreakdownDimension>;

/** fundingIndependence.facts */
export interface FundingFacts {
  contributions: number;
  pacShare: number;
  /** Null: the campaign itemizes every gift, so the filings can't say. */
  smallDonorShare: number | null;
  smallDonorExpectedShare: number | null;
  smallDonorComparison: "house-median" | "state-size";
  /** Each share in the words every surface uses (backend
   * score_display.shown_share: "20%", "under 1%"). Optional for a
   * breakdown cached before the field existed. */
  shown?: {
    pacShare: string | null;
    smallDonorShare: string | null;
    smallDonorExpectedShare: string | null;
  };
}

/** A vote against the party, as the chamber recorded the roll call. */
export interface BreakVote {
  vote: string;
  rollCall: VoteRollCall | null;
}

/** constituentAlignment.facts */
export interface AlignmentFacts {
  party: string;
  partyVotes: number;
  breaks: number | null;
  breakRate: number | null;
  expectedBreakRate: number | null;
  /** Votes against the party from its flank: listed, not counted. Absent
   *  (with the two lists) until the member's whole-Congress record is
   *  measured. */
  flankBreaks?: number | null;
  breakVotes?: BreakVote[];
  flankBreakVotes?: BreakVote[];
  /** Senators: approval among the state's other-party voters and
   *  independents, against the typical senator; null for the House, or
   *  where it isn't measured. */
  approval?: {
    groups: { group: "D" | "R" | "I"; approve: number; typical: number }[];
    z: number;
    survey: string;
  } | null;
  /** The seat's lean the expected rate is read from (Cook's PVI), and
   *  Civitas's own computed lean beside it (House seats; null for senators,
   *  or lines with no computed table). */
  seatLean?: {
    cookPvi: number;
    computedLean: number | null;
    linesCongress: number | null;
  };
}

/** legislativeEffectiveness.facts: bills and joint resolutions whose
 *  furthest stage is each of introduced, committee action, beyond
 *  committee, passed a chamber, law; how many that is; and how many simple
 *  and concurrent resolutions the member sponsored besides. */
export interface EffectivenessFacts {
  billsByStage: number[];
  bills: number;
  resolutions: number;
}

/** President: the three parts of the record, each with `facts` (the figures
 *  below). */
export interface PresidentScoreBreakdown {
  publicMandate: ScoreBreakdownDimension;
  effectiveness: ScoreBreakdownDimension;
  historicalLegacy: ScoreBreakdownDimension;
}

/** President: publicMandate.facts. Approval where polling exists (Truman
 *  onward), else the average election margin; means are all presidents'. */
export interface PublicMandateFacts {
  approval: number | null;
  approvalMean: number | null;
  approvalTrend: number | null;
  trendMean: number | null;
  /** First-quartile average approval: where the term started. */
  approvalStart?: number | null;
  /** The change presidents starting at approvalStart went on to make. */
  trendExpected?: number | null;
  /** Set for the sitting president: the comparison is predecessors over
   *  their first this-many days, not their full terms. */
  comparedOverDays?: number | null;
  electionMargin: number | null;
  marginMean: number | null;
  /** Average approval over the last 90 days. */
  recentApproval: number | null;
  /** Approval in the president's own party, the other party and among
   *  independents, and what presidents typically got from each under the
   *  same polarization in Congress (president v9). */
  approvalGroups?: { own: number; opp: number; ind: number } | null;
  approvalExpected?: { own: number; opp: number; ind: number } | null;
  /** Points above (+) or below (-) the era's expectation, averaged over the
   *  three groups; and the typical president's figure. */
  approvalVsEra?: number | null;
  approvalVsEraMean?: number | null;
}

/** President: effectiveness.facts. Jobs per attributed year (the first year
 *  set aside) against presidencies since 1939. GDP: since 1947, growth per
 *  person against the peer economies' median over the same years, catch-up
 *  set aside (gdpRelative, beside gdpRelativeMean); before, total growth
 *  against other prewar presidencies (gdpGrowth vs gdpMean). gdpSince:
 *  since 1947, else before. */
export interface PresidentEffectivenessFacts {
  jobsMillions: number | null;
  jobsPerYear: number | null;
  jobsMean: number | null;
  gdpGrowth: number | null;
  gdpMean: number | null;
  gdpSince: boolean | null;
  gdpPerPerson: number | null;
  gdpPeers: number | null;
  /** Points of gdpPerPerson - gdpPeers the peers' catch-up accounts for. */
  gdpCatchUp: number | null;
  gdpRelative: number | null;
  gdpRelativeMean: number | null;
  /** Since 1947 (president v10): the unemployment rate the year the term
   *  began, its change over the credited years, and the change presidents
   *  starting at that rate saw; inflation the year the term began, its
   *  average over the credited years, and what presidents starting there
   *  averaged. */
  unemploymentStart?: number | null;
  unemploymentChange?: number | null;
  unemploymentExpected?: number | null;
  inflationStart?: number | null;
  inflationAverage?: number | null;
  inflationExpected?: number | null;
  economyYears?: number | null;
}

/** President: historicalLegacy.facts. C-SPAN 2021 survey points; otherTerms
 *  are the same person's other presidencies the survey rated. */
export interface HistoricalLegacyFacts {
  points: number | null;
  pointsMean: number | null;
  /** The survey's own order: this presidency's place by total points among
   *  every rated one (ties shared), and how many are rated. */
  historiansRank?: number | null;
  historiansRated?: number;
  /** The survey edition the points are from, and its page; null when no
   *  read is on record. */
  surveyYear?: number | null;
  surveyUrl?: string | null;
  otherTerms: { id: string; number: number; points: number }[];
}
