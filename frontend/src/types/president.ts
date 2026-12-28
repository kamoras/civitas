export interface President {
  id: string;
  /** The portrait's path on this site (/photo/president/<id>), or null. */
  photoUrl?: string | null;
  /** The portrait's credit line and its Commons page. */
  photoCredit?: { text: string; url: string | null } | null;
  name: string;
  party: string;
  number: number;
  termStart: string;
  termEnd: string | null;
  isCurrent: boolean;
  avgApproval: number | null;
  gdpGrowthAvg: number | null;
  jobsCreatedMillions: number | null;
  eoCount: number | null;
  /** Before approval polling (pre-Truman): average margin of
   * victory across this president's own election win(s). Null for
   * presidents with live approval data, and for the five who never won a
   * presidential election in their own right. */
  electionMargin: number | null;
  /** Raw C-SPAN 2021 Presidential Historians Survey point total. */
  historicalLegacyScore: number | null;
  /** The historians' own ranking (C-SPAN survey points, competition rank)
   *  among every rated presidency, and how many are rated; the list
   *  endpoint's only (GET /api/presidents). Null where the survey hasn't
   *  rated this presidency. */
  historiansRank?: number | null;
  historiansRated?: number | null;
  /** The survey edition (year) those points are from; null before the
   *  survey has been read. */
  historiansEdition?: number | null;
  /** Average approval over a rolling last-90-days window rather than the
   * full term — null
   * once a president leaves office and no new polls populate it. */
  recentAvgApproval: number | null;
}
