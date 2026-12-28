import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ActionPage from "./page";
import { ActionInitialProvider } from "./ActionInitial";
import { fetchActionIssues, fetchOpenComments } from "@/lib/api";
import type { ActionIssue, ActionIssuesResponse } from "@/types/action";

/* The tab bar writes every tab's URL through the History API, the issues
   tab included. A bare /action entry is what Next's client router cache
   later hands an in-app <Link href="/action"> back with (AGENTS.md,
   "Client-side URL state"), so the issues tab must name itself. */

/* useSearchParams follows the address bar the way Next's does: Next patches
   pushState/replaceState and listens for popstate, then re-renders every
   useSearchParams consumer with the new search. A mock that only read
   window.location on renders the page happened to do anyway could not see
   the page's own writes coming back — which is the trap under test. */
const nav = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((l) => l());
  const subscribe = (l: () => void) => {
    listeners.add(l);
    window.addEventListener("popstate", l);
    return () => {
      listeners.delete(l);
      window.removeEventListener("popstate", l);
    };
  };
  return { notify, subscribe };
});
vi.mock("next/navigation", async () => {
  const React = await import("react");
  return {
    useSearchParams: () => {
      const search = React.useSyncExternalStore(nav.subscribe, () => window.location.search);
      return React.useMemo(() => new URLSearchParams(search), [search]);
    },
    usePathname: () => window.location.pathname,
    useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  };
});
vi.mock("@/lib/api", () => ({
  fetchActionIssues: vi.fn(() => new Promise(() => {})),
  fetchOpenComments: vi.fn(() => new Promise(() => {})),
}));
vi.mock("@/components/layout/Navbar", () => ({ default: () => <header /> }));
vi.mock("@/components/layout/Footer", () => ({ default: () => <footer /> }));
vi.mock("@/components/BackToTop", () => ({ default: () => null }));
vi.mock("@/components/action/ShareButtons", () => ({ default: () => null }));
/* An in-app <Link> to this same route: a soft navigation, which in Next is a
   history push the page did not make. */
function softLink(href: string, label: string) {
  return (
    <a
      href={href}
      onClick={(e) => {
        e.preventDefault();
        window.history.pushState(null, "", href);
        nav.notify();
      }}
    >
      {label}
    </a>
  );
}
vi.mock("./TimelineTab", () => ({
  default: ({ year, onSelectYear }: { year: number | null; onSelectYear: (y: number) => void }) => (
    <div>
      <p>timeline</p>
      <p>archive year {year ?? "current"}</p>
      <button onClick={() => onSelectYear(2026)}>Open 2026</button>
      {softLink("/action?date=2026-09-01", "Sept 1 entry")}
    </div>
  ),
}));
vi.mock("./MonitorsTab", () => ({ default: () => <p>monitors</p> }));

const DATES = ["2026-09-28", "2026-09-20", "2026-09-01"];
const LATEST = DATES[0];

function issueFor(date: string, slot: "a" | "b" | "c"): ActionIssue {
  const tag = date === LATEST ? "latest" : date;
  return {
    id: Number(date.replaceAll("-", "")) * 10 + slot.charCodeAt(0),
    publicId: `pub-${slot}-${tag}`,
    date,
    firstSurfaced: date,
    rank: slot.charCodeAt(0) - 96,
    title: `Issue ${slot} of ${date}`,
    summary: `Summary ${slot}`,
    facts: [],
    factSources: [],
    newFacts: [],
    actions: [],
    sourceUrls: [],
    sourceNames: [],
    policyAreas: [],
    relatedBills: [],
    relatedExploreDocs: [],
    relatedSenators: [],
    concernedCount: 0,
    notPriorityCount: 0,
    isTrending: false,
    status: "confirmed",
    sourceType: null,
  } as unknown as ActionIssue;
}

const scrolls = vi.fn();
beforeEach(() => {
  scrolls.mockClear();
  Element.prototype.scrollIntoView = scrolls;
  const push = History.prototype.pushState;
  const replace = History.prototype.replaceState;
  vi.spyOn(window.history, "pushState").mockImplementation(function (this: History, ...a) {
    push.apply(window.history, a);
    nav.notify();
  });
  vi.spyOn(window.history, "replaceState").mockImplementation(function (this: History, ...a) {
    replace.apply(window.history, a);
    nav.notify();
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(fetchActionIssues).mockImplementation(() => new Promise(() => {}));
  window.history.replaceState(null, "", "/");
});

describe("a seat-flip issue's developing disclosure", () => {
  function serveCount(countOfficial: boolean) {
    const count = (slot: "a" | "b"): ActionIssue =>
      ({
        ...issueFor(LATEST, slot),
        title: `Democrat leads race ${slot} in the count the state lists as official, in a seat Republicans hold`,
        status: "developing",
        sourceType: "election_results",
        countOfficial,
        countAsOf: `${LATEST}T02:00:00Z`,
      }) as ActionIssue;
    vi.mocked(fetchActionIssues).mockImplementation((() =>
      Promise.resolve({
        date: LATEST,
        availableDates: DATES,
        generatedAt: `${LATEST}T12:00:00Z`,
        issues: [count("a"), count("b")],
      })) as unknown as typeof fetchActionIssues);
  }

  async function disclosures() {
    window.history.replaceState(null, "", "/action?tab=issues");
    render(<ActionPage />);
    // Every box shows its disclosure, without opening its "More".
    return screen.findAllByText(/broader news coverage has not yet confirmed/);
  }

  it("says an official count is official, on the top issue and on the next", async () => {
    serveCount(true);
    const shown = await disclosures();
    expect(shown).toHaveLength(2);
    for (const p of shown) {
      expect(p.textContent).toMatch(/which the state lists as official/);
      expect(p.textContent).not.toMatch(/not final/);
    }
  });

  it("says a count that is not official is not final", async () => {
    serveCount(false);
    const shown = await disclosures();
    expect(shown).toHaveLength(2);
    for (const p of shown) expect(p.textContent).toMatch(/which is not final/);
  });
});

describe("the list beside the top issue", () => {
  it("doesn't call a seat flip from another day one of 'this day's'", async () => {
    const flip = {
      ...issueFor("2026-09-29", "b"),
      status: "developing",
      sourceType: "election_results",
    } as ActionIssue;
    vi.mocked(fetchActionIssues).mockImplementation((() =>
      Promise.resolve({
        date: LATEST,
        availableDates: DATES,
        generatedAt: `${LATEST}T12:00:00Z`,
        issues: [issueFor(LATEST, "a"), flip],
      })) as unknown as typeof fetchActionIssues);
    window.history.replaceState(null, "", "/action?tab=issues");
    render(<ActionPage />);
    expect(await screen.findByRole("heading", { level: 2, name: /^Issues/ })).toHaveTextContent(
      /^Issues$/
    );
  });
});

describe("the masthead's freshness line", () => {
  it("names the last check and, apart, the last story change", async () => {
    const now = new Date();
    const yesterday = new Date(now.getTime() - 24 * 3600 * 1000);
    vi.mocked(fetchActionIssues).mockImplementation((() =>
      Promise.resolve({
        date: LATEST,
        availableDates: DATES,
        checkedAt: now.toISOString(),
        generatedAt: yesterday.toISOString(),
        issues: [issueFor(LATEST, "a")],
      })) as unknown as typeof fetchActionIssues);
    window.history.replaceState(null, "", "/action?tab=issues");
    render(<ActionPage />);
    const line = await screen.findByText(/^Checked /);
    expect(line.textContent).toMatch(
      /^Checked \d{1,2}:\d{2}.* · stories updated [A-Z][a-z]{2} \d{1,2}, /
    );
  });
});

describe("issue boxes", () => {
  function serve() {
    vi.mocked(fetchActionIssues).mockImplementation((() =>
      Promise.resolve({
        date: LATEST,
        availableDates: DATES,
        generatedAt: `${LATEST}T12:00:00Z`,
        issues: [issueFor(LATEST, "a"), issueFor(LATEST, "b")],
      })) as unknown as typeof fetchActionIssues);
  }

  it("opens and scrolls to the box a deep link names, and only that one", async () => {
    serve();
    window.history.replaceState(null, "", "/action?tab=issues&issue=pub-b-latest");
    render(<ActionPage />);
    const box = (await screen.findByRole("heading", { name: /Issue b/ })).closest("article")!;
    expect(box.querySelector("details")!.open).toBe(true);
    const top = screen.getByRole("heading", { name: /Issue a/ }).closest("article")!;
    expect(top.querySelector("details")!.open).toBe(false);
    await vi.waitFor(() => expect(scrolls).toHaveBeenCalled());
  });

  it("writes ?issue= when a reader opens a box's More", async () => {
    serve();
    window.history.replaceState(null, "", "/action?tab=issues");
    render(<ActionPage />);
    const box = (await screen.findByRole("heading", { name: /Issue b/ })).closest("article")!;
    await userEvent.click(box.querySelector("summary")!);
    await vi.waitFor(() => expect(window.location.search).toContain("issue=pub-b-latest"));
  });

  it("draws an open comment period as a box with a countdown and the abstract behind More", async () => {
    serve();
    vi.mocked(fetchOpenComments).mockResolvedValue([
      {
        id: 7,
        key: "2026-12345",
        title: "Optional Practical Training Fees",
        firstSentence: "This rule proposes new fees.",
        summary: "This rule proposes new fees for Optional Practical Training.",
        commentWindow: {
          opened: "2026-09-01",
          closes: "2026-11-09",
          totalDays: 69,
          daysLeft: 19,
          elapsedPercent: 72,
          marks: [
            {
              id: "elapsed",
              label: "Comment period",
              shown: "50 of 69 days gone",
              context: "opened Sep 1, 2026, closes Nov 9, 2026",
            },
          ],
        },
        agencyName: "Homeland Security Department",
        agencySlug: null,
        commentsCloseOn: "2026-11-09",
        commentUrl: "https://www.regulations.gov/x",
        docType: "proposed_rule",
        date: "2026-09-01",
      },
    ]);
    window.history.replaceState(null, "", "/action?tab=issues");
    render(<ActionPage />);
    const box = (
      await screen.findByRole("heading", { name: "Optional Practical Training Fees" })
    ).closest("article")!;
    expect(within(box).getByRole("group", { name: /^Comment period, 19 days left/ })).toBeTruthy();
    expect(box.textContent).toMatch(/19/);
    expect(
      screen.getByRole("link", { name: "Comment on Optional Practical Training Fees" })
    ).toBeInTheDocument();
    expect(box.querySelector("details")!.textContent).toMatch(/new fees for Optional/);
  });
});

describe("the latest day, as the server read it", () => {
  const latest = {
    date: LATEST,
    availableDates: DATES,
    generatedAt: `${LATEST}T12:00:00Z`,
    issues: [issueFor(LATEST, "a"), issueFor(LATEST, "b")],
  } as unknown as ActionIssuesResponse;

  it("lists today's issues from the first render, without asking again", () => {
    window.history.replaceState(null, "", "/action");
    render(
      <ActionInitialProvider value={latest}>
        <ActionPage />
      </ActionInitialProvider>
    );
    expect(screen.getByText(`Issue a of ${LATEST}`)).toBeInTheDocument();
    expect(fetchActionIssues).not.toHaveBeenCalled();
  });

  it("still reads another day in the browser", () => {
    window.history.replaceState(null, "", "/action?date=2026-09-20");
    render(
      <ActionInitialProvider value={latest}>
        <ActionPage />
      </ActionInitialProvider>
    );
    expect(fetchActionIssues).toHaveBeenCalledWith("2026-09-20");
    expect(screen.queryByText(`Issue a of ${LATEST}`)).toBeNull();
  });
});

describe("the Archive's year", () => {
  it("is read from the address bar, and written to it", async () => {
    window.history.replaceState(null, "", "/action?tab=timeline");
    render(<ActionPage />);
    expect(await screen.findByText("archive year current")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Open 2026" }));
    expect(window.location.search).toBe("?tab=timeline&year=2026");
  });

  it("opens a past year's link on that year, and ignores one that is no year", async () => {
    window.history.replaceState(null, "", "/action?tab=timeline&year=2026");
    const { unmount } = render(<ActionPage />);
    expect(await screen.findByText("archive year 2026")).toBeInTheDocument();
    unmount();
    window.history.replaceState(null, "", "/action?tab=timeline&year=abc");
    render(<ActionPage />);
    expect(await screen.findByText("archive year current")).toBeInTheDocument();
  });
});
