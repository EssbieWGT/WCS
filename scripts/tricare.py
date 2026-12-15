"""Update tricare with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "tricare", archive="./masterdata/tricare.csv", data="./data/tricare.csv",
        uploads="./uploads/tricare.csv", timestamps="./timestamps/tricareTS.json",
        rejects="./masterdata/TricareNo.csv", classifier=ai.tricare_interest_filter,
        always_accept=ai.tricare_always_accept,
        sources=lambda: [{"url": "https://www.google.com/alerts/feeds/07456959579114045064/2802828745890061489"}],
        days=3, sentiment=True, companies=None,
    ))
