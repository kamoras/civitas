import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import MethodsLedger from "./MethodsLedger";
import type { Senator } from "@/types/senator";
import type { MemberBreakdown } from "@/types/scoreBreakdown";

const member = {
  id: "pat-doe",
  name: "Pat Doe",
  state: "MI",
  party: "D",
  representationScore: { confidence: { constituentAlignment: "high" } },
} as unknown as Senator;

const breakdown: MemberBreakdown = {
  constituentAlignment: {
    basis: "scored",
    facts: { party: "D", partyVotes: 76, breaks: 6, breakRate: 0.08, expectedBreakRate: 0.05 },
  },
  legislativeEffectiveness: { basis: "scored", facts: null },
  fundingIndependence: { basis: "scored", facts: null },
};

function renderLedger() {
  const view = render(
    <MethodsLedger
      member={member}
      chamber="senate"
      breakdown={breakdown}
      scoredOn={{ date: "2026-10-16", algorithmVersion: "v6.35" }}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: /Methods, data and citation/ }));
  return view;
}

describe("MethodsLedger", () => {
  it("shows no 0 to 100 score, weight or component table", () => {
    renderLedger();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText(/^Score/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Weight/)).not.toBeInTheDocument();
    expect(screen.queryByText(/out of 100|0 to 100/)).not.toBeInTheDocument();
  });

  it("states each column's source, period and the record behind it", () => {
    renderLedger();
    expect(screen.getByText("76 party-line votes · Full")).toBeInTheDocument();
    expect(screen.getAllByText("Period")).toHaveLength(3);
    expect(screen.getByText(/most recent completed election \(six years/)).toBeInTheDocument();
  });

  it("has no axe violations", async () => {
    const { container } = renderLedger();
    const results = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
    expect(results.violations).toEqual([]);
  });
});
