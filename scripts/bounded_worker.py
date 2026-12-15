"""Private JSON worker entry point; never write archives or timestamps here."""

from contextlib import redirect_stdout
import json
import sys
from process_limits import atomic_json_write
from email_safety import passive_row, local_article, guarded_get


def fetch_feed(url):
    import feedparser

    # Socket timeouts complement the parent's absolute elapsed-time deadline.
    with guarded_get(
        url, timeout=(10, 15), stream=True,
        headers={"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER},
    ) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content) > 5 * 1024 * 1024:
                raise ValueError("RSS response exceeds the 5 MiB limit")
        headers = {key.lower(): value for key, value in response.headers.items()}
        headers.setdefault("content-location", response.url)
        feed = feedparser.parse(bytes(content), response_headers=headers)
        if feed.bozo:
            print(f"Feed parsing warning for {url}: {feed.bozo_exception}")
        # JSON dictionaries have no feedparser aliases; retain RSS/Atom publication dates.
        return {"entries": [dict(entry, date=(entry.get("date") or entry.get("published") or entry.get("updated", "")),
                                 _feed_title=feed.feed.get("title", "Unknown Outlet")) for entry in feed.entries]}


def fetch_article(row, checkpoint_path):
    import newsFunc as news

    if passive_row(row):
        return {'article': local_article(row), 'bytes': 0, 'captured': 0}

    def checkpoint(article):
        atomic_json_write(checkpoint_path, {
            "article": article, "bytes": news.total_bytes_scraped,
            "captured": news.articles_scraped,
        })

    parsed = {}

    def capture_html(html):
        checkpoint(news.parse_article(row["link"], html, row, use_newspaper=False))
        parsed["article"] = news.parse_article(row["link"], html, row, checkpoint=checkpoint)

    checkpoint(news.parse_article(row["link"], "", row))
    reason = news.request_policy.skip_reason(row["link"])
    if reason:
        print(f"Skipping page fetch for {row['link']}: {reason}")
        return {"article": news.parse_article(row["link"], "", row), "bytes": 0, "captured": 0}
    with news._browser_session() as browser:
        html_content = news._fetch_article_with_browser(
            row["link"], browser,
            on_html=capture_html,
        )
        article = parsed.get("article")
        if article is None:
            article = news.parse_article(row["link"], html_content, row, checkpoint=checkpoint)
    return {
        "article": article,
        "bytes": news.total_bytes_scraped,
        "captured": news.articles_scraped,
    }


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    with redirect_stdout(sys.stderr):
        if sys.argv[1] == "feed":
            result = fetch_feed(payload)
        elif sys.argv[1] == "article":
            result = fetch_article(payload, sys.argv[2])
        elif sys.argv[1] == "html":
            import newsFunc as news
            with news._browser_session() as browser:
                html = news._fetch_article_with_browser(
                    payload["url"], browser, payload["timeout"],
                    on_html=lambda html: atomic_json_write(sys.argv[2], {"html": html}),
                )
            result = {"html": html}
        else:
            raise ValueError(f"Unknown operation: {sys.argv[1]}")
    json.dump(result, sys.stdout)
