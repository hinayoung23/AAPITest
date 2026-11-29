"""Source-specific version extraction and bounded upstream scheduling signals."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import math
import re
from urllib.parse import urlsplit


class Metadata(HTMLParser):
    def __init__(self): super().__init__(); self.values = {}
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'meta': self.values[attrs.get('name', attrs.get('property', ''))] = attrs.get('content', '')


def retry_after(headers, *, stamp=None):
    value = {k.lower(): v for k, v in headers.items()}.get('retry-after')
    if value is None: return None
    stamp = stamp or datetime.now(UTC)
    try:
        delay = float(value)
    except ValueError:
        try: delay = (parsedate_to_datetime(value).astimezone(UTC) - stamp).total_seconds()
        except (ValueError, TypeError, OverflowError): return None
    except TypeError:
        return None
    if not math.isfinite(delay): return None
    try:
        return (stamp + timedelta(seconds=min(604800, max(1, delay)))).isoformat()
    except OverflowError:
        return None


def version_metadata(url, raw, content_type=''):
    parsed = urlsplit(url)
    result = {'latest_observed_version': None, 'publication_state': 'reachable', 'version_adapter': 'content_digest_v1'}
    if parsed.hostname in {'arxiv.org', 'export.arxiv.org'}:
        metadata = Metadata(); metadata.feed(raw)
        identifier = metadata.values.get('citation_arxiv_id')
        versions = re.findall(r'(?:arXiv:|/abs/|/html/|/pdf/)?(\d{4}\.\d{4,5}v\d+)', raw)
        paper = re.search(r'\d{4}\.\d{4,5}', parsed.path)
        if paper: versions = [v for v in versions if v.rsplit('v', 1)[0] == paper.group()]
        if versions:
            identifier = max(versions, key=lambda s: int(s.rsplit('v', 1)[1]))
        result.update(latest_observed_version=identifier, published_at=metadata.values.get('citation_date'), version_adapter='arxiv_metadata_v1')
        if re.search(r'(?:this (?:paper|submission|article) has been withdrawn|withdrawn by (?:the )?authors)', raw, re.I):
            result['publication_state'] = 'withdrawn'
    elif parsed.hostname == 'api.github.com':
        try:
            value = json.loads(raw)
            rows = value if isinstance(value, list) else [value]
            row = next((r for r in rows if isinstance(r, dict) and not r.get('draft')), {})
            version = row.get('tag_name') or row.get('name') or row.get('sha')
            result.update(latest_observed_version=version, published_at=row.get('published_at') or row.get('commit', {}).get('committer', {}).get('date'), version_adapter='github_release_tag_commit_v1')
        except (ValueError, TypeError): pass
    else:
        metadata = Metadata(); metadata.feed(raw)
        version = metadata.values.get('citation_version') or metadata.values.get('article:modified_time') or metadata.values.get('dcterms.modified')
        result.update(latest_observed_version=version, version_adapter='publisher_metadata_v1')
    return result


class SourceFetchError(ValueError):
    def __init__(self, message, *, state='unreachable', next_due=None, location=None, status=None):
        self.state, self.next_due, self.location, self.status = state, next_due, location, status
        super().__init__(message)


def entries(family):
    urls = list(dict.fromkeys(family.get('version_entries', []) + family.get('discovery_entries', [])))
    repository = family.get('stable_identifiers', {}).get('github_repo')
    if repository and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        urls = ['https://api.github.com/repos/' + repository + '/releases', 'https://api.github.com/repos/' + repository + '/tags', 'https://api.github.com/repos/' + repository + '/commits', *urls]
    return list(dict.fromkeys(urls))
