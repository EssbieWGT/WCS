"""Build a standalone TRICARE draft; never modify collection data or publish a report.

Run in the existing collection Python environment (torch, transformers, tzdata):
    pipenv run python scripts/tricareReport.py --preview
    pipenv run python scripts/tricareReport.py --edition AM
    pipenv run python scripts/tricareReport.py --since 2026-09-28T00:00:00-04:00 \
        --until 2026-09-30T08:00:00-04:00 --evaluate harvested/tricare.csv

Each run creates reports/tricare/<cutoff>_<edition>_<unique-id>/ with draft.csv,
review.csv, decisions.csv, and manifest.json. Drafts never update sent history.
Pass --sent-csv PATH (repeatable) for CSVs you have actually finalized/sent.
Default window: 72 hours of first-observed times, capped at --until.
Naive firstEyes timestamps use --source-timezone (America/New_York by default).
The model must already be cached; this script never downloads model weights.

Thresholds and ordering below are uncalibrated starting rules. Classification
scores measure label support, NOT editorial importance or calibrated accuracy.
Only exact normalized URLs/titles are deduplicated; event-level duplicates still
need editorial review. Historical labels are used only by optional evaluation.
This file is self-contained so each client's rules can evolve independently.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import re
import sys
import time
import uuid
import warnings
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from email_safety import restricted_url

CLIENT = "tricare"
RELEVANCE = "substantive reporting, beneficiary experiences or official announcements about TRICARE, the Defense Health Agency or the Military Health System"
IRRELEVANCE = "job advertisements, quizzes, generic advertising, stock reports or unrelated stories with only incidental mentions of military health care"
# Initial baseline: source rules preserve Social/Outbound; specific topics compete
# with News/Other. Undefined historical acronyms are not guessed or auto-assigned.
CATEGORIES = {
    "Congress": "congressional legislation, hearings, military health budgets or the National Defense Authorization Act affecting TRICARE or DHA",
    "Oversight": "audits, inspector general investigations or government accountability reviews of military health care",
    "Shutdown": "a federal government shutdown and its effects on TRICARE or military health care",
    "T5": "TRICARE T-5 regional managed care contract transition, including beneficiary or provider problems during the transition",
    "Contracting": "military health care contract awards, procurement or contract disputes",
    "GLP-1": "TRICARE coverage of GLP-1 medications for obesity, weight loss or diabetes",
    "Pharmacy": "TRICARE pharmacy benefits, prescription drug access, formularies or pharmacy networks",
    "Access to Care": "military patient appointment delays, provider shortages or difficulty obtaining medical care",
    "ABA": "TRICARE autism care and applied behavior analysis therapy benefits",
    "Dental": "TRICARE dental benefits and dental care access",
    "Open Season": "TRICARE open season, enrollment periods or health plan selection",
    "Vaccines": "military health or TRICARE vaccination policies and immunization benefits",
    "Research": "scientific studies about military health care, service member health or TRICARE outcomes",
    "MSO/VSO": "military or veteran service organizations advocating changes to TRICARE or military health care",
    "Commentary": "an opinion column or editorial about TRICARE or military health policy",
    "News": "general substantive news reporting about TRICARE, the Defense Health Agency or the Military Health System",
    "Other": "other substantive military health system developments or beneficiary information",
}
CATEGORY_ORDER = ["Congress", "Oversight", "Shutdown", "T5", "Contracting", "GLP-1", "Pharmacy",
                  "Access to Care", "ABA", "Dental", "Open Season", "Vaccines", "Research",
                  "MSO/VSO", "Commentary", "News", "Social", "Outbound", "Other"]
CATEGORY_ALIASES = {"t-5": "T5", "glp1": "GLP-1", "contracts": "Contracting",
                    "legislation": "Congress", "ndaa": "Congress", "access": "Access to Care"}
SOCIAL_DOMAINS = {"reddit.com", "facebook.com", "linkedin.com", "twitter.com", "x.com"}
OFFICIAL_DOMAINS = {"tricare.mil", "health.mil", "dha.mil", "dvidshub.net"}
UNDEFINED_CATEGORY_CODES = {"SCR", "CPD", "CSR", "REATTRACT", "HFSA", "UYH"}
# These defaults are deliberately visible and can be tuned against held-out data.
INCLUDE_THRESHOLD = 0.75
EXCLUDE_THRESHOLD = 0.30
CATEGORY_THRESHOLD = 0.55
MIN_MARGIN = 0.10
ROOT = Path(__file__).resolve().parents[1]
OUTPUT_COLUMNS = ["id", "name", "published", "outlet", "title", "authors", "category",
                  "market", "categoryorder", "articleorder", "url", "description", "text",
                  "image", "error", "sentiment", "firstEyes"]
AUDIT_COLUMNS = ["decision", "reason", "topic", "relevance_score", "irrelevance_score",
                 "category_score", "category_margin", "category_source", "category_scores",
                 "market_evidence", "input_sha256", "duplicate_of"]

# Match explicit geographic evidence, not publisher location. No bare lowercase "us".
MARKETS = {
    "US": r"United States|USA|U\.S\.?|(?-i:\bUS\b)",
    "UK": r"United Kingdom|Britain|British|\bUK\b|Scotland|England",
    "EU": r"European Union|European Commission|\bEU\b|\bEASA\b|ReFuelEU|FuelEU|Europe|European|Germany|German|France|French|Netherlands|Dutch|Rotterdam|Spain|Spanish|Italy|Italian|Denmark|Danish|Sweden|Swedish|Finland|Finnish|Belgium|Belgian|Greece|Greek|Portugal|Portuguese|Ireland|Irish|Poland|Polish|Austria|Austrian",
    "PRC": r"China|Chinese", "RoK": r"South Korea|South Korean",
    "Australia": r"Australia|Australian", "Canada": r"Canada|Canadian",
    "India": r"India|Indian", "Singapore": r"Singapore|Singaporean",
    "Japan": r"Japan|Japanese", "Brazil": r"Brazil|Brazilian",
    "UAE": r"United Arab Emirates|\bUAE\b|Abu Dhabi|Dubai",
    "Norway": r"Norway|Norwegian", "Malaysia": r"Malaysia|Malaysian",
    "Indonesia": r"Indonesia|Indonesian", "New Zealand": r"New Zealand",
    "Egypt": r"Egypt|Egyptian", "South Africa": r"South Africa|South African",
    "Mexico": r"Mexico|Mexican", "Thailand": r"Thailand|Thai",
    "Kenya": r"Kenya|Kenyan", "Colombia": r"Colombia|Colombian",
    "The Philippines": r"Philippines|Philippine|Filipino", "Panama": r"Panama|Panamanian",
    "Liberia": r"Liberia|Liberian", "Morocco": r"Morocco|Moroccan",
    "Oman": r"Oman|Omani", "Saudi Arabia": r"Saudi Arabia|Saudi",
}
US_STATES = ("Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|"
             "Florida|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|"
             "Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|"
             "Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|"
             "North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|"
             "South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington State|"
             "West Virginia|Wisconsin|Wyoming")


def clean(value):
    value = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    value = re.sub(r"\s+", " ", value).strip()
    return "" if value.lower() in {"nan", "none", "not available", "no description"} else value


def url_key(value):
    """Strip only known tracking parameters; retain meaningful query parameters."""
    try:
        original = str(value or '').strip()
        raw = urlsplit(original)
        if raw.scheme.lower() in {'http', 'https'} and raw.netloc and restricted_url(original):
            return original  # Opaque tracking tokens and clip-specific record fragments.
        parts = urlsplit(clean(value))
        if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
            return ""
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/",
                           urlencode(sorted(query)), ""))
    except ValueError:
        return ""


def title_key(value):
    return re.sub(r"[^\w]+", " ", clean(value).casefold()).strip()


def read_csv(path):
    csv.field_size_limit(100_000_000)
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "url" not in reader.fieldnames:
            raise ValueError(f"CSV needs a url column: {path}")
        return list(reader)


def timestamp(value, source_tz):
    try:
        parsed = datetime.fromisoformat(clean(value).replace("Z", "+00:00"))
        # Reject time-only values found in some edited/harvested CSVs.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=source_tz)
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def cli_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("UTC offset is required, e.g. 2026-09-30T08:00:00-04:00")
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def prepare_candidates(rows, since, until, source_tz, sent_urls):
    candidates, counts = [], Counter()
    for source in rows:
        observed = timestamp(source.get("firstEyes"), source_tz)
        if observed is None:
            counts["missing_or_invalid_firstEyes"] += 1
            continue
        if not since <= observed <= until:
            counts["outside_window"] += 1
            continue
        row = {key: source.get(key, "") or "" for key in OUTPUT_COLUMNS}
        # Do not leak existing manual tags into inference or report proposals.
        row.update({key: "" for key in ["category", "market", "categoryorder", "articleorder"]})
        row.update({key: "" for key in AUDIT_COLUMNS})
        row["_observed"] = observed
        row["_published"] = timestamp(row["published"], source_tz) or observed
        row["_key"] = url_key(row["url"])
        row["decision"] = "pending"
        if not row["_key"]:
            row.update(decision="review", reason="missing_or_invalid_url")
        elif row["_key"] in sent_urls:
            row.update(decision="already_sent", reason="present_in_explicit_sent_csv")
        elif row["_published"] > until:
            row.update(decision="review", reason="publication_after_cutoff")
        candidates.append(row)
    # Keep the earliest observed record for a URL, like the collection archive.
    candidates.sort(key=lambda r: (r["_observed"], r["_key"], r["title"]))
    seen = {}
    for row in candidates:
        if row["_key"] and row["_key"] in seen:
            row.update(decision="duplicate", reason="duplicate_url", duplicate_of=seen[row["_key"]])
        elif row["_key"]:
            seen[row["_key"]] = row["url"]
    counts["candidates"] = len(candidates)
    return candidates, dict(counts)


def article_input(row):
    title = clean(row["title"])
    description = clean(row["description"])[:1400]
    # Limit context so a long page cannot overwhelm title and description.
    text = clean(row["text"])[:1800] if clean(row["error"]).upper() != "Y" else ""
    return f"Headline: {title}\nDescription: {description}\nArticle excerpt: {text}"


def infer_market(row):
    if CLIENT == "tricare":
        return "", "not_used_in_historical_tricare_reports", False
    for field in ["title", "description"]:
        text = clean(row[field])
        markets = {name for name, pattern in MARKETS.items()
                   if re.search(r"\b(?:" + pattern + r")\b", text, re.I)}
        states = {match.group(0) for match in re.finditer(r"\b(?:" + US_STATES + r")\b", text, re.I)}
        if states:
            markets.add("US")
        global_scope = bool(re.search(r"\b(global|worldwide|international|IMO|ICAO)\b", text, re.I))
        evidence = f"{field}: " + ", ".join(sorted(markets))
        if global_scope:
            return "International", f"{field}: explicit international scope", False
        if len(markets) > 1:
            return "International", evidence + "; multiple markets need confirmation", True
        if markets:
            market = next(iter(markets))
            if market == "US" and len(states) == 1:
                market = "US - " + next(iter(states)).title().replace("Washington State", "Washington")
            return market, evidence, False
    return "", "no_explicit_geographic_evidence", True


def domain_in(url, domains):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def category_override(row):
    if domain_in(row["url"], SOCIAL_DOMAINS):
        return "Social" if "Social" in CATEGORY_ORDER else None
    if domain_in(row["url"], OFFICIAL_DOMAINS):
        return "Outbound"
    return None


def load_classifier(model, device):
    # Import lazily: --help and --preview do not need ML packages or load weights.
    try:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline
    except ImportError as exc:
        raise RuntimeError("Use the collection environment with torch and transformers installed "
                           "(e.g. pipenv run python). No dependencies were installed.") from exc
    selected_device = (0 if torch.cuda.is_available() else -1) if device == "auto" else int(device)
    tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True)
    weights = AutoModelForSequenceClassification.from_pretrained(model, local_files_only=True)
    if "entailment" not in {str(label).lower() for label in weights.config.label2id}:
        raise ValueError("The selected model must be an NLI classifier with an entailment label")
    print(f"Loaded {model} on {'CPU' if selected_device == -1 else 'GPU ' + str(selected_device)}")
    return pipeline("zero-shot-classification", model=weights, tokenizer=tokenizer,
                    device=selected_device)


def score_batch(classifier, texts, labels, batch_size):
    # Transformers expands every article into one NLI pair per label. Older
    # torch versions warn about that internal iterable length; validate actual
    # article-result counts below instead of emitting hundreds of warnings.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Length of IterableDataset", category=UserWarning)
        results = classifier(texts, candidate_labels=labels, multi_label=True,
                             hypothesis_template="This news article concerns {}.", batch_size=batch_size)
    if isinstance(results, dict):
        results = [results]
    if len(results) != len(texts):
        raise ValueError("Classifier returned an unexpected number of results")
    scores = []
    for result in results:
        mapping = dict(zip(result["labels"], result["scores"]))
        if set(mapping) != set(labels) or any(not math.isfinite(float(s)) or not 0 <= float(s) <= 1
                                              for s in mapping.values()):
            raise ValueError("Classifier returned invalid label scores")
        scores.append({key: float(value) for key, value in mapping.items()})
    return scores


def classify_candidates(rows, classifier, args):
    pending = [row for row in rows if row["decision"] == "pending"]
    labels = [RELEVANCE, IRRELEVANCE] + list(CATEGORIES.values())
    for start in range(0, len(pending), args.batch_size):
        batch = pending[start:start + args.batch_size]
        texts = [article_input(row) for row in batch]
        print(f"Classifying {start + 1}-{start + len(batch)} of {len(pending)}", flush=True)
        # Inference failures abort the run, rather than silently excluding stories.
        outputs = score_batch(classifier, texts, labels, args.batch_size)
        for row, text, scores in zip(batch, texts, outputs):
            ranked = sorted(((name, scores[label]) for name, label in CATEGORIES.items()),
                            key=lambda pair: (-pair[1], list(CATEGORIES).index(pair[0])))
            topic, top_score = ranked[0]
            margin = top_score - ranked[1][1]
            row.update(topic=topic, relevance_score=scores[RELEVANCE],
                       irrelevance_score=scores[IRRELEVANCE], category_score=top_score,
                       category_margin=margin, category_scores=json.dumps(dict(ranked)),
                       category_source="zero_shot", input_sha256=hashlib.sha256(text.encode()).hexdigest())
            market, evidence, uncertain_market = infer_market(row)
            row.update(market=market, market_evidence=evidence)
            override = category_override(row)
            category = override or topic
            if override:
                row["category_source"] = "source_domain_rule"
            if CLIENT == "saf" and category in {"Policy", "Business"}:
                category = (("US " if market == "US" or market.startswith("US - ") else "International ")
                            + category) if market else ""
            row["category"] = category
            reasons = []
            headline_codes = set(re.findall(r"\b[A-Z][A-Z0-9-]+\b", clean(row["title"])))
            if headline_codes & UNDEFINED_CATEGORY_CODES or "reattract" in clean(row["title"]).lower():
                reasons.append("undefined_historical_category_code")
            rel, irrelevant = scores[RELEVANCE], scores[IRRELEVANCE]
            if not clean(row["title"]):
                reasons.append("missing_headline")
            if rel <= args.exclude_threshold and irrelevant >= args.include_threshold and not reasons:
                row.update(decision="exclude", reason="low_relevance_and_strong_exclusion_support")
                continue
            if rel < args.include_threshold:
                reasons.append("uncertain_relevance")
            if rel - irrelevant < args.min_margin:
                reasons.append("conflicting_relevance_scores")
            if not override and (top_score < args.category_threshold or margin < args.min_margin):
                reasons.append("uncertain_category")
            if uncertain_market:
                reasons.append("uncertain_market")
            row.update(decision="review" if reasons else "include",
                       reason=";".join(reasons) or "passes_initial_rules")


def assemble_report(rows):
    """Category sequence, then newest publication, then title/URL for stable ties."""
    included = sorted((r for r in rows if r["decision"] == "include"),
                      key=lambda r: (CATEGORY_ORDER.index(r["category"]),
                                     -r["_published"].timestamp(), title_key(r["title"]), r["_key"]))
    seen_titles, selected = {}, []
    for row in included:
        key = title_key(row["title"])
        if key and key in seen_titles:
            row.update(decision="duplicate", reason="same_normalized_headline_in_draft",
                       duplicate_of=seen_titles[key])
            continue
        if key:
            seen_titles[key] = row["url"]
        selected.append(row)
    categories = [category for category in CATEGORY_ORDER if any(r["category"] == category for r in selected)]
    order = Counter()
    for row in selected:
        order[row["category"]] += 1
        row["categoryorder"] = categories.index(row["category"]) + 1
        row["articleorder"] = order[row["category"]]
    return selected


def normalize_category(value):
    value = clean(value)
    canonical = {name.casefold(): name for name in CATEGORY_ORDER}
    return CATEGORY_ALIASES.get(value.casefold(), canonical.get(value.casefold(), value))


def evaluate(rows, path):
    truth = {url_key(r["url"]): r for r in read_csv(path) if url_key(r["url"])}
    # Count each URL once, but retain different-URL headline duplicates so
    # suppression of a manually selected version remains visible in evaluation.
    unique = {}
    for row in rows:
        if row["_key"] in truth and row["decision"] != "already_sent":
            unique.setdefault(row["_key"], row)
    matched = list(unique.values())
    category_rows = [r for r in matched if clean(truth[r["_key"]].get("category"))]
    market_rows = [r for r in matched if clean(truth[r["_key"]].get("market"))]
    return {
        "note": "Positive-only comparison for URL-matched candidates in this window. Not precision, "
                "full end-to-end recall, or report-order accuracy. Harvest date is not a report cutoff.",
        "matched_harvested_candidates": len(matched),
        "selected": sum(r["decision"] == "include" for r in matched),
        "needs_review": sum(r["decision"] == "review" for r in matched),
        "excluded": sum(r["decision"] == "exclude" for r in matched),
        "duplicates_suppressed": sum(r["decision"] == "duplicate" for r in matched),
        "category_labeled": len(category_rows),
        "category_matches": sum(normalize_category(r["category"]) == normalize_category(truth[r["_key"]]["category"])
                                for r in category_rows),
        "market_labeled": len(market_rows),
        "market_exact_matches": sum(clean(r["market"]) == clean(truth[r["_key"]]["market"]) for r in market_rows),
        "unsupported_historical_categories": dict(Counter(normalize_category(truth[r["_key"]]["category"])
            for r in category_rows if normalize_category(truth[r["_key"]]["category"]) not in CATEGORY_ORDER)),
    }


def write_csv(path, rows, columns):
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--input", type=Path, default=ROOT / "masterdata" / f"{CLIENT}.csv")
    p.add_argument("--output-root", type=Path, default=ROOT / "reports" / CLIENT)
    p.add_argument("--since", type=cli_timestamp, help="Inclusive firstEyes cutoff, with UTC offset")
    p.add_argument("--until", type=cli_timestamp, default=None, help="Inclusive cutoff, with UTC offset; default now")
    p.add_argument("--lookback-hours", type=float, default=72)
    p.add_argument("--source-timezone", default="America/New_York")
    p.add_argument("--edition", choices=["AM", "PM", "adhoc"], default="adhoc")
    p.add_argument("--sent-csv", type=Path, action="append", default=[], help="Finalized CSV to exclude; repeatable")
    p.add_argument("--evaluate", type=Path, help="Harvested CSV for positive-only evaluation, never model input")
    p.add_argument("--model", default="facebook/bart-large-mnli", help="Cached NLI model ID or local directory")
    p.add_argument("--device", default="auto", help="auto, -1 for CPU, or CUDA device number")
    p.add_argument("--batch-size", type=int, default=8, help="Actual pipeline inference batch size")
    p.add_argument("--include-threshold", type=float, default=INCLUDE_THRESHOLD)
    p.add_argument("--exclude-threshold", type=float, default=EXCLUDE_THRESHOLD)
    p.add_argument("--category-threshold", type=float, default=CATEGORY_THRESHOLD)
    p.add_argument("--min-margin", type=float, default=MIN_MARGIN)
    p.add_argument("--preview", action="store_true", help="Print candidate counts; no model, downloads, or file writes")
    return p


def main(argv=None, classifier=None):
    p = parser()
    args = p.parse_args(argv)
    if args.batch_size < 1 or not math.isfinite(args.lookback_hours) or args.lookback_hours <= 0:
        p.error("batch-size and lookback-hours must be positive")
    if any(not math.isfinite(v) or not 0 <= v <= 1 for v in
           [args.include_threshold, args.exclude_threshold, args.category_threshold, args.min_margin]):
        p.error("thresholds and min-margin must be between 0 and 1")
    if args.exclude_threshold >= args.include_threshold:
        p.error("exclude-threshold must be below include-threshold")
    if args.device != "auto" and not re.fullmatch(r"-1|\d+", args.device):
        p.error("device must be auto, -1, or a CUDA device number")
    until = args.until or datetime.now(timezone.utc)
    since = args.since or until - timedelta(hours=args.lookback_hours)
    if since >= until:
        p.error("since must be before until")
    try:
        source_tz = ZoneInfo(args.source_timezone)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError("Time zone data unavailable. Use the collection environment with tzdata installed.") from exc
    start = time.perf_counter()
    sent_urls = {url_key(row["url"]) for path in args.sent_csv for row in read_csv(path)}
    rows, counts = prepare_candidates(read_csv(args.input), since, until, source_tz, sent_urls)
    print(json.dumps({"client": CLIENT, "since": since.isoformat(), "until": until.isoformat(),
                      "counts": counts, "initial_decisions": dict(Counter(r["decision"] for r in rows))}, indent=2))
    if args.preview:
        return None
    if any(row["decision"] == "pending" for row in rows):
        classifier = classifier if classifier is not None else load_classifier(args.model, args.device)
        classify_candidates(rows, classifier, args)
    draft = assemble_report(rows)
    evaluation = evaluate(rows, args.evaluate) if args.evaluate else None
    # Unique run directory, exclusive creation: never replace a previous draft or source.
    destination = args.output_root / (until.strftime("%Y%m%dT%H%M%SZ") + "_" + args.edition + "_" + uuid.uuid4().hex[:10])
    destination.mkdir(parents=True, exist_ok=False)
    write_csv(destination / "draft.csv", draft, OUTPUT_COLUMNS)
    write_csv(destination / "review.csv", [r for r in rows if r["decision"] == "review"], OUTPUT_COLUMNS + AUDIT_COLUMNS)
    write_csv(destination / "decisions.csv", rows, OUTPUT_COLUMNS + AUDIT_COLUMNS)
    manifest = {
        "client": CLIENT, "status": "draft_not_sent", "model": args.model,
        "model_revision": getattr(getattr(getattr(classifier, "model", None), "config", None), "_commit_hash", None),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "input": str(args.input.resolve()), "since": since.isoformat(), "until": until.isoformat(),
        "source_timezone": args.source_timezone, "edition": args.edition,
        "sent_csvs": [str(path.resolve()) for path in args.sent_csv],
        "thresholds": {key: getattr(args, key) for key in ["include_threshold", "exclude_threshold", "category_threshold", "min_margin"]},
        "category_order": CATEGORY_ORDER, "article_order": "publication descending, title, URL; within category",
        "category_definitions": CATEGORIES, "relevance_definition": RELEVANCE, "exclusion_definition": IRRELEVANCE,
        "counts": counts, "decisions": dict(Counter(r["decision"] for r in rows)),
        "evaluation": evaluation, "elapsed_seconds": round(time.perf_counter() - start, 3),
        "limitations": ["Uncalibrated baseline; manual review required before sending.",
                        "Market uses explicit headline/description geography; no entity disambiguation.",
                        "Only exact normalized URL/headline duplicates are suppressed.",
                        "Candidate availability follows firstEyes, not publication date.",
                        "Collected text is not versioned; historical replays may contain later text edits."]}
    with (destination / "manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, ensure_ascii=False)
    print(f"Draft: {destination / 'draft.csv'}")
    print(f"Decisions: {manifest['decisions']}; elapsed {manifest['elapsed_seconds']} seconds")
    if evaluation:
        print(json.dumps(evaluation, indent=2))
    return destination


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Report failed: {exc}", file=sys.stderr)
        sys.exit(1)
