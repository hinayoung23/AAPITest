"""Bounded primary-index discovery with daily cache and upstream request spacing."""
from __future__ import annotations

from datetime import datetime, UTC
import re
import threading
import time
from urllib.parse import urlencode
from xml.etree import ElementTree

from iatest.engines.http import HTTPExecutor, NetworkScope
from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import now

_LOCK = threading.Lock()
_NEXT_REQUEST = 0.0


def parse_atom(raw):
    if len(raw.encode()) > 1048576 or '<!doctype' in raw.lower() or '<!entity' in raw.lower():
        raise ValueError('Primary index response exceeds XML bounds')
    root = ElementTree.fromstring(raw)
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    if root.tag != '{http://www.w3.org/2005/Atom}feed': raise ValueError('Primary index did not return an Atom feed')
    rows = []
    for entry in root.findall('a:entry', ns)[:10]:
        identifier = entry.findtext('a:id', '', ns)
        match = re.fullmatch(r'https?://arxiv.org/abs/(\d{4}\.\d{4,5}(?:v\d+)?)', identifier)
        if not match:
            if 'errors' in identifier: raise ValueError('Primary index returned a query error')
            continue
        rows.append({'url': 'https://arxiv.org/abs/' + match.group(1), 'title': ' '.join(entry.findtext('a:title', '', ns).split())[:2000], 'snippet': ' '.join(entry.findtext('a:summary', '', ns).split())[:2000], 'published_on': entry.findtext('a:published', '', ns), 'updated_on': entry.findtext('a:updated', '', ns), 'discovery_basis': 'arxiv_primary_index'})
    return rows


def search_index(client, query):
    global _NEXT_REQUEST
    key = digest(['arxiv-primary-v1', query, datetime.now(UTC).date().isoformat()])
    cached = client.store.ledger.get('search_cache', key)
    if cached: return cached['results'], 'searched'
    # Keep queries in the evaluation domain; all tokens are literal search terms.
    words = list(dict.fromkeys(re.findall(r'[a-zA-Z][a-zA-Z0-9_-]{2,39}', query.lower())))[:12]
    terms = [w for w in words if w not in {'agent', 'agents', 'evaluation', 'benchmark', 'official', 'papers', 'the', 'and', 'for', 'current'}]
    expression = 'all:agent AND (all:evaluation OR all:benchmark)'
    if terms: expression += ' AND (' + ' OR '.join('all:' + w for w in terms) + ')'
    url = 'https://export.arxiv.org/api/query?' + urlencode({'search_query': expression, 'start': 0, 'max_results': 10, 'sortBy': 'lastUpdatedDate', 'sortOrder': 'descending'})
    with _LOCK:
        client.control.wait(max(0, _NEXT_REQUEST - time.monotonic()))
        _NEXT_REQUEST = time.monotonic() + 3
        executor = HTTPExecutor(NetworkScope(client.store.root, client.store.project, ['https://export.arxiv.org']), client.control)
        try:
            response = executor.request({'url': url, 'method': 'GET', 'expected_status': [200], 'follow_redirects': False, 'timeout_seconds': 20}, max_bytes=1048576)
        finally: executor.close()
    if not response['ok'] or response['truncated']: raise ValueError('Primary index is unavailable')
    rows = parse_atom(response['text'])
    client.store.ledger.put('search_cache', key, {'id': key, 'results': rows, 'checked_at': now(), 'backend': 'arxiv_primary_index'})
    return rows, 'searched'
