import { ABOUT_CHAPTERS, ABOUT_OVERVIEW_HREF } from "./aboutPages";
import { COURT_HREF } from "./court";
import type { PoliticianBranch } from "@/types/politicians";

/**
 * Shared hrefs for in-app navigation targets that need a specific URL shape.
 */

/**
 * Where in-app links should point for the Action Center's default (issues) view.
 *
 * Note the explicit `?tab=issues` — it is load-bearing, not decoration. `/action`
 * is a statically prerendered route, and Next's client router reuses the cached
 * entry's search string when a soft navigation targets the same route with an
 * *empty* search. So once a session has loaded `/action?tab=timeline` (a shared
 * link, a bookmark, a refresh), every later `<Link href="/action">` in the app
 * lands back on the timeline tab with `?tab=timeline` still in the address bar —
 * the navbar's own Action Center link could not return you to the default view.
 * A link that names its tab is never reused this way, which is what makes this
 * immune.
 *
 * Bare `/action` stays valid as a public entry point: a cold page load has no
 * client router cache to restore from and renders the issues tab as normal. This
 * constant is only about links followed *inside* an already-running session.
 */
export const ACTION_CENTER_HREF = "/action?tab=issues";

/** The Action Center's Archive tab (the year-in-review timeline). Same
 * reasoning as above. */
export const ACTION_CENTER_ARCHIVE_HREF = "/action?tab=timeline";

/** The Action Center's national-monitors tab. Same reasoning as above. */
export const ACTION_CENTER_MONITORS_HREF = "/action?tab=monitors";

/**
 * One national monitor, opened in place on the Action Center's monitors tab.
 * The tab is named for the same reason as above; `monitor` is read once, when
 * the tab mounts, to expand and scroll to that row.
 */
export function monitorHref(slug: string): string {
  return `${ACTION_CENTER_MONITORS_HREF}&monitor=${encodeURIComponent(slug)}`;
}

/** The Today tab's address: the day being shown (when it isn't the live
 *  view) and the issue expanded on it, so a reload or a shared link opens
 *  the same thing. Writing one without the other opened a different day. */
export function issuesUrl(date: string | null, issue: string | null): string {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  if (issue) params.set("issue", issue);
  const q = params.toString();
  return q ? `/action?${q}` : "/action";
}

/** A federal agency's page, by its Federal Register slug. */
export function agencyHref(slug: string): string {
  return `/agencies/${encodeURIComponent(slug)}`;
}

/**
 * Site search's Documents filter: Explore's hybrid ranking of every federal
 * document, with its own filters (`/search?tab=documents`). `/explore`
 * redirects here (308), but in-app links name the tab, for the same reason
 * as ACTION_CENTER_HREF: `tab` is what makes this the documents list rather
 * than the merged one, and a bare `/search` lands on the merged list.
 * Extra filters are appended with `&` (documentsHref).
 */
export const SEARCH_DOCUMENTS_HREF = "/search?tab=documents";

/** The Documents filter with Explore's own parameters: `q`, `agency` (a
 *  Federal Register slug), `politician_id`, `comment=open`, `type` (a
 *  document type) and `sort` (`relevance` or `date`). */
export function documentsHref(params: Record<string, string | undefined> = {}): string {
  const extra = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) extra.set(k, v);
  const rest = extra.toString();
  return rest ? `${SEARCH_DOCUMENTS_HREF}&${rest}` : SEARCH_DOCUMENTS_HREF;
}

/** Every document open for public comment, rules first. */
export const OPEN_COMMENTS_HREF = documentsHref({ comment: "open" });

/** The Documents filter, limited to an agency's documents (its
 *  sub-agencies' included). */
export function agencyDocumentsHref(slug: string): string {
  return documentsHref({ agency: slug });
}

/** Special elections, vacant seats and every federal election date and
 * deadline (app/elections/calendar). */
export const CALENDAR_HREF = "/elections/calendar";

/**
 * The elections archive: every general election Civitas has kept a record
 * of (`/elections/archive`), and each one's page (`/elections/{cycle}`).
 *
 * The last tab of `SECTIONS.elections`, and the tab an archive page marks
 * as its own. The index never goes empty: before the first archive it says
 * when one starts.
 */
export const ELECTIONS_ARCHIVE_HREF = "/elections/archive";

/** The year in US politics: the year just over, or from December the one
 *  ending (app/year/page.tsx redirects to it). */
export const LATEST_YEAR_HREF = "/year";

/** One year of US politics (app/year/[year]). */
export function yearHref(year: number): string {
  return `/year/${year}`;
}

/** One archived general election's page. */
export function electionArchiveHref(cycle: number): string {
  return `/elections/${cycle}`;
}

/** A race on its archived election's page (the anchor the page gives it,
 *  and the one the old `/elections/{raceId}` links resolve to). */
export function archivedRaceHref(cycle: number, raceId: string): string {
  return `${electionArchiveHref(cycle)}#race-${raceId}`;
}

/**
 * Congress's members: the directory, where a reader finds their senators
 * and representative by state, town or county (`?branch=senate|house`,
 * `?state=`, `?county=`). The page a member's breadcrumb leads back to.
 * `/politicians` redirects here (next.config.mjs). It never reads
 * `?chamber=`: that was the measures page's parameter when it lived at
 * this address, and a `/congress/members?chamber=` link redirects to
 * MEASURES_HREF.
 */
export const MEMBERS_HREF = "/congress/members";

/** The executive branch's hub: the president, agencies, actions, comment
 *  periods and nominations, each from stored records. */
export const EXECUTIVE_HREF = "/executive";

/** Every president, the sitting one first, with the historians' rank. */
export const PRESIDENTS_HREF = "/executive/presidents";

/** The sitting president's record. A server redirect to their
 *  `/politicians/[id]`, resolved from the API on each request
 *  (app/executive/president), so no name or id is written here. */
export const PRESIDENT_HREF = "/executive/president";

/** The sitting president's documents in Explore (executive orders,
 *  proclamations, memoranda), newest first: a redirect resolved like
 *  PRESIDENT_HREF (app/executive/orders). */
/** Every agency's budget, largest first: a page of its own, so the
 * "Budgets" tab is never the same page as "Every agency". Outside
 * /agencies on purpose: every path under it is an agency's slug, which the
 * Federal Register names, so a static page there could shadow an agency.
 * It was /agencies/budget until 2026-10; that address still answers with a
 * permanent redirect while no agency holds the slug (LEGACY_BUDGETS_SLUG). */
export const AGENCY_BUDGETS_HREF = "/executive/budgets";

/** The Budgets page's old address under /agencies (app/agencies/[slug]). */
export const LEGACY_BUDGETS_SLUG = "budget";

export const EXECUTIVE_ORDERS_HREF = "/executive/orders";

/** Every member of a chamber on five plain measures, side by side
 *  (`?chamber=senate|house`). */
export const MEASURES_HREF = "/congress/members/measures";

/** The directory filtered to a state (and a chamber). */
export function membersHref(state?: string | null, branch?: "senate" | "house"): string {
  const params = new URLSearchParams();
  if (branch) params.set("branch", branch);
  if (state) params.set("state", state);
  const q = params.toString();
  return q ? `${MEMBERS_HREF}?${q}` : MEMBERS_HREF;
}

/** One page of a section's navigation. A tab or view with `views` is that
 * many pages, the first of which is its own (same key, same href). */
export interface SectionPage {
  key: string;
  label: string;
  href: string;
  /** Its name where it stands alone (a hub card, site search), when the
   *  label only makes sense beside its siblings ("Week"). */
  title?: string;
  /** Other paths that are this page (`/congress/president/senate`). */
  match?: readonly string[];
  views?: readonly SectionPage[];
  /** Its views are drawn by the page itself (PeriodNav: Day, Week and
   *  Month lead to the period of the date shown, which a fixed href can't). */
  ownToggle?: true;
}

interface Section {
  label: string;
  href: string;
  match: readonly string[];
  tabs: readonly SectionPage[];
}

/**
 * The site's sections and each one's pages, in the order the main
 * navigation, each section's tab bar and its hub's cards list them: one
 * table, so a page added here appears in all of them. `href` is the
 * section's hub; `match` is the paths that count as being in the section
 * (the main navigation's current-section mark).
 *
 * The menus list the `tabs` only, so no section names more than five pages.
 * A tab's `views` are its other pages: a second row of the tab bar on the
 * tab's own pages (SectionTabs). A view's own `views` are a toggle on the
 * page (Day, Week and Month on the floor reports). Every view keeps its
 * own address: a page with its own path renders on the server, is linkable
 * and sits in the sitemap, and the consolidation of the menus (2026-10)
 * needed no redirect.
 *
 * Every tab and view is a page of its own (a link with `aria-current`, not
 * an in-page ARIA tab), and none is ever dropped for the election phase: a
 * page out of its phase (the seat map from election day on) says so itself,
 * so the tab still leads somewhere that explains. The hrefs repeat
 * `ELECTION_MAP_HREF`, `REDISTRICTING_HREF` and `NOMINATIONS_HREF` as
 * literals because those modules import this one; `routes.test.ts` holds
 * them equal. "Week" and "Month" lead to
 * the report of the last week and month Congress met (app/congress/week,
 * app/congress/month), not the calendar's, so a recess never opens on an
 * empty report.
 */
export const SECTIONS = {
  action: {
    label: "Action Center",
    href: ACTION_CENTER_HREF,
    match: ["/action", "/issue", "/year"],
    tabs: [
      { key: "today", label: "Today", href: ACTION_CENTER_HREF },
      { key: "ongoing", label: "Ongoing", href: ACTION_CENTER_MONITORS_HREF },
      { key: "archive", label: "Archive", href: ACTION_CENTER_ARCHIVE_HREF },
      { key: "year", label: "The year", href: LATEST_YEAR_HREF, title: "The year in US politics" },
    ],
  },
  congress: {
    label: "Congress",
    href: "/congress",
    // `/politicians` is every member's, president's and justice's record:
    // most are members, and a president's or justice's page passes its own
    // section to the Navbar (recordTrail).
    match: ["/congress", "/compare", "/politicians"],
    tabs: [
      // The floor's record, four ways: the Congress so far, and a day, a
      // week or a month of it. PeriodNav draws them (ownToggle), so Day,
      // Week and Month open the period of the date being read.
      {
        key: "reports",
        label: "Reports",
        href: "/congress",
        ownToggle: true,
        views: [
          { key: "reports", label: "This Congress", href: "/congress" },
          { key: "day", label: "Day", title: "Latest day", href: "/congress/day" },
          { key: "week", label: "Week", title: "Latest week", href: "/congress/week" },
          { key: "month", label: "Month", title: "Latest month", href: "/congress/month" },
        ],
      },
      // The members: the chamber measure by measure, the directory where a
      // reader finds their own, and two side by side.
      {
        key: "measures",
        label: "Members",
        href: MEASURES_HREF,
        views: [
          // Votes with the president is By the numbers' fifth row; its full
          // page (every vote and the president's position, a chamber per
          // address) is linked from that row and sits under it here.
          {
            key: "measures",
            label: "By the numbers",
            href: MEASURES_HREF,
            match: ["/congress/president"],
          },
          { key: "members", label: "Directory", title: "Members", href: MEMBERS_HREF },
          { key: "compare", label: "Compare", title: "Compare two members", href: "/compare" },
        ],
      },
      { key: "bills", label: "Bills", href: "/congress/bills" },
      { key: "committees", label: "Committees", href: "/congress/committees" },
      // Congress's page only: the Senate confirms. The Executive hub has a
      // card for it (SectionCards' HUB_EXTRAS), since "who did the
      // president nominate" is looked for there too.
      { key: "nominations", label: "Nominations", href: "/congress/nominations" },
    ],
  },
  // Article II: the president, every president, and the agencies that
  // carry out the law. The section's own link is its hub (/executive).
  executive: {
    label: "Executive",
    href: EXECUTIVE_HREF,
    match: [EXECUTIVE_HREF, "/agencies", "/compare/presidents"],
    tabs: [
      { key: "president", label: "The President", href: PRESIDENT_HREF },
      {
        key: "presidents",
        label: "Every president",
        href: PRESIDENTS_HREF,
        views: [
          { key: "presidents", label: "Every president", href: PRESIDENTS_HREF },
          {
            key: "compare",
            label: "Compare",
            title: "Compare presidents",
            href: "/compare/presidents",
          },
        ],
      },
      {
        key: "agencies",
        label: "Agencies",
        href: "/agencies",
        views: [
          { key: "agencies", label: "Every agency", title: "Agencies", href: "/agencies" },
          { key: "budget", label: "Budgets", href: AGENCY_BUDGETS_HREF },
        ],
      },
      { key: "orders", label: "Executive orders", href: EXECUTIVE_ORDERS_HREF },
      { key: "comments", label: "Comment periods", href: OPEN_COMMENTS_HREF },
    ],
  },
  // Article III. Only the Supreme Court is covered, so the label says so.
  court: {
    label: "Supreme Court",
    href: COURT_HREF,
    match: [COURT_HREF],
    tabs: [{ key: "court", label: "Justices and decisions", href: COURT_HREF }],
  },
  elections: {
    label: "Elections",
    href: "/elections",
    match: ["/elections"],
    tabs: [
      { key: "ballots", label: "Ballots", href: "/elections" },
      {
        key: "map",
        label: "Seat map",
        href: "/elections/map?chamber=senate&view=usual",
        views: [
          { key: "map", label: "Seat map", href: "/elections/map?chamber=senate&view=usual" },
          { key: "redistricting", label: "New House maps", href: "/elections/redistricting" },
        ],
      },
      { key: "calendar", label: "Calendar", href: "/elections/calendar" },
      { key: "archive", label: "Archive", href: ELECTIONS_ARCHIVE_HREF },
    ],
  },
  about: {
    label: "About",
    href: ABOUT_OVERVIEW_HREF,
    match: ["/about"],
    tabs: [
      { key: "overview", label: "Overview", href: ABOUT_OVERVIEW_HREF },
      ...ABOUT_CHAPTERS.map((c) => ({ key: c.href, label: c.title, href: c.href })),
    ],
  },
} as const satisfies Record<string, Section>;

export type SectionKey = keyof typeof SECTIONS;
type Keys<T> = T extends { key: infer K }
  ? K | (T extends { views: readonly (infer V)[] } ? Keys<V> : never)
  : never;
/** Any page's key in a section: a tab's, a view's or a view's view's. */
export type SectionTabKey<S extends SectionKey> = Keys<(typeof SECTIONS)[S]["tabs"][number]>;

/** The pages from a section's tab down to the one keyed `key`, the deepest
 *  match first (a tab's first view shares its key): `[Reports, Floor,
 *  Week]` for "week". Empty for null or a key the section hasn't. */
export function tabChain(section: SectionKey, key: string | null): SectionPage[] {
  const walk = (pages: readonly SectionPage[]): SectionPage[] => {
    for (const p of pages) {
      const below = p.views ? walk(p.views) : [];
      if (below.length) return [p, ...below];
      if (p.key === key) return [p];
    }
    return [];
  };
  return key == null ? [] : walk(SECTIONS[section].tabs);
}

/** Every page of a section once, tabs and views: what site search lists.
 *  A view sharing its parent's href is the parent's own page, so the
 *  parent stands for it. */
export function sectionPages(section: SectionKey): SectionPage[] {
  const out: SectionPage[] = [];
  const walk = (pages: readonly SectionPage[], parent: string | null) => {
    for (const p of pages) {
      if (p.href !== parent) out.push(p);
      if (p.views) walk(p.views, p.href);
    }
  };
  walk(SECTIONS[section].tabs, null);
  return out;
}

/** A section's pages one by one, every view's own page once: the hub's
 *  cards, each named by its `title` where it has one. */
export function sectionLeaves(section: SectionKey): SectionPage[] {
  const leaves = (p: SectionPage): SectionPage[] => (p.views ? p.views.flatMap(leaves) : [p]);
  return SECTIONS[section].tabs.flatMap(leaves);
}

/** Every path a tab or view stands for: its own, its `match`, its views'. */
export function pagePaths(page: SectionPage): string[] {
  return [pathOf(page.href), ...(page.match ?? []), ...(page.views ?? []).flatMap(pagePaths)];
}

/** A section's pages other than its hub: what its menu lists under the
 * hub's own link, so no menu names one page twice. */
export function sectionSubpages(section: SectionKey) {
  const { href, tabs } = SECTIONS[section];
  return tabs.filter((t) => t.href !== href);
}

/**
 * The section `pathname` (no query string, as usePathname gives it) is in:
 * the one whose `match` names the longest prefix of it, by whole path
 * segments, so `/compare/presidents` belongs to the section that lists it
 * even when another lists `/compare`. Null for a page that is no section's
 * (the footer's pages, the homepage). A record shared by several sections
 * (`/politicians/[id]`) passes its own to the Navbar instead: see
 * recordTrail.
 */
export function currentSection(pathname: string): SectionKey | null {
  let best: SectionKey | null = null;
  let bestLength = -1;
  for (const key of Object.keys(SECTIONS) as SectionKey[]) {
    for (const p of SECTIONS[key].match) {
      if ((pathname === p || pathname.startsWith(`${p}/`)) && p.length > bestLength) {
        best = key;
        bestLength = p.length;
      }
    }
  }
  return best;
}

/** An href's path, without its query string or fragment. */
export function pathOf(href: string): string {
  return href.split(/[?#]/)[0];
}

/**
 * How a section's tab `href` stands to `pathname`, as its `aria-current`:
 * "page" when it is the page, "true" when the page is one of the tab's
 * views (the Week report under Reports) or sits under one (an agency's page
 * under Agencies, a bill under Bills) and no other tab claims it more
 * closely, else undefined. Never for a tab sharing its path with another
 * (the Action Center's three tabs are one path, told apart by the query
 * string, which this can't read without suspending every page), and
 * nothing counts as under the hub (every page of the section is).
 */
export function currentTab(
  section: SectionKey,
  href: string,
  pathname: string
): "page" | "true" | undefined {
  const { tabs, href: hub } = SECTIONS[section];
  const path = pathOf(href);
  const own = tabs.filter((t) => pathOf(t.href) === path);
  if (own.length !== 1) return undefined;
  if (path === pathname) return "page";
  // An exact path outranks any prefix, a longer prefix a shorter one.
  const EXACT = 10_000;
  const reach = (t: SectionPage) =>
    Math.max(
      -1,
      ...pagePaths(t).map((p) =>
        p === pathname ? EXACT : p !== pathOf(hub) && pathname.startsWith(`${p}/`) ? p.length : -1
      )
    );
  const mine = reach(own[0]);
  if (mine < 0) return undefined;
  return tabs.some((t) => t !== own[0] && reach(t) >= mine) ? undefined : "true";
}

/** One step of a breadcrumb: a page's name and address. */
export interface Crumb {
  label: string;
  href: string;
}

/**
 * Where a member's, president's or justice's record sits in the site: the
 * section of the branch they serve in (the Navbar's current-section mark)
 * and the breadcrumb down to the record. The record keeps one URL,
 * `/politicians/[id]`, whatever the branch (a member who moves from the
 * House to the Senate keeps it, and the public API and feeds link it), so
 * its path can't say which section it is in; the branch does.
 */
export function recordTrail(branch: PoliticianBranch): { section: SectionKey; crumbs: Crumb[] } {
  switch (branch) {
    case "senate":
    case "house":
      return {
        section: "congress",
        crumbs: [
          { label: SECTIONS.congress.label, href: SECTIONS.congress.href },
          { label: "Members", href: MEMBERS_HREF },
        ],
      };
    case "president":
      return {
        section: "executive",
        crumbs: [
          { label: SECTIONS.executive.label, href: SECTIONS.executive.href },
          { label: "Every president", href: PRESIDENTS_HREF },
        ],
      };
    case "scotus":
      return {
        section: "court",
        crumbs: [{ label: SECTIONS.court.label, href: SECTIONS.court.href }],
      };
  }
}
