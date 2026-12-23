"use client";

import { createContext, useContext } from "react";
import type { ActionIssuesResponse } from "@/types/action";

/** The latest day's issues, as the server read them (action/layout.tsx),
 * so Today's list is in the HTML rather than painted after hydration. The
 * same answer the page's own first request gets (lib/api fetchActionIssues
 * with no date); a page opened on another day (?date=) reads its own. */
const ActionInitialContext = createContext<ActionIssuesResponse | null>(null);

export function ActionInitialProvider({
  value,
  children,
}: {
  value: ActionIssuesResponse | null;
  children: React.ReactNode;
}) {
  return <ActionInitialContext.Provider value={value}>{children}</ActionInitialContext.Provider>;
}

export function useActionInitial(): ActionIssuesResponse | null {
  return useContext(ActionInitialContext);
}
