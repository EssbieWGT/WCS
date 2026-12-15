"""Parser for the Onclusive as-it-happens layout inspected December 15, 2026.

Parse local MIME only: never load images or follow links while extracting content.
Unknown layouts and incomplete mentions fail the entire email for safe retry.
"""
from datetime import datetime
from email import policy
from email.parser import BytesParser
import hashlib
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from dateutil.parser import parse as parse_date
from dateutil.tz import tzoffset
from email_safety import restricted_url

TIMEZONES = {name: tzoffset(name, hours * 3600) for name, hours in
             [('EST', -5), ('EDT', -4), ('CST', -6), ('CDT', -5),
              ('MST', -7), ('MDT', -6), ('PST', -8), ('PDT', -7), ('UTC', 0)]}
ALIASES = {'Source': 'outlet', 'Market': 'market', 'Date Collected': 'collected_at',
           'Audience': 'audience', 'Publicity': 'publicity_value', 'Author': 'authors',
           'Language': 'language', 'Media type': 'media_type', 'Sentiment': 'vendor_sentiment',
           'Clip Length': 'clip_length', 'Station': 'station', 'Program': 'program',
           'Content Start': 'content_start', 'Content End': 'content_end',
           'Clip ID': 'clip_id', 'Media ID': 'media_id',
           'Publisher URL': 'publisher_url', 'Article URL': 'publisher_url',
           'Publication Date': 'publication_date', 'Date Published': 'publication_date'}

def parse_onclusive(raw, message_id):
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    body = mail.get_body(preferencelist=('html',))
    if body is None:
        raise ValueError('Onclusive HTML body missing; retain for format inspection')
    soup = BeautifulSoup(body.get_content(), 'html.parser')
    if not soup.select_one('img[alt="Critical Mention"]'):
        raise ValueError('Unrecognized Onclusive branding/layout')
    headings = soup.select('h3')
    if not headings:
        raise ValueError('No media mention headings; retain for inspection')
    rows = []
    for heading in headings:
        anchor = heading.find('a', href=True)
        block = heading.find_parent('div')
        if anchor is None or block is None or len(block.select('h3')) != 1:
            raise ValueError('Unknown mention boundary; refusing partial email extraction')
        metadata = {}
        for tr in block.select('tr'):
            cells = tr.find_all('td', recursive=False)
            if len(cells) == 2:
                key = cells[0].get_text(' ', strip=True)
                value = cells[1].get_text(' ', strip=True)
                if key in ALIASES:
                    metadata[ALIASES[key]] = value
        for required in ('outlet', 'collected_at', 'media_type'):
            if not metadata.get(required):
                raise ValueError(f'Mention is missing {required}')
        title = anchor.get_text(' ', strip=True)
        raw_url = anchor['href']
        if not title or urlsplit(raw_url).scheme not in ('http', 'https'):
            raise ValueError('Mention needs a title and HTTP(S) link')
        collected = parse_date(metadata['collected_at'], tzinfos=TIMEZONES)
        if collected.tzinfo is None:
            raise ValueError('Date Collected has an unknown time zone')
        excerpt = block.find('pre')
        if excerpt is None:
            raise ValueError('Missing excerpt/transcript block; retain for inspection')
        # Joining inline highlights with spaces avoids gluing TRICARE to adjacent words.
        text = re.sub(r'[ \t]+', ' ', excerpt.get_text(' ', strip=True).replace('\r', '')).strip()
        media = metadata['media_type'].lower()
        media = {'tv': 'television', 'online': 'web', 'online news': 'web'}.get(media, media)
        row = dict(metadata, title=title, url=raw_url, link=raw_url, original_url=raw_url,
                   passive_email=True, source_kind='criticalmention', image='',
                   media_type=media, published=collected.isoformat(), date=collected.isoformat(),
                   published_basis='date_collected', description=text, summary=text,
                   text=text, content_extent='email_excerpt', firstEyes=datetime.now().isoformat(),
                   cm_message_id=message_id, name='Critical Mention', error='Y')
        if not restricted_url(raw_url):
            row.setdefault('publisher_url', raw_url)
        # Only explicitly labelled destinations are eligible; never unwrap/decode hrefs.
        if metadata.get('publisher_url'):
            cell = next((tr.find_all('td', recursive=False)[1] for tr in block.select('tr')
                         if len(tr.find_all('td', recursive=False)) == 2
                         and tr.find_all('td', recursive=False)[0].get_text(' ', strip=True)
                         in ('Publisher URL', 'Article URL')), None)
            direct_anchor = cell.find('a', href=True) if cell else None
            row['publisher_url'] = direct_anchor['href'] if direct_anchor else metadata['publisher_url']
        if row.get('publisher_url') and restricted_url(row['publisher_url']):
            row.pop('publisher_url')
        if metadata.get('publication_date'):
            published = parse_date(metadata['publication_date'], tzinfos=TIMEZONES)
            row.update(published=published.isoformat(), date=published.isoformat(),
                       published_basis='publication_date')
        if media in ('radio', 'television', 'broadcast'):
            for required in ('station', 'content_start', 'content_end', 'clip_length'):
                if not metadata.get(required):
                    raise ValueError(f'Broadcast missing {required}; identity cannot be established')
            row['transcript'] = text
            identity = '\n'.join(metadata[key] for key in
                                 ('station', 'collected_at', 'content_start', 'content_end', 'clip_length'))
            identity += '\n' + metadata.get('program', '') + '\n' + metadata.get('clip_id', '')
            row['derived_clip_key'] = hashlib.sha256((identity + '\n' + text).encode()).hexdigest()
        # Preserve unknown metadata separately rather than dropping new vendor fields.
        row['metadata_labels'] = {cells[0].get_text(' ', strip=True): cells[1].get_text(' ', strip=True)
                                  for tr in block.select('tr')
                                  if len(cells := tr.find_all('td', recursive=False)) == 2
                                  and cells[0].get_text(' ', strip=True) in ALIASES}
        rows.append(row)
    return rows
