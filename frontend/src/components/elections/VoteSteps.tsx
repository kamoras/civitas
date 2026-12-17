import type { VoteStep, VoteTask, VoterCalendar } from "@/types/election";
import { safeHref } from "@/lib/formatting";
import { INLINE_LINK } from "@/lib/controlStyles";
import { countdownText } from "@/components/elections/VoterCalendar";
import RecordFigure from "@/components/shared/RecordFigure";
import type { CountdownFigure } from "@/types/figure";
import { TYPE } from "@/lib/typeStyles";

/** The verb on each step's button. No two share a label (WCAG 2.4.6). */
export const STEP_LABEL: Record<VoteTask, string> = {
  check_registration: "Check your registration",
  register: "Register to vote",
  sample_ballot: "See your sample ballot",
  polling_place: "Find your polling place",
  mail_ballot: "Vote early or by mail",
};

/** A step's label: the task's verb, except a sample ballot in a state whose
 *  election authority publishes none statewide, which says who does and
 *  why the button opens a directory of local offices (backend
 *  `sample_ballot_office`). */
export function stepLabel(step: VoteStep): string {
  if (step.task === "sample_ballot" && !step.isStateSpecific && step.localOffice) {
    return `Your ${step.localOffice} publishes sample ballots: find your ${step.localOffice} election office`;
  }
  return STEP_LABEL[step.task];
}

/** Where the step goes, printed under its label: the host, then whose
 *  page it is ("pa.gov · Pennsylvania Department of State"), or, for a
 *  fallback, the federal or national directory it is. */
function destination(step: VoteStep): string {
  if (step.task === "sample_ballot" && !step.isStateSpecific && !step.localOffice) {
    return `your county election office, through ${step.sourceName ?? "USAGov"}`;
  }
  return [step.host, step.sourceName].filter(Boolean).join(" · ");
}

function deadlineText(step: VoteStep): string | null {
  const d = step.deadline;
  if (!d) return null;
  const left =
    d.status === "open" ? countdownText({ status: "open", countdown: d.countdown }) : null;
  return left ? `${d.sentence} · ${left}` : d.sentence;
}

/** A step whose site turns away the nightly link check: said, with the
 *  national fallback beside it. Never worked around (AGENTS.md section 7). */
function Unconfirmed({ step, className }: { step: VoteStep; className: string }) {
  const fallbackHref = step.fallback ? safeHref(step.fallback.url) : null;
  if (!step.unconfirmed || !fallbackHref || !step.fallback) return null;
  return (
    <p className={`${className} wrap-anywhere`}>
      This site doesn&apos;t allow automated checks, so we can&apos;t confirm it&apos;s up. If it
      doesn&apos;t open, use{" "}
      <a
        href={fallbackHref}
        target="_blank"
        rel="noopener noreferrer"
        className={INLINE_LINK}
        aria-label={`${step.fallback.host}: ${stepLabel(step)} through ${step.fallback.sourceName} (opens in new tab)`}
      >
        {step.fallback.host} <span aria-hidden="true">↗</span>
      </a>
    </p>
  );
}

/** A step link's name: its visible text, number included, in the order
 *  it is shown, then what the eye gets from the page around it. The
 *  visible text must be in it whole, or a speech-input user saying what
 *  they see can't click it (WCAG 2.5.3, axe's label-content-name-mismatch;
 *  axe 4.14 reads the aria-hidden number as visible text). */
function stepAriaLabel(step: VoteStep, n: number, deadline: string | null): string {
  return `Step ${n}: ${stepLabel(step)}: ${destination(step)}${deadline ? `. ${deadline}` : ""}${step.unconfirmed ? ". Unconfirmed" : ""} (opens in new tab)`;
}

function Step({ step, n }: { step: VoteStep; n: number }) {
  const label = stepLabel(step);
  const href = safeHref(step.url ?? "");
  const deadline = deadlineText(step);
  const closed = step.deadline?.status === "closed";
  const where = destination(step);
  const body = (
    <>
      <span aria-hidden="true" className="w-6 shrink-0 font-mono text-dek text-ink-lo">
        {n}
      </span>{" "}
      <span className="min-w-0 flex-1 wrap-anywhere">
        <span className={`${TYPE.boxTitle} block`}>{label}</span>{" "}
        {where && <span className="block text-small text-ink-lo">{where}</span>}{" "}
        {deadline && (
          <span
            className={`block text-small font-semibold ${closed ? "text-ink-lo" : "text-signal-amber"}`}
          >
            {deadline}
          </span>
        )}
      </span>
      {href && (
        <span aria-hidden="true" className="shrink-0 text-ink-lo">
          ↗
        </span>
      )}
    </>
  );
  return (
    <li className="min-w-0 border border-white/15 bg-surface">
      {href ? (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={stepAriaLabel(step, n, deadline)}
          className="flex min-h-[52px] items-start gap-3 px-4 py-3 hover:bg-white/[0.04] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {body}
        </a>
      ) : (
        // A state with no voter registration: said, with no link to follow.
        <div className="flex min-h-[52px] items-start gap-3 px-4 py-3">{body}</div>
      )}
      <Unconfirmed
        step={step}
        className="border-t border-white/[0.09] px-4 py-2 pl-[52px] text-small text-ink-lo"
      />
    </li>
  );
}

/**
 * Above the ballot: the state's official sample-ballot lookup as the one
 * button, then the next voter deadline in one line with a jump to every
 * step and the full calendar, after the contests. The ballot lookup leads
 * because a reader who couldn't find it clicked registration instead
 * (#1123); registration is left out here so the two can't be confused
 * again (it is in the steps and the deadline line). Its link, liveness
 * wording and fallback are the steps' own. Every date stays quoted with its
 * rule and source in the calendar below (AGENTS.md section 7).
 */
export function VoteStepsLead({
  calendar,
  steps,
}: {
  calendar: VoterCalendar | null | undefined;
  steps: VoteStep[] | null | undefined;
}) {
  const hasSteps = !!steps?.length;
  const ballotStep = steps?.find((s) => s.task === "sample_ballot") ?? null;
  const ballotHref = ballotStep ? safeHref(ballotStep.url ?? "") : null;
  const read = calendar && !calendar.unread ? calendar : null;
  const next = read?.next ?? null;
  const passed = !!read && !next && read.items.length > 0;
  if (!hasSteps && !calendar) return null;
  const left = next ? countdownText(next) : null;
  const soon =
    next?.status === "open" && (next.countdown === "today" || next.countdown === "tomorrow");
  const figure: CountdownFigure | null =
    next?.status === "open" && next.daysLeft != null
      ? { type: "countdown", closes: next.closesOn, daysLeft: next.daysLeft, caption: "" }
      : null;
  const jump = (
    <a
      href={hasSteps ? "#vote-steps" : "#voter-deadlines"}
      // Inline, in the sentence: as an inline-flex box it would not wrap
      // at 200% text on a 320px screen.
      className="text-small font-semibold text-ink-hi underline underline-offset-2 [overflow-wrap:anywhere] hover:text-phos"
    >
      {hasSteps ? "Your vote, step by step, and every deadline" : "Every voter deadline"}
      <span aria-hidden="true">&nbsp;↓</span>
    </a>
  );
  return (
    <div data-testid="vote-steps-lead" className="mb-4">
      {ballotStep && ballotHref && (
        <div className="mb-2">
          <a
            href={ballotHref}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="ballot-lookup"
            aria-label={`${stepLabel(ballotStep)}. Opens ${destination(ballotStep)}${
              ballotStep.unconfirmed ? ". Unconfirmed" : ""
            } (opens in new tab)`}
            className="flex min-h-11 w-full items-center gap-3 bg-phos px-4 py-2 text-surface-base hover:bg-phos-mid focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 sm:w-fit"
          >
            <span className="min-w-0 flex-1 wrap-anywhere">
              <span className={`${TYPE.kickerToned} block`}>{stepLabel(ballotStep)}</span>{" "}
              <span className="block text-small">Opens {destination(ballotStep)}</span>
            </span>
            <span aria-hidden="true">↗</span>
          </a>
          <Unconfirmed step={ballotStep} className="mt-1 text-small text-ink-lo" />
        </div>
      )}
      {/* The next deadline in one line (#1160's form), with the days left
          as a figure beside it: the backend's count, on the state's clock.
          Every deadline stays quoted with its rule and source in the
          calendar the link leads to (AGENTS.md section 7). */}
      <div
        className={`flex items-center gap-3 border border-white/30 border-l-4 bg-surface px-3 py-2 ${
          soon ? "border-l-signal-orange" : "border-l-ink-hi"
        }`}
      >
        {figure && (
          <div className="w-16 shrink-0">
            <RecordFigure f={figure} size="box" />
          </div>
        )}
        <p className="min-w-0 text-small">
          {next && (
            <span className="text-ink-hi">
              Next deadline: {next.sentence}
              {!figure && left && (
                <span className="font-semibold text-signal-amber"> · {left}</span>
              )}
              .{" "}
            </span>
          )}
          {passed && (
            <span className="text-ink-hi">Every voter deadline for this election has passed. </span>
          )}
          {jump}
        </p>
      </div>
    </div>
  );
}

/**
 * "Your vote, step by step": one official link per voting task, in the
 * order a voter does them, each naming where it goes and carrying its
 * deadline. Every link is checked nightly (backend
 * pipeline/fetch/ballot_lookup.py); nothing about the visitor is asked or
 * sent (AGENTS.md section 8).
 */
export default function VoteSteps({ steps, stateName }: { steps: VoteStep[]; stateName: string }) {
  if (steps.length === 0) return null;
  return (
    <section id="vote-steps" aria-labelledby="vote-steps-heading" className="mb-6 min-w-0">
      <h2 id="vote-steps-heading" className={`${TYPE.section} border-t-[3px] border-ink-hi pt-2`}>
        Your vote, step by step
      </h2>
      <p className="mb-3 mt-1 text-small text-ink-lo">
        Each button opens an official site for {stateName}, named under it.
      </p>
      <ol className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {steps.map((s, i) => (
          <Step key={s.task} step={s} n={i + 1} />
        ))}
      </ol>
      <p className="mt-3 text-body text-ink-lo">
        This page is research, not your official ballot. Your sample ballot also lists county, city
        and local questions this page leaves out.
      </p>
    </section>
  );
}
