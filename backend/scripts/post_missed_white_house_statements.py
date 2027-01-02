"""Post White House signing and veto statements that the 15-minute job
missed and that are now past its 48-hour window (bill_milestones
_STATEMENT_MAX_AGE), named by their addresses.

Each statement is read from its own page, as the job reads it, and makes
the posts the job would have made. A post already published, by subject or
source, is never made again, so a re-run posts nothing twice. With --post
it holds the job's lease, so the two never post at once; without it, it
only prints the posts it would make.

    docker exec "$(docker ps -q -f name=civitas_backend)" \\
        python3 scripts/post_missed_white_house_statements.py URL [URL ...]
    # then the same with --post
"""

import argparse
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.database import SessionLocal  # noqa: E402
from app.http_client import make_async_client  # noqa: E402
from app.pipeline import lease  # noqa: E402
from app.pipeline.analyze import bill_milestones  # noqa: E402
from app.pipeline.fetch import white_house_bills  # noqa: E402


async def run(urls: list[str], post: bool) -> int:
    db = SessionLocal()
    failed = 0
    try:
        async with make_async_client() as client:
            for url in urls:
                statement = await white_house_bills.fetch_statement_at(client, url)
                if statement is None:
                    print(f"{url}: not read (see the log line above)")
                    failed += 1
                    continue
                print(f"{url}: published {statement['published']:%Y-%m-%d %H:%M} UTC, "
                      f"{len(statement['signed'])} signed, {len(statement['vetoed'])} vetoed")
                planned = bill_milestones.unposted(db, statement, late=True)
                if not planned:
                    print("  nothing left to post")
                    continue
                if post:
                    subjects = bill_milestones.post_statement(db, statement, late=True)
                    planned = [p for p in planned if p["subject"] in subjects]
                for p in planned:
                    print(f"  {'posted' if post else 'would post'}: {p['title']} | {p['text']} | {p['url']}")
    finally:
        db.close()
    return 1 if failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("urls", nargs="+", help="each statement's whitehouse.gov address")
    parser.add_argument("--post", action="store_true", help="publish the posts (default: only print them)")
    args = parser.parse_args()
    if not args.post:
        sys.exit(asyncio.run(run(args.urls, post=False)))
    with lease.job(lease.BILL_MILESTONES, who="missed White House statements") as held:
        if not held:
            print("The White House job or a data reset holds the lease: try again in a few minutes.")
            sys.exit(1)
        sys.exit(asyncio.run(run(args.urls, post=True)))


if __name__ == "__main__":
    main()
