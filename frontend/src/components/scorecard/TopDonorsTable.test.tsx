import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import TopDonorsTable from "./TopDonorsTable";
import type { Donor } from "@/types/senator";

const donor = (name: string, type: Donor["type"]): Donor => ({
  name,
  total: 1000,
  type,
  industry: "OTHER",
  pacSponsor: null,
  pacIndustry: null,
  pacAnalysis: null,
});

describe("TopDonorsTable", () => {
  it("says a donor's type wasn't determined rather than naming one", () => {
    render(<TopDonorsTable donors={[donor("Acme Holdings", "Undetermined")]} />);
    expect(screen.getAllByText("Type not determined").length).toBeGreaterThan(0);
    expect(screen.queryByText("Undetermined")).toBeNull();
  });
});
