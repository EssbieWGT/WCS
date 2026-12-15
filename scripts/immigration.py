"""Update immigration with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "immigration", archive="./masterdata/immigration.csv", data="./data/immigration.csv",
        uploads="./uploads/immigration.csv", timestamps="./timestamps/immigration.json",
        rejects="./masterdata/immigrationNo.csv", classifier=ai.immigration_interest_filter,
        sources=lambda: feed_sources("./static/immigration.csv"),
        days=3, sentiment=False, companies=None,
    ))
