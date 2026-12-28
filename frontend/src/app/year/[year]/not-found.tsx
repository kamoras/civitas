import RecordNotFound from "@/components/notFound/RecordNotFound";
import CoverageNote from "@/components/congress/CoverageNote";
import { LATEST_YEAR_HREF } from "@/lib/routes";

export default function YearNotFound() {
  return (
    <RecordNotFound
      label="No year at this address"
      message="No day of this year is in Civitas's record."
      steps={[
        { href: LATEST_YEAR_HREF, label: "The latest year in US politics" },
        { href: "/congress", label: "What Congress did on its latest day" },
        { href: "/elections/archive", label: "Every archived election" },
      ]}
    >
      <CoverageNote of="days" />
    </RecordNotFound>
  );
}
