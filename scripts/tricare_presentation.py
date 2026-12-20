"""Deterministic display policy, independent of matching anchors and CSV identity."""
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from mention_identity import normalized, content_text
from email_safety import restricted_url


def publication_key(row):
    from tricare_quality import digest
    return digest(row.get('original_url') or row.get('url') or row.get('link') or
                  json.dumps({k: row.get(k) for k in ('outlet','title','published')}, sort_keys=True))[:24]


def priorities():
    from tricare_sources import config
    path = config().get('outlet_priorities') or Path(__file__).resolve().parents[1]/'config/tricare-priorities.json'
    return json.loads(Path(path).read_text(encoding='utf-8'))


def outlet_policy(row, table):
    from tricare_quality import domain_is
    label = normalized(row.get('outlet'))
    for item in table:
        if (domain_is(row.get('url',''), item.get('domains', []))
                or label in [normalized(v) for v in item.get('labels', [])]):
            return item
    return {}


def usable_link(row):
    """Successful saved retrieval evidence, never syntactic validation alone."""
    from tricare_quality import extraction_status
    url = row.get('url') or row.get('link','')
    if restricted_url(url):
        return ''
    proof = row.get('link_verification') or {}
    if (isinstance(proof, dict) and proof.get('status') == 200
            and proof.get('url') == url and proof.get('usable') is True):
        return url
    if row.get('error') == 'N' and extraction_status(row) in ('primary_article','legacy_body_unverified'):
        return url
    return ''


def display_link(row):
    """Keep stored links available for manual clicks; never fetch or verify them."""
    url = row.get('url') or row.get('link') or ''
    try:
        parts = urlsplit(url)
        return url if parts.scheme.lower() in ('http','https') and parts.hostname and not (parts.username or parts.password) else ''
    except (TypeError,ValueError):
        return ''


def rank(row, table):
    from tricare_quality import domain_is, extraction_status
    policy = outlet_policy(row, table)
    origin = row.get('verified_origin') or {}
    verified = (isinstance(origin, dict) and origin.get('verified') is True and bool(origin.get('evidence'))
                and bool(origin.get('domain')) and domain_is(row.get('url',''), [origin['domain']]))
    dma = re.search(r'\bDMA\s*:\s*(\d+)\b', row.get('market',''), re.I)
    words = len(content_text(row.get('text')).split())
    # Missing prominence/market remains neutral, never synthesized from geography.
    return (int(verified), int(policy.get('tier',0)), int(bool(usable_link(row))),
            int(extraction_status(row) == 'primary_article'), min(4, words//150),
            int(policy.get('priority',0)), -int(dma.group(1)) if dma else -10000)


def present(report, table=None, previous=None, overrides=None, classifier=None):
    from tricare_quality import timestamp, similarity, content_text as plain
    table = priorities() if table is None else table
    previous = previous or {}
    overrides = overrides or {}
    old = {g['story_id']: g for g in previous.get('clusters',[])}
    rows = report['records']
    def publication_time(row):
        published = timestamp(row)
        return published.timestamp() if published else float('-inf')
    for row in rows:
        row['_display_key'] = publication_key(row)
        row['normalized_outlet'] = row.get('normalized_outlet') or row.get('outlet') or (urlsplit(display_link(row)).hostname if display_link(row) and not restricted_url(display_link(row)) else '') or 'Source unavailable'
    for group in report['clusters']:
        members = group['members']
        by_key = {publication_key(rows[i]): i for i in members}
        prior = dict(old.get(group['story_id'], {}))
        chosen = overrides.get(group['story_id'])
        if chosen in by_key:
            representative = by_key[chosen]
            reason = 'editor selection'
        else:
            representative = min(members, key=lambda i: (tuple(-v for v in rank(rows[i],table)),
                timestamp(rows[i]).timestamp() if timestamp(rows[i]) else float('inf'), publication_key(rows[i])))
            current = by_key.get(prior.get('representative_key'))
            if current is not None and rank(rows[current],table) >= rank(rows[representative],table):
                representative = current
            reason = 'deterministic publisher, retrieval, completeness, outlet and DMA ranking'
        row = rows[representative]
        dates = [date for i in members if (date := timestamp(rows[i])) is not None]
        prior_first = timestamp({'published':prior.get('first_published')})
        if prior_first is not None:
            dates.append(prior_first)
        first = min(dates) if dates else None
        selected_date = timestamp(row)
        group['first_published'] = first.isoformat() if first else ''
        group['representative_published'] = selected_date.isoformat() if selected_date else ''
        group.update(representative=representative, representative_key=publication_key(row),
                     representative_reason=reason, headline=row.get('title',''),
                     display_sentiment=row.get('sentiment',''), preferred_editorial_url=display_link(row))
        # Reuse the previous canonical classification only for highly similar complete bodies.
        prior_row = next((r for r in previous.get('records',[]) if publication_key(r)==prior.get('representative_key')),None)
        if prior_row and prior.get('display_sentiment','') != '' and group['representative_key'] == prior.get('representative_key') and plain(row.get('text')) == plain(prior_row.get('text')):
            group['display_sentiment'] = prior['display_sentiment']
        elif classifier and group['display_sentiment'] == '':
            same = False
            if prior_row and prior.get('display_sentiment','') != '':
                yes, evidence = similarity(row,prior_row)
                wa, wb = len(plain(row.get('text')).split()),len(plain(prior_row.get('text')).split())
                same = yes and evidence['containment'] >= .97 and evidence['kind']=='syndication' and .9 <= wa/max(1,wb) <= 1.1
            if same:
                group['display_sentiment'] = prior['display_sentiment']
            else:
                group['display_sentiment'] = classifier(row)
        group['children'] = [dict(key=publication_key(rows[i]), outlet=rows[i].get('normalized_outlet') or rows[i].get('outlet',''),
                                  published=rows[i].get('published') or rows[i].get('date',''),
                                  market=rows[i].get('market',''), url=display_link(rows[i])) for i in members]
        group['children'].sort(key=lambda child:(publication_time(child),child['key']),reverse=True)
    report['clusters'].sort(key=lambda group:(publication_time({'published':group['first_published']}),group['story_id']),reverse=True)
    return report
