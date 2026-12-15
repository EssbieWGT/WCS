"""Precision-first duplicate evidence computed entirely from delivered content.

Similarity is only a review hint. Collection dates are not publication dates,
syndication across outlets is retained, and broadcasts never match web articles.
"""
import hashlib
import json
import re
import unicodedata
from bs4 import BeautifulSoup
from dateutil.parser import parse


BROADCAST = {'radio', 'tv', 'television', 'broadcast'}


def content_text(value):
    value = BeautifulSoup(str(value or ''), 'html.parser').get_text(' ', strip=True)
    value = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(value.split())


def normalized(value):
    value = content_text(value)
    return ' '.join(re.findall(r'\w+', value))


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def features(row):
    # Content hashes retain punctuation and numeric signs; similarity is not identity.
    text = content_text(row.get('transcript') or row.get('text') or row.get('summary')
                      or row.get('description', ''))
    published = row.get('published') or row.get('date', '')
    day = ''
    if re.search(r'\b\d{4}\b', str(published)):
        try:
            day = parse(str(published)).date().isoformat()
        except (ValueError, OverflowError):
            pass
    return dict(title=normalized(row.get('title')), outlet=normalized(row.get('outlet')),
                day=day, publication_date=bool(day and row.get('published_basis') != 'date_collected'),
                text=text, content_hash=digest(text) if text else '',
                media=normalized(row.get('media_type')), station=normalized(row.get('station')),
                program=normalized(row.get('program')), start=content_text(row.get('content_start')),
                end=content_text(row.get('content_end')), clip=str(row.get('clip_id') or ''))


def local_key(row):
    f = features(row)
    # Missing content/metadata must never collapse unrelated tracking URLs.
    identity = dict(f, original=row.get('original_url') or row.get('link') or row.get('url'))
    if (f['title'] and f['outlet'] and f['day']
            and len(f['text']) >= 100 and len(f['text'].split()) >= 16):
        identity.pop('original')
    else:
        identity['message'] = row.get('cm_message_id', '')
    return digest(json.dumps(identity, sort_keys=True))


def match(left, right):
    """Return (confident duplicate, potential duplicate, evidence)."""
    a, b = features(left), features(right)
    broadcast = a['media'] in BROADCAST or b['media'] in BROADCAST
    if broadcast:
        if a['media'] not in BROADCAST or b['media'] not in BROADCAST:
            return False, False, ''
        # Explicit clip IDs are scoped to a station; conflicting IDs stay distinct.
        if a['clip'] and b['clip'] and a['clip'] != b['clip']:
            return False, False, ''
        same_station = bool(a['station'] and a['station'] == b['station'])
        if same_station and a['clip'] and a['clip'] == b['clip']:
            return True, False, 'station and explicit clip ID'
        airing = all(a[k] and a[k] == b[k] for k in ('station', 'program', 'day', 'start', 'end'))
        exact = bool(airing and a['text'] and a['content_hash'] == b['content_hash'])
        return exact, bool(airing and not exact), 'airing metadata and transcript hash' if exact else ''
    same_title = bool(a['title'] and a['title'] == b['title'])
    same_outlet = bool(a['outlet'] and a['outlet'] == b['outlet'])
    same_day = bool(a['day'] and a['day'] == b['day'])
    substantive = len(a['text']) >= 100 and len(a['text'].split()) >= 16
    # Repeated copies of a delivered CM excerpt may use its collection day.
    # This exception never establishes cross-source publication-date evidence.
    same_email_source = (left.get('source_kind') == right.get('source_kind') == 'criticalmention'
                         and left.get('published_basis') == right.get('published_basis') == 'date_collected')
    exact = (same_title and same_outlet and same_day
             and (a['publication_date'] and b['publication_date'] or same_email_source)
             and substantive and a['content_hash'] == b['content_hash'])
    potential = same_title and same_outlet and (same_day or not a['day'] or not b['day'])
    return bool(exact), bool(potential and not exact), 'headline, outlet, publication date and excerpt hash' if exact else ''
