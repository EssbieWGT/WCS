"""Persist article-host pacing and cooldowns across sequential workers and runs."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import random
import time
from urllib.parse import urlparse

from safe_files import atomic_text_file
from email_safety import restricted_url

STATE_PATH = Path(__file__).resolve().parents[1] / "development" / "article_request_state.json"
MIN_HOST_INTERVAL_SECONDS = 0.5
MAX_HOST_INTERVAL_SECONDS = 5
BLOCK_COOLDOWN_SECONDS = 24 * 60 * 60
FEED_ONLY_HOSTS = {"researchgate.net", "ft.com"}


def hostname(url):
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return host.removeprefix("www.")


def load_state():
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("expected a host dictionary")
        return state
    except FileNotFoundError:
        return {}


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with atomic_text_file(STATE_PATH) as handle:
        json.dump(state, handle, indent=2)


def skip_reason(url):
    if restricted_url(url):
        return 'passive email policy; tracking and vendor infrastructure are never fetched'
    host = hostname(url)
    if any(host == site or host.endswith("." + site) for site in FEED_ONLY_HOSTS):
        return "feed-only host; keeping original feed content"
    record = load_state().get(host, {})
    until = record.get("blocked_until", 0)
    if until > time.time():
        expires = datetime.fromtimestamp(until, timezone.utc).isoformat()
        return f"host cooldown until {expires}: {record.get('reason', 'access blocked')}"
    return ""


def before_request(url):
    """Return False during a cooldown; otherwise space navigations to this host."""
    reason = skip_reason(url)
    if reason:
        print(f"Skipping page fetch for {url}: {reason}", flush=True)
        return False
    state = load_state()
    host = hostname(url)
    record = state.setdefault(host, {})
    interval = random.uniform(MIN_HOST_INTERVAL_SECONDS, MAX_HOST_INTERVAL_SECONDS)
    delay = max(0, record.get("last_request", 0) + interval - time.time())
    if delay:
        print(f"Waiting {delay:.1f}s before requesting {host}", flush=True)
        time.sleep(delay)
    record["last_request"] = time.time()
    save_state(state)
    return True


def record_block(url, reason, retry_after=None):
    """Keep a blocked host quiet for a day, or longer if Retry-After asks for it."""
    now = time.time()
    until = now + BLOCK_COOLDOWN_SECONDS
    if retry_after:
        try:
            until = max(until, now + max(0, float(retry_after)))
        except (ValueError, TypeError):
            try:
                until = max(until, parsedate_to_datetime(retry_after).timestamp())
            except (ValueError, TypeError, OverflowError):
                pass
    state = load_state()
    record = state.setdefault(hostname(url), {})
    record.update(blocked_until=max(until, record.get("blocked_until", 0)), reason=reason)
    save_state(state)
    print(f"Pausing page fetches for {hostname(url)}: {reason}", flush=True)
