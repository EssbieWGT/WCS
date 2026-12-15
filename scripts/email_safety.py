"""Local-only email handling and shared, non-configurable egress restrictions."""
from urllib.parse import urlsplit, urljoin


RESTRICTED_DOMAINS = (
    'criticalmention.com', 'criticalmention.net', 'criticalmention.tv',
    'onclusive.com', 'sendgrid.net', 'sendgrid.com',
)


def restricted_url(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower().rstrip('.')
        return (parts.scheme.lower() not in ('http', 'https') or not host
                or bool(parts.username or parts.password)
                or any(host == domain or host.endswith('.' + domain)
                       for domain in RESTRICTED_DOMAINS)
                or 'criticalmention' in host or 'sendgrid' in host)
    except (ValueError, TypeError):
        return True


def passive_row(row):
    return bool(row.get('passive_email') or row.get('cm_message_id')
                or row.get('source_kind') == 'criticalmention'
                or str(row.get('name', '')).strip().casefold() == 'critical mention')


def local_article(row):
    """Keep delivered text and metadata without exporting remote email assets."""
    result = dict(row)
    result.update(url=row.get('link') or row.get('url', ''),
                  published=row.get('published') or row.get('date', ''),
                  text=row.get('transcript') or row.get('text') or row.get('summary')
                       or row.get('description', ''),
                  description=row.get('description') or row.get('summary', ''),
                  image='', error='Y')
    return result


def guarded_get(url, **kwargs):
    """Check every HTTP redirect before sending it; never use automatic redirects."""
    import requests
    kwargs.pop('allow_redirects', None)
    for _ in range(10):
        if restricted_url(url):
            raise ValueError('Passive ingestion policy blocks this URL')
        response = requests.get(url, allow_redirects=False, **kwargs)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        destination = response.headers.get('Location')
        response.close()
        if not destination:
            raise ValueError('Redirect is missing Location')
        url = urljoin(url, destination)
    raise ValueError('Redirect limit exceeded')
