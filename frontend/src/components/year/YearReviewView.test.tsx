import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import YearReviewView from "./YearReviewView";
import type { YearReview, YearReviewRow } from "@/types/yearReview";

vi.mock("@/components/layout/Navbar", () => ({ default: () => <header /> }));
vi.mock("@/components/layout/Footer", () => ({ default: () => <footer /> }));

const row = (n: number): YearReviewRow => ({
  href: `/congress/bills/HR.${n}?congress=119`,
  label: `H.R. ${n}`,
  text: `Law ${n}`,
  note: "March 1, 2026",
});

const review: YearReview = {
  year: 2026,
  title: "US politics in 2026",
  finished: false,
  throughDay: "2026-12-28",
  status: "The year so far, through December 28, 2026.",
  sentence: "The Senate met 180 days.",
  groups: [
    {
      id: "congress",
      label: "Congress",
      source: "Congressional Record",
      boxes: [
        {
          id: "laws",
          kicker: "New laws",
          title: "Bills that became law",
          dek: "Measures cleared.",
          figure: { type: "stat", value: 7, text: "7", caption: "became law" },
          link: null,
          rows: [1, 2, 3, 4, 5, 6, 7, 10, 11, 12].map(row),
          more: "every new law",
        },
        {
          id: "closest",
          kicker: "Closest votes",
          title: "Decided by the fewest votes",
          dek: "Measured from what each needed.",
          figure: null,
          link: { href: "/congress", label: "Congress" },
          rows: [row(9)],
          more: "the closest votes",
        },
      ],
    },
  ],
  months: [
    {
      month: "2026-01",
      senate: { daysInSession: 15, recordVotes: 40 },
      house: { daysInSession: 12, recordVotes: 38 },
    },
  ],
  tiles: [],
  years: [2026, 2025],
};

describe("YearReviewView", () => {
  it("says how far a running year goes, and links the other years", () => {
    render(<YearReviewView review={review} pageUrl="https://x.example/year/2026" />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(review.title);
    expect(screen.getByText(review.status!)).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Other years" });
    expect(
      within(nav)
        .getAllByRole("link")
        .map((a) => a.getAttribute("href"))
    ).toEqual(["/year/2025"]);
  });

  it("shows a short list on its box and puts a long one behind More", () => {
    render(<YearReviewView review={review} pageUrl="https://x.example/year/2026" />);
    expect(screen.getByRole("link", { name: "H.R. 9" }).closest("details")).toBeNull();
    expect(screen.getByText("H.R. 7").closest("details")).not.toBeNull();
    expect(screen.getByText("More: every new law")).toBeInTheDocument();
  });

  it("offers each box as a picture, and each month's report", () => {
    const { container } = render(
      <YearReviewView review={review} pageUrl="https://x.example/year/2026" />
    );
    expect(container.querySelectorAll("[data-share-section] button")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "January" })).toHaveAttribute(
      "href",
      "/congress/month/2026-01"
    );
  });
});
