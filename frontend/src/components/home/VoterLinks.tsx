"use client";

import Link from "@/components/Link";
import { useYourState } from "@/hooks/useYourState";
import { membersHref } from "@/lib/routes";
import { stateBallotHref } from "@/lib/elections";

/**
 * The masthead's "Your members" and "Your ballot": the state chosen in the
 * header for this tab (useYourState, AGENTS.md §8: read in the browser,
 * never sent) when there is one, else the member directory and the
 * elections index, where a state is picked from a list. Links, never a
 * field. The labels don't change with the state, so nothing moves when
 * it is read after hydration.
 *
 * #1450 took these out with the home page's task boxes, since the header's
 * state picker leads to both. Under 56rem that picker is inside the menu,
 * so a phone's home page had no visible way to the reader's own members.
 */
export default function VoterLinks({ className }: { className: string }) {
  const { state, ready } = useYourState();
  const chosen = ready && state ? state : null;
  return (
    <>
      <Link href={membersHref(chosen)} className={className}>
        Your members
      </Link>
      <Link href={chosen ? stateBallotHref(chosen) : "/elections"} className={className}>
        Your ballot
      </Link>
    </>
  );
}
