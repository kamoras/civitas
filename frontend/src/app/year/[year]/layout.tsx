import type { Metadata } from "next";

/** The title this route's 404 shows (see congress/[date]/layout.tsx). */
export const metadata: Metadata = { title: "Year not found" };

export default function YearLayout({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}
