import Link from "@/components/Link";
import Footer from "@/components/layout/Footer";
import Navbar from "@/components/layout/Navbar";
import PageMasthead from "@/components/layout/PageMasthead";
import SectionTabs from "@/components/layout/SectionTabs";
import ShareSectionButton from "@/components/share/ShareSectionButton";
import { ShareSubjectProvider } from "@/components/share/ShareSubjectContext";
import BoxGrid from "@/components/shared/BoxGrid";
import ScrollRegion from "@/components/shared/ScrollRegion";
import RecordBox from "@/components/shared/RecordBox";
import { SourceLine } from "@/components/shared/Type";
import { monthHref, monthLabel } from "@/lib/congress";
import { BOXED_CONTROL, INLINE_LINK } from "@/lib/controlStyles";
import { yearHref } from "@/lib/routes";
import { shareMetaAttrs } from "@/lib/shareImage";
import { TYPE } from "@/lib/typeStyles";
import type { YearReview, YearReviewBox, YearReviewRow } from "@/types/yearReview";

function Rows({ rows }: { rows: YearReviewRow[] }) {
  return (
    <ul className="flex flex-col">
      {rows.map((r) => (
        <li
          key={`${r.href} ${r.label}`}
          className="border-b border-white/[0.09] py-2 last:border-b-0"
        >
          {r.href === null ? (
            <span className="text-body text-ink-hi">{r.label}</span>
          ) : r.href.startsWith("/") ? (
            <Link href={r.href} className={INLINE_LINK}>
              {r.label}
            </Link>
          ) : (
            <a href={r.href} className={INLINE_LINK}>
              {r.label}
            </a>
          )}
          {r.text && <span className="block text-body text-ink">{r.text}</span>}
          {r.note && <span className={`block ${TYPE.small}`}>{r.note}</span>}
        </li>
      ))}
    </ul>
  );
}

/** Rows a reader came for are on the box, up to a quarter's top stories; a
 *  long list (every new law) is behind its "More". */
const SHOWN_ROWS = 9;

function Box({ box, source, asOf }: { box: YearReviewBox; source: string; asOf: string }) {
  const long = box.rows.length > SHOWN_ROWS;
  return (
    <RecordBox
      id={box.id}
      share={box.id}
      attrs={shareMetaAttrs({ source, asOf })}
      kicker={box.kicker}
      title={box.title}
      dek={box.dek}
      figure={box.figure}
      links={box.link ? [box.link] : undefined}
      below={
        <>
          {box.rows.length > 0 && !long && <Rows rows={box.rows} />}
          <div className="mt-2">
            <ShareSectionButton label={box.kicker} />
          </div>
        </>
      }
      more={long ? { label: box.more, children: <Rows rows={box.rows} /> } : null}
    />
  );
}

function Months({ months }: { months: YearReview["months"] }) {
  const cell = "py-1.5 pr-3 text-right tabular-nums";
  return (
    <section aria-labelledby="months-heading">
      <h2 id="months-heading" className={`${TYPE.section} border-b-2 border-ink-hi pb-1.5`}>
        Congress, month by month
      </h2>
      <ScrollRegion label="Days in session and record votes by month">
        <table className="mt-2 w-full max-w-3xl text-left text-small">
          <caption className="sr-only">Days in session and record votes by month</caption>
          <thead>
            <tr>
              <td />
              <th scope="colgroup" colSpan={2} className={`${TYPE.label} pr-3 text-right`}>
                Senate
              </th>
              <th scope="colgroup" colSpan={2} className={`${TYPE.label} pr-3 text-right`}>
                House
              </th>
            </tr>
            <tr className="border-b border-white/25">
              <th scope="col" className={`${TYPE.small} py-1 pr-3`}>
                Month
              </th>
              {["senate", "house"].map((c) =>
                ["Days", "Votes"].map((label) => (
                  <th
                    key={`${c}-${label}`}
                    scope="col"
                    className={`${TYPE.small} py-1 pr-3 text-right`}
                  >
                    {label}
                  </th>
                ))
              )}
            </tr>
          </thead>
          <tbody>
            {months.map((m) => (
              <tr key={m.month} className="border-b border-white/[0.09]">
                <th scope="row" className={`${TYPE.small} py-1.5 pr-3`}>
                  <Link href={monthHref(`${m.month}-01`)} className={INLINE_LINK}>
                    {monthLabel(m.month).replace(/ \d{4}$/, "")}
                  </Link>
                </th>
                <td className={cell}>{m.senate.daysInSession}</td>
                <td className={cell}>{m.senate.recordVotes}</td>
                <td className={cell}>{m.house.daysInSession}</td>
                <td className={cell}>{m.house.recordVotes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollRegion>
    </section>
  );
}

export default function YearReviewView({
  review,
  pageUrl,
}: {
  review: YearReview;
  pageUrl: string;
}) {
  const others = review.years.filter((y) => y !== review.year);
  return (
    <div className="min-h-screen bg-surface-base font-sans text-ink-hi">
      <Navbar />
      <main id="main-content" tabIndex={-1} className="px-4 pb-16 pt-[var(--header-clearance)]">
        <div className="mx-auto max-w-6xl">
          <SectionTabs section="action" active="year" />
          <PageMasthead
            className="mb-6"
            eyebrow="Action Center · the year on the record"
            title={review.title}
          >
            <p>{review.sentence}</p>
            {review.status && <p className="mt-1 text-body text-ink-min">{review.status}</p>}
          </PageMasthead>
          <ShareSubjectProvider
            subject={{
              title: review.title,
              url: pageUrl,
              source: review.groups.map((g) => g.source).join("; "),
              asOf: review.throughDay,
            }}
          >
            <div className="flex flex-col gap-12">
              {review.groups.map((g) => (
                <div key={g.id}>
                  <BoxGrid columns={2} label={g.label} labelId={`${g.id}-heading`}>
                    {g.boxes.map((b) => (
                      <Box key={b.id} box={b} source={g.source} asOf={review.throughDay} />
                    ))}
                  </BoxGrid>
                  <SourceLine className="mt-3">Source: {g.source}.</SourceLine>
                </div>
              ))}
              <Months months={review.months} />
              {others.length > 0 && (
                <nav aria-label="Other years" className="flex flex-wrap items-center gap-2">
                  <span className={TYPE.small}>Other years</span>
                  {others.map((y) => (
                    <Link
                      key={y}
                      href={yearHref(y)}
                      className={`inline-flex min-h-11 items-center border px-4 text-small tabular-nums ${BOXED_CONTROL.unselected}`}
                    >
                      {y}
                    </Link>
                  ))}
                </nav>
              )}
            </div>
          </ShareSubjectProvider>
        </div>
      </main>
      <Footer />
    </div>
  );
}
