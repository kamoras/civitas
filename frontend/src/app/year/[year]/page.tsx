import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { connection } from "next/server";
import YearReviewView from "@/components/year/YearReviewView";
import { yearHref } from "@/lib/routes";
import { CARD_ALT, cardImage } from "@/lib/seo";
import { absoluteUrl, notFoundMetadata, pageMetadata } from "@/lib/site";
import { fetchYear, yearSummary } from "@/lib/yearServer";

type Props = { params: Promise<{ year: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const review = await fetchYear((await params).year);
  if (!review)
    return notFoundMetadata(
      "Year not found",
      "No day of this year is in Civitas's record of Congress."
    );
  return pageMetadata({
    title: review.title,
    description: yearSummary(review),
    path: yearHref(review.year),
    type: "article",
    images: cardImage(`year=${review.year}`, CARD_ALT.year(review.title, review.tiles)),
  });
}

/** /year/{year}: a year of Congress and its federal election, in boxes. */
export default async function YearPage({ params }: Props) {
  // Per request: the backend isn't reachable under `next build`.
  await connection();
  const review = await fetchYear((await params).year);
  if (!review) notFound();
  return <YearReviewView review={review} pageUrl={absoluteUrl(yearHref(review.year))} />;
}
