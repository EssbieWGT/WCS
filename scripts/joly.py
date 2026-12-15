"""Update joly with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "joly", archive="./masterdata/joly.csv", data="./data/joly.csv",
        uploads="./uploads/joly.csv", timestamps="./timestamps/joly.json",
        rejects="./masterdata/jolyNo.csv", classifier=ai.joly_interest_filter,
        sources=lambda: feed_sources("./static/companies.csv", encoding="cp1252"),
        days=7, sentiment=False, companies='./static/companies.csv',
    ))
