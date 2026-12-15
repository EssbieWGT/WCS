"""Read-only Gmail capture and configurable, fail-closed Critical Mention ingestion.

No email layout or sender is assumed. A parser profile must be reviewed against
real as-it-happens emails before automatic extraction can be enabled.
"""
import argparse
import base64
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit, quote

from email_safety import restricted_url

from update_queue import update_lock, UpdateBusy, BUSY_EXIT

SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'
MAILBOX = 'WCSClipsMailbox@gmail.com'
PREFIX = 'TRICARE, DHA, MHS News Alert:'
LOG = logging.getLogger(__name__)

def private_path(path):
    """Refuse secrets/audit files where the automatic Git publisher can add them."""
    resolved = Path(path).resolve()
    root = Path(__file__).resolve().parents[1]
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return resolved
    ignored = subprocess.run(['git', 'check-ignore', '--quiet', '--', str(relative)], cwd=root,
                             capture_output=True, timeout=10)
    if ignored.returncode != 0:
        raise ValueError('Private state and credentials must be outside Git or in an ignored directory')
    tracked = subprocess.run(['git', 'ls-files', '--', str(relative)], cwd=root,
                             capture_output=True, text=True, timeout=10)
    if tracked.stdout.strip():
        raise ValueError('Private path contains version-controlled files')
    return resolved

def atomic_bytes(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def canonical_url(url):
    """Conservative identity: retain host, path, content query IDs and clip IDs."""
    p = urlsplit(url.strip())
    if p.scheme.lower() not in ('http', 'https') or not p.hostname or p.username or p.password:
        raise ValueError('Expected a public http(s) media URL')
    if restricted_url(url):
        return url  # Tracking tokens, query order and fragments are opaque.
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid')]
    fragment = p.fragment if p.fragment.startswith('wcs-cm-record=') else ''
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, urlencode(query), fragment))

class Store:
    def __init__(self, directory):
        self.root = private_path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.root / 'ingestion.sqlite'), timeout=30)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS messages (
              id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, sender TEXT,
              status TEXT NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS mentions (
              message_id TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL,
              PRIMARY KEY(message_id, ordinal));
            CREATE TABLE IF NOT EXISTS observations (
              canonical TEXT NOT NULL, source TEXT NOT NULL, payload TEXT NOT NULL,
              PRIMARY KEY(canonical, source, payload));
            CREATE TABLE IF NOT EXISTS identities (key TEXT PRIMARY KEY, canonical TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS url_aliases (
              original TEXT PRIMARY KEY, resolved TEXT NOT NULL, evidence TEXT NOT NULL);
        ''')
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.db.close()
    def observe(self, canonical, source, row):
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?)',
                            (canonical, source, json.dumps(row, sort_keys=True)))
    def raw_path(self, message_id):
        # Gmail IDs are opaque; hashing prevents untrusted paths from escaping.
        return self.root / 'raw' / (hashlib.sha256(message_id.encode()).hexdigest() + '.eml')
    def save_mail(self, message_id, raw):
        previous = self.db.execute('SELECT sha256 FROM messages WHERE id=?', (message_id,)).fetchone()
        if previous:
            if previous[0] != hashlib.sha256(raw).hexdigest():
                raise ValueError('Existing Gmail ID has different content; original preserved')
            return False
        mail = BytesParser(policy=policy.default).parsebytes(raw)
        if not str(mail.get('Subject', '')).startswith(PREFIX):
            LOG.info('Skipped non-prefix message %s', message_id)
            return False
        atomic_bytes(self.raw_path(message_id), raw)
        sender = parseaddr(str(mail.get('From', '')))[1].lower()
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO messages VALUES (?,?,?,?,NULL)',
                (message_id, hashlib.sha256(raw).hexdigest(), sender, 'captured'))
        LOG.info('Email captured id=%s bytes=%d', message_id, len(raw))
        return True

def execute(request):
    """Retry only temporary API/transport failures; auth errors need intervention."""
    for attempt in range(4):
        try:
            return request.execute()
        except Exception as error:
            status = getattr(getattr(error, 'resp', None), 'status', None)
            retryable = status in (429, 500, 502, 503, 504) or isinstance(error, (TimeoutError, OSError))
            # Gmail sometimes reports rate limiting as 403, distinct from permission errors.
            if status == 403 and any(reason in str(error) for reason in ('rateLimitExceeded', 'userRateLimitExceeded')):
                retryable = True
            if not retryable or attempt == 3:
                raise
            LOG.warning('Gmail temporary error; retry %d', attempt + 1)
            time.sleep(2 ** attempt)

def gmail_service(cfg, authorize=False):
    if cfg.get('gmail_library_dir'):
        directory = private_path(cfg['gmail_library_dir'])
        if not directory.is_dir():
            raise RuntimeError('Configured private Gmail libraries are missing')
        if str(directory) not in sys.path:
            sys.path.insert(0, str(directory))
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    import google_auth_httplib2
    import httplib2
    token = private_path(cfg['token_file'])
    private_path(cfg['credentials_file'])
    if token.exists():
        token_data = json.loads(token.read_text(encoding='utf-8'))
        recorded_scopes = token_data.get('scopes', [])
        if isinstance(recorded_scopes, str):
            recorded_scopes = recorded_scopes.split()
        if set(recorded_scopes) != {SCOPE}:
            raise ValueError('Existing token scope must be exactly gmail.readonly; use a fresh token file')
    creds = Credentials.from_authorized_user_file(str(token), [SCOPE]) if token.exists() else None
    save_token = False
    if creds and set(creds.scopes or []) != {SCOPE}:
        raise ValueError('Token must have exactly gmail.readonly scope; reauthorize with a fresh token file')
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif authorize:
            flow = InstalledAppFlow.from_client_secrets_file(cfg['credentials_file'], [SCOPE])
            creds = flow.run_local_server(port=0, access_type='offline', prompt='consent',
                                          login_hint=MAILBOX, timeout_seconds=300)
        else:
            raise RuntimeError('Authorize interactively first with the authorize command')
        save_token = True
    granted = getattr(creds, 'granted_scopes', None)
    if granted is not None and set(granted) != {SCOPE}:
        raise ValueError('Authorization must grant exactly gmail.readonly')
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=30))
    service = build('gmail', 'v1', http=http, cache_discovery=False)
    profile = execute(service.users().getProfile(userId='me'))
    if profile['emailAddress'].lower() != MAILBOX.lower():
        raise ValueError('Authorized account is not the dedicated WCS mailbox')
    if save_token:
        atomic_bytes(token, creds.to_json().encode())
    return service

def capture(service, store):
    page = None
    failures = []
    while True:
        response = execute(service.users().messages().list(
            userId='me', q='subject:"' + PREFIX + '"', maxResults=100, pageToken=page))
        for item in response.get('messages', []):
            message_id = item['id']
            if store.db.execute('SELECT 1 FROM messages WHERE id=?', (message_id,)).fetchone():
                continue
            try:
                response_raw = execute(service.users().messages().get(userId='me', id=message_id, format='raw'))
                raw = response_raw['raw']
                store.save_mail(message_id, base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
            except Exception:
                LOG.exception('Capture failed for id=%s; retry next run', message_id)
                failures.append(message_id)
        page = response.get('nextPageToken')
        if not page:
            break
    if failures:
        raise RuntimeError(f'{len(failures)} emails could not be captured; successful captures retained')

def parse_mail(raw, profile, message_id):
    """Layout-driven adapter. No selectors ship enabled without real samples."""
    if profile.get('format') == 'onclusive-as-it-happens-v1':
        from criticalmention_parser import parse_onclusive
        return parse_onclusive(raw, message_id)
    from bs4 import BeautifulSoup
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    body = mail.get_body(preferencelist=('html',))
    if body is None:
        raise ValueError('No HTML body; inspect this format before adding a parser')
    soup = BeautifulSoup(body.get_content(), 'html.parser')
    blocks = soup.select(profile['mention_selector'])
    if not blocks:
        raise ValueError('No mention blocks matched; mail retained for inspection')
    rows = []
    for block in blocks:
        fields = {}
        for name, selector in profile['fields'].items():
            node = block.select_one(selector['selector'])
            fields[name] = (str(node.get(selector['attribute'], '')) if selector.get('attribute')
                            else node.get_text(' ', strip=True)) if node else ''
        for required in ('title', 'url', 'outlet', 'published', 'media_type'):
            if not fields.get(required):
                raise ValueError(f'Missing {required}; refusing partially parsed email')
        # Invalid timestamps must not silently remove records from the recent export.
        from dateutil.parser import parse
        published = parse(fields['published'])
        if published.tzinfo is None:
            raise ValueError('Publication time needs an explicit timezone in the parser profile')
        original_url = fields['url']
        url = canonical_url(original_url)
        media = fields['media_type'].lower()
        if media in ('tv', 'television', 'radio', 'broadcast'):
            if not fields.get('clip_id'):
                raise ValueError('Broadcast requires a stable clip ID to keep separate clips distinct')
            url = urlunsplit((*urlsplit(url)[:4], 'wcs-cm-record=' + quote(fields['clip_id'], safe='')))
        text = fields.get('transcript') or fields.get('text') or fields.get('description', '')
        row = dict(fields, name='Critical Mention', link=url, url=url, original_url=original_url,
                   passive_email=True, source_kind='criticalmention', image='',
                   published=published.isoformat(), date=published.isoformat(),
                   summary=fields.get('description', '') or text[:2000],
                   description=fields.get('description', '') or text[:2000], text=text,
                   firstEyes=datetime.now().isoformat(), cm_message_id=message_id)
        if not restricted_url(original_url):
            row.setdefault('publisher_url', original_url)
        rows.append(row)
    return rows

def resolve_title_url(url, store, request=None):
    """Compatibility shim: tracking resolution is permanently disabled, including caches."""
    return url

def prepare_mentions(rows, store, cfg):
    from mention_identity import local_key
    if cfg.get('resolve_title_links'):
        LOG.warning('resolve_title_links ignored: passive email ingestion forbids resolution')
    for row in rows:
        original = row.setdefault('original_url', row.get('url') or row['link'])
        row.update(passive_email=True, source_kind='criticalmention', image='')
        # Ignore legacy resolved URLs and cached aliases. Only explicit email fields count.
        direct = row.get('publisher_url')
        target = direct if direct and not restricted_url(direct) else original
        row['url'] = row['link'] = target
        row.pop('resolved_url', None)
        if row.get('clip_id') or row.get('derived_clip_key') or restricted_url(target):
            # Fragments are local record IDs, never decoded tracking destinations.
            row['url'] = row['link'] = target.split('#', 1)[0] + '#wcs-cm-record=' + local_key(row)
    return rows

def extract_pending(store, cfg):
    if not cfg.get('parser_verified') or not cfg.get('expected_sender'):
        LOG.warning('Extraction held: representative email parser and sender verification required')
        return
    for message_id, expected_hash, sender in store.db.execute(
            "SELECT id,sha256,sender FROM messages WHERE status != 'parsed'").fetchall():
        try:
            if sender != cfg['expected_sender'].lower():
                raise ValueError('Sender does not match reviewed expected_sender')
            raw = store.raw_path(message_id).read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected_hash:
                raise ValueError('Raw email hash mismatch')
            if cfg.get('sender_auth_domain'):
                mail = BytesParser(policy=policy.default).parsebytes(raw)
                results = [str(value) for value in mail.get_all('Authentication-Results', [])
                           if str(value).lstrip().startswith('mx.google.com;')]
                domain = re.escape(cfg['sender_auth_domain'])
                if not results or not (re.search(r'dmarc=pass\b[^;]*header\.from=' + domain + r'\b', results[0])
                    and re.search(r'dkim=pass\b[^;]*header\.i=@' + domain + r'\b', results[0])):
                    raise ValueError('Gmail authentication headers do not verify expected sender domain')
            rows = parse_mail(raw, cfg['parser'], message_id)
            with store.db:
                for ordinal, row in enumerate(rows):
                    store.db.execute('INSERT OR REPLACE INTO mentions VALUES (?,?,?)',
                                     (message_id, ordinal, json.dumps(row)))
                store.db.execute("UPDATE messages SET status='parsed',error=NULL WHERE id=?", (message_id,))
            LOG.info('Email processed id=%s mentions=%d', message_id, len(rows))
        except Exception as error:
            with store.db:
                store.db.execute("UPDATE messages SET status='held',error=? WHERE id=?", (str(error), message_id))
            LOG.exception('Extraction held id=%s; original retained for retry', message_id)

def collect(cfg, service=None):
    with update_lock(Path(cfg['state_dir']) / 'gmail.lock'), Store(cfg['state_dir']) as store:
        try:
            capture(service or gmail_service(cfg), store)
        except Exception:
            LOG.exception('Gmail unavailable; processing previously captured emails')
        extract_pending(store, cfg)
        rows = [json.loads(row[0]) for row in store.db.execute('SELECT payload FROM mentions')]
        rows = prepare_mentions(rows, store, cfg)
        LOG.info('Critical Mention durable mentions available=%d', len(rows))
        return rows

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['authorize', 'capture', 'inspect'])
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding='utf-8-sig'))
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if args.command == 'authorize':
        gmail_service(cfg, authorize=True)
        LOG.info('Read-only OAuth authorization verified for dedicated mailbox')
    elif args.command == 'capture':
        with update_lock(Path(cfg['state_dir']) / 'gmail.lock'), Store(cfg['state_dir']) as store:
            capture(gmail_service(cfg), store)
    else:
        # Bodies stay private; this inventory identifies samples for local inspection.
        with Store(cfg['state_dir']) as store:
            for message_id, sender, status, error in store.db.execute('SELECT id,sender,status,error FROM messages'):
                print(json.dumps(dict(id=message_id, sender=sender, status=status, error=error,
                                      raw_path=str(store.raw_path(message_id)))))

if __name__ == '__main__':
    try:
        main()
    except UpdateBusy as error:
        LOG.error('%s', error)
        raise SystemExit(BUSY_EXIT)
