"""Update cef with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "cef", archive="./masterdata/cef.csv", data="./data/cef.csv",
        uploads="./uploads/cef.csv", timestamps="./timestamps/cef.json",
        rejects="./masterdata/cefNo.csv", classifier=ai.cef_interest_filter,
        sources=lambda: feed_sources("./static/cef.csv", mode="preview") + [{"url": "./data/states.csv", "kind": "states_csv"}],
        days=3, sentiment=False, companies=None,
    ))
