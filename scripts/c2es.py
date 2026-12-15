"""Update c2es with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "c2es", archive="./masterdata/c2es.csv", data="./data/c2es.csv",
        uploads="./uploads/c2es.csv", timestamps="./timestamps/c2es.json",
        rejects="./masterdata/c2esNo.csv", classifier=ai.c2es_interest_filter,
        sources=lambda: feed_sources("./static/c2es.csv"),
        days=3, sentiment=False, companies=None,
    ))
