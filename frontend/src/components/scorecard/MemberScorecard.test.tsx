import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import MemberScorecard from "./MemberScorecard";
import type { MemberBoxes } from "@/types/politicians";
import { ConfigProvider } from "@/hooks/useConfig";
import type { AppConfig } from "@/lib/api";
import type { KeyVote, Senator } from "@/types/senator";
import type { RepresentationScoreBreakdown } from "@/types/scoreBreakdown";

const fetchRepVotes = vi.fn();
vi.mock("@/lib/api", () => ({
  fetchPeerComparison: vi.fn().mockReturnValue(new Promise(() => {})),
  fetchRepVotes: (...args: unknown[]) => fetchRepVotes(...args),
  fetchSenatorVotes: vi.fn(),
  fetchRepStockTrades: vi
    .fn()
    .mockResolvedValue({ trades: [], total: 0, lateCount: 0, page: 1, totalPages: 1 }),
  fetchSenatorStockTrades: vi.fn(),
  fetchPresidentStockTrades: vi.fn(),
  fetchRepHoldings: vi.fn().mockResolvedValue({ available: false }),
  fetchPresidentHoldings: vi.fn(),
  fetchSenatorHoldings: vi.fn(),
  fetchMemberPresidentialSupport: vi.fn().mockResolvedValue(null),
}));

// A House member as the API served one on 2026-09-28, trimmed and renamed.
const member = {
  id: "jordan-hale",
  name: "Jordan Hale",
  state: "TN",
  party: "R",
  yearsInOffice: 7,
  initials: "TB",
  representationScore: {
    fundingIndependence: 73,
    promisePersistence: 55,
    constituentAlignment: 8,
    fundingDiversity: 62,
    legislativeEffectiveness: 43,
    overall: 41.35,
  },
  funding: {
    totalRaised: 1238070,
    totalContributions: 1212091,
    totalFromPacs: 138817,
    pacSharePct: 5,
    smallDonorPercentage: 24,
    topDonors: [
      {
        name: "American Israel Public Affairs Committee Political Action Committee",
        total: 17611,
        type: "PAC",
        industry: "LOBBYISTS",
        pacSponsor: null,
        pacIndustry: null,
        pacAnalysis: null,
      },
      {
        name: "Hale for Congress",
        total: 50000,
        type: "CandidateAffiliated",
        industry: "OTHER",
        pacSponsor: null,
        pacIndustry: null,
        pacAnalysis: null,
      },
    ],
    industryBreakdown: [
      {
        industry: "LARGE_INDIVIDUAL",
        name: "Large Individual Donors",
        total: 580000,
        percentage: 47,
      },
      { industry: "SMALL_DONORS", name: "Small Donors", total: 290000, percentage: 23 },
    ],
  },
  votingRecord: {
    totalVotes: 121,
    votedWithPartyCount: 70,
    votedAgainstPartyCount: 6,
    partyLoyaltyPct: 92.1,
    recentVoteCount: 119,
    keyVoteCount: 2,
  },
  lobbyingMatches: [],
  campaignPromises: [],
  partisanDepth: null,
  sponsoredBills: [
    {
      billId: "HR.1373",
      title: "Tennessee Valley Authority Transparency Act of 2025",
      introducedDate: "2025-02-14",
      latestAction: "Received in the Senate",
      latestActionDate: "2025-06-01",
      policyArea: "ENERGY",
      policyAreas: [],
      partyLeaning: null,
      congress: 119,
      billType: "HR",
      isLaw: false,
      stage: "IN_OTHER_CHAMBER",
    },
    {
      billId: "HR.10535",
      title: "To amend section 3506 of title 44",
      introducedDate: "2026-09-24",
      latestAction: "Referred",
      latestActionDate: "2026-09-24",
      policyArea: "TAXES",
      policyAreas: [],
      partyLeaning: null,
      congress: 119,
      billType: "HR",
      isLaw: false,
      stage: "REFERRED",
    },
  ],
  leadershipScore: 0.33,
  ideologyScore: 0.74,
  sponsorshipDescription: "conservative Republican",
  officePhone: "(202) 225-5435",
} as unknown as Senator;

const breakdown: RepresentationScoreBreakdown = {
  fundingIndependence: {
    score: 73,
    components: [
      {
        label: "PAC dependency",
        weight: 0.38,
        score: 81.4,
        detail: "11% of $1,212,091 in contributions came from PACs",
      },
    ],
    facts: {
      contributions: 1212091,
      pacShare: 0.1145,
      smallDonorShare: 0.24,
      smallDonorExpectedShare: 0.06,
      smallDonorComparison: "house-median",
    },
  },
  constituentAlignment: {
    score: 8,
    components: [
      {
        label: "Seat-relative vote alignment",
        weight: 0.7,
        score: 0,
        detail: "broke with party on 7.9%",
      },
    ],
    facts: { party: "R", partyVotes: 76, breaks: 6, breakRate: 0.0789, expectedBreakRate: 0.011 },
  },
  legislativeEffectiveness: {
    score: 43,
    components: [
      {
        label: "Legislative leadership",
        weight: 0.25,
        score: 33.5,
        detail: "PageRank leadership 33/100",
      },
    ],
    facts: { billsByStage: [58, 3, 0, 4, 0], bills: 65, resolutions: 6 },
  },
};

// House roll call 277 of 2026: the motion to recommit H.R. 8800.
const recommit: KeyVote = {
  billName: "H R 8800",
  billId: "HouseRC-2026-277",
  date: "",
  vote: "Yea",
  policyArea: "DEFENSE",
  policyAreas: [],
  partyAlignmentWeight: 0,
  stance: "neutral",
  description: "",
  partyLeaning: "D",
  votedWithParty: false,
  voteCategory: "recent",
  rollCall: {
    chamber: "house",
    congress: 119,
    session: 2,
    number: 277,
    date: "2026-07-22",
    question: "On Motion to Recommit",
    title: "H R 8800",
    result: "Failed",
    billId: "HR.8800",
    billLabel: "H.R. 8800",
    sourceUrl: "https://clerk.house.gov/evs/2026/roll277.xml",
    parties: [
      { party: "R", yea: 2, nay: 215, present: 0, notVoting: 3 },
      { party: "D", yea: 211, nay: 0, present: 0, notVoting: 2 },
    ],
  },
};

function renderCard(cardBreakdown: RepresentationScoreBreakdown = breakdown) {
  // Inside <main>, as the profile page mounts it.
  return render(
    <main>
      <MemberScorecard
        member={member}
        chamber="house"
        breakdown={cardBreakdown}
        district={2}
        stateName="Tennessee"

        committees={[
          { committeeName: "House Committee on Foreign Affairs", chamber: "house", title: null },
          { committeeName: "House Committee on the Budget", chamber: "house", title: null },
        ]}
      />
    </main>
  );
}

beforeEach(() => {
  // jsdom has no layout: opening the methods section (#methods) scrolls to it.
  Element.prototype.scrollIntoView = vi.fn();
  fetchRepVotes.mockReset();
  fetchRepVotes.mockResolvedValue({
    votes: [recommit],
    total: 1,
    page: 1,
    perPage: 100,
    totalPages: 1,
    counts: { all: 121, yea: 79, nay: 39, againstParty: 6 },
  });
});

describe("MemberScorecard", () => {
  it("states each score's evidence without anything to expand", async () => {
    renderCard();
    expect(screen.getByRole("heading", { level: 1, name: "Jordan Hale" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "Jordan Hale\u2019s votes, money and bills this Congress, each beside members in similar seats."
      )
    ).toBeInTheDocument();
    // Each figure's explanation is behind worded help, not a bare "[?]".
    expect(screen.getAllByRole("button", { name: /^What this means: / }).length).toBeGreaterThan(0);
    expect(screen.queryByText("[?]")).not.toBeInTheDocument();
    // A committee chip names the committee, not "the Budget".
    const committees = screen.getByRole("list", { name: "Committees" });
    expect(within(committees).getByText("Budget")).toBeInTheDocument();
    expect(within(committees).getByText("Foreign Affairs")).toBeInTheDocument();
    // No composite or rank on the page (redesign 2026-10).
    expect(screen.queryByText(/of 433 representatives/)).not.toBeInTheDocument();
    expect(
      screen.getByText(
        /11% of \$1\.2M in contributions came from PACs\. 24% came from donors giving \$200 or less; the House median is 6%\./
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        /Voted against most Republicans on 6 of 76 party-line votes \(7\.9%\)\. Republicans in seats that lean like TN-2 do that on 1\.1%\./
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        /Sponsored 65 bills this Congress \(and 6 simple or concurrent resolutions\)\. 4 passed the House, 3 got committee action; none has become law\./
      )
    ).toBeInTheDocument();
    // A member's own committee isn't one of their donors.
    expect(screen.queryByText("Hale for Congress")).not.toBeInTheDocument();
  });

  it("says when the filings can't measure small donors", async () => {
    const fi = breakdown.fundingIndependence;
    renderCard({
      ...breakdown,
      fundingIndependence: { ...fi, facts: { ...fi.facts, smallDonorShare: null } },
    } as RepresentationScoreBreakdown);
    expect(
      screen.getByText(/The campaign itemizes every gift, so its filings can.t say how much came/)
    ).toBeInTheDocument();
  });

  it("states each share in the backend's words, as every other surface does", async () => {
    const fi = breakdown.fundingIndependence;
    renderCard({
      ...breakdown,
      fundingIndependence: {
        ...fi,
        facts: {
          ...fi.facts,
          shown: { pacShare: "under 1%", smallDonorShare: "20%", smallDonorExpectedShare: "6%" },
        },
      },
    } as RepresentationScoreBreakdown);
    expect(
      screen.getByText(
        /Under 1% of \$1\.2M in contributions came from PACs\. 20% came from donors giving \$200 or less; the House median is 6%\./
      )
    ).toBeInTheDocument();
  });

  it("lists every vote against party with the chamber's own tallies", async () => {
    renderCard();
    expect(fetchRepVotes).toHaveBeenCalledWith(
      "jordan-hale",
      expect.objectContaining({ category: "all", filter: "against-party" })
    );
    // The Clerk's bare "H R 8800" shows as the site's own label.
    // Each break opens its bill's page.
    expect(await screen.findByRole("link", { name: "H.R. 8800" })).toHaveAttribute(
      "href",
      "/congress/bills/HR.8800?congress=119"
    );
    expect(screen.getByText("Voted yea")).toBeInTheDocument();
    expect(
      screen.getByText(/Republicans 2 yea, 215 nay · Democrats 211 yea, 0 nay/)
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Jul 22, 2026" })).toHaveAttribute(
      "href",
      "/congress/2026-07-22"
    );
  });

  it("lists the breaks the score counts, and the flank's apart, from the breakdown", async () => {
    const counted = {
      ...breakdown,
      constituentAlignment: {
        ...breakdown.constituentAlignment,
        facts: {
          party: "R",
          partyVotes: 292,
          breaks: 1,
          breakRate: 0.0034,
          expectedBreakRate: 0.004,
          flankBreaks: 1,
          breakVotes: [
            { vote: "Nay", rollCall: { ...recommit.rollCall!, number: 12, billId: "HR.1" } },
          ],
          flankBreakVotes: [{ vote: "Yea", rollCall: recommit.rollCall! }],
        },
      },
    };
    render(
      <MemberScorecard
        member={member}
        chamber="house"
        breakdown={counted}
        district={2}
        stateName="Tennessee"

        committees={[]}
      />
    );
    expect(screen.getByText("Votes against party (1)")).toBeInTheDocument();
    expect(screen.getByText("From the right flank, not counted (1)")).toBeInTheDocument();
    expect(
      screen.getByText(/so they are not counted as breaks toward the other party/)
    ).toBeInTheDocument();
    expect(screen.getByText(/Each bill or nomination counts once/)).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "H.R. 8800" })).toHaveLength(2);
    // Served with the score: nothing to fetch.
    expect(fetchRepVotes).not.toHaveBeenCalled();
  });

  it("shows constituents' approval by party in the alignment column", async () => {
    // Illustrative figures, not the fixture member's.
    const surveyed = {
      ...member,
      constituentApproval: {
        survey: "CES 2024 Common Content (pre-election wave, Oct-Nov 2024)",
        fielded: "2024-10/2024-11",
        surveyedAs: "Jordan Hale",
        byParty: [
          { party: "D" as const, approve: 0.21, ownWeight: 0.3, respondents: 40 },
          { party: "R" as const, approve: 0.74, ownWeight: 0.6, respondents: 90 },
        ],
      },
    };
    render(
      <main>
        <MemberScorecard
          member={surveyed}
          chamber="house"
          breakdown={breakdown}
          district={2}
          stateName="Tennessee"
          committees={[]}
        />
      </main>
    );
    await screen.findByText("H.R. 8800");
    const column = document.getElementById("approval")!;
    const list = within(column).getByRole("list", { name: /Approval among constituents/ });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.textContent)
    ).toEqual([
      expect.stringMatching(/Democrats21% approve40 with an opinion · mostly based on similar/),
      expect.stringMatching(/Republicans74% approve90 with an opinion$/),
    ]);
    expect(within(column).queryByText(/score/)).not.toBeInTheDocument();
    const violations = (
      await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } })
    ).violations.map((v) => v.id);
    expect(violations).toEqual([]);
  });

  it("opens the full record in a drawer and closes it with Escape", async () => {
    renderCard();
    await userEvent.click(
      screen.getByRole("button", { name: /All 2 sponsored bills and resolutions/ })
    );
    const dialog = screen.getByRole("dialog", { name: "Sponsored bills" });
    expect(within(dialog).getByText(/Sponsored legislation/)).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("links the donor-vote overlaps from the funding column, only when there are some", async () => {
    const { unmount } = renderCard();
    expect(screen.queryByRole("button", { name: /lines up with votes/ })).not.toBeInTheDocument();
    unmount();
    const match = {
      lobbyistOrg: "Example Industry Association",
      industry: "LOBBYISTS",
      lobbyingSpend: 0,
      donationToSenator: 5000,
      billsInfluenced: [],
      senatorVoteAligned: true,
      description: "",
    };
    render(
      <main>
        <MemberScorecard
          member={{ ...member, lobbyingMatches: [match] }}
          chamber="house"
          breakdown={breakdown}
          district={2}
        />
      </main>
    );
    const funding = document.getElementById("funding-independence")!;
    await userEvent.click(
      within(funding).getByRole("button", {
        name: /See how this money lines up with votes \(1 link\)/,
      })
    );
    expect(screen.getByRole("dialog", { name: "Donor and vote links" })).toBeInTheDocument();
  });

  it("has no structural accessibility violations, closed or with a drawer open", async () => {
    renderCard();
    await screen.findByText("H.R. 8800");
    const run = async () =>
      (
        await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } })
      ).violations.map((v) => v.id);
    expect(await run()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: /All donors and industries/ }));
    expect(await run()).toEqual([]);
  });

  it("names an at-large seat as one, never district 0", async () => {
    render(
      <main>
        <MemberScorecard
          member={{ ...member, yearsInOffice: 1 }}
          chamber="house"
          breakdown={breakdown}
          district={0}
          stateName="Tennessee"
          committees={[]}
        />
      </main>
    );
    await screen.findByText("H.R. 8800");
    expect(
      screen.getByText(/Tennessee · At-large district · Republican · 1 year in office/)
    ).toBeInTheDocument();
    expect(screen.getByText(/in seats that lean like TN-AL do that/)).toBeInTheDocument();
    expect(screen.queryByText(/District 0|TN-0/)).not.toBeInTheDocument();
  });

  it("states the years of service the API sends, in place of a count", async () => {
    render(
      <main>
        <MemberScorecard
          member={member}
          chamber="house"
          breakdown={breakdown}
          district={2}
          stateName="Tennessee"
          committees={[]}
          boxes={
            {
              committees: { count: 0, line: "No committee seats on file", posts: [], items: [] },
              tenure: "in the House since 2026, and 2007 to 2025",
            } as unknown as MemberBoxes
          }
        />
      </main>
    );
    await screen.findByText("H.R. 8800");
    expect(
      screen.getByText(/Republican · in the House since 2026, and 2007 to 2025/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/7 years in office/)).not.toBeInTheDocument();
  });

  it("links Congress.gov by the member's Bioguide id, and not at all without one", async () => {
    const { unmount } = renderCard();
    expect(screen.queryByRole("link", { name: /Congress\.gov/ })).not.toBeInTheDocument();
    unmount();
    render(
      <main>
        <MemberScorecard
          member={{ ...member, bioguideId: "H000001" }}
          chamber="house"
          breakdown={breakdown}
          district={2}
          committees={[]}
        />
      </main>
    );
    expect(screen.getByRole("link", { name: /Congress\.gov/ })).toHaveAttribute(
      "href",
      "https://www.congress.gov/member/jordan-hale/H000001"
    );
  });

  it("lists only bills as furthest along, not resolutions the chamber agreed to", async () => {
    const config = {
      industries: {},
      platformCategories: {},
      policyAreas: [],
      billStages: {
        REFERRED: { name: "Referred to Committee", color: "", order: 2 },
        PASSED_CHAMBER: { name: "Passed Chamber", color: "", order: 6 },
        IN_OTHER_CHAMBER: { name: "In Other Chamber", color: "", order: 7 },
      },
      substantiveBillTypes: ["HJRES", "HR", "S", "SJRES"],
    } as AppConfig;
    const withResolution = {
      ...member,
      sponsoredBills: [
        ...(member.sponsoredBills ?? []),
        {
          ...member.sponsoredBills![0],
          billId: "HRES.1",
          title: "Electing a Member to a certain standing committee",
          billType: "HRES",
          stage: "PASSED_CHAMBER",
        },
      ],
    };
    render(
      <ConfigProvider value={config}>
        <main>
          <MemberScorecard
            member={withResolution}
            chamber="house"
            breakdown={breakdown}
            district={2}
            committees={[]}
          />
        </main>
      </ConfigProvider>
    );
    const column = document.getElementById("legislative-effectiveness")!;
    expect(
      within(column).getByText("Tennessee Valley Authority Transparency Act of 2025")
    ).toBeInTheDocument();
    expect(within(column).queryByText(/Electing a Member/)).not.toBeInTheDocument();
  });

  it("doesn't list the bill the box's headline names again under it", async () => {
    const config = {
      industries: {},
      platformCategories: {},
      policyAreas: [],
      billStages: {
        REFERRED: { name: "Referred to Committee", color: "", order: 2 },
        PASSED_CHAMBER: { name: "Passed Chamber", color: "", order: 6 },
        IN_OTHER_CHAMBER: { name: "In Other Chamber", color: "", order: 7 },
      },
      substantiveBillTypes: ["HJRES", "HR", "S", "SJRES"],
    } as AppConfig;
    const withTwo = {
      ...member,
      sponsoredBills: [
        ...(member.sponsoredBills ?? []),
        {
          ...member.sponsoredBills![0],
          billId: "HR.2",
          title: "Second Bill Act",
          stage: "PASSED_CHAMBER",
        },
      ],
    };
    const boxes = {
      committees: { count: 0, line: "No committee seats on file", posts: [], items: [] },
      bills: {
        kicker: "Bills · this Congress",
        headline: "H.R. 1373 passed the House",
        dek: "Tennessee Valley Authority Transparency Act of 2025. Latest action June 1, 2025.",
        figure: null,
        billId: "HR.1373",
      },
    } as unknown as MemberBoxes;
    render(
      <ConfigProvider value={config}>
        <main>
          <MemberScorecard
            member={withTwo}
            chamber="house"
            breakdown={breakdown}
            district={2}
            committees={[]}
            boxes={boxes}
          />
        </main>
      </ConfigProvider>
    );
    const column = document.getElementById("legislative-effectiveness")!;
    expect(within(column).getByText("Next furthest along")).toBeInTheDocument();
    expect(within(column).getByText("Second Bill Act")).toBeInTheDocument();
    // Named once: in the box's line, not again in the list.
    expect(within(column).getAllByText(/Tennessee Valley Authority Transparency Act/)).toHaveLength(
      1
    );
  });

  it("leads each column with the API's finding, with no 0 to 100 score behind it", async () => {
    const withFindings = {
      fundingIndependence: {
        ...breakdown.fundingIndependence,
        finding:
          "Gifts of $200 or less made up 24% of the money, more than the House median of 6%.",
      },
      constituentAlignment: {
        ...breakdown.constituentAlignment,
        finding:
          "Breaks with the party about 7 times as often as Republicans in districts that lean the same way.",
      },
      legislativeEffectiveness: {
        ...breakdown.legislativeEffectiveness,
        finding: "Of 65 bills sponsored this Congress, 4 passed the House; none has become law.",
      },
    } as RepresentationScoreBreakdown;
    renderCard(withFindings);
    for (const [id, dimension] of [
      ["funding-independence", "fundingIndependence"],
      ["constituent-alignment", "constituentAlignment"],
      ["legislative-effectiveness", "legislativeEffectiveness"],
    ] as const) {
      const column = document.getElementById(id)!;
      const finding = within(column).getByText(withFindings[dimension].finding!);
      // The box's line, right under its title, before the evidence.
      expect(finding.previousElementSibling?.tagName).toMatch(/^H\d$/);
      // No score disclosure and no component bars (redesign 2026-10).
      expect(within(column).queryByText("How this is computed")).not.toBeInTheDocument();
      expect(
        within(column).queryByText(withFindings[dimension].components[0].label)
      ).not.toBeInTheDocument();
      expect(within(column).queryByText(/out of 100/)).not.toBeInTheDocument();
    }
    // The figures the findings leave out are still on the page.
    expect(
      screen.getByText(/11% of \$1\.2M in contributions came from PACs\.$/)
    ).toBeInTheDocument();
    expect(screen.getByText(/Voted against most Republicans on 6 of 76/)).toBeInTheDocument();
    expect(
      screen.getByText(/Besides these, 6 simple or concurrent resolutions\./)
    ).toBeInTheDocument();
    // The old ledes' duplicate sentences are gone.
    expect(screen.queryByText(/Sponsored 65 bills this Congress/)).not.toBeInTheDocument();
    expect(screen.queryByText(/came from donors giving \$200 or less/)).not.toBeInTheDocument();
  });

  it("keeps the methods, data and citation one step away, opened by its link", async () => {
    const user = userEvent.setup();
    renderCard();
    const toggle = screen.getByRole("button", { name: /Methods, data and citation/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    // The header's link is the one step.
    await user.click(screen.getByRole("link", { name: "Methods, data & citation" }));
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const section = document.getElementById("methods")!;
    // Sources and periods, not component scores.
    expect(within(section).getAllByText("Source")[0]).toBeVisible();
    expect(
      within(section).queryByText(breakdown.constituentAlignment.components[0].detail)
    ).not.toBeInTheDocument();
    expect(
      within(section).getByRole("link", { name: /Every vote this Congress, as a spreadsheet/ })
    ).toHaveAttribute("href", "/api/public/v1/representatives/jordan-hale/votes.csv");
    expect(
      within(section).getByRole("link", { name: /Every vote this Congress, with/ })
    ).toHaveAttribute("href", "/api/public/v1/representatives/jordan-hale/votes?per_page=100");
    expect(within(section).getByRole("link", { name: "Kirkland & Slapin 2017" })).toHaveAttribute(
      "href",
      "/about/references#kirkland2017"
    );
    expect(
      within(section).getByText(/^Civitas Research\. \(n\.d\.\)\. Jordan Hale, Representative/)
    ).toBeInTheDocument();
  });

  it("opens the methods when the page is opened at #methods", () => {
    window.history.replaceState(null, "", "#methods");
    try {
      renderCard();
      expect(screen.getByRole("button", { name: /Methods, data and citation/ })).toHaveAttribute(
        "aria-expanded",
        "true"
      );
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("draws each box from the backend's words, and counts nothing itself", async () => {
    const stat = (value: number, text: string, caption: string) => ({
      type: "stat" as const,
      value,
      text,
      caption,
    });
    const line = (kicker: string, text: string, caption: string, dek: string) => ({
      kicker,
      headline: `${text} ${caption}`,
      dek,
      figure: stat(0, text, caption),
    });
    const boxes: MemberBoxes = {
      committees: {
        count: 2,
        line: "2 committees · Ranking Member, Budget",
        posts: ["Ranking Member, Budget"],
        items: [
          {
            name: "Budget",
            fullName: "House Committee on the Budget",
            title: "Ranking Member",
            chamber: "house",
          },
          {
            name: "Foreign Affairs",
            fullName: "House Committee on Foreign Affairs",
            title: null,
            chamber: "house",
          },
        ],
      },
      ballot: {
        line: "Seat on the 2026 ballot; nominees not confirmed yet",
        raceId: "2026-HOUSE-TN-2",
      },
      fundingElectionYear: 2024,
      money: line("Money · 2024 election", "$1.2M", "in contributions", "Money line."),
      votes: line("Votes · this Congress", "4", "breaks were on nominations", "Votes line."),
      bills: {
        kicker: "Bills · this Congress",
        headline: "H.R. 12 passed the House",
        dek: "Bills line.",
        figure: null,
      },
      president: null,
      approval: null,
      holdings: null,
      trades: line(
        "Stock trades · STOCK Act reports",
        "0",
        "trades disclosed, 0 late",
        "Trades line."
      ),
      positions: null,
      record: line(
        "Government record · verbatim sources",
        "3",
        "documents on public record",
        "Record line."
      ),
    };
    render(
      <main>
        <MemberScorecard
          member={member}
          chamber="house"
          breakdown={breakdown}
          district={2}
          boxes={boxes}
        />
      </main>
    );
    expect(screen.getByText("2 committees · Ranking Member, Budget")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /Seat on the 2026 ballot; nominees not confirmed yet/ })
    ).toHaveAttribute("href", expect.stringContaining("#race-2026-HOUSE-TN-2"));
    const money = document.getElementById("funding-independence")!;
    expect(within(money).getByText("Money · 2024 election")).toBeInTheDocument();
    expect(within(money).getByText("$1.2M")).toBeInTheDocument();
    expect(within(money).getByText("Money line.")).toBeInTheDocument();
    expect(
      within(document.getElementById("legislative-effectiveness")!).getByText(
        "H.R. 12 passed the House"
      )
    ).toBeInTheDocument();
    // Each fact once: the rates and shares are the peer strips', so the
    // boxes don't restate them (no seat-norm scale, no share sentences).
    expect(screen.queryByText(/seat norm/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Voted against most Republicans/)).not.toBeInTheDocument();
    expect(screen.queryByText(/came from PACs/)).not.toBeInTheDocument();
    // No box for what the backend says isn't on record.
    expect(document.getElementById("with-the-president")).toBeNull();
    expect(document.getElementById("approval")).toBeNull();
    // The section chips reach every box.
    const chips = screen.getByRole("navigation", { name: "On this page" });
    for (const name of ["Money", "Votes", "Bills", "Holdings", "Trades", "Record", "Methods"]) {
      expect(within(chips).getByRole("link", { name })).toBeInTheDocument();
    }
  });
});
