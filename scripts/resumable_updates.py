"""Checkpoint collection, AI decisions and article results before publication."""

from datetime import datetime
import os
from pathlib import Path
import sys
import time

import getFunc as gf
from safe_files import write_csv_atomic
from update_queue import UpdateQueue, UpdateBusy, update_lock, PENDING_EXIT, BUSY_EXIT


def should_pause():
    deadline = os.environ.get("WCS_WORK_DEADLINE")
    return bool(deadline and time.time() >= float(deadline))


def flush_queue(queue, *, record_empty=False):
    """Clear completed records only after every CSV and timestamp was saved."""
    queue.recover_attempt()
    outputs = queue.state["outputs"]
    completed = [item for item in queue.state["items"] if item["stage"] == "done"]
    # Preserve extracted text even if sentiment was interrupted. Its queued
    # result will replace this provisional row when sentiment finishes.
    provisional = [item for item in queue.state["items"] if item["stage"] == "sentiment"]
    rows = [item["result"] for item in completed + provisional]
    if rows:
        gf.process_csv(
            outputs["archive"], rows, outputs["data"], outputs["uploads"],
            dayNumber=outputs["days"], raise_errors=True, replace_urls=True,
        )
        if outputs.get("companies"):
            companies = gf.pd.read_csv(outputs["companies"], encoding="latin1")
            exported = gf.pd.read_csv(outputs["uploads"])
            aligned = exported.drop(columns=["id"]).merge(companies[["name", "id"]], on="name", how="inner")
            write_csv_atomic(gf.reorder_dataframe_columns(aligned), outputs["uploads"])
        if Path(outputs['archive']).name.lower() == 'tricare.csv':
            from tricare_sources import config
            if config().get('quality_pipeline', False):
                from tricare_quality import export_stories
                export_stories(outputs['data'], outputs['uploads'])
    if completed or provisional or record_empty:
        gf.append_to_json_file(outputs["timestamps"], {
            "timestamp": datetime.now().isoformat(), "entries": len(completed),
            "pending": queue.pending, "partial": bool(queue.pending),
        })
    queue.state["items"] = [
        item for item in queue.state["items"] if item["stage"] not in ("done", "rejected")
    ]
    queue.save()
    queue.clear_if_finished()
    print(f"Saved {len(completed)} completed articles; {queue.pending} work items pending.", flush=True)


def flush_file(path):
    path = Path(path)
    with update_lock(path.with_suffix(".lock")):
        if path.exists():
            flush_queue(UpdateQueue(path))


def _collect(queue, source, *, always_accept=None):
    kind = source.get("kind", "feed")
    if kind == "criticalmention":
        # An optional source failure must never stop the Google Alerts pipeline.
        import logging
        try:
            from criticalmention import collect
            rows = collect(source["config"])
        except Exception:
            logging.exception("Critical Mention collection failed; saved mail will be retried")
            return
        mode = "ready"
    elif kind == "states_csv":
        rows = gf.pd.read_csv(source["url"]).fillna("").to_dict("records")
        for row in rows:
            row["link"] = row["url"]
            row["date"] = row.get("published", "")
        mode = "ready"
    elif kind == "state_feed":
        from bs4 import BeautifulSoup
        import re
        rows = []
        for entry in gf.fetch_feed_entries(source["url"]):
            html = (entry.get("content") or [{}])[0].get("value", "")
            image = re.search(r'<img [^>]*src="([^"]+)"', html)
            # The feed worker returns plain JSON dictionaries: feedparser's
            # virtual "description" alias is stored under "summary".
            description = BeautifulSoup(
                entry.get("summary") or entry.get("description") or html, "html.parser"
            ).get_text().strip()
            rows.append({
                "name": source["name"], "published": entry.get("date", ""),
                "outlet": entry.get("_feed_title", source["name"]),
                "title": entry.get("title", ""), "description": description[:360] + ("[...]" if len(description) > 360 else ""),
                "image": image.group(1) if image else "", "authors": entry.get("author", "Not Available"),
                "text": BeautifulSoup(html, "html.parser").get_text().strip(),
                "url": entry.get("link", ""), "link": entry.get("link", ""),
                "firstEyes": datetime.now().isoformat(),
            })
        mode = "ready"
    else:
        rows = gf.get_multi_feed(gf.pd.DataFrame([source]))
        if not source.get('tricare_quality'):
            filtered_links = {row.get("link") for row in gf.filter_entries_by_link(rows)}
            rows = [row for row in rows if row.get("link") in filtered_links
                    or (always_accept and always_accept(row))]
        mode = source.get("mode", "article")
    if source.get('tricare_quality'):
        for row in rows:
            row['name'] = source.get('name') or row.get('name', '')
            row.setdefault('original_url', row.get('link') or row.get('url', ''))
            row['firstEyes'] = row.get('firstEyes') or datetime.now().isoformat()
            row['tricare_quality'] = True
    outputs = queue.state["outputs"]
    # Read each large archive's URL column once per process, rather than once
    # per feed. Queue membership below also removes duplicates across feeds.
    if not hasattr(queue, "known_urls"):
        queue.known_urls = set()
        if Path(outputs["archive"]).exists():
            queue.known_urls.update(gf.pd.read_csv(outputs["archive"], usecols=["url"])["url"].dropna())
        if not source.get('tricare_quality') and outputs.get("rejects") and Path(outputs["rejects"]).exists():
            rejected = gf.read_rejection_history(outputs["rejects"])
            queue.known_urls.update(
                link for link in rejected["link"].dropna()
                if not (always_accept and always_accept({"link": link}))
            )
    if source.get("provenance"):
        from tricare_sources import record_sources
        try:
            rows = record_sources(rows, source, outputs["archive"], queue)
        except Exception:
            if kind != "criticalmention":
                raise
            import logging
            logging.exception("Critical Mention metadata failed; saved mentions will be retried")
            return
    import logging
    collected = len(rows)
    if source.get('tricare_quality'):
        from tricare_quality import preflight
        rows = preflight(rows)
    elif source.get('tricare_screening'):
        from tricare_sources import config as tricare_config
        from tricare_screening import screen, VERSION
        if tricare_config().get('commercial_screening', True):
            rows = screen(rows, source['tricare_screening'], version=source.get('screening_policy', VERSION))
    rows = [row for row in rows if row.get("link") not in queue.known_urls]
    before = len(queue.state["items"])
    queue.add(rows, mode)
    if source.get('tricare_quality'):
        # Extract before judging context. Legacy queues and other clients keep their stages.
        for item in queue.state['items']:
            if item['row'].get('tricare_quality') and item['stage'] == 'review':
                item['stage'] = 'article'
        queue.save()
    added = len(queue.state["items"]) - before
    logging.info("Source %s: mentions=%d queued=%d duplicates_or_cached=%d",
                 source.get("url", kind), collected, added, collected - added)


def _articles(queue):
    for item in queue.state["items"]:
        if item["stage"] not in ("article", "sentiment", "quality_review"):
            continue
        if should_pause():
            break
        if item["stage"] == "article":
            from email_safety import passive_row, local_article, restricted_url
            if passive_row(item['row']) or restricted_url(item['row'].get('link', '')):
                result = local_article(item['row'])
            elif item["mode"] == "ready":
                result = dict(item["row"])
            elif item["mode"] == "preview":
                result = gf.get_link_preview(item["row"])
            else:
                import newsFunc as nf
                queue.state["active_url"] = item["row"]["link"]
                queue.save()
                result = nf.process_articles([item["row"]], checkpoint_path=queue.attempt_path)[0]
            item["result"] = result
            if item['row'].get('tricare_quality'):
                result['tricare_quality'] = True
                result['name'] = item['row'].get('name', '')
            item["stage"] = "sentiment" if queue.state["outputs"].get("sentiment") else "done"
            if item['row'].get('tricare_quality'):
                item['stage'] = 'quality_review'
            queue.state.pop("active_url", None)
            queue.save()
            queue.attempt_path.unlink(missing_ok=True)
        if item['stage'] == 'quality_review' and not should_pause():
            from tricare_quality import review_result
            decision = review_result(item['row'], item['result'])
            if decision is None:
                queue.save()
                continue
            if not decision:
                item['stage'] = 'rejected'
                queue.save()
                continue
            item['stage'] = 'sentiment' if queue.state['outputs'].get('sentiment') else 'done'
            queue.save()
        if item["stage"] == "sentiment" and not should_pause():
            import aiFunc as ai
            result = item["result"]
            if item['row'].get('tricare_quality'):
                # Classify the chosen story representative during sidecar export only.
                # Saved per-record historical scores remain untouched.
                result.setdefault('sentiment', '')
            else:
                result["sentiment"] = ai.tricare_sentiment_analysis([result])[0]
            item["stage"] = "done"
            queue.save()


def run_update(name, *, archive, data, uploads, timestamps, sources,
               classifier=None, rejects=None, days=3, sentiment=False, companies=None,
               always_accept=None):
    """Normal runs collect fresh feeds; continuation runs only consume saved work."""
    outputs = {"archive": archive, "data": data, "uploads": uploads, "timestamps": timestamps,
               "rejects": rejects, "days": days, "sentiment": sentiment, "companies": companies}
    path = Path(archive).parent / "pending" / (name + ".json")
    try:
        with update_lock(path.with_suffix(".lock")):
            queue = UpdateQueue(path, outputs)
            queue.recover_attempt()
            if any(item["stage"] == "done" for item in queue.state["items"]):
                flush_queue(queue)
            if os.environ.get("WCS_RESUME_ONLY") != "1" and not queue.state["sources"]:
                queue.state["sources"] = [dict(source) for source in sources()]
                queue.save()
            # Snapshot fresh feeds before slow processing can outlast their
            # retention window; then finish accepted backlog before new review.
            while queue.state["sources"] and not should_pause():
                _collect(queue, queue.state["sources"][0], always_accept=always_accept)
                queue.state["sources"].pop(0)
                queue.save()
            _articles(queue)
            reviews = [item["row"] for item in queue.state["items"] if item["stage"] == "review"]
            by_link = {item["row"]["link"]: item for item in queue.state["items"]}

            def decision(row, outcome):
                item = by_link[row["link"]]
                if outcome == "accepted":
                    item["row"] = row
                    item["stage"] = "article"
                elif outcome == "rejected":
                    item["stage"] = "rejected"
                queue.save()

            if reviews and not should_pause():
                if classifier is None:
                    for row in reviews:
                        decision(row, "accepted")
                else:
                    classifier(reviews, on_decision=decision, should_stop=should_pause)
            _articles(queue)
            flush_queue(queue, record_empty=True)
            if name in ("tricare", "immigration", "c2es", "nflps", "joly"):
                import newsFunc as nf
                nf.save_scraped_data(datetime.now().isoformat(), "TRICARE" if name == "tricare" else name)
            return PENDING_EXIT if queue.pending else 0
    except UpdateBusy as error:
        print(str(error), flush=True)
        return BUSY_EXIT


def feed_sources(path, *, mode="article", encoding="utf-8-sig"):
    rows = gf.pd.read_csv(path, encoding=encoding, encoding_errors="replace").fillna("").to_dict("records")
    return [dict(row, mode=mode) for row in rows]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flush", required=True, type=Path)
    args = parser.parse_args()
    try:
        flush_file(args.flush)
    except UpdateBusy as error:
        print(str(error), flush=True)
        sys.exit(BUSY_EXIT)
