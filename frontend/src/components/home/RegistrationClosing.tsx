import { connection } from "next/server";
import type { ThisWeek } from "@/types/thisWeek";
import ClosingLine from "@/components/elections/ClosingLine";

const BACKEND = process.env.BACKEND_URL || "http://backend:8000";

/**
 * The states whose voter registration closes soon, as one line above the
 * record, from GET /api/this-week; nothing when none does. The home page
 * used to have a band of three tasks here (your members, your ballot,
 * Congress this week): it repeated the header's state picker and menu and
 * said nothing of its own, so it went (2026-12).
 */
export default async function RegistrationClosing() {
  await connection();
  let data: ThisWeek | null = null;
  try {
    const res = await fetch(`${BACKEND}/api/this-week`, { next: { revalidate: 300 } });
    if (res.ok) data = (await res.json()) as ThisWeek;
  } catch {
    data = null;
  }
  const election = data?.election;
  if (!election?.registrationClosing?.length) return null;
  return (
    <div className="mx-auto max-w-7xl px-4 sm:px-6">
      <ClosingLine
        rows={election.registrationClosing}
        days={election.closingSoonDays ?? 10}
        className="mt-5"
      />
    </div>
  );
}
