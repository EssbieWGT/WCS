"""Update nflps with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "nflps", archive="./masterdata/nflps.csv", data="./data/nflps.csv",
        uploads="./uploads/nflps.csv", timestamps="./timestamps/nflps.json",
        rejects="./masterdata/nflpsNo.csv", classifier=ai.nflps_interest_filter,
        sources=lambda: [{"url": "https://www.google.com/alerts/feeds/07456959579114045064/8307463539409162352"}],
        days=3, sentiment=False, companies=None,
    ))
