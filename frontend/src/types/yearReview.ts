import type { StatFigure } from "./figure";

/** GET /api/year/{year} (backend services/year_review.py). Every line and
 *  figure is the backend's; the page only draws them. */
export interface YearReviewRow {
  /** Null for a row that is only a count. */
  href: string | null;
  label: string;
  text: string;
  note: string;
}

export interface YearReviewBox {
  id: string;
  kicker: string;
  title: string;
  dek: string;
  figure: StatFigure | null;
  link: { href: string; label: string } | null;
  rows: YearReviewRow[];
  /** What the box's "More" holds, when it has rows. */
  more: string;
}

export interface YearReview {
  year: number;
  title: string;
  /** False while the year runs, or its last sittings' records are due. */
  finished: boolean;
  throughDay: string;
  /** Why the figures can still move; null once finished. */
  status: string | null;
  sentence: string;
  groups: { id: string; label: string; source: string; boxes: YearReviewBox[] }[];
  months: {
    month: string;
    senate: { daysInSession: number; recordVotes: number };
    house: { daysInSession: number; recordVotes: number };
  }[];
  tiles: { value: string; label: string }[];
  /** Every year with a page, newest first. */
  years: number[];
}
