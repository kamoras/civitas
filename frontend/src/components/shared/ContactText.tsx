"use client";

import { useMounted } from "@/hooks/useMounted";

// An address as the backend writes it, "name [at] agency.gov"
// (backend/app/contact_emails.py: change both together).
const SPELLED_EMAIL =
  /([A-Za-z0-9][A-Za-z0-9._%+'-]{0,63}) \[at\] ((?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,24})/g;

/**
 * Document text with its email addresses as mailto links. The server's HTML
 * and the page data keep the backend's "[at]" spelling, so a scraper reading
 * either finds no address; the links are made in the browser, and a reader
 * without JavaScript still has the spelled-out address.
 */
export default function ContactText({ text }: { text: string }) {
  const mounted = useMounted();
  if (!mounted) return text;
  const parts: React.ReactNode[] = [];
  let end = 0;
  for (const m of text.matchAll(SPELLED_EMAIL)) {
    const [spelled, name, domain] = m;
    parts.push(
      text.slice(end, m.index),
      <a
        key={m.index}
        href={`mailto:${encodeURIComponent(name)}@${domain}`}
        className="underline underline-offset-2 hover:text-phos"
      >
        {name}@{domain}
      </a>
    );
    end = m.index + spelled.length;
  }
  parts.push(text.slice(end));
  return parts;
}
