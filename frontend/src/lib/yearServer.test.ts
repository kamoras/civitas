import { describe, expect, it } from "vitest";
import { yearSummary } from "./yearServer";

describe("yearSummary", () => {
  it("says a year still running is one, ahead of its figures", () => {
    expect(
      yearSummary({
        status: "The year so far, through December 30, 2026.",
        sentence: "The Senate met 180 days.",
      })
    ).toBe("The year so far, through December 30, 2026. The Senate met 180 days.");
  });

  it("is the figures alone once the year is finished", () => {
    expect(yearSummary({ status: null, sentence: "The Senate met 180 days." })).toBe(
      "The Senate met 180 days."
    );
  });
});
