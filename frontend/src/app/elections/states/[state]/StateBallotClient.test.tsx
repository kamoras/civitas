import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import StateBallotClient from "./StateBallotClient";
import type { RaceWithCandidates, StateBallot, VoteStep } from "@/types/election";

vi.mock("@/lib/api", () => ({
  // The seat map is not shown (out of the campaign, or not built): no lines.
  fetchMapSeats: vi.fn().mockResolvedValue(null),
  fetchTownsForState: vi.fn().mockResolvedValue([]),
  fetchTownBallot: vi.fn(),
}));
vi.mock("@/components/layout/Navbar", () => ({ default: () => <header /> }));
vi.mock("@/components/layout/Footer", () => ({ default: () => <footer /> }));
vi.mock("@/components/BackToTop", () => ({ default: () => null }));
vi.mock("@/components/elections/DistrictMap", () => ({ default: () => null }));

// jsdom doesn't implement scrollIntoView — the app code's real, correct
// call to it (deep-linking/expand-to-district) just has nothing to call
// in this environment.
Element.prototype.scrollIntoView = vi.fn();
vi.mock("@/components/elections/CoverageFeed", async () => {
  const actual = await vi.importActual<typeof import("@/components/elections/CoverageFeed")>(
    "@/components/elections/CoverageFeed"
  );
  return { ...actual, default: () => <div /> };
});

function candidate(overrides: Partial<RaceWithCandidates["candidates"][number]>) {
  return {
    id: "c1",
    name: "Jane Doe",
    party: "DEM",
    confirmed: true,
    incumbentChallenge: null as string | null,
    candidateStatus: "C" as string | null,
    hasRaisedFunds: true,
    contributions: null as number | null,
    cashOnHand: null as number | null,
    lastFinancialsSync: null as string | null,
    incumbentRecord: null,
    ...overrides,
  };
}

function houseRace(overrides: Partial<RaceWithCandidates> = {}): RaceWithCandidates {
  return {
    id: "2026-HOUSE-OH-1",
    cycleYear: 2026,
    office: "H",
    state: "OH",
    district: 1,
    isSpecial: false,
    pvi: -3,
    pviLevel: "district",
    candidateSource: "filers",
    counties: ["Hamilton County (part)"],
    candidates: [
      candidate({
        id: "dem1",
        name: "Greg Lindqvist",
        party: "DEM",
        incumbentChallenge: "I",
        cashOnHand: 3_610_213,
      }),
      candidate({ id: "rep1", name: "Eric Conway", party: "REP", cashOnHand: 474_156 }),
    ],
    ...overrides,
  };
}

function ballot(overrides: Partial<StateBallot> = {}): StateBallot {
  return {
    state: "OH",
    cycleYear: 2026,
    electionDate: "2026-11-03",
    electionType: "general",
    primaryDate: null,
    ballotBasis: {
      basis: "filers",
      primaryPassed: null,
      daysSincePrimary: null,
      supersededByPrimary: false,
    },
    statePvi: 6,
    senateRaces: [],
    nextSenateElection: null,
    houseRaces: [houseRace()],
    coverage: [],
    measures: [],
    measureCoverage: {
      status: "not_yet_covered",
      sourceName: null,
      checkedAt: null,
      lastAttemptAt: null,
    },
    statewideRaces: [],
    statewideCoverage: { status: "not_yet_covered", sourceName: null, checkedAt: null },
    stateLegRaces: [],
    judicialRaces: [],
    judicialCoverage: { status: "not_yet_covered", checkedAt: null, sourceName: null },
    officialLookup: {
      url: "https://www.usa.gov/election-office",
      label: "Find your election office",
      sourceName: "USA.gov",
      isStateSpecific: false,
      verifiedAt: null,
    },
    omits: [],
    ...overrides,
  };
}

/** Opens a contest from its box's title (the office) and returns the
 * drawer to query inside; every assertion about the detail is scoped to
 * the dialog. */
async function openContest(name: RegExp) {
  const grid = screen.getByTestId("ballot-contests");
  const heading = within(grid)
    .getAllByRole("heading")
    .find((h) => name.test(h.textContent ?? ""));
  if (!heading) throw new Error(`No contest box titled ${name}`);
  await userEvent.click(within(heading).getByRole("button"));
  return within(screen.getByRole("dialog"));
}

describe("the ballot page", () => {
  it("offers the state's own feed, with no account, under the title", () => {
    const b = ballot();
    render(<StateBallotClient ballot={b} />);
    const name = b.stateName ?? b.state;
    const head = document.querySelector<HTMLElement>("main header")!;
    expect(
      within(head).getByRole("link", { name: `Follow ${name} without an account` })
    ).toHaveAttribute("href", `/feed/states/${b.state}.xml`);
    expect(within(head).getByRole("link", { name: "about feeds" })).toHaveAttribute(
      "href",
      "/feeds"
    );
    expect(within(head).getByText("A research tool, not an official ballot.")).toBeTruthy();
    // Said once: the page no longer draws a phone copy and a desktop copy.
    expect(screen.getAllByText("A research tool, not an official ballot.")).toHaveLength(1);
  });

  it("lays the ballot out as contest boxes, federal first, with no drawer open", () => {
    render(<StateBallotClient ballot={ballot({ nextSenateElection: null })} />);
    const grid = within(screen.getByTestId("ballot-contests"));
    expect(grid.getByRole("heading", { level: 2, name: "Contests" })).toBeInTheDocument();
    const titles = grid.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(titles[0]).toBe("U.S. Representative");
    expect(titles.at(-1)).toBe("News coverage");
    // What the page leaves out follows, one line, listed in the phone's "On
    // this page" bar (which needs the id and the label on one element).
    const omits = document.getElementById("not-on-this-page")!;
    expect(omits).toHaveAttribute("data-section", "Not on this page");
    expect(omits.querySelector("details")).toBeTruthy();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps a contest box compact: names in view, money and commands behind More", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          houseRaces: [
            houseRace({
              candidates: [candidate({ id: "d", name: "A Dem", party: "DEM", contributions: 5e5 })],
            }),
          ],
        })}
      />
    );
    const box = screen
      .getByRole("heading", { name: "U.S. Representative" })
      .closest("article") as HTMLElement;
    const more = box.querySelector("details")!;
    expect(more.open).toBe(false);
    // The name is in view, outside the disclosure; the money is inside it.
    const names = within(box).getAllByText("A Dem");
    expect(names.some((n) => !more.contains(n))).toBe(true);
    expect(more).toHaveTextContent(/raised/);
    expect(within(more).getByRole("button", { name: /Research this race/ })).toBeTruthy();
  });

  it("says what the lists are in one line each above the contests, the rest behind More", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          ballotBasis: {
            basis: "nominees",
            primaryPassed: true,
            daysSincePrimary: 70,
            supersededByPrimary: false,
          },
          rankedChoice: true,
        })}
      />
    );
    for (const id of ["ballot-nominees", "ranked-choice"]) {
      const note = screen.getByTestId(id);
      expect(note.tagName).toBe("DETAILS");
      expect((note as HTMLDetailsElement).open).toBe(false);
      expect(
        note.compareDocumentPosition(screen.getByTestId("ballot-contests")) &
          Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
    }
  });

  it("works on an older API without boxes: each contest keeps its own label", () => {
    render(<StateBallotClient ballot={ballot({ boxes: undefined, nextSenateElection: null })} />);
    expect(screen.queryByRole("region", { name: "This ballot" })).not.toBeInTheDocument();
    expect(
      within(screen.getByTestId("ballot-contests")).getByText(/2-year term/)
    ).toBeInTheDocument();
  });

  it("names federal offices one way everywhere", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          senateRaces: [
            houseRace({ id: "2026-SEN-OH", office: "S", district: null, counties: null }),
          ],
        })}
      />
    );
    expect(screen.getAllByText("U.S. Senator").length).toBeGreaterThan(0);
    expect(screen.getAllByText("U.S. Representative").length).toBeGreaterThan(0);
    expect(screen.queryByText(/United States Senator/)).not.toBeInTheDocument();
  });

  it("draws the backend's boxes for the ballot's shape, each with its figure", () => {
    const stat = (value: number, caption: string, text?: string) => ({
      type: "stat" as const,
      value,
      caption,
      ...(text ? { text } : {}),
    });
    render(
      <StateBallotClient
        ballot={ballot({
          ballotBasis: {
            basis: "nominees",
            primaryPassed: true,
            daysSincePrimary: 70,
            supersededByPrimary: false,
          },
          boxes: {
            contestCount: 6,
            summary: [
              {
                key: "candidates",
                kicker: "Who is on it",
                title: "10 federal candidates, 4 with a voting record in Congress",
                dek: "Nominees from the August 11, 2026 primary results.",
                figure: stat(10, "candidates"),
              },
              {
                key: "lean",
                kicker: "Usual vote",
                title: "Ohio leans R+5",
                dek: "Not a forecast.",
                figure: stat(5, "statewide lean", "R+5"),
              },
            ],
            contests: {
              house: { dek: "2 districts; each voter has one.", figure: stat(2, "districts") },
            },
          },
        })}
      />
    );
    const grid = within(screen.getByRole("region", { name: "This ballot" }));
    expect(grid.getByRole("img", { name: "10 candidates." })).toBeInTheDocument();
    // Each figure's sentence is behind "More".
    expect(
      grid.getByText("Nominees from the August 11, 2026 primary results.").closest("details")
    ).toBeTruthy();
    expect(grid.getByRole("img", { name: "R+5 statewide lean." })).toBeInTheDocument();
    // The lists' basis is said above the ballot; the figures follow the
    // contests, so the ballot stays near the top.
    const contestsGrid = screen.getByTestId("ballot-contests");
    const follows = (a: Node, b: Node) =>
      !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(follows(screen.getByTestId("ballot-nominees"), contestsGrid)).toBe(true);
    expect(follows(contestsGrid, screen.getByRole("region", { name: "This ballot" }))).toBe(true);
    // A contest's line and count are the backend's too.
    const contests = within(screen.getByTestId("ballot-contests"));
    expect(contests.getByText("2 districts; each voter has one.")).toBeInTheDocument();
    expect(contests.getByRole("img", { name: "2 districts." })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Everyone on OH's ballot, and who is behind them"
    );
  });

  it("says loudly, above the ballot, when the lists are filers for a decided primary", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          ballotBasis: {
            basis: "filers",
            primaryPassed: true,
            daysSincePrimary: 40,
            supersededByPrimary: true,
          },
        })}
      />
    );
    const notice = screen.getByTestId("ballot-superseded");
    expect(
      notice.compareDocumentPosition(screen.getByTestId("ballot-contests")) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it("shows a candidate the state certified even with no FEC activity", () => {
    // North Carolina's Libertarian Senate nominee: on the certified
    // ballot, no funds, not a statutory candidate — once filed away under
    // "other filers".
    render(
      <StateBallotClient
        ballot={ballot({
          houseRaces: [
            houseRace({
              candidateSource: "confirmed",
              candidates: [
                candidate({ id: "d", name: "A Dem", party: "DEM" }),
                candidate({
                  id: "l",
                  name: "Shannon Bly",
                  party: "LIB",
                  confirmed: true,
                  candidateStatus: "N",
                  hasRaisedFunds: false,
                }),
              ],
            }),
          ],
        })}
      />
    );
    const box = screen.getByTestId("ballot-contests");
    expect(within(box).getAllByText("Shannon Bly").length).toBeGreaterThan(0);
  });

  it("leads with the next voter deadline in one line, the full calendar after the ballot", () => {
    const deadline = {
      kind: "registration" as const,
      method: "online" as const,
      basis: null,
      label: "Online registration",
      rule: "Up to 8 days before Election Day.",
      date: "2026-10-26",
      endDate: null,
      time: null,
      endTime: null,
      daysBefore: 8,
      countedDate: "2026-10-26",
      adjustment: null,
      status: "open" as const,
      daysLeft: 6,
      countdown: "6 days",
      sentence: "Online registration closes Oct 26",
      closesOn: "2026-10-26",
      source: {
        publisher: "Secretary of State",
        url: "https://sos.example.gov",
        type: "official" as const,
      },
      verification: { status: "verified" as const, checkedOn: "2026-10-13" },
    };
    render(
      <StateBallotClient
        ballot={ballot({
          voterCalendar: {
            timeZone: "America/New_York",
            localToday: "2026-10-20",
            note: null,
            next: deadline,
            registrationSummary: "Online registration closes Oct 26 (6 days left).",
            items: [deadline],
          },
        })}
      />
    );
    const lead = screen.getByTestId("vote-steps-lead");
    expect(lead).toHaveTextContent("Next deadline: Online registration closes Oct 26.");
    expect(within(lead).getByRole("img", { name: "6 days left." })).toBeInTheDocument();
    expect(within(lead).getByRole("link", { name: /Every voter deadline/ })).toHaveAttribute(
      "href",
      "#voter-deadlines"
    );
    const ballotColumns = screen.getByTestId("ballot-contests");
    expect(
      lead.compareDocumentPosition(ballotColumns) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    // Every deadline, with its rule and source, still on the page: after
    // the contests, so the ballot is in a phone's first screen.
    const section = screen.getByRole("region", { name: /Voter deadlines/ });
    expect(section).toHaveTextContent("Online registration closes Oct 26 (6 days left).");
    expect(
      ballotColumns.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it("keeps the list of what this page does not cover in view", () => {
    render(<StateBallotClient ballot={ballot({ omits: ["County and municipal offices"] })} />);
    expect(screen.getAllByText("County and municipal offices").length).toBeGreaterThan(0);
  });

  it("leads with one button per voting task; a walled step says so and gives the backup", () => {
    const step = (task: VoteStep["task"], over: Partial<VoteStep> = {}): VoteStep => ({
      task,
      url: `https://my.arizona.vote/${task}`,
      host: "my.arizona.vote",
      sourceName: "Arizona Secretary of State",
      isStateSpecific: true,
      unconfirmed: false,
      fallback: null,
      deadline: null,
      ...over,
    });
    render(
      <StateBallotClient
        ballot={ballot({
          state: "AZ",
          stateName: "Arizona",
          voteSteps: [
            step("check_registration", {
              unconfirmed: true,
              fallback: {
                url: "https://www.nass.org/can-i-vote/voter-registration-status",
                sourceName: "Can I Vote (National Association of Secretaries of State)",
                host: "nass.org",
              },
            }),
            step("register"),
            step("sample_ballot"),
            step("polling_place"),
            step("mail_ballot"),
          ],
        })}
      />
    );
    const own = screen.getByRole("link", {
      name: /^Step 1: Check your registration: my\.arizona\.vote/,
    });
    expect(own).toHaveAttribute("href", "https://my.arizona.vote/check_registration");
    expect(screen.getByText(/This site doesn't allow automated checks/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /: Check your registration through Can I Vote/ })
    ).toHaveAttribute("href", "https://www.nass.org/can-i-vote/voter-registration-status");
    // The page's one register link is the step's.
    expect(screen.getAllByRole("link", { name: /^Step \d: Register/ })).toHaveLength(1);
    expect(screen.queryByText(/Official voter lookup/)).not.toBeInTheDocument();
    // The sample-ballot lookup is a button above the ballot (#1123), and
    // the register link is not beside it.
    const lookup = screen.getByTestId("ballot-lookup");
    expect(lookup).toHaveAttribute("href", "https://my.arizona.vote/sample_ballot");
    expect(
      lookup.compareDocumentPosition(screen.getByTestId("ballot-contests")) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      within(screen.getByTestId("vote-steps-lead")).queryByRole("link", { name: /^Register/ })
    ).not.toBeInTheDocument();
  });

  it("gives a verified lookup no caveat", () => {
    render(<StateBallotClient ballot={ballot()} />);
    expect(screen.queryAllByText(/This site doesn't allow automated checks/)).toHaveLength(0);
  });
});

describe("the contest drawer", () => {
  const twoContests = () =>
    ballot({
      senateRaces: [houseRace({ id: "2026-SEN-OH", office: "S", district: null, counties: null })],
    });

  it("opens a contest's research and closes with Escape", async () => {
    render(<StateBallotClient ballot={twoContests()} />);
    const drawer = await openContest(/U\.S\. Senator/);
    expect(drawer.getByRole("heading", { name: "U.S. Senator" })).toBeInTheDocument();
    expect(drawer.getByRole("tab", { name: "Money" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens as a sheet from the bottom of a phone's screen, closed by a tap above it", async () => {
    // Mobile spec P7: a phone's contest research covered the whole screen.
    render(<StateBallotClient ballot={twoContests()} />);
    await openContest(/U\.S\. Senator/);
    const dialog = screen.getByRole("dialog");
    expect(dialog.className).toMatch(/\bh-\[85svh\]/);
    expect(dialog.className).toMatch(/\blg:h-full\b/);
    const backdrop = screen.getByRole("button", {
      name: "Close and return to the ballot",
      hidden: true,
    });
    expect(backdrop.className).not.toMatch(/\bhidden\b/);
    await userEvent.click(backdrop);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("walks the ballot in order with Next and Previous", async () => {
    render(<StateBallotClient ballot={twoContests()} />);
    const drawer = await openContest(/U\.S\. Senator/);
    expect(drawer.getByText(/Section 1 of/)).toBeInTheDocument();
    await userEvent.click(drawer.getByRole("button", { name: "U.S. Representative\u00a0→" }));
    expect(
      within(screen.getByRole("dialog")).getByRole("heading", { name: "U.S. Representative" })
    ).toBeInTheDocument();
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "←\u00a0U.S. Senator" })
    );
    expect(
      within(screen.getByRole("dialog")).getByRole("heading", { name: "U.S. Senator" })
    ).toBeInTheDocument();
  });

  it("links a member of the other chamber running here, as what they are now", async () => {
    const senate = houseRace({
      id: "2026-SEN-OH",
      office: "S",
      district: null,
      counties: null,
      candidates: [
        candidate({ id: "dem1", name: "Greg Lindqvist", party: "DEM" }),
        candidate({
          id: "rep1",
          name: "Eric Conway",
          party: "REP",
          memberRecord: { id: "eric-conway", score: 61, chamber: "house", seat: "OH-2" },
        }),
      ],
    });
    render(<StateBallotClient ballot={ballot({ senateRaces: [senate] })} />);
    const drawer = await openContest(/U\.S\. Senator/);
    expect(
      drawer.getByRole("link", { name: /House member, OH-2 · where this member stands/ })
    ).toHaveAttribute("href", "/politicians/eric-conway");
    await userEvent.click(drawer.getByRole("tab", { name: "Record" }));
    expect(
      drawer.getByRole("link", { name: /House member, OH-2 · record and peers/ })
    ).toHaveAttribute("href", "/politicians/eric-conway");
    // Never worded as this seat's incumbent.
    expect(drawer.queryByText(/Incumbent/)).toBeNull();
    expect(drawer.getAllByText("not linked")).toHaveLength(1);
  });

  it("switches a race's research with the arrow keys", async () => {
    render(<StateBallotClient ballot={twoContests()} />);
    const drawer = await openContest(/U\.S\. Senator/);
    drawer.getByRole("tab", { name: "Money" }).focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(drawer.getByRole("tab", { name: "Record" })).toHaveAttribute("aria-selected", "true");
    // "Not linked", never "no scorecard": the API links only an
    // unambiguously matched incumbent, so an unlinked candidate can still
    // be a member of Congress with one.
    expect(drawer.getAllByText("not linked")).toHaveLength(2);
    expect(drawer.queryByText(/no scorecard|has a Civitas scorecard/i)).toBeNull();
    expect(
      drawer.getByText("No one in this race is linked to a member's record on Civitas.")
    ).toBeInTheDocument();
  });

  it("opens the race a #race-{id} link names, and can still be closed", async () => {
    // The bug this guards against: "nothing chosen yet" (defer to the
    // URL) and "closed" were once the same value, so a contest a link had
    // opened could never be closed.
    window.history.replaceState(null, "", "/elections/states/OH#race-2026-HOUSE-OH-1");
    render(<StateBallotClient ballot={ballot()} />);
    const drawer = within(screen.getByRole("dialog"));
    expect(drawer.getByRole("heading", { name: "U.S. Representative" })).toBeInTheDocument();
    await userEvent.click(drawer.getByRole("button", { name: "All contests" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    window.history.replaceState(null, "", "/");
  });

  it("opens a #race- link reached by in-app navigation, once the URL is this page's", async () => {
    // A soft navigation renders the new page BEFORE Next commits its URL:
    // the first render still sees the page the reader came from.
    window.history.replaceState(null, "", "/elections");
    render(<StateBallotClient ballot={ballot()} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    // Next commits the URL (pushState: no event of its own); the page picks
    // it up on its next look.
    await act(async () => {
      window.history.pushState(null, "", "/elections/states/OH#race-2026-HOUSE-OH-1");
      await new Promise((r) => requestAnimationFrame(() => r(null)));
    });
    const drawer = within(await screen.findByRole("dialog"));
    expect(drawer.getByRole("heading", { name: "U.S. Representative" })).toBeInTheDocument();
    window.history.replaceState(null, "", "/");
  });

  it("latches the page's own URL, not the hash of the page it came from", async () => {
    // Came from another page that had a #race- hash of its own.
    window.history.replaceState(null, "", "/elections/states/GA#race-2026-HOUSE-OH-1");
    render(<StateBallotClient ballot={ballot()} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await act(async () => {
      window.history.pushState(null, "", "/elections/states/OH");
      await new Promise((r) => requestAnimationFrame(() => r(null)));
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    window.history.replaceState(null, "", "/");
  });
});

describe("U.S. Representative", () => {
  const twoDistricts = (overrides: Partial<StateBallot> = {}) =>
    ballot({
      ...overrides,
      houseRaces: [
        houseRace({ id: "d1", district: 1 }),
        houseRace({
          id: "d2",
          district: 2,
          counties: [
            "Hamilton County (part)",
            "Butler County",
            "Warren County",
            "Clermont County",
            "Clinton County",
          ],
          candidates: [
            candidate({ id: "dem2", name: "Second District Dem", party: "DEM", cashOnHand: 1000 }),
            candidate({ id: "rep2", name: "Second District Rep", party: "REP", cashOnHand: 900 }),
          ],
        }),
      ],
    });

  it("offers every district from the ballot itself, no address needed", async () => {
    render(<StateBallotClient ballot={twoDistricts()} />);
    const box = screen.getByTestId("ballot-contests");
    expect(within(box).getByRole("button", { name: "District 1" })).toBeInTheDocument();
    expect(within(box).getByRole("button", { name: "District 2" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Select your district")).not.toBeInTheDocument();
  });

  it("lists each district's leading matchup in the picker", async () => {
    render(<StateBallotClient ballot={twoDistricts()} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getByText("Greg Lindqvist (I)")).toBeInTheDocument();
    expect(drawer.getByText("Second District Dem")).toBeInTheDocument();
  });

  it("shows a district's lean in the picker and on a picked district during the campaign", async () => {
    render(<StateBallotClient ballot={twoDistricts()} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getAllByText("D+3").length).toBe(2);
    await userEvent.click(drawer.getByRole("button", { name: /Second District Dem/ }));
    expect(within(screen.getByRole("dialog")).getByText("D+3")).toBeInTheDocument();
    window.location.hash = "";
  });

  it("marks a sitting member on new lines as a sitting member, never the new district's incumbent", async () => {
    render(<StateBallotClient ballot={twoDistricts({ newDistrictLines: true })} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getByText("Greg Lindqvist (sitting member)")).toBeInTheDocument();
    expect(drawer.queryByText(/\(I\)/)).not.toBeInTheDocument();
    await userEvent.click(drawer.getByRole("button", { name: /Greg Lindqvist/ }));
    const research = within(screen.getByRole("dialog"));
    expect(research.getByText("Sitting member")).toBeInTheDocument();
    expect(research.queryByText("Incumbent")).not.toBeInTheDocument();
    window.location.hash = "";
  });

  it("marks a sitting member on a single new-lines seat's ballot box the same way", () => {
    render(<StateBallotClient ballot={ballot({ newDistrictLines: true })} />);
    const box = screen.getByTestId("ballot-contests");
    expect(within(box).getAllByText("Sitting member").length).toBeGreaterThan(0);
    expect(within(box).queryByText("Incumbent")).not.toBeInTheDocument();
  });

  it("keeps INCUMBENT on a state's old lines", () => {
    render(<StateBallotClient ballot={ballot()} />);
    const box = screen.getByTestId("ballot-contests");
    expect(within(box).getAllByText("Incumbent").length).toBeGreaterThan(0);
  });

  it("opens a picked district's research with its full county list", async () => {
    render(<StateBallotClient ballot={twoDistricts()} />);
    const box = screen.getByTestId("ballot-contests");
    await userEvent.click(within(box).getByRole("button", { name: "District 2" }));
    const drawer = within(screen.getByRole("dialog"));
    expect(
      drawer.getByText(
        "Covers: Hamilton County (part), Butler County, Warren County, Clermont County, Clinton County"
      )
    ).toBeInTheDocument();
    expect(window.location.hash).toBe("#race-d2");
    await userEvent.click(drawer.getByRole("button", { name: "← Pick another district" }));
    expect(within(screen.getByRole("dialog")).getByText("Greg Lindqvist (I)")).toBeInTheDocument();
    window.location.hash = "";
  });

  it("flags a district's PVI as statewide when no district-level crosswalk data exists", async () => {
    render(
      <StateBallotClient ballot={ballot({ houseRaces: [houseRace({ pviLevel: "state" })] })} />
    );
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getByText("(statewide)")).toBeInTheDocument();
  });

  it("does not flag PVI as statewide when real district-level data exists", async () => {
    render(<StateBallotClient ballot={ballot()} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.queryByText("(statewide)")).not.toBeInTheDocument();
  });

  it("never colours a statewide stand-in as the district's own lean", async () => {
    render(
      <StateBallotClient
        ballot={ballot({ houseRaces: [houseRace({ pvi: 6, pviLevel: "state" })] })}
      />
    );
    const drawer = await openContest(/U\.S\. Representative/);
    const lean = drawer.getByText("R+6");
    expect(lean).not.toHaveClass("text-signal-red");
    expect(lean).toHaveClass("text-ink-lo");
  });

  it("colours a district's own lean", async () => {
    render(<StateBallotClient ballot={ballot({ houseRaces: [houseRace({ pvi: 6 })] })} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getByText("R+6")).toHaveClass("text-signal-red");
  });

  const fourDistricts = (overrides: Partial<StateBallot> = {}) =>
    ballot({
      houseRaces: [1, 2, 3, 4].map((d) =>
        houseRace({
          id: `d${d}`,
          district: d,
          counties: [`County ${d}`],
          pvi: 6,
          pviLevel: "state",
        })
      ),
      ...overrides,
    });

  it("offers house.gov and a candidate's name where the lines are unchanged", async () => {
    render(<StateBallotClient ballot={fourDistricts()} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(drawer.getAllByRole("link", { name: /house\.gov/ }).length).toBeGreaterThan(0);
    expect(
      drawer.getByLabelText("Filter districts by city, town, county, candidate or district number")
    ).toBeInTheDocument();
  });

  it("never sends a reader on new lines to a lookup by representative", async () => {
    render(
      <StateBallotClient
        ballot={fourDistricts({
          state: "TX",
          stateName: "Texas",
          newDistrictLines: true,
          officialLookup: {
            url: "https://teamrv-mvp.sos.texas.gov/MVP/mvp.do",
            label: "Texas voter portal",
            sourceName: "Texas Secretary of State",
            isStateSpecific: true,
            verifiedAt: null,
          },
        })}
      />
    );
    const drawer = await openContest(/U\.S\. Representative/);
    // house.gov answers for the district today's member holds.
    expect(drawer.queryByRole("link", { name: /house\.gov/ })).not.toBeInTheDocument();
    expect(drawer.getByText(/new congressional district lines/)).toBeInTheDocument();
    // Campaign wording, addressed to someone who is about to vote.
    expect(drawer.getByText(/new congressional district lines/).closest("p")).toHaveTextContent(
      /^You vote in exactly one of these\. Texas has drawn new congressional district lines since your current representative was elected, so your district may not be the one they were elected in, and lookups/
    );
    expect(drawer.getByText(/new congressional district lines/).closest("p")).not.toHaveTextContent(
      /this year/
    );
    expect(
      drawer.getByText(/lookups by representative can answer for the old map, not these lines/)
    ).toBeInTheDocument();
    // The state's own lookup does know the new lines.
    expect(
      drawer.getByRole("link", { name: "Texas voter portal (opens in new tab)" })
    ).toHaveAttribute("href", "https://teamrv-mvp.sos.texas.gov/MVP/mvp.do");
    const input = drawer.getByLabelText(
      "Filter districts by city, town, county or district number"
    );
    await userEvent.type(input, "zzz");
    expect(
      drawer.getByText(/Try the name of your city, town or county, or a district number/)
    ).toBeInTheDocument();
    expect(drawer.queryByText(/surname/)).not.toBeInTheDocument();
    // Never an address field.
    expect(drawer.queryByLabelText(/address|zip/i)).not.toBeInTheDocument();
  });

  it("finds a district by a city or town in it, and says when a city is split", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          houseRaces: [1, 2, 3, 4].map((d) =>
            houseRace({
              id: `d${d}`,
              district: d,
              counties: [`County ${d}`],
              // Rivertown spans districts 2 and 4; Oakdale is whole in 3.
              places: [
                ...(d === 2 || d === 4 ? ["Rivertown city"] : []),
                ...(d === 3 ? ["Oakdale"] : []),
                `Hamlet ${d}`,
              ],
            })
          ),
        })}
      />
    );
    const drawer = await openContest(/U\.S\. Representative/);
    const input = drawer.getByRole("searchbox");
    await userEvent.type(input, "rivertown");
    expect(document.querySelector("[data-place-summary]")).toHaveTextContent(
      /^Rivertown is split between districts 2 and 4/
    );
    expect(drawer.getByRole("status")).toHaveTextContent(
      /2 of 4 districts match rivertown\. Rivertown is split between districts 2 and 4/
    );
    // The row says it matched the city, ahead of its counties.
    expect(drawer.getAllByText(/^Rivertown city, County/)).toHaveLength(2);
    await userEvent.clear(input);
    await userEvent.type(input, "Oakdale");
    expect(document.querySelector("[data-place-summary]")).toHaveTextContent(
      "Oakdale is in district 3."
    );
    // A place nobody lists names no district.
    await userEvent.clear(input);
    await userEvent.type(input, "Elsewhere");
    expect(document.querySelector("[data-place-summary]")).toBeNull();
  });

  it("words new lines around the sitting member on the next cycle's ballot, before Jan 3", async () => {
    // From Nov 18 to Jan 3 the page is on 2028's ballot while the members
    // elected on the old lines still sit: the backend keeps the flag set.
    // "votes on new lines this year" would be false there.
    render(
      <StateBallotClient
        ballot={fourDistricts({
          state: "TX",
          stateName: "Texas",
          cycleYear: 2028,
          electionDate: "2028-11-07",
          newDistrictLines: true,
          houseRaces: [1, 2, 3, 4].map((d) =>
            houseRace({
              id: `2028-HOUSE-TX-${d}`,
              cycleYear: 2028,
              state: "TX",
              district: d,
              counties: [`County ${d}`],
              pvi: 6,
              pviLevel: "district",
            })
          ),
        })}
      />
    );
    const drawer = await openContest(/U\.S\. Representative/);
    const intro = drawer.getByText(/new congressional district lines/).closest("p");
    expect(intro).toHaveTextContent(
      /Texas has drawn new congressional district lines since your current representative was elected, so your district may not be the one they were elected in, and lookups/
    );
    expect(intro).not.toHaveTextContent(/this year/);
    expect(drawer.queryByRole("link", { name: /house\.gov/ })).not.toBeInTheDocument();
  });

  it("links what changed on the new map, and says it per district", async () => {
    const note = {
      predecessorNumber: 2,
      predecessorSharePct: 78,
      sourceCount: 2,
      pviBefore: 3,
      pviAfter: 9,
      unchanged: false,
    };
    const b = fourDistricts({ newDistrictLines: true });
    b.houseRaces = b.houseRaces.map((r) => ({ ...r, redistricting: note }));
    render(<StateBallotClient ballot={b} />);
    expect(
      screen.getAllByRole("link", { name: /what changed/i }).map((a) => a.getAttribute("href"))
    ).toContain("/elections/redistricting/OH");
    const drawer = await openContest(/U\.S\. Representative/);
    await userEvent.click(drawer.getAllByRole("button", { name: /County 1/ })[0]);
    expect(
      drawer.getByText(/Most of this district's residents \(78%\) were in the old 2nd/)
    ).toBeInTheDocument();
  });

  it("links no redistricting page where the lines are unchanged", () => {
    render(<StateBallotClient ballot={fourDistricts()} />);
    expect(screen.queryByRole("link", { name: /What changed/ })).not.toBeInTheDocument();
  });

  it("links no lookup at all on new lines when the state has none of its own", async () => {
    render(<StateBallotClient ballot={fourDistricts({ newDistrictLines: true })} />);
    const drawer = await openContest(/U\.S\. Representative/);
    expect(
      drawer.queryByRole("link", { name: /house\.gov|election office/i })
    ).not.toBeInTheDocument();
  });
});

describe("statewide executive offices", () => {
  const covered = {
    statewideCoverage: {
      status: "covered" as const,
      sourceName: "Rhode Island Board of Elections",
      checkedAt: "2026-09-21T04:08:00.625851Z",
    },
    statewideRaces: [
      {
        office: "governor",
        label: "Governor",
        nominees: [
          { party: "DEM", name: "Helena Buonanno Foulkes" },
          { party: "REP", name: "Aaron C. Guckian" },
        ],
      },
      {
        office: "secretary_of_state",
        label: "Secretary of State",
        nominees: [{ party: "DEM", name: "Gregg M. Amore" }],
      },
    ],
  };

  it("renders each office with its nominees", async () => {
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText("Governor")).toBeInTheDocument();
    expect(drawer.getByText("Helena Buonanno Foulkes")).toBeInTheDocument();
    expect(drawer.getByText("Aaron C. Guckian")).toBeInTheDocument();
    expect(drawer.getByText("Secretary of State")).toBeInTheDocument();
  });

  it("names the source and the date it was checked", async () => {
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    expect(
      drawer.getByText(/Rhode Island Board of Elections · last checked 2026-09-21/)
    ).toBeInTheDocument();
  });

  it("says names from primary results may be incomplete, office by office", async () => {
    // A nomination nobody contested is often not itemised in a results
    // feed at all — Arkansas publishes two of its seven offices that way,
    // and Alabama none of its unopposed nominees — so neither the list of
    // offices nor the names under one may read as exhaustive.
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    expect(
      drawer.getByText(/an office may be missing, or missing a party's nominee/)
    ).toBeInTheDocument();
  });

  it("says what primary results can omit without claiming minor parties never appear", async () => {
    // Ohio's official primary canvass has a Libertarian workbook (William
    // B. Redpath for Senate), so "never include minor-party candidates"
    // would be false there; what primary results genuinely can omit is an
    // unopposed nominee a feed does not itemise, independents (who run in
    // no primary) and a nominee a party named after it (R.C. 3513.31).
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    const caveat = drawer.getByText(/Names come from primary results/);
    expect(caveat.textContent).toMatch(/independent/);
    expect(caveat.textContent).toMatch(/replaced after the primary/);
    expect(caveat.textContent).not.toMatch(/never include/);
  });

  const council = (district: string, towns: string[], name: string) => ({
    office: `executive_council-${district}`,
    label: `Executive Council, District ${district}`,
    officeCode: "executive_council",
    officeLabel: "Executive Council",
    seat: district,
    electedBy: "district" as const,
    areas: towns,
    termYears: 2,
    nominees: [{ party: "REP", name }],
  });

  it("says a district-elected body's voter votes in one seat, and finds it by town", async () => {
    const seats = [
      council("1", ["Albany", "Alexandria"], "Joseph D. Kenney"),
      council("2", ["Acworth", "Concord"], "Tobin Menard"),
      council("3", ["Atkinson"], "Janet Stevens"),
      council("4", ["Allenstown", "Auburn"], "John Stephen"),
    ];
    render(
      <StateBallotClient
        ballot={ballot({ ...covered, statewideRaces: [...covered.statewideRaces, ...seats] })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/Executive Council · 4 seats/)).toBeInTheDocument();
    expect(drawer.getByText(/Each voter votes in one district's seat only/)).toBeInTheDocument();
    fireEvent.change(drawer.getByLabelText(/Filter Executive Council seats/), {
      target: { value: "concord" },
    });
    expect(drawer.getByText("Tobin Menard")).toBeInTheDocument();
    expect(drawer.queryByText("John Stephen")).not.toBeInTheDocument();
  });

  it("offers the town filter it tells the reader to use, however few the seats", async () => {
    const seats = [
      council("1", ["Albany"], "Joseph D. Kenney"),
      council("2", ["Concord"], "Tobin Menard"),
    ];
    render(<StateBallotClient ballot={ballot({ ...covered, statewideRaces: seats })} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/Filter by your town to find yours/)).toBeInTheDocument();
    fireEvent.change(drawer.getByLabelText(/Filter Executive Council seats/), {
      target: { value: "concord" },
    });
    expect(drawer.queryByText("Joseph D. Kenney")).not.toBeInTheDocument();
  });

  it("groups a body's seats in the ballot box, which is shared as an image on its own", () => {
    const seats = [
      council("1", ["Albany"], "Joseph D. Kenney"),
      council("2", ["Concord"], "Tobin Menard"),
    ];
    render(
      <StateBallotClient
        ballot={ballot({ ...covered, statewideRaces: [...covered.statewideRaces, ...seats] })}
      />
    );
    const box = within(screen.getByTestId("ballot-contests"));
    // Governor, Secretary of State and the Council: three offices, not four rows.
    expect(box.getByText(/^3 offices · from primary results$/)).toBeInTheDocument();
    expect(box.getByText(/Executive Council/)).toBeInTheDocument();
    expect(box.getByText(/Each voter votes in their district's seat only/)).toBeInTheDocument();
    expect(box.getByText("District 2")).toBeInTheDocument();
    expect(box.getByText("Tobin Menard")).toBeInTheDocument();
  });

  it("points a district seat with no published towns to the official lookup", async () => {
    const seat = {
      ...council("2", [], "Dennis McCann"),
      office: "public_service_commission-2",
      label: "Public Service Commission, District 2",
      officeCode: "public_service_commission",
      officeLabel: "Public Service Commission",
    };
    render(<StateBallotClient ballot={ballot({ ...covered, statewideRaces: [seat] })} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/Find yours with/)).toBeInTheDocument();
    expect(drawer.getByRole("link", { name: "the official lookup" })).toBeInTheDocument();
  });

  it("says every voter votes for each seat of a statewide-elected body", async () => {
    const seat = {
      ...council("3", [], "Tim Echols"),
      office: "public_service_commission-3",
      label: "Public Service Commission, District 3",
      officeCode: "public_service_commission",
      officeLabel: "Public Service Commission",
      electedBy: "statewide" as const,
    };
    render(<StateBallotClient ballot={ballot({ ...covered, statewideRaces: [seat] })} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/Every voter in the state votes for each seat/)).toBeInTheDocument();
    expect(drawer.queryByText(/one district's seat only/)).not.toBeInTheDocument();
  });

  it("says a certified ballot list is the whole list", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          ...covered,
          statewideCoverage: { ...covered.statewideCoverage, ballotList: true },
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    expect(
      drawer.getByText(/Every candidate on the state's list for the November ballot/)
    ).toBeInTheDocument();
    expect(drawer.queryByText(/missing a party's nominee/)).not.toBeInTheDocument();
  });

  it("says plainly that no money or score exists for these offices", async () => {
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/no federal campaign-finance filings/)).toBeInTheDocument();
  });

  it("states a confirmed absence in words rather than showing nothing", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideRaces: [],
          statewideCoverage: {
            status: "confirmed_none",
            sourceName: "Ohio Secretary of State",
            checkedAt: "2026-09-21T04:08:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    expect(
      drawer.getByText(/No statewide executive offices are on OH's November 3, 2026 ballot/)
    ).toBeInTheDocument();
    expect(drawer.queryByText(/no federal campaign-finance filings/)).not.toBeInTheDocument();
  });

  it("is not a contest at all for a state nobody has checked", () => {
    // The page's "not on this page" list already names these contests as
    // out of scope. An empty contest would repeat that and read as a
    // state that elects nobody.
    render(<StateBallotClient ballot={ballot()} />);
    expect(screen.queryByText("Statewide offices")).not.toBeInTheDocument();
  });

  it("colours nominees by the same party codes federal candidates use", async () => {
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText("Helena Buonanno Foulkes").className).toContain("text-dem-blue");
    expect(drawer.getByText("Aaron C. Guckian").className).toContain("text-rep-red");
  });

  it("names each nominee's party in text, not only in colour", async () => {
    // WCAG 1.4.1: a single unopposed nominee has no opposing colour to be
    // read against.
    render(<StateBallotClient ballot={ballot(covered)} />);
    const drawer = await openContest(/Statewide offices/);
    const sos = drawer.getByText("Gregg M. Amore").closest("span")!.parentElement!;
    expect(sos.textContent).toContain("DEM");
  });

  it("renders an independent nominee without forcing them into a major party", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideCoverage: covered.statewideCoverage,
          statewideRaces: [
            {
              office: "governor",
              label: "Governor",
              nominees: [{ party: "IND", name: "Someone Unaffiliated" }],
            },
          ],
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    const el = drawer.getByText("Someone Unaffiliated");
    expect(el.className).not.toContain("text-dem-blue");
    expect(el.className).not.toContain("text-rep-red");
  });

  it("shows a party with no code as the state printed it, not as OTH", async () => {
    // Real 2026 Vermont general-ballot lines.
    render(
      <StateBallotClient
        ballot={ballot({
          statewideCoverage: covered.statewideCoverage,
          statewideRaces: [
            {
              office: "governor",
              label: "Governor",
              nominees: [
                { party: "OTH", partyLabel: "FREEDOM AND UNITY", name: "DEAN ROY" },
                { party: "REP", partyLabel: null, name: "PHIL SCOTT" },
              ],
            },
          ],
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    const roy = drawer.getByText("DEAN ROY").closest("span")!.parentElement!;
    expect(roy.textContent).toContain("FREEDOM AND UNITY");
    expect(roy.textContent).not.toContain("OTH");
    const scott = drawer.getByText("PHIL SCOTT").closest("span")!.parentElement!;
    expect(scott.textContent).toContain("REP");
  });

  it("shows a non-partisan candidate as non-partisan, not as a party code", async () => {
    // North Dakota's real 2026 Superintendent of Public Instruction line.
    render(
      <StateBallotClient
        ballot={ballot({
          statewideCoverage: covered.statewideCoverage,
          statewideRaces: [
            {
              office: "school_superintendent",
              label: "Superintendent of Public Instruction",
              nominees: [{ party: "N", partyLabel: "Nonpartisan", name: "Levi Bachmeier" }],
            },
          ],
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    const row = drawer.getByText("Levi Bachmeier").closest("span")!.parentElement!;
    expect(row.textContent).toContain("Nonpartisan");
    expect(row.textContent).not.toContain("IND");
  });
});

describe("state legislature", () => {
  const legislature = {
    stateLegRaces: [
      {
        chamber: "upper",
        label: "State Senate",
        districts: [
          {
            district: "5",
            towns: ["Providence city"],
            nominees: [{ party: "DEM", name: "Samuel W. Bell" }],
          },
        ],
      },
      {
        chamber: "lower",
        label: "State House",
        districts: [
          {
            district: "9",
            towns: ["Cranston city"],
            nominees: [{ party: "DEM", name: "Nine Dem" }],
          },
          {
            district: "13",
            towns: ["Foster town", "Glocester town"],
            nominees: [{ party: "REP", name: "Derick A. Reels" }],
          },
          {
            district: "74",
            towns: ["Jamestown town"],
            nominees: [{ party: "DEM", name: "Island Dem" }],
          },
          {
            district: "75",
            towns: ["Newport city"],
            nominees: [{ party: "REP", name: "Newport Rep" }],
          },
        ],
      },
    ],
  };
  const open = () => openContest(/State Senate · State House/);

  it("renders both chambers with their contested seat counts", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    expect(drawer.getByText("State Senate · 1 seat contested")).toBeInTheDocument();
    expect(drawer.getByText("State House · 4 seats contested")).toBeInTheDocument();
  });

  it("shows each seat's towns so a reader can find it without an address", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    expect(drawer.getByText("Foster town, Glocester town")).toBeInTheDocument();
    expect(drawer.getByText("Derick A. Reels")).toBeInTheDocument();
  });

  it("offers no filter for a chamber short enough to read whole", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    expect(drawer.queryByLabelText(/Filter State Senate seats/)).not.toBeInTheDocument();
    expect(drawer.getByLabelText(/Filter State House seats/)).toBeInTheDocument();
  });

  it("filters a chamber by town", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    await userEvent.type(drawer.getByLabelText(/Filter State House seats/), "jamestown");
    expect(drawer.getByText("Island Dem")).toBeInTheDocument();
    expect(drawer.queryByText("Derick A. Reels")).not.toBeInTheDocument();
    expect(drawer.queryByText("Newport Rep")).not.toBeInTheDocument();
  });

  it("filters by an exact district identifier rather than a substring", async () => {
    // "9" must not also bring back 75 or 13. Districts are strings —
    // Minnesota's are "10A"/"10B".
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    await userEvent.type(drawer.getByLabelText(/Filter State House seats/), "9");
    expect(drawer.getByText("Nine Dem")).toBeInTheDocument();
    expect(drawer.queryByText("Newport Rep")).not.toBeInTheDocument();
  });

  it("explains an empty filter result instead of showing a blank chamber", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    await userEvent.type(drawer.getByLabelText(/Filter State House seats/), "zzzz");
    expect(drawer.getByText(/No State House seat matches/)).toBeInTheDocument();
  });

  it("truncates a long town list but still filters on the hidden names", async () => {
    // A rural Minnesota senate district covers 292 townships.
    const many = Array.from({ length: 40 }, (_, i) => `Township ${i + 1}`);
    render(
      <StateBallotClient
        ballot={ballot({
          stateLegRaces: [
            {
              chamber: "lower",
              label: "State House",
              districts: [
                { district: "1", towns: many, nominees: [{ party: "DEM", name: "Rural Rep" }] },
                {
                  district: "2",
                  towns: ["Elsewhere city"],
                  nominees: [{ party: "REP", name: "Other Rep" }],
                },
                {
                  district: "3",
                  towns: ["Third city"],
                  nominees: [{ party: "REP", name: "Third Rep" }],
                },
                {
                  district: "4",
                  towns: ["Fourth city"],
                  nominees: [{ party: "REP", name: "Fourth Rep" }],
                },
              ],
            },
          ],
        })}
      />
    );
    const drawer = await openContest(/State House/);
    expect(drawer.getByText(/& 37 more/)).toBeInTheDocument();
    expect(drawer.queryByText(/Township 40/)).not.toBeInTheDocument();
    await userEvent.type(drawer.getByLabelText(/Filter State House seats/), "Township 40");
    expect(drawer.getByText("Rural Rep")).toBeInTheDocument();
    expect(drawer.queryByText("Other Rep")).not.toBeInTheDocument();
  });

  it("is not a contest at all for a state whose seats are not covered", () => {
    render(<StateBallotClient ballot={ballot()} />);
    expect(screen.queryByText(/Seats contested/)).not.toBeInTheDocument();
    expect(screen.queryByText(/State Senate/)).not.toBeInTheDocument();
  });

  it("colours nominees with the same party codes as every other race", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    expect(drawer.getByText("Samuel W. Bell").className).toContain("text-dem-blue");
    expect(drawer.getByText("Derick A. Reels").className).toContain("text-rep-red");
  });

  it("names each seat's party in text as well as colour", async () => {
    render(<StateBallotClient ballot={ballot(legislature)} />);
    const drawer = await open();
    const row = drawer.getByText("Derick A. Reels").closest("span")!.parentElement!;
    expect(row.textContent).toContain("REP");
  });
});

describe("judges", () => {
  const withJudicial = (judicialRaces: StateBallot["judicialRaces"]) =>
    ballot({
      judicialRaces,
      judicialCoverage: {
        status: judicialRaces.length ? "covered" : "not_yet_covered",
        checkedAt: "2026-09-22T00:00:00Z",
        sourceName: "NC State Board of Elections",
      },
    });

  it("is not a contest when the state has no judicial coverage", () => {
    render(<StateBallotClient ballot={withJudicial([])} />);
    expect(screen.queryByText("Judges")).not.toBeInTheDocument();
  });

  it("groups seats under their court and shows each nominee's party in text", async () => {
    render(
      <StateBallotClient
        ballot={withJudicial([
          {
            court: "appeals",
            label: "Court of Appeals",
            seats: [{ seat: "Seat 4", nominees: [{ party: "R", name: "Michael C. Byrne" }] }],
          },
          {
            court: "district",
            label: "District Court",
            seats: [
              { seat: "District 14, Seat 3", nominees: [{ party: "D", name: "Sherry Miller" }] },
            ],
          },
        ])}
      />
    );
    const drawer = await openContest(/Judges/);
    expect(drawer.getByText("Court of Appeals")).toBeInTheDocument();
    expect(drawer.getByText("District Court")).toBeInTheDocument();
    expect(drawer.getByText("District 14, Seat 3")).toBeInTheDocument();
    expect(drawer.getByText(/Michael C\. Byrne/)).toBeInTheDocument();
    expect(drawer.getByText(/Sherry Miller/)).toBeInTheDocument();
  });

  it("says retention questions are not covered, so the list isn't read as the whole bench", async () => {
    render(
      <StateBallotClient
        ballot={withJudicial([
          {
            court: "district",
            label: "District Court",
            seats: [{ seat: "Seat 1", nominees: [{ party: "R", name: "A Judge" }] }],
          },
        ])}
      />
    );
    const drawer = await openContest(/Judges/);
    expect(drawer.getByText(/Retention questions are a separate ballot item/i)).toBeInTheDocument();
  });

  it("says none are on the ballot when the state was checked and has none", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          state: "ID",
          judicialRaces: [],
          judicialCoverage: {
            status: "confirmed_none",
            checkedAt: "2026-09-22T00:00:00Z",
            sourceName: "Idaho Secretary of State",
          },
        })}
      />
    );
    const drawer = await openContest(/Judges/);
    expect(drawer.getByText(/No judicial contests are on ID/i)).toBeInTheDocument();
    expect(drawer.getByText(/takes a majority wins the seat outright/i)).toBeInTheDocument();
  });
});

describe("ballot measures", () => {
  it("never implies zero measures for a state not loaded yet", async () => {
    render(<StateBallotClient ballot={ballot()} />);
    const drawer = await openContest(/Statewide ballot measures/);
    expect(
      drawer.getByText(/OH's statewide ballot measures are not yet covered/)
    ).toBeInTheDocument();
    expect(drawer.getByText("not")).toBeInTheDocument(); // "This does not mean there are none"
    expect(drawer.getByText(/we have not checked this state yet/)).toBeInTheDocument();
  });

  it("says a list is no longer re-read because the state's terms forbid it, never that a read failed", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [measure],
          measureCoverage: {
            status: "covered",
            sourceName: measure.sourceName,
            checkedAt: "2026-10-28T12:31:00Z",
            lastAttemptAt: "2026-10-29T12:31:00Z",
            termsBlock: {
              host: "elections.example.gov",
              publisher: "State of Example",
              terms_url: "https://example.gov/terms",
            },
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(drawer.getByText(/election site is no longer read automatically/)).toBeInTheDocument();
    expect(drawer.getByRole("link", { name: /terms of use/ })).toHaveAttribute(
      "href",
      "https://example.gov/terms"
    );
    expect(drawer.queryByText(/attempt to re-read .* failed/)).not.toBeInTheDocument();
  });

  it("gives an unread state's own reason, with the official lookup", async () => {
    const reason = "Civitas does not read Ohio's official measure list automatically yet.";
    render(
      <StateBallotClient
        ballot={ballot({
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: null,
            checkedAt: null,
            lastAttemptAt: "2026-09-28T00:00:00Z",
            unreadReason: reason,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(
      drawer.getByText(/OH's statewide ballot measures are not yet covered/)
    ).toBeInTheDocument();
    expect(
      drawer.getByText(/does not read Ohio's official measure list automatically yet/)
    ).toBeInTheDocument();
    expect(drawer.queryByText(/no measures|none on the ballot/i)).not.toBeInTheDocument();
    expect(drawer.getByRole("link", { name: /official lookup/ })).toHaveAttribute(
      "href",
      expect.stringMatching(/^https:/)
    );
    // Nothing is attempted for an unread state; a nightly bookkeeping
    // timestamp must not read as one.
    expect(drawer.queryByText(/Last attempt/)).not.toBeInTheDocument();
  });

  it("words a de-registered state's leftover measures from its reason, not as a failed check", async () => {
    const reason = "Civitas does not read Ohio's official measure list automatically yet.";
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, sourceName: "Ohio SoS" }],
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
            unreadReason: reason,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const notice = drawer.getByRole("status");
    expect(notice).toHaveTextContent("Civitas has stopped reading OH's measures automatically");
    // The registry's "does not read … automatically yet" reason would
    // contradict "has stopped reading" — the leftover notice never repeats it.
    expect(notice).not.toHaveTextContent("automatically yet");
    expect(notice).toHaveTextContent("from our last read, 2026-09-20");
    expect(notice).not.toHaveTextContent(/latest check|attempt|2026-09-28/);
  });

  it("does not describe an unread state's removed measures as a fresh list", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, sourceName: "Ohio SoS", status: "removed" }],
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
            unreadReason: "Civitas does not read Ohio's official measure list automatically yet.",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(drawer.queryByText(/latest list no longer includes/)).not.toBeInTheDocument();
    expect(
      drawer.getByText(/Civitas has stopped reading OH's measures automatically/)
    ).toBeInTheDocument();
  });

  it("says a registered state's list is not published yet, not that it was never read", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Maine SoS",
            checkedAt: null,
            lastAttemptAt: "2026-09-28T00:00:00Z",
            unreadReason: null,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(
      drawer.getByText(/has not published its list for this election yet/)
    ).toBeInTheDocument();
  });

  const measure = {
    id: "OH-2026-11-03-1",
    state: "OH",
    electionDate: "2026-11-03",
    electionType: "general",
    number: "1",
    title: "Issue 1",
    measureType: null,
    origin: null,
    status: "certified",
    officialTitle: null,
    officialSummary: "Summary.",
    fiscalImpact: null,
    yesMeans: null,
    noMeans: null,
    titleAuthority: null,
    fiscalAuthority: null,
    sourceName: "Ohio SoS",
    sourceUrl: null,
    republishedBy: null,
    asOf: null,
  };

  it("lists a long ballot's measures to jump to, landing focus on the chosen one", async () => {
    const measures = [1, 2, 3, 4, 5].map((n) => ({
      ...measure,
      id: `OH-2026-11-03-${n}`,
      number: String(n),
      title: `Issue ${n}`,
    }));
    render(
      <StateBallotClient
        ballot={ballot({
          measures,
          measureCoverage: {
            status: "covered",
            sourceName: "Ohio SoS",
            checkedAt: null,
            lastAttemptAt: null,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const nav = drawer.getByRole("navigation", { name: "Jump to a measure" });
    await userEvent.click(within(nav).getByRole("button", { name: "4: Issue 4" }));
    expect(drawer.getByRole("heading", { level: 3, name: "4" })).toHaveFocus();
  });

  it("offers no jump list for a short ballot", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [measure],
          measureCoverage: {
            status: "covered",
            sourceName: "Ohio SoS",
            checkedAt: null,
            lastAttemptAt: null,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(drawer.queryByRole("navigation", { name: "Jump to a measure" })).toBeNull();
  });

  it("says when the measures shown are from the last successful read after a failure", async () => {
    // The regression: with any measures on file the section showed them as
    // current and hid the coverage status, so a failed re-read (a measure
    // struck since, say) was invisible to the reader.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [measure],
          measureCoverage: {
            status: "ingest_failed",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const notice = drawer.getByRole("status");
    expect(notice).toHaveTextContent("latest attempt to re-read OH's measures failed (2026-09-28)");
    expect(notice).toHaveTextContent("last successful read, 2026-09-20");
    expect(drawer.getByText("Summary.")).toBeInTheDocument();
  });

  it("carries the stale notice and removed marks into the ballot box, which is shared on its own", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [
            measure,
            { ...measure, id: "OH-2", number: "2", title: "Issue 2", status: "removed" },
          ],
          measureCoverage: {
            status: "ingest_failed",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const box = within(screen.getByTestId("ballot-contests"));
    expect(box.getByText(/From our last successful read: may be out of date/)).toBeInTheDocument();
    expect(box.getByText("removed")).toBeInTheDocument();
    expect(box.getByText("1 measure")).toBeInTheDocument();
  });

  it("says whose determination an operator's none is in the ballot box, rows and all", () => {
    // An operator's accepted absence marks every row removed, so the box
    // takes its list branch; without the line, the shared image read as
    // the state having struck the measures.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, status: "removed" }],
          measureCoverage: {
            status: "confirmed_none",
            sourceName: "Ohio SoS",
            basis: "operator",
            checkedAt: "2026-09-28T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const box = within(screen.getByTestId("ballot-contests"));
    expect(box.getByText(/our determination, not a list from the state/)).toBeInTheDocument();
    expect(box.getByText("removed")).toBeInTheDocument();
  });

  it("keeps the stale notice when the latest check found the document missing", async () => {
    // Round 3: a status other than ingest_failed (not_yet_covered, after a
    // document that was read goes missing) hid the notice while the
    // measures still rendered as current.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [measure],
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const notice = drawer.getByRole("status");
    expect(notice).toHaveTextContent(
      "latest check could not find OH's published list (2026-09-28)"
    );
    expect(notice).toHaveTextContent("last successful read, 2026-09-20");
  });

  it("credits the measures to their own source, not the coverage row's", async () => {
    // Round 4: during a switch of source the coverage row named the new
    // office while every card was the previous source's, and the footer
    // credited the new office — with the previous source's read date.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, sourceName: "Ohio Legislative Service Commission" }],
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(
      drawer.getByText(/on record from Ohio Legislative Service Commission/)
    ).toBeInTheDocument();
    expect(drawer.queryByText(/Ohio SoS/)).not.toBeInTheDocument();
    expect(drawer.queryByText(/2026-09-20/)).not.toBeInTheDocument();
  });

  it("words a list the source itself dropped accurately, not as a missing list", async () => {
    // Round 5: Oklahoma's register was read and no longer dates its only
    // State Question for this ballot; "could not find the published list"
    // was false.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, status: "removed" }],
          measureCoverage: {
            status: "not_yet_covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const notice = drawer.getByRole("status");
    expect(notice).toHaveTextContent("OH's latest list no longer includes the measures below");
    expect(notice).not.toHaveTextContent("could not find");
  });

  it("says a failed read failed, even when every card shown is removed", async () => {
    // Round 6: the "latest list no longer includes" copy described a read
    // that worked; on a night whose fetch failed it misdescribed it.
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [{ ...measure, status: "removed" }],
          measureCoverage: {
            status: "ingest_failed",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-20T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    const notice = drawer.getByRole("status");
    expect(notice).toHaveTextContent("latest attempt to re-read OH's measures failed (2026-09-28)");
    expect(notice).not.toHaveTextContent("no longer includes");
  });

  it("presents an operator's none as ours, never as the state's", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measureCoverage: {
            status: "confirmed_none",
            sourceName: "Ohio SoS",
            basis: "operator",
            checkedAt: "2026-09-28T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(drawer.getByText(/This is our operator's determination/)).toBeInTheDocument();
    expect(drawer.getByText(/not a list published by the state/)).toBeInTheDocument();
    expect(drawer.queryByText(/Per Ohio SoS/)).not.toBeInTheDocument();
  });

  it("shows no stale notice when the latest read worked", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          measures: [measure],
          measureCoverage: {
            status: "covered",
            sourceName: "Ohio SoS",
            checkedAt: "2026-09-28T00:00:00Z",
            lastAttemptAt: "2026-09-28T00:00:00Z",
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide ballot measures/);
    expect(drawer.queryByRole("status")).not.toBeInTheDocument();
    expect(drawer.getByText(/last read successfully 2026-09-28/)).toBeInTheDocument();
  });

  const threeMeasures = () =>
    ballot({
      measures: [1, 2, 3].map((n) => ({
        ...measure,
        id: `OH-${n}`,
        number: String(n),
        title: `Issue ${n}`,
      })),
      measureCoverage: {
        status: "covered",
        sourceName: "Ohio SoS",
        checkedAt: "2026-09-28T00:00:00Z",
        lastAttemptAt: "2026-09-28T00:00:00Z",
      },
    });

  it("opens the drawer at a measure from its row in the ballot box, focus on its heading", async () => {
    render(<StateBallotClient ballot={threeMeasures()} />);
    const box = within(screen.getByTestId("ballot-contests"));
    await userEvent.click(box.getByRole("button", { name: "3: Issue 3" }));
    const drawer = within(screen.getByRole("dialog"));
    expect(drawer.getByRole("heading", { name: "Statewide ballot measures" })).toBeInTheDocument();
    expect(document.activeElement).toBe(drawer.getByRole("heading", { name: "3" }));
    expect(window.location.hash).toBe("#measure-OH-3");
    // Closing returns the reader to the ballot, the hash cleared.
    await userEvent.click(drawer.getByRole("button", { name: "All contests" }));
    expect(window.location.hash).toBe("");
  });

  it("gives each measure its own button in the box", async () => {
    render(<StateBallotClient ballot={threeMeasures()} />);
    const index = within(screen.getByTestId("ballot-contests"));
    const group = within(index.getByRole("list", { name: "Open a measure" }));
    await userEvent.click(group.getByRole("button", { name: /Issue 2/ }));
    const drawer = within(screen.getByRole("dialog"));
    expect(document.activeElement).toBe(drawer.getByRole("heading", { name: "2" }));
  });

  it("opens at the measure a #measure- link names", async () => {
    window.history.replaceState(null, "", "/elections/states/OH#measure-OH-2");
    render(<StateBallotClient ballot={threeMeasures()} />);
    const drawer = within(await screen.findByRole("dialog"));
    expect(document.activeElement).toBe(drawer.getByRole("heading", { name: "2" }));
    window.history.replaceState(null, "", "/");
  });

  it("opens the measures at their top from the section's own button", async () => {
    render(<StateBallotClient ballot={threeMeasures()} />);
    const drawer = await openContest(/Statewide ballot measures/);
    expect(document.activeElement).toBe(
      drawer.getByRole("heading", { name: "Statewide ballot measures" })
    );
  });
});

describe("state offices not loaded", () => {
  it("fills the State column with a placeholder rather than leaving it empty", async () => {
    render(<StateBallotClient ballot={ballot()} />);
    const box = screen.getByTestId("ballot-contests");
    // The placeholder contest, titled for the offices it stands for.
    expect(within(box).getAllByText("State offices")).toHaveLength(1);
    const drawer = await openContest(/State offices/);
    expect(drawer.getByText(/does not have OH's own offices yet/)).toBeInTheDocument();
    expect(drawer.getByText("not")).toBeInTheDocument(); // "This does not mean there are none"
  });

  it("shows no placeholder once any state office is on file", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideRaces: [],
          statewideCoverage: {
            status: "confirmed_none",
            sourceName: "Ohio Secretary of State",
            checkedAt: null,
          },
        })}
      />
    );
    // No placeholder contest.
    expect(
      within(screen.getByTestId("ballot-contests")).queryAllByText("State offices")
    ).toHaveLength(0);
  });
});

describe("term lengths", () => {
  it("gives the term a vote is for: two years in the House, six in the Senate", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          senateRaces: [
            houseRace({ id: "2026-SEN-OH", office: "S", district: null, counties: null }),
          ],
        })}
      />
    );
    const box = screen.getByTestId("ballot-contests");
    expect(
      within(box).getByText(/you vote in one · 2-year term|One statewide seat · 2-year term/)
    ).toBeInTheDocument();
    expect(within(box).getByText(/6-year term/)).toBeInTheDocument();
  });

  it("says a special Senate election fills only the rest of the term", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          senateRaces: [
            houseRace({
              id: "2026-SEN-OH-S",
              office: "S",
              district: null,
              counties: null,
              isSpecial: true,
            }),
          ],
        })}
      />
    );
    const box = screen.getByTestId("ballot-contests");
    expect(
      within(box).getByText(/Special election · .* · fills the rest of the term/)
    ).toBeInTheDocument();
    expect(within(box).queryByText(/6-year term/)).not.toBeInTheDocument();
  });
});

describe("state office terms", () => {
  it("gives a state office's term where the backend has it, and nothing where it does not", () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideCoverage: { status: "covered", sourceName: "GA SoS", checkedAt: null },
          statewideRaces: [
            {
              office: "governor",
              label: "Governor",
              nominees: [{ party: "DEM", name: "A Dem" }],
              termYears: 4,
            },
            {
              office: "public_service_commission-3",
              label: "Public Service Commission, District 3",
              nominees: [{ party: "REP", name: "A Rep" }],
              termYears: 6,
            },
            {
              office: "labor_commissioner",
              label: "Labor Commissioner",
              nominees: [{ party: "REP", name: "Another Rep" }],
              termYears: null,
            },
          ],
        })}
      />
    );
    const box = screen.getByTestId("ballot-contests");
    expect(within(box).getByText(/· 4-year terms/)).toBeInTheDocument();
    expect(within(box).getByText(/· 6-year terms/)).toBeInTheDocument();
    expect(within(box).getByText("Labor Commissioner").textContent).toBe("Labor Commissioner");
  });

  it("gives each legislative chamber's term", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          stateLegRaces: [
            {
              chamber: "upper",
              label: "State Senate",
              termYears: 4,
              districts: [
                {
                  district: "5",
                  towns: ["Providence city"],
                  nominees: [{ party: "DEM", name: "A Senator" }],
                },
              ],
            },
          ],
        })}
      />
    );
    const drawer = await openContest(/State Senate/);
    expect(drawer.getByText(/State Senate · 1 seat contested/).textContent).toContain(
      "4-year terms"
    );
  });
});

describe("a state with no executive offices up this cycle", () => {
  const basis =
    "Virginia elects its Governor in odd-numbered years (next in 2029), so none is on a 2026 ballot.";

  it("says why it knows, instead of crediting a feed nobody read for these offices", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideRaces: [],
          statewideCoverage: {
            status: "confirmed_none",
            sourceName: "Virginia Department of Elections",
            checkedAt: null,
            basis,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(basis)).toBeInTheDocument();
    expect(drawer.getByText(/From the state's election calendar/)).toBeInTheDocument();
    expect(drawer.queryByText(/as published by/)).not.toBeInTheDocument();
  });

  it("credits the source as before when a feed was read", async () => {
    render(
      <StateBallotClient
        ballot={ballot({
          statewideRaces: [],
          statewideCoverage: {
            status: "confirmed_none",
            sourceName: "Ohio Secretary of State",
            checkedAt: null,
          },
        })}
      />
    );
    const drawer = await openContest(/Statewide offices/);
    expect(drawer.getByText(/as published by Ohio Secretary of State/)).toBeInTheDocument();
  });
});

describe("local contests", () => {
  it("says a general Google Civic hasn't loaded is pending, never that nothing is on it", async () => {
    const api = await import("@/lib/api");
    vi.mocked(api.fetchTownsForState).mockResolvedValueOnce([
      { name: "Cambridge", sourceName: "City of Cambridge" },
    ]);
    vi.mocked(api.fetchTownBallot).mockResolvedValueOnce({
      status: "pending",
      address: "795 Massachusetts Ave, Cambridge, MA 02139",
      source: "Google Civic Information API",
      sourceUrl: null,
      electionName: "General Election",
      electionDate: "2026-11-03",
      contests: [],
    });
    render(<StateBallotClient ballot={ballot()} />);
    await screen.findByRole("heading", { name: /Local contests/ });
    const drawer = await openContest(/Local contests/);
    fireEvent.change(drawer.getByRole("combobox"), { target: { value: "Cambridge" } });
    const status = await drawer.findByText(/Google Civic has not loaded Cambridge's ballot/);
    expect(status.textContent).toContain("does not mean nothing is on it");
    expect(drawer.queryByText(/No local races on file/)).toBeNull();
  });
});
