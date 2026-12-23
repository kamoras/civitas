"""Email addresses in served document text, written "name [at] agency.gov".

A federal notice names the official who answers questions about it, with an
email address. The stored text keeps the address as published; what leaves
the server spells the @ out, so a scraper matching addresses in a page, an
API response or a feed finds none, and a person can still read it. The
site's pages turn it back into a mailto link in the browser
(frontend/src/components/shared/ContactText.tsx, which reads this spelling:
change both together). A scraper that runs the page, or knows the spelling,
still gets the address.
"""

import re

from app.pipeline.lexical_index import HIGHLIGHT_END, HIGHLIGHT_START

AT = " [at] "

# An @ between a name and a dotted domain, so a handle ("@USTreasury") or a
# price ("5 @ $3") is left alone. A search snippet can mark a matched term
# inside the address, so the highlight marks count as part of it.
_EMAIL_AT = re.compile(
    rf"(?<=[A-Za-z0-9_+%.\-{HIGHLIGHT_END}])@"
    rf"(?=[A-Za-z0-9.\-{HIGHLIGHT_START}{HIGHLIGHT_END}]*[A-Za-z0-9{HIGHLIGHT_END}]"
    rf"\.{HIGHLIGHT_START}?[A-Za-z]{{2}})"
)


def spell_out(text: str) -> str:
    """`text` with the @ of each email address spelled out."""
    return _EMAIL_AT.sub(AT, text)


def spell_out_streamed(text: str) -> str:
    """`spell_out` for text still being written: stops before an address
    whose end hasn't arrived, so each result begins with the one before."""
    last_word = re.search(r"\S*\Z", text)
    at = text.find("@", last_word.start())
    return spell_out(text if at < 0 else text[:at])
