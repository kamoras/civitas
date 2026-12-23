export type BranchFilter = "all" | "senate" | "house";

/** Only the chambers: a president or justice isn't anyone's member by
 *  state (they have their own pages), and `?branch=` written by the old
 *  directory for them never reaches here (next.config.mjs). */
export function branchParam(value: string | null | undefined): BranchFilter {
  return value === "senate" || value === "house" ? value : "all";
}

/** The request the directory makes for a branch: its cache key and the
 *  API's `branch` (none for both chambers). The server page and the client
 *  both use it, so the server's first answer is the one the client asks for. */
export function directoryRequest(branch: BranchFilter): { key: string; apiBranch?: string } {
  return { key: `politicians:${branch}`, apiBranch: branch === "all" ? undefined : branch };
}
