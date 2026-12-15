"""Update EPA news with durable classification and article progress."""

import sys
from resumable_updates import run_update

ISSUE_LIST = [
    {
        "name": "EPA Rollbacks",
        "description": "Changes in federal rules, court decisions, etc., related to the EPA.",
        "prompt_label": "EPA Rollbacks (federal rules, court decisions, deregulation, policy reversals.)",
        "threshold": 0.7
    },
    {
        "name": "Clean Air & Water",
        "description": "Content/Data related to the EPA's work on Clean Air or Clean Water, generally.",
        "prompt_label": "Clean Air & Water (research, environmental data)",
        "threshold": 0.7
    },
        {
        "name": "Oversight",
        "description": "Investigations and oversight of EPA activities.",
        "prompt_label": "Clean Air & Water (watchdog, criticism, GAO, IG, FOIA)",
        "threshold": 0.7
    },
    {
        "name": "Costs & Impacts",
        "description": "Discussions related to how policy changes are inflicting costs on communities.",
        "prompt_label": "Costs & Impacts (quality of life, health, economic harm, community risk)",
        "threshold": 0.7
    },
    {
        "name": "North Carolina",
        "description": "News out of North Carolina related to the EPA.",
        "prompt_label": "North Carolina (North Carolina)",
        "threshold": 0.7
    }, 
    {
        "name": "Opposition & Allies",
        "description": "Statements or activity from environmental NGOs, industry, or State AGs.",
        "prompt_label": "Opposition & Allies (Attorney General, Governor, NGO, statement, press release)",
        "threshold": 0.7
    }
]


def classify(rows, **options):
    # Load the GPU model only after the feed entries have been checkpointed.
    import zeroAI
    return zeroAI.batch_classify_articles(rows, ISSUE_LIST, **options)


if __name__ == "__main__":
    sys.exit(run_update(
        "epn", archive="./masterdata/epn.csv", data="./data/epn.csv",
        uploads="./uploads/epn.csv", timestamps="./timestamps/epnTS.json",
        rejects="./masterdata/epnNo.csv", classifier=classify,
        sources=lambda: [{"url": "https://www.google.com/alerts/feeds/07456959579114045064/7624403593417788679", "mode": "preview"}],
    ))
