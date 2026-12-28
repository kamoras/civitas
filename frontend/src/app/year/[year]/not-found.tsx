import RecordNotFound from "@/components/notFound/RecordNotFound";
import CoverageNote from "@/components/congress/CoverageNote";

export default function YearNotFound() {
  return (
    <RecordNotFound
      label="No year at this address"
      message="No day of this year is in Civitas's record of Congress."
      steps={[
        { href: "/congress", label: "What Congress did on its latest day" },
        { href: "/elections/archive", label: "Every archived election" },
      ]}
    >
      <CoverageNote of="days" />
    </RecordNotFound>
  );
}
