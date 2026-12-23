import { afterEach, describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { cleanup, render, screen } from "@testing-library/react";
import ContactText from "./ContactText";

const TEXT = "Contact Jane Doe, jane.doe [at] agency.example.gov. Or b+c [at] x.gov, 202-555-0100.";

afterEach(cleanup);

describe("ContactText", () => {
  it("sends the spelled-out address in the server's HTML, with no link", () => {
    expect(renderToString(<ContactText text={TEXT} />)).toBe(TEXT);
  });

  it("links each address in the browser, the text around it unchanged", () => {
    const { container } = render(<ContactText text={TEXT} />);
    expect(container).toHaveTextContent(
      "Contact Jane Doe, jane.doe@agency.example.gov. Or b+c@x.gov, 202-555-0100."
    );
    expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "mailto:jane.doe@agency.example.gov",
      "mailto:b%2Bc@x.gov",
    ]);
  });

  it("leaves an [at] that is not an address alone", () => {
    const { container } = render(<ContactText text="meet [at] noon" />);
    expect(container.innerHTML).toBe("meet [at] noon");
  });
});
