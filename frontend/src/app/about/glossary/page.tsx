import Link from "@/components/Link";
import { pageMetadata } from "@/lib/site";
import { AboutPage, Summary, Point, Section, Boxes, Box } from "@/components/about/AboutPage";

export const metadata = pageMetadata({
  title: "Glossary: the terms Civitas uses",
  description:
    "Plain definitions of the terms on Civitas's pages: party-line votes, peers and the seat average, PAC and small-donor money, Martin-Quinn positions, comment periods, budgetary resources and more.",
  path: "/about/glossary",
});

const LINK = "text-phos underline underline-offset-2";

// One box per term, its id the anchor other pages link to
// (/about/glossary#party-line-vote). The definitions restate the site's own
// method pages (/about/scores, /court, /executive/budgets) in one line and
// link there for the method; where the two would differ, the method page
// is right and this one is fixed. A term goes here when a page uses it
// without saying what it means on the first screen.

export default function GlossaryChapter() {
  return (
    <AboutPage
      href="/about/glossary"
      eyebrow="About · terms"
      title="Glossary"
      lede={<p>What the words on these pages mean.</p>}
      intro={
        <p>
          The terms the site uses, each in a sentence or two. Every one links to the page that
          explains its method in full.
        </p>
      }
    >
      <Summary>
        <Point>
          A member is compared with <strong>peers</strong>: the other members of the same chamber
          who caucus with the same party.
        </Point>
        <Point>
          Figures say what the record shows, never better or worse. A comparison is a measurement,
          not a finding of wrongdoing.
        </Point>
      </Summary>

      <Section id="congress" title="Congress">
        <Boxes>
          <Box
            id="roll-call"
            title="Roll call (record vote)"
            dek="A vote on which each member's yea or nay is recorded by name. Votes taken by voice are not, so they can't be counted for any one member."
          />
          <Box
            id="party-line-vote"
            title="Party-line vote"
            dek="A roll call where most of one party voted yes and most of the other voted no."
            links={[{ label: "How breaks are counted", href: "/about/scores#alignment" }]}
          />
          <Box
            id="votes-against-the-party"
            title="Votes against the party"
            dek="The share of party-line votes on which a member sided with most of the other party."
            links={[{ label: "The method", href: "/about/scores#alignment" }]}
          />
          <Box
            id="peers"
            title="Peers"
            dek="The other members of the same chamber who caucus with the same party. An independent counts with the party they caucus with."
            links={[{ label: "Who counts as a peer", href: "/about/scores#peers" }]}
          />
          <Box
            id="seat-average"
            title="Seat average (the dashed tick)"
            dek="For votes against the party, the average break rate of members of the same party in seats that lean the same way. It is an average, so most members sit below it."
            links={[{ label: "The dashed tick", href: "/about/scores#peers" }]}
          />
          <Box
            id="bills-past-committee"
            title="Bills past committee"
            dek="How many of the bills a member sponsored this Congress were reported by a committee, passed a chamber or became law. Committee is where most bills stop."
            links={[{ label: "The method", href: "/about/scores#effectiveness" }]}
          />
          <Box
            id="reported"
            title="Reported by a committee"
            dek="The committee voted to send the bill on to the full chamber, usually with a written report. Most bills are never reported."
          />
          <Box
            id="became-law"
            title="Became law"
            dek="Passed both chambers in the same words, then signed by the president, left unsigned for ten days (Sundays excepted) while Congress sat, or passed again over a veto."
          />
          <Box
            id="cloture"
            title="Cloture"
            dek="A Senate vote to end debate so a question can come to a vote. Most need three-fifths of the senators sworn in (60 of 100); nominations need a simple majority."
          />
          <Box
            id="congressional-record"
            title="Congressional Record and Daily Digest"
            dek="The Record is Congress's official account of each day on the floor, speeches included. The Daily Digest is its summary of what each chamber and its committees did that day."
          />
        </Boxes>
      </Section>

      <Section id="money" title="Campaign money">
        <Boxes>
          <Box
            id="pac"
            title="PAC (political action committee)"
            dek="A committee that pools money for a company, union, trade group or cause and gives it to campaigns. The PAC share says who pays, not what was bought."
            links={[{ label: "PAC money", href: "/about/scores#funding" }]}
          />
          <Box
            id="small-donors"
            title="Small donors"
            dek="People whose gifts to a campaign add up to $200 or less in the election cycle, the line above which the campaign must name each donor."
            links={[{ label: "Known limits", href: "/about/limitations#money" }]}
          />
          <Box
            id="cycle"
            title="Election cycle"
            dek="The period a campaign's money is counted over: two years for a House seat, six for a Senate seat. So a senator's and a representative's totals are read side by side, not ranked."
          />
        </Boxes>
      </Section>

      <Section id="court" title="Supreme Court">
        <Boxes>
          <Box
            id="term"
            title="Term"
            dek="The Court's year, named for the October it opens. A term decides most of its cases by the end of the following June, so most of a term's decisions carry the next year's dates."
          />
          <Box
            id="martin-quinn"
            title="Martin-Quinn position"
            dek="Andrew Martin and Kevin Quinn's estimate of where a justice sits left to right in a term, from every justice's votes in every case. Left is more liberal. It is an estimate from votes, not a rating of anyone's work."
            links={[{ label: "On the Court page", href: "/court" }]}
          />
          <Box
            id="credible-interval"
            title="95% interval"
            dek="The range that, under the estimate's model, holds the true value with 95% probability. Two justices whose ranges overlap can't be told apart on that line."
          />
          <Box
            id="median-justice"
            title="Median justice"
            dek="The justice in the middle of the nine on the left-right line, with four on each side. Their vote decides any case that splits along that line."
          />
          <Box
            id="dissent-and-concurrence"
            title="Majority, dissent and concurrence"
            dek="The majority decides the case. A dissent disagrees with the result. A concurrence agrees with the result but gives reasons of its own."
          />
          <Box
            id="one-vote-case"
            title="One-vote case"
            dek="A case decided by a single vote, such as 5–4."
          />
        </Boxes>
      </Section>

      <Section id="agencies" title="Agencies and rules">
        <Boxes>
          <Box
            id="federal-register"
            title="Federal Register"
            dek="The government's daily publication of agencies' proposed and final rules, notices, and the president's executive orders and proclamations."
          />
          <Box
            id="comment-period"
            title="Comment period"
            dek="The window in which anyone can send an agency comments on a proposed rule, usually on regulations.gov. The agency has to consider them before it finalizes the rule."
          />
          <Box
            id="proposed-and-final-rule"
            title="Proposed rule and final rule"
            dek="A proposed rule is a draft put out for comment. A final rule is the version the agency adopts, and it has the force of law."
          />
          <Box
            id="budgetary-resources"
            title="Budgetary resources"
            dek="The money an agency can commit in a fiscal year: new funding from Congress plus what it carried over."
            links={[{ label: "Agency budgets", href: "/executive/budgets" }]}
          />
          <Box
            id="nomination"
            title="Nomination"
            dek="The president names someone to a post the Senate must confirm. Each has its own number (PN and a number), and one person named to more than one post can hold several."
          />
        </Boxes>
      </Section>

      <Section id="elections" title="Elections">
        <Boxes>
          <Box
            id="how-a-seat-usually-votes"
            title="How a seat usually votes"
            dek="A state's or district's lean, from how it has voted for president. A broad stand-in for local opinion, not a measure of it."
            links={[{ label: "Known limits", href: "/about/limitations" }]}
          />
          <Box
            id="incumbent"
            title="Incumbent"
            dek="The person who holds the seat now and is running to keep it."
          />
          <Box
            id="ballot-measure"
            title="Ballot measure"
            dek="A question voters decide directly, such as an amendment to the state constitution or a citizens' initiative. Civitas quotes each one word for word."
            links={[{ label: "Elections & ballots", href: "/about/elections" }]}
          />
        </Boxes>
        <p className="text-small text-ink-lo">
          Missing a term?{" "}
          <Link href="/feedback" className={LINK}>
            Tell us
          </Link>
          .
        </p>
      </Section>
    </AboutPage>
  );
}
