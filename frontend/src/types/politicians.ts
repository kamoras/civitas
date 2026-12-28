import type { StatFigure } from "./figure";
export type PoliticianBranch = "senate" | "house" | "president" | "scotus";

export interface PoliticianCard {
  id: string;
  branch: PoliticianBranch;
  name: string;
  party: string;
  state?: string;
  stateName?: string;
  district?: number | null;
  role: string;
  thumbnailUrl?: string | null;
  hasScorecard: boolean;
  overallScore?: number | null;
  activeIssueCount: number;
  isCurrent?: boolean;
  vacancyReason?: string | null;
  leftOfficeDate?: string | null;
  leadershipTitle?: string | null;
}

export interface Committee {
  committeeName: string;
  chamber: string;
  title?: string | null;
}

export interface PoliticianIdentity {
  name: string;
  party: string;
  role: string;
  state?: string;
  stateName?: string;
  district?: number | null;
  yearsInOffice?: number;
  contactFormUrl?: string;
  websiteUrl?: string;
  officePhone?: string;
  officeAddress?: string;
  vacancyReason?: string | null;
  leftOfficeDate?: string | null;
  leadershipTitle?: string | null;
  committees?: Committee[];
  // President
  number?: number;
  termStart?: string;
  termEnd?: string | null;
  isCurrent?: boolean;
  // Justice
  appointingPresident?: string;
  dateStart?: string;
  thumbnailUrl?: string | null;
  isActive?: boolean;
}

export interface PoliticianActiveIssue {
  id: number;
  publicId: string;
  title: string;
  summary: string;
  rank: number;
  date: string;
  firstSurfaced: string;
  policyAreas: string[];
}

export interface GovernmentDoc {
  id: number;
  /** The document's permanent Explore key (optional only for an older backend). */
  key?: string;
  docType: string;
  title: string;
  date: string;
  url?: string;
  source?: string;
}

export interface GovernmentRecord {
  totalDocs: number;
  recentDocs: GovernmentDoc[];
}

/** A member ranked next to the profile's, on the same leaderboard. */
export interface ChamberNeighbour {
  id: string;
  name: string;
  party: string;
  state: string;
  district: number | null;
  /** Overall score as displayed. */
  score: number;
  rank: number;
}

/** Every serving member of the profile's chamber, for its strip. */
export interface ChamberField {
  /** The profile's party, which `partyMedian` is of. */
  party: string;
  /** Each member's overall score as displayed, with their party, lowest first. */
  scores: { score: number; party: string }[];
  /** Null for a party with too few members to state one. */
  partyMedian: number | null;
  chamberMedian: number;
  above: ChamberNeighbour | null;
  below: ChamberNeighbour | null;
}

export interface PoliticianProfile {
  id: string;
  branch: PoliticianBranch;
  identity: PoliticianIdentity;
  hasScorecard: boolean;
  overallScore?: number | null;
  scorecard?: Record<string, unknown> | null;
  /** A serving member's place on their chamber's leaderboard. */
  chamberRank?: { rank: number; of: number } | null;
  /** The chamber the rank is taken over (api/politicians.py _chamber_field);
   *  null where there is no chamber rank. */
  chamberField?: ChamberField | null;
  /** The latest scoring run: its date and the scoring method's version. */
  scoredOn?: { date: string; algorithmVersion: string | null } | null;
  activeIssues: PoliticianActiveIssue[];
  governmentRecord: GovernmentRecord;
  /** The race this member is a candidate in on the site's election ballot
   * (backend member_on_ballot): their own seat or another office. Null
   * when nothing ties them to one, which is not a claim they aren't
   * running. Optional for an older backend. */
  onBallot?: {
    raceId: string;
    cycleYear: number;
    state: string;
    office: "S" | "H";
    district: number | null;
  } | null;
  /** The member's own seat's race on the site's election ballot, found
   * by seat (a House district, or a senator's class), and where the
   * member stands in it, from stored rows only (backend
   * member_seat_race). Null for a seat with no race this cycle, a
   * senator whose class isn't on file, or an older backend. */
  seatRace?: SeatRace | null;
  /** Every box's title, line and figure on a member's page (backend
   * services/member_boxes.py). Optional for an older backend, and null for
   * a president or justice. */
  boxes?: MemberBoxes | null;
}

/** One record box as the backend writes it: kicker, title, one line, and a
 *  figure. Null where the member has nothing on record for it. */
export interface MemberBox {
  kicker: string;
  headline: string;
  dek: string | null;
  figure: StatFigure | null;
}

export interface MemberBoxes {
  committees: {
    count: number;
    /** "5 committees · Ranking Member, Finance" */
    line: string;
    posts: string[];
    items: { name: string; fullName: string; title: string | null; chamber: string | null }[];
  };
  /** The header's one-line ballot status and the race it links. */
  ballot: { line: string; raceId: string | null } | null;
  /** "in the Senate since 2026, and 2007 to 2025"; null when Congress.gov's
   *  terms aren't on file, absent from an older backend. */
  tenure?: string | null;
  fundingElectionYear: number | null;
  money: MemberBox;
  votes: MemberBox;
  /** `billId`: the bill the headline names. */
  bills: MemberBox & { billId?: string | null };
  president: (MemberBox & { finding: string; verdict: string | null }) | null;
  approval: MemberBox | null;
  holdings: MemberBox | null;
  trades: MemberBox;
  positions: MemberBox | null;
  record: MemberBox;
}

export interface SeatRace {
  raceId: string;
  cycleYear: number;
  state: string;
  office: "S" | "H";
  district: number | null;
  /** The state's map was redrawn: the race is this number on the new lines. */
  redrawn: boolean;
  /** "nominee": a confirmed nominee here; "notNominee": nominees are
   * confirmed and the member isn't one; "unconfirmed": the state's
   * nominees aren't read yet. */
  status: "nominee" | "notNominee" | "unconfirmed";
  /** The confirmation is the state's complete November ballot list, not
   * its primary results. */
  certified: boolean;
  /** The source of the confirmation (or of the reading that hasn't
   * confirmed anyone yet). */
  sourceName: string | null;
}

/** GET /api/politicians/house-districts: a state's House districts by
 *  county, on the lines of the Congress in office (the ones its sitting
 *  members were elected on). `available` is false when no bundled file
 *  holds that Congress's lines; `districts` is then empty. */
export interface HouseDistrictsByCounty {
  state: string;
  congress: number;
  available: boolean;
  /** `places`: the cities, towns and communities in the district on the
   * same lines (null when no place list holds them). */
  districts: { district: number; counties: string[]; places?: string[] | null }[];
  /** The lookup folder holding these lines' shapes ("congress-119"; a
   *  state that kept its map keeps an earlier Congress's folder), null
   *  when none can be named yet. */
  lookupLines?: string | null;
  /** Where that folder is served (the bundled shapes or a data refresh's
   *  build); null when no build holds it yet. */
  lookupBase?: string | null;
}
