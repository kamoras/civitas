import type { Court, CourtJustice, CourtPair } from "@/types/court";

/** A split as the Court's tally reads it: "6-3" from the API is "6–3". */
export function splitLabel(split: string): string {
  return split.replace("-", "–");
}

/** What a count of splits leaves out: "11 more decided cases of the 2025
 *  term aren't counted: no source has entered their votes yet." Null when
 *  it leaves out nothing. */
export function awaitingVotesLine(court: Pick<Court, "lineups">): string | null {
  const short = court.lineups.terms.filter((t) => t.awaitingVotes);
  const n = short.reduce((sum, t) => sum + (t.awaitingVotes ?? 0), 0);
  if (n === 0) return null;
  const terms = termsPhrase(short.map((t) => t.term));
  return `${n} more decided ${n === 1 ? "case" : "cases"} of ${terms} ${
    n === 1 ? "isn't" : "aren't"
  } counted: no source has entered ${n === 1 ? "its" : "their"} votes yet.`;
}

/** The terms every count leaves out, one sentence each: "The 2024 term is
 *  left out: 13 of its decided cases have votes on record and 43 don't
 *  yet." Null when none is. */
export function partialTermsLine(court: Pick<Court, "record">): string | null {
  const partial = court.record.partialTerms ?? [];
  if (partial.length === 0) return null;
  return partial
    .map(
      (p) =>
        `The ${p.term} term is left out: ${p.cases} of its decided cases ${
          p.cases === 1 ? "has" : "have"
        } votes on record and ${p.awaitingVotes} don't yet.`
    )
    .join(" ");
}

/** The terms a record covers, in words: "the 2025 term", "the 2023 to 2025
 *  terms" (consecutive), "the 2022 and 2025 terms", "the 2021, 2023 and
 *  2025 terms". Never "the last four terms": a window can include a term
 *  with no decisions yet. */
export function termsPhrase(terms: number[]): string {
  const t = [...new Set(terms)].sort((a, b) => a - b);
  if (t.length === 0) return "";
  if (t.length === 1) return `the ${t[0]} term`;
  const consecutive = t.every((y, i) => i === 0 || y === t[i - 1] + 1);
  if (consecutive) return `the ${t[0]} to ${t[t.length - 1]} terms`;
  return `the ${t.slice(0, -1).join(", ")} and ${t[t.length - 1]} terms`;
}

/** A Martin-Quinn position, signed with a true minus: "+0.52", "−1.84". */
export function signedPosition(x: number): string {
  return `${x >= 0 ? "+" : "−"}${Math.abs(x).toFixed(2)}`;
}

/** The surname a lineup and the heatmap label a justice by: the API's
 *  last name without a suffix ("Smith, Jr." is "Smith"). */
export function surname(j: Pick<CourtJustice, "lastName" | "name">): string {
  const last = (j.lastName || j.name).split(",")[0].trim();
  return last || j.name;
}

/** Each pair once, looked up either way round. */
export function pairLookup(pairs: CourtPair[]): (a: string, b: string) => CourtPair | null {
  const map = new Map<string, CourtPair>();
  for (const p of pairs) {
    map.set(`${p.a}|${p.b}`, p);
    map.set(`${p.b}|${p.a}`, p);
  }
  return (a, b) => map.get(`${a}|${b}`) ?? null;
}

/** The heatmap's scale: from the lowest share shown, rounded down to ten,
 *  to 100. A fixed floor would spend most of the ramp on shares no pair
 *  has. */
export function heatDomain(pairs: CourtPair[]): [number, number] {
  if (pairs.length === 0) return [0, 100];
  const low = Math.min(...pairs.map((p) => p.share));
  return [Math.min(90, Math.floor(low / 10) * 10), 100];
}

// The ramp's ends are theme variables (globals.css --heat-low and
// --heat-high): paper to a mid teal in the light theme, carbon to a dark
// teal in the dark, each end under the heading ink at 4.5:1 or more, so
// every cell's value label passes WCAG AA whatever its shade (court.test.ts
// checks both themes).
export const HEAT_LOW = "var(--heat-low)";
export const HEAT_HIGH = "var(--heat-high)";

/** A cell's background for `share` on the domain: a straight line between
 *  the ramp's ends. More agreement is more teal; the value label carries
 *  the figure itself, so colour is never the only encoding. */
export function heatColor(share: number, [lo, hi]: [number, number]): string {
  const t = hi > lo ? Math.max(0, Math.min(1, (share - lo) / (hi - lo))) : 1;
  return `color-mix(in srgb, ${HEAT_HIGH} ${Math.round(t * 100)}%, ${HEAT_LOW})`;
}

/** Where a position falls on an axis from `lo` to `hi`, as a percentage. */
export function axisAt(x: number, lo: number, hi: number): number {
  return hi > lo ? ((Math.max(lo, Math.min(hi, x)) - lo) / (hi - lo)) * 100 : 50;
}

/** The line's axis: every estimate and interval, padded to whole numbers
 *  and always including 0, so the left-right midpoint of the scale shows. */
export function positionDomain(justices: CourtJustice[]): [number, number] {
  const xs = justices.flatMap((j) =>
    j.mq ? [j.mq.position, j.mq.low ?? j.mq.position, j.mq.high ?? j.mq.position] : []
  );
  if (xs.length === 0) return [-1, 1];
  return [Math.min(0, Math.floor(Math.min(...xs))), Math.max(0, Math.ceil(Math.max(...xs)))];
}

/** The Court page's address, for the section table and every link. */
export const COURT_HREF = "/court";

/** What every figure on the Court page is read from. */
export const COURT_SOURCES = "Supreme Court Database; Oyez; Martin-Quinn scores";

/** The page's lead, from the API's counts: the share of decisions that
 *  were unanimous (most readers expect the Court to split on most cases),
 *  and how many turned on one vote. Null with nothing stored. */
export function courtLead(
  court: Pick<Court, "record">
): { figure: string; headline: string; detail: string } | null {
  const r = court.record;
  if (r.cases === 0) return null;
  const terms = termsPhrase(r.terms);
  return {
    figure: `${r.unanimousPct}%`,
    headline: `of the Court's decisions in ${terms} were unanimous.`,
    detail: `${r.unanimous} of ${r.cases} orally argued cases${
      r.awaitingVotes ? " with votes on record" : ""
    } had no dissent. ${r.oneVote} ${
      r.oneVote === 1 ? "was" : "were"
    } decided by a single vote (${r.oneVotePct}%).`,
  };
}

/** Where the current term stands, so an empty new term reads as what it
 *  is: the term has begun and nothing is decided yet. A term is named for
 *  the October it opens and decides most cases the next spring, so the
 *  line says so: "the 2026 term has no decisions" beside decisions dated
 *  June 2026 read as a contradiction. */
export function currentTermLine(court: Pick<Court, "currentTerm" | "record">): string {
  const { term, decided } = court.currentTerm;
  if (decided > 0)
    return `The ${term} term, which opened in October ${term}: ${decided} ${
      decided === 1 ? "decision" : "decisions"
    } so far.`;
  const opened = `The ${term} term opened in October ${term} and has no decision on record yet`;
  const last = court.record.terms[court.record.terms.length - 1];
  return last
    ? `${opened}; the latest decisions are from the ${last} term, which ran from October ${last} into ${last + 1}.`
    : `${opened}.`;
}
