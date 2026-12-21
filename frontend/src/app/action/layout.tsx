import { connection } from "next/server";
import { TOPIC_FEEDS, pageMetadata } from "@/lib/site";
import type { ActionIssuesResponse } from "@/types/action";
import { ActionInitialProvider } from "./ActionInitial";

// Canonical is bare /action: ?tab= and ?issue= are views of this one page,
// not separate documents (the in-app ?tab=issues links are a router-cache
// workaround — see ACTION_CENTER_HREF — and must not index as duplicates).
export const metadata = pageMetadata({
  title: "Action Center: Today's Civic Issues & What You Can Do",
  description:
    "Nonpartisan summaries of today's top national issues, the bills and officials involved, ongoing national monitors, and concrete actions you can take.",
  path: "/action",
  feed: TOPIC_FEEDS.issues,
});

const BACKEND = process.env.BACKEND_URL || "http://backend:8000";

// The latest day's issues, read per request (`next build` has no backend),
// at the backend's own lifetime for them (TTL.VOLATILE in lib/api). Null
// when the backend can't answer, or answers without the lists the page
// reads; the page then reads them in the browser, as it did before. Until
// 2026-12 the Today tab served "Loading…" to link previews, search engines
// and slow phones until its JavaScript ran.
async function readLatestIssues(): Promise<ActionIssuesResponse | null> {
  await connection();
  try {
    const res = await fetch(`${BACKEND}/api/action/issues`, { next: { revalidate: 30 } });
    if (!res.ok) return null;
    const body = (await res.json()) as Partial<ActionIssuesResponse> | null;
    if (!body || !Array.isArray(body.issues) || !Array.isArray(body.availableDates)) return null;
    return body as ActionIssuesResponse;
  } catch {
    return null;
  }
}

export default async function ActionLayout({ children }: { children: React.ReactNode }) {
  return <ActionInitialProvider value={await readLatestIssues()}>{children}</ActionInitialProvider>;
}
