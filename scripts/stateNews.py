"""Update state news, saving each completed feed before reading the next."""

import sys
import getFunc as gf
from resumable_updates import run_update


def sources():
    rows = gf.pd.read_csv("./static/media_outlets.csv").fillna("").to_dict("records")
    return [{"url": row["link"], "name": row["name"], "kind": "state_feed"} for row in rows]


if __name__ == "__main__":
    sys.exit(run_update(
        "stateNews", archive="./masterdata/states.csv", data="./data/states.csv",
        uploads="./uploads/states.csv", timestamps="./timestamps/statesTS.json",
        sources=sources,
    ))
