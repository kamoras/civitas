import { redirect } from "next/navigation";
import { connection } from "next/server";
import { ACTION_CENTER_HREF, yearHref } from "@/lib/routes";
import { fetchLatestYear } from "@/lib/yearServer";

/** "The year" in the Action Center (SECTIONS): the year just over, or from
 * December the one ending. Per request: `next build` can't reach the
 * backend. Before any year is on record, the Action Center itself. */
export default async function LatestYear() {
  await connection();
  const year = await fetchLatestYear();
  redirect(year === null ? ACTION_CENTER_HREF : yearHref(year));
}
