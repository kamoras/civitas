import type { Metadata } from "next";
import { pageMetadata } from "@/lib/site";
import { MEMBERS_HREF } from "@/lib/routes";
import { describeMembersDirectory } from "@/lib/seo";
import type { PoliticianCard } from "@/types/politicians";
import MembersDirectory from "./MembersDirectory";
import { branchParam, directoryRequest } from "./branch";

// A client page's metadata, set by its server page.
export const metadata: Metadata = pageMetadata({
  ...describeMembersDirectory(),
  path: MEMBERS_HREF,
});

const BACKEND = process.env.BACKEND_URL || "http://backend:8000";

type Params = Promise<Record<string, string | string[] | undefined>>;

/** The directory the page's first view lists, read on the server so the
 *  names are in the HTML: a shared /congress/members?state=CT showed only
 *  "Loading…" to a link preview, a search engine, or a slow phone before
 *  its JavaScript ran (2026-12). Null when the backend can't answer; the
 *  page then reads it in the browser, as it did before. The same list
 *  the client asks for (lib/api fetchPoliticianDirectory), at its TTL. */
async function readDirectory(apiBranch?: string): Promise<PoliticianCard[] | null> {
  try {
    const qs = apiBranch ? `?branch=${apiBranch}` : "";
    const res = await fetch(`${BACKEND}/api/politicians${qs}`, { next: { revalidate: 120 } });
    if (!res.ok) return null;
    const body: unknown = await res.json();
    return Array.isArray(body) ? (body as PoliticianCard[]) : null;
  } catch {
    return null;
  }
}

export default async function MembersPage({ searchParams }: { searchParams: Params }) {
  const raw = (await searchParams).branch;
  const branch = branchParam(Array.isArray(raw) ? raw[0] : raw);
  const { key, apiBranch } = directoryRequest(branch);
  const data = await readDirectory(apiBranch);
  return <MembersDirectory initial={data ? { key, data } : undefined} />;
}
