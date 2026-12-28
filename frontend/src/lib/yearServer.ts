import { fetchRecord } from "@/lib/ssrPayload";
import type { YearReview } from "@/types/yearReview";

const BACKEND = process.env.BACKEND_URL || "http://backend:8000";

/** The address's year, or null for anything that isn't four digits. */
export function parseYear(segment: string | null): number | null {
  return segment && /^[1-9]\d{3}$/.test(segment) ? Number(segment) : null;
}

/** The year in a sentence or two for a card or a search result, which are read
 *  away from the page: a year still running, or still being counted, says so. */
export function yearSummary(review: Pick<YearReview, "status" | "sentence">): string {
  return [review.status, review.sentence].filter(Boolean).join(" ");
}

/** The year "The year" opens (backend latest_year), or null before any. */
export async function fetchLatestYear(): Promise<number | null> {
  const latest = await fetchRecord<{ year: number | null }>(
    `${BACKEND}/api/year`,
    { next: { revalidate: 300 } },
    "year"
  );
  return latest?.year ?? null;
}

/** A year's page, or null when no day of it is on record. An outage throws
 *  (fetchRecord), so a shared link isn't answered with a 404. */
export async function fetchYear(segment: string): Promise<YearReview | null> {
  const year = parseYear(segment);
  if (year === null) return null;
  return fetchRecord<YearReview>(
    `${BACKEND}/api/year/${year}`,
    { next: { revalidate: 300 } },
    "title",
    "groups",
    "months",
    "years"
  );
}
