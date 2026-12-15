"""Update tricare with durable progress and bounded batch continuation."""

import sys
import aiFunc as ai
from tricare_sources import sources, classifier, work_path
from resumable_updates import run_update, feed_sources


if __name__ == "__main__":
    sys.exit(run_update(
        "tricare", archive=work_path("masterdata/tricare.csv"), data=work_path("data/tricare.csv"),
        uploads=work_path("uploads/tricare.csv"), timestamps=work_path("timestamps/tricareTS.json"),
        rejects=work_path("masterdata/TricareNo.csv"), classifier=classifier,
        always_accept=ai.tricare_always_accept,
        sources=sources,
        days=3, sentiment=True, companies=None,
    ))
