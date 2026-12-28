import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import TimelineTab from "./TimelineTab";
import { fetchTimeline, type TimelineResponse } from "@/lib/api";

vi.mock("@/lib/api", () => ({ fetchTimeline: vi.fn() }));

const entry = (date: string) => ({
  date,
  title: `Story ${date}`,
  summary: "",
  policyAreas: [],
  sourceUrl: null,
  sourceName: null,
  monitorSlug: null,
});

function timeline(year: number, over: Partial<TimelineResponse> = {}): TimelineResponse {
  return {
    year,
    years: [2027, 2026],
    firstDay: `${year}-01-01`,
    totalDays: 1,
    currentMonth: 0,
    currentWeekNum: 0,
    topThemes: [],
    monitors: [{ slug: "m", title: "M", status: "active", updateCount: 1 }],
    months: [
      {
        month: 1,
        name: "January",
        isCurrent: year === 2027,
        summary: null,
        topAreas: [],
        entries: [entry(`${year}-01-01`)],
        weeks: [],
        topThemes: [],
      },
    ],
    upcomingEvents: [],
    yearSummary: null,
    ...over,
  };
}

const props = {
  onSelectYear: vi.fn(),
  onOpenDay: vi.fn(),
  onOpenMonitor: vi.fn(),
  openableDates: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchTimeline).mockImplementation(async (year) =>
    year === 2026
      ? timeline(2026, {
          firstDay: "2026-04-27",
          yearSummary: { summary: "What 2026 was.", topAreas: [], entryCount: 1 },
        })
      : timeline(2027)
  );
});

describe("the Archive's years", () => {
  it("opens on the current year and offers the past one", async () => {
    render(<TimelineTab year={null} {...props} />);
    const past = await screen.findByRole("button", { name: "2026" });
    expect(fetchTimeline).toHaveBeenCalledWith(undefined);
    expect(screen.getByRole("button", { name: "2027" })).toHaveAttribute("aria-pressed", "true");
    expect(past).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(past);
    expect(props.onSelectYear).toHaveBeenCalledWith(2026);
  });

  it("shows a past year as finished, from its first day on record", async () => {
    render(<TimelineTab year={2026} {...props} />);
    expect(await screen.findByText("What 2026 was.")).toBeInTheDocument();
    expect(screen.getByText(/since April 27, 2026/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Month by month" })).toBeInTheDocument();
    expect(screen.queryByText(/active\)/)).toBeNull();
  });

  it("keeps the picker, and focus on it, while another year loads", async () => {
    const { rerender } = render(<TimelineTab year={null} {...props} />);
    const past = await screen.findByRole("button", { name: "2026" });
    past.focus();
    vi.mocked(fetchTimeline).mockReturnValue(new Promise(() => {}));
    rerender(<TimelineTab year={2026} {...props} />);
    await waitFor(() => expect(screen.getByText("Reading the archive…")).toBeInTheDocument());
    expect(past).toHaveFocus();
    expect(past).toHaveAttribute("aria-pressed", "true");
  });

  it("offers no picker while the archive holds one year", async () => {
    vi.mocked(fetchTimeline).mockResolvedValue(timeline(2026, { years: [2026] }));
    render(<TimelineTab year={null} {...props} />);
    expect(await screen.findByText("Earlier this year")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Year" })).toBeNull();
  });
});
