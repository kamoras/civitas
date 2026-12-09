import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import Masthead, { electionLinks } from "./Masthead";
import { ELECTION_MAP_HREF } from "@/lib/electionMap";

describe("Masthead", () => {
  it("says what the site is and its terms in plain lines, and asks for nothing", () => {
    render(<Masthead />);
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "The U.S. government, on the public record.",
      })
    ).toBeInTheDocument();
    const terms = screen.getByText(/^Congress, the President and the Supreme Court:/);
    expect(terms.className).not.toMatch(/rotate|border/);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("adds the season's election pages", () => {
    render(<Masthead electionPhase="campaign" />);
    expect(screen.getByRole("link", { name: "Seat map" })).toHaveAttribute(
      "href",
      ELECTION_MAP_HREF
    );
    expect(electionLinks(null)).toEqual([]);
  });
});
