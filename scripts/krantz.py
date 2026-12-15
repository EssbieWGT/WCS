"""Update krantz with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "krantz", archive="./masterdata/krantz.csv", data="./data/krantz.csv",
        uploads="./uploads/krantz.csv", timestamps="./timestamps/krantz.json",
        rejects="./masterdata/krantzNo.csv", classifier=ai.krantz_interest_filter,
        sources=lambda: feed_sources("./static/krantz.csv", mode="preview"),
        days=3, sentiment=False, companies=None,
    ))
