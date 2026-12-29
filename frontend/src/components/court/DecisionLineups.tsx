import type { Court } from "@/types/court";
import { awaitingVotesLine, partialTermsLine, splitLabel, termsPhrase } from "@/lib/court";
import ChartReadout from "@/components/shared/ChartReadout";
import { MARK_ATTR } from "@/types/readout";
import { TYPE } from "@/lib/typeStyles";

// Lopsided splits light, close ones dark, in the order the API gives
// them; a split past the end takes the darkest. Each shade is a theme
// variable (globals.css --split-1..6: on paper the lightest steps sit a
// little darker, so the lopsided bars still show against the page). Text on
// the first three is a fixed near-black, on the rest a fixed near-white:
// both clear 4.5:1 on their shade in both themes (court.test.ts).
export const SPLIT_SHADES = [1, 2, 3, 4, 5, 6].map((k) => `var(--split-${k})`);
export const DARK_TEXT_SHADES = 3;
export const DARK_TEXT = "#0E0C0A";
export const LIGHT_TEXT = "#F2EEE7";
// A segment narrower than this leaves its label to the table.
const MIN_LABEL_SHARE = 0.12;

export function shade(i: number): { background: string; color: string } {
  const k = Math.min(i, SPLIT_SHADES.length - 1);
  return { background: SPLIT_SHADES[k], color: k < DARK_TEXT_SHADES ? DARK_TEXT : LIGHT_TEXT };
}

/**
 * How the Court split, term by term: one bar per term, each segment a
 * split (9–0 … 5–4) sized by its share of the term's cases. Each segment
 * reads its split, count and share on hover, tap and the keyboard, in the
 * API's words; the table under them is the same counts in rows.
 */
export default function DecisionLineups({ court }: { court: Court }) {
  const { splits, terms } = court.lineups;
  if (terms.length === 0) return null;
  const notCounted = [partialTermsLine(court), awaitingVotesLine(court)].filter(Boolean).join(" ");
  return (
    <div className="flex flex-col gap-4">
      <h3 className={TYPE.boxTitle}>How the Court split, by term</h3>
      {notCounted && <p className="max-w-prose text-small text-ink-lo">{notCounted}</p>}
      <div className="flex flex-col gap-2">
        <ChartReadout
          label="How the Court split, by term"
          marks={terms.flatMap((t) => t.marks ?? [])}
          startId={terms.at(-1)?.marks?.[0]?.id}
          className="flex flex-col gap-2"
        >
          {terms.map((t) => (
            <div key={t.term} className="flex items-center gap-3">
              <span className="w-12 shrink-0 font-mono text-small text-ink-lo">{t.term}</span>
              <div className="flex h-7 flex-1 gap-0.5">
                {splits.map((s, i) => {
                  const count = t.counts[s] ?? 0;
                  if (!count) return null;
                  // The API's width; from an older one, the counts' (drawing only).
                  const width = t.shares?.[s] ?? (100 * count) / t.cases;
                  return (
                    <span
                      key={s}
                      {...{ [MARK_ATTR]: `${t.term}-${s}` }}
                      className="@container flex items-center justify-center overflow-hidden font-mono text-small"
                      style={{ ...shade(i), width: `${width}%` }}
                    >
                      {/* Shown only where the segment is wide enough for it, a
                        container query in rem, so it follows the text size:
                        on a phone, and at 200% text, labels were cut off
                        mid-figure ("7–2 · 1"). The table below has them. */}
                      {width >= MIN_LABEL_SHARE * 100 && (
                        <span className="hidden whitespace-nowrap @min-[5.5rem]:inline">
                          {`${splitLabel(s)} · ${count}`}
                        </span>
                      )}
                    </span>
                  );
                })}
              </div>
            </div>
          ))}
        </ChartReadout>
        <div
          aria-hidden="true"
          className="flex flex-wrap gap-x-4 gap-y-1 pl-[3.75rem] font-mono text-small text-ink-lo"
        >
          {splits.map((s, i) => (
            <span key={s} className="inline-flex items-center gap-1.5">
              <span className="h-3 w-3" style={{ background: shade(i).background }} />
              {splitLabel(s)}
            </span>
          ))}
        </div>
      </div>

      {/* A row per split, a column per term: the splits vary with the record,
        and eight of them as columns ran past a phone's width. */}
      <table className="w-full border-collapse text-small">
        <caption className="mb-1 text-left text-small text-ink-lo">
          Orally argued cases decided in {termsPhrase(terms.map((t) => t.term))}, by the
          Court&apos;s vote (majority&ndash;dissent). A count of 8 or fewer justices is a case a
          justice sat out.
        </caption>
        <thead>
          <tr className="border-b border-white/15 font-mono text-small text-ink-min">
            <th scope="col" className="py-1.5 pr-2 text-left font-normal">
              Vote
            </th>
            {terms.map((t) => (
              <th key={t.term} scope="col" className="py-1.5 pl-2 text-right font-normal">
                {t.term}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {splits.map((s) => (
            <tr key={s} className="border-b border-white/[0.07] font-mono tabular-nums">
              <th scope="row" className="py-1.5 pr-2 text-left font-normal text-ink">
                {splitLabel(s)}
              </th>
              {terms.map((t) => (
                <td key={t.term} className="py-1.5 pl-2 text-right text-ink">
                  {t.counts[s] ?? 0}
                </td>
              ))}
            </tr>
          ))}
          <tr className="font-mono tabular-nums">
            <th scope="row" className="py-1.5 pr-2 text-left font-normal text-ink-hi">
              All cases
            </th>
            {terms.map((t) => (
              <td key={t.term} className="py-1.5 pl-2 text-right text-ink-hi">
                {t.cases}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}
