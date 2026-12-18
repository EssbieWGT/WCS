import time
import random
import json
from contextlib import contextmanager, ExitStack
from datetime import datetime
from html import unescape
from newspaper import Article
from bs4 import BeautifulSoup
from urllib.parse import urlparse, urljoin
from playwright.sync_api import sync_playwright
import re
import os
from process_limits import run_worker
import request_policy
from email_safety import passive_row, local_article, restricted_url

ARTICLE_DEADLINE_SECONDS = 60

# File to store the scrape log
SCRAPED_BYTES_FILE = "./development/scraped_bytes.txt"
# These count captured HTML, not verified complete article bodies.
total_bytes_scraped = 0
articles_scraped = 0

CAPTCHA_PATTERNS = (
    r"please enable js.*ad blocker",
    r"verify you are not a robot",
    r"requires javascript to work properly",
    r"complete the captcha",
    r"security check.*javascript",
    r"application error.*client-side exception",
    r"as a premium subscriber.*error processing",
    r"anyone can view, post, and comment to this community",
    r"you are human.",
    r"please make sure your browser supports JavaScript and cookies",
    r"our systems have detected unusual traffic from your computer network",
    r"microsoft start app logo",
    r"px-captcha",
    r"7-day free trial",
    r"an error has occurred",
    r"log in to continue."
)


@contextmanager
def _browser_session():
    """Share a browser within a batch; each article still gets an isolated context."""
    with ExitStack() as stack:
        browser = None
        try:
            playwright = stack.enter_context(sync_playwright())
            browser = playwright.chromium.launch(
                channel='msedge', headless=True,
            )
        except Exception as e:
            print(f"Browser unavailable; using available feed content: {e}")
        try:
            yield browser
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception as e:
                    print(f"Error closing browser: {e}")


def _fetch_article_with_browser(url: str, browser, timeout: int = 30000, *, on_html=None) -> str:
    """Make one navigation attempt and preserve any HTML already loaded on failure."""
    global total_bytes_scraped, articles_scraped
    if browser is None:
        return ""

    context = None
    html_content = ""
    try:
        if not request_policy.before_request(url):
            return ""
        context = browser.new_context(
            locale="en-US",
            viewport={"width": 1280, "height": 800},
            java_script_enabled=True,
            service_workers='block',
        )
        context.set_default_navigation_timeout(timeout)
        context.set_default_timeout(timeout)
        page = context.new_page()
        page.set_extra_http_headers({
            "Accept-Language": "en-US,en;q=0.9",
            "DNT": "1"
        })
        # Stop as soon as the main document signals a block, even if navigation
        # subsequently stalls. This state survives a worker deadline.
        blocked = []
        visited_hosts = {request_policy.hostname(url)}

        def guard_navigation(route):
            request = route.request
            if restricted_url(request.url):
                route.abort()
                return
            if request.resource_type == "document" and request.frame == page.main_frame:
                host = request_policy.hostname(request.url)
                reason = request_policy.skip_reason(request.url)
                if reason:
                    print(f"Skipping navigation to {request.url}: {reason}", flush=True)
                    blocked.append(reason)
                    route.abort()
                    return
                if host not in visited_hosts:
                    if not request_policy.before_request(request.url):
                        blocked.append("redirected host unavailable")
                        route.abort()
                        return
                    visited_hosts.add(host)
            # Playwright routes do not intercept subsequent server redirects.
            # Fetch each hop explicitly, including asset redirects, before fulfilment.
            target = request.url
            method = request.method
            response = None
            try:
                for _ in range(10):
                    if restricted_url(target):
                        route.abort()
                        return
                    response = route.fetch(url=target, method=method, max_redirects=0)
                    if response.status not in (301, 302, 303, 307, 308):
                        route.fulfill(response=response)
                        return
                    location = response.headers.get('location')
                    if not location:
                        route.abort()
                        return
                    status = response.status
                    target = urljoin(target, location)
                    response.dispose()
                    response = None
                    if restricted_url(target):
                        route.abort()
                        return
                    if request.resource_type == 'document':
                        if not request_policy.before_request(target):
                            route.abort()
                            return
                    if ((status == 303 and method != 'HEAD')
                            or (status in (301, 302) and method == 'POST')):
                        method = 'GET'
                route.abort()
            except Exception:
                route.abort()
            finally:
                if response is not None:
                    response.dispose()

        page.route("**/*", guard_navigation)
        # Cover popups and frames as well as the article page.
        context.route("**/*", guard_navigation)

        def inspect_response(response):
            if response.request.resource_type != "document" or response.frame != page.main_frame:
                return
            if response.status not in (403, 429) and not (
                response.status == 503 and response.headers.get("retry-after")
            ):
                return
            reason = f"HTTP {response.status}"
            for target in {url, response.url}:
                request_policy.record_block(target, reason, response.headers.get("retry-after"))
            blocked.append(reason)

        page.on("response", inspect_response)
        try:
            # Preserve the existing readiness condition and 30-second navigation budget.
            print(f"Navigation started for {url} (timeout={timeout}ms)", flush=True)
            page.goto(url, timeout=timeout, wait_until="networkidle")
        except Exception as e:
            print(f"Navigation incomplete for {url}; checking loaded HTML: {e}")
        if blocked:
            return ""
        print(f"HTML capture started for {url}", flush=True)
        html_content = page.content()
        reason = block_page_reason(html_content)
        if reason:
            html_content = ""
            for target in {url, page.url}:
                request_policy.record_block(target, reason)
            return ""
        if html_content:
            bytes_scraped = len(html_content.encode('utf-8'))
            total_bytes_scraped += bytes_scraped
            articles_scraped += 1
            print(f"Captured {bytes_scraped} HTML bytes from {url}. Total bytes: {total_bytes_scraped}")
            if on_html is not None:
                on_html(html_content)
    except Exception as e:
        print(f"Error capturing page {url}: {e}")
    finally:
        if context is not None:
            try:
                print(f"Article context cleanup started for {url}", flush=True)
                context.close()
            except Exception as e:
                print(f"Error closing article context for {url}: {e}")
    return html_content


def block_page_reason(html):
    """Recognize short challenge pages without matching scripts or news bodies."""
    soup = BeautifulSoup(html or "", "html.parser")
    for node in soup.select("script, style, noscript"):
        node.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = soup.get_text(" ", strip=True)
    pattern = r"unusual (?:activity|traffic)|access denied|too many requests|verify (?:that )?you are (?:a )?human|verify you are not a robot|complete the captcha|temporarily blocked"
    if re.search(pattern, title, re.I) or (len(text) < 2000 and re.search(pattern, text, re.I)):
        return "access challenge or unusual activity page"
    if soup.select_one("#px-captcha, .px-captcha, #captcha, .g-recaptcha") and len(text) < 2000:
        return "CAPTCHA page"
    return ""


def fetch_article_with_playwright(url: str, timeout: int = 30000) -> str:
    """Bound standalone browser capture, including startup and cleanup."""
    global total_bytes_scraped, articles_scraped
    if restricted_url(url):
        return ''
    try:
        html = run_worker("html", {"url": url, "timeout": timeout}, max(ARTICLE_DEADLINE_SECONDS, timeout / 1000 + 30))["html"]
        if html:
            total_bytes_scraped += len(html.encode("utf-8"))
            articles_scraped += 1
        return html
    except Exception as error:
        print(f"Standalone fetch failed for {url}: {error}", flush=True)
        return ""


def _plain_text(value) -> str:
    if not isinstance(value, str):
        return ""
    if re.search(r"<[a-zA-Z!/][^>]*>", value):
        value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    return unescape(value).strip()


def _usable_text(value) -> bool:
    if not isinstance(value, str) or value.strip().lower() in (
        "", "nan", "none", "not available", "no description"
    ):
        return False
    return not any(re.search(pattern, value, re.IGNORECASE) for pattern in CAPTCHA_PATTERNS)


def _page_metadata(soup, url: str) -> dict:
    def meta(*selectors):
        for selector in selectors:
            tag = soup.select_one(selector)
            value = tag.get("content", "") if tag is not None else ""
            if _usable_text(value):
                return value
        return ""

    image = meta('meta[property="og:image"]', 'meta[name="twitter:image"]')
    return {
        "title": meta('meta[property="og:title"]') or (
            soup.title.get_text(" ", strip=True) if soup.title else ""
        ),
        "description": meta(
            'meta[property="og:description"]', 'meta[name="description"]',
            'meta[name="twitter:description"]'
        ),
        "outlet": meta('meta[property="og:site_name"]'),
        "image": urljoin(url, image) if image else ""
    }


def _alternate_article_body(soup, row: dict) -> tuple[str, str]:
    """Recover bodies from explicit page/feed structures, without additional requests."""
    candidates = []
    article_types = {
        "Article", "NewsArticle", "ReportageNewsArticle", "AnalysisNewsArticle",
        "OpinionNewsArticle", "BlogPosting", "ScholarlyArticle"
    }
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            pending = [json.loads(script.get_text())]
        except (ValueError, TypeError):
            continue
        while pending:
            value = pending.pop()
            if isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, dict):
                types = value.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if isinstance(types, list) and any(
                    isinstance(kind, str) and kind.rsplit("/", 1)[-1] in article_types
                    for kind in types
                ):
                    body = _plain_text(value.get("articleBody"))
                    if _usable_text(body):
                        candidates.append((body, "structured_article_body"))
                pending.extend(item for item in value.values() if isinstance(item, (dict, list)))

    for node in soup.select('[itemprop="articleBody"], article'):
        container = BeautifulSoup(str(node), "html.parser")
        for unwanted in container.select("script, style, nav, aside, header, footer, form, noscript"):
            unwanted.decompose()
        paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p")]
        explicit_body = node.get("itemprop") == "articleBody"
        body = container.get_text("\n", strip=True) if explicit_body else "\n\n".join(paragraphs)
        # Generic article elements may be teaser cards. Require substantive paragraphs.
        if _usable_text(body) and (explicit_body or (len(paragraphs) >= 2 and len(body.split()) >= 80)):
            candidates.append((body, "article_container"))

    body = _plain_text(row.get("text"))
    if _usable_text(body):
        candidates.append((body, "feed_text"))
    content = row.get("content", [])
    content = content if isinstance(content, list) else [content]
    for item in content:
        body = _plain_text(item.get("value") if isinstance(item, dict) else item)
        if _usable_text(body):
            candidates.append((body, "feed_content"))

    return max(candidates, key=lambda candidate: len(candidate[0]), default=("", ""))


def parse_article(url: str, html_content: str, row: dict, *, use_newspaper=True, checkpoint=None) -> dict:
    """Prefer the existing Newspaper body; recover other bodies before using excerpts."""
    if passive_row(row):
        return local_article(row)
    if row.get('tricare_quality'):
        from tricare_quality import extract_result
        return extract_result(url, html_content, row, checkpoint=checkpoint)
    now = datetime.now().isoformat()
    soup = BeautifulSoup(html_content or "", "html.parser")
    metadata = _page_metadata(soup, url)
    excerpts = [
        _plain_text(row.get("summary")), _plain_text(row.get("description")),
        _plain_text(metadata["description"])
    ]
    excerpt = max((text for text in excerpts if _usable_text(text)), key=len, default="")
    article = None
    body = ""
    source = ""
    if html_content and use_newspaper:
        try:
            # Extraction uses the captured HTML only; skip image-validation downloads.
            article = Article(url, fetch_images=False, follow_meta_refresh=False)
            article.download(input_html=html_content, ignore_read_more=True)
            article.parse()
        except Exception as e:
            print(f"Newspaper extraction failed for {url}: {e}")

        if article is not None:
            body = getattr(article, "text_cleaned", "") or getattr(article, "text", "")
            if _usable_text(body):
                source = "newspaper"
            else:
                body = ""

    if not body:
        body, source = _alternate_article_body(soup, row)

    def article_value(name):
        value = getattr(article, name, "") if article is not None else ""
        return value if _usable_text(value) else ""

    # Newspaper summaries and metadata remain preferred on its successful path.
    description = (
        article_value("summary") or article_value("meta_description") or excerpt or "Not Available"
    )
    if not body:
        source = "excerpt" if excerpt else "unavailable"
        description = excerpt or "Not Available"

    authors = getattr(article, "authors", []) if article is not None else []
    result = {
        "id": row.get("id", ""),
        "name": row.get("name", ""),
        "published": row.get("date", row.get("published", "Not Available")),
        "outlet": article_value("meta_site_name") or metadata["outlet"] or urlparse(url).netloc,
        "title": row.get("title") or article_value("title") or metadata["title"] or "Not Available",
        "authors": ", ".join(authors) if body and authors else ("Not Available" if body else ""),
        "description": description,
        "text": body or excerpt or "Not Available",
        "image": article_value("meta_img") or metadata["image"] or row.get("image", ""),
        "url": url,
        # N means an article body was extracted; excerpts remain marked as fallbacks.
        "error": "N" if body else "Y",
        "firstEyes": now
    }
    # Save usable text before optional NLP, which can stall independently of navigation.
    if checkpoint is not None:
        checkpoint(result)
    if source == "newspaper":
        print(f"Summary generation started for {url}", flush=True)
        try:
            article.nlp()
            result["description"] = article_value("summary") or result["description"]
        except Exception as e:
            print(f"Summary generation failed for {url}; retaining article text: {e}")
    if checkpoint is not None:
        checkpoint(result)
    print(f"Article result for {url}: source={source}, words={len(result['text'].split())}, error={result['error']}")
    return result


def process_articles(articles: list[dict], min_delay: float = 0, max_delay: float = 0.5, *, checkpoint_path=None) -> list[dict]:
    """Bound each complete article attempt, including browser cleanup and NLP."""
    global total_bytes_scraped, articles_scraped
    linked_articles = [row for row in articles if row.get("link")]
    if not linked_articles:
        return []

    results = []
    for index, row in enumerate(linked_articles, 1):
        if passive_row(row) or restricted_url(row['link']):
            results.append(local_article(row))
            continue
        polite_delay(min_delay, max_delay)
        print(f"Article {index}/{len(linked_articles)}: {row['link']} (deadline={ARTICLE_DEADLINE_SECONDS}s)", flush=True)
        try:
            options = {"checkpoint_path": checkpoint_path} if checkpoint_path is not None else {}
            result = run_worker("article", row, ARTICLE_DEADLINE_SECONDS, **options)
            if result.get("timed_out"):
                print(f"Article deadline reached for {row['link']}; retaining its last saved content.", flush=True)
            results.append(result["article"])
            total_bytes_scraped += result["bytes"]
            articles_scraped += result["captured"]
        except Exception as error:
            print(f"Article attempt failed for {row['link']}: {error}; using feed content.", flush=True)
            if checkpoint_path is not None and os.path.exists(checkpoint_path):
                with open(checkpoint_path, encoding="utf-8") as handle:
                    results.append(json.load(handle)["article"])
                print("Retaining the article content saved before the worker failed.", flush=True)
            else:
                results.append(parse_article(row["link"], "", row))
    return results


# Helper function to introduce random delays (polite scraping)
def polite_delay(min_delay: float, max_delay: float) -> bool:
    delay = random.uniform(min_delay, max_delay)
    print(f"Waiting for {delay:.2f} seconds...")
    time.sleep(delay)
    return True

def save_scraped_data(firstEyes: str, Search: str):
    """
    Saves the count of articles, total bytes scraped, and the datestamp to `scraped_bytes_total.txt`.

    Args:
        firstEyes (str): The timestamp for logging.
    """
    global total_bytes_scraped, articles_scraped
    # Convert firstEyes timestamp to a human-readable format
    try:
        timestamp = datetime.fromisoformat(firstEyes).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")  # Default if firstEyes is invalid
    log_entry = f"{timestamp} | Articles: {articles_scraped} | Total Bytes: {total_bytes_scraped} | Search: {Search}\n"
    try:
        # Append log entry to the file
        with open(SCRAPED_BYTES_FILE, "a") as f:
            f.write(log_entry)
        print(f"Scraped data logged: {log_entry.strip()}")
    except Exception as e:
        print(f"Error writing to log file: {e}")
