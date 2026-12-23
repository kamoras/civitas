import { afterEach, describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { YOUR_STATE_KEY } from "@/hooks/useYourState";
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

  describe("your members and ballot", () => {
    afterEach(() => sessionStorage.clear());

    it("leads to the directory and the elections index before a state is chosen", () => {
      render(<Masthead />);
      expect(screen.getByRole("link", { name: "Your members" })).toHaveAttribute(
        "href",
        "/congress/members"
      );
      expect(screen.getByRole("link", { name: "Your ballot" })).toHaveAttribute(
        "href",
        "/elections"
      );
    });

    it("goes straight to the state chosen in the header", async () => {
      sessionStorage.setItem(YOUR_STATE_KEY, "OH");
      render(<Masthead electionPhase="results" />);
      expect(await screen.findByRole("link", { name: "Your members" })).toHaveAttribute(
        "href",
        "/congress/members?state=OH"
      );
      expect(screen.getByRole("link", { name: "Your ballot" })).toHaveAttribute(
        "href",
        "/elections/states/OH"
      );
      expect(screen.getByRole("link", { name: "Results" })).toBeInTheDocument();
    });
  });
});
