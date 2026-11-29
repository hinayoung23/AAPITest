"""Conditional source monitoring, bounded search/fetch and provenance validation."""
from __future__ import annotations

import copy
from datetime import UTC, datetime
import hashlib
from html.parser import HTMLParser
import re
import time
import httpx
from urllib.parse import urlencode, urlsplit, urljoin, unquote

from iatest.ai.connections import endpoint_origin
from iatest.core.config import load_config
from iatest.engines.http import HTTPExecutor, NetworkScope
from iatest.evaluation.connections import resolve
from iatest.evaluation.contracts import canonical, digest, obj, array, STRING, ASSET_SCHEMAS
from iatest.evaluation.metrics import REGISTRY, validate_template
from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.execution.control import RunControl, RunCancelled
from iatest.evaluation.monitoring import version_metadata, retry_after, SourceFetchError, entries


class TextCapture(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def publication_in_scope(url, families):
    """Shared hosting origins alone do not establish a benchmark's publisher."""
    parsed = urlsplit(url)
    path = parsed.path
    for _ in range(4):
        decoded = unquote(path)
        if decoded == path: break
        path = decoded
    else: return False
    if '\\' in path or any(part in {'.', '..'} for part in path.split('/')):
        return False
    parsed = parsed._replace(path=path)
    for family in families:
        for entry in entries(family):
            base = urlsplit(entry)
            if endpoint_origin(url, allow_http=True) != endpoint_origin(entry, allow_http=True):
                continue
            if parsed.hostname == 'api.github.com':
                expected = family.get('stable_identifiers', {}).get('github_repo')
                if expected and parsed.path.startswith('/repos/' + expected + '/'):
                    return True
            elif parsed.hostname == "github.com":
                expected = family.get("stable_identifiers", {}).get("github_repo", base.path.strip("/"))
                if parsed.path.strip("/") == expected or parsed.path.startswith("/" + expected + "/"):
                    return True
            elif parsed.hostname in {"arxiv.org", "export.arxiv.org"}:
                paper = family.get("stable_identifiers", {}).get("arxiv")
                if paper and re.fullmatch(r"/(abs|html|pdf)/" + re.escape(paper) + r"(v[0-9]+)?(\.pdf)?/?", parsed.path):
                    return True
            else:
                # Dedicated official publisher domains use the registered catalog scope.
                return True
    return False


def capture_text(text, content_type):
    if 'json' in content_type:
        from iatest.evaluation.contracts import loads, bounded
        value = loads(text)
        if not isinstance(value, (dict, list)) or isinstance(value, dict) and 'message' in value and not any(k in value for k in ('sha', 'name', 'tag_name')):
            raise ValueError('Source JSON is an error response')
        bounded(value)
        return canonical(value).decode()
    if "html" in content_type:
        parser = TextCapture()
        parser.feed(text)
        text = " ".join(parser.parts)
    elif "pdf" in content_type or "\x00" in text:
        raise ValueError("Use the official HTML/metadata endpoint for source monitoring")
    text = re.sub(r"\s+", " ", text).strip()
    lowered = text.lower()
    if len(text) < 100 or any(marker in lowered for marker in ("verify you are human", "just a moment...", "captcha", "access denied", "rate limit exceeded", "enable javascript and cookies")):
        raise ValueError("Source response is an error/challenge or lacks substantive content")
    return text


def release_documents(url,text):
    """Expose publisher JSON string values without changing capture/version hashes."""
    parsed=urlsplit(url)
    if parsed.hostname!='api.github.com' or not re.fullmatch(r'/repos/[^/]+/[^/]+/releases(?:/(?:latest|[0-9]+|tags/[^/]+))?/?',parsed.path):
        return []
    try:
        from iatest.evaluation.contracts import loads
        value=loads(text)
    except ValueError:return []
    rows=value if isinstance(value,list) else [value]
    documents=[];remaining=48000
    capture_sha=hashlib.sha256(text.encode()).hexdigest()
    for index,row in enumerate(rows):
        if not isinstance(row,dict) or row.get('draft') or not isinstance(row.get('body'),str):continue
        body=row['body'].encode()[:min(24000,remaining)].decode(errors='ignore')
        if not body:continue
        locator=('/'+str(index) if isinstance(value,list) else '')+'/body'
        documents.append({'locator':locator,'text':body,'text_sha256':hashlib.sha256(body.encode()).hexdigest(),'capture_sha256':capture_sha})
        remaining-=len(body.encode())
        if len(documents)>=3 or remaining<=0:break
    return documents


def excerpt_locator(evidence,excerpt):
    if excerpt in evidence.get('text',''):return 'captured official document excerpt'
    for document in evidence.get('quotation_documents',[]):
        text=document.get('text','');locator=document.get('locator','')
        if (isinstance(text,str) and re.fullmatch(r'(?:/[0-9]+)?/body',locator)
                and document.get('capture_sha256')==evidence.get('sha256')
                and document.get('text_sha256')==hashlib.sha256(text.encode()).hexdigest()
                and excerpt in text):
            return 'source_json:'+locator
    return None


class ResearchClient:
    def __init__(self, store, budget=None, *, control=None):
        self.store, self.budget = store, budget or {}
        self.control = control or RunControl(timeout_seconds=self.budget.get("timeout_seconds", 300), max_requests=self.budget.get("max_fetch_requests", self.budget.get("max_fetched_pages", 24)) + self.budget.get("max_search_requests", 0))
        self.fetch_count, self.search_count = 0, 0

    def request(self, url, headers=None):
        endpoint_origin(url, allow_http=True)
        executor = HTTPExecutor(NetworkScope(self.store.root, self.store.project, [url]), self.control)
        try:
            return executor.request({"url": url, "method": "GET", "follow_redirects": False, "timeout_seconds": 20, "expected_status": [200, 304]}, headers=headers or {}, max_bytes=min(2097152, load_config(self.store.root)["evaluation"]["research"]["max_page_bytes"]))
        finally:
            executor.close()

    def fetch(self, url, *, selector="document_text_v1", expected_version=None):
        self.fetch_count += 1
        if self.fetch_count > self.budget.get("max_fetch_requests", self.budget.get("max_fetched_pages", 24)):
            raise ValueError("Source fetch budget exhausted")
        key = digest([url, selector, expected_version])
        cache = self.store.ledger.get("source_cache", key)
        headers = {"Accept": "text/html,application/json,application/atom+xml,text/plain"}
        if cache and cache.get("text_sha256") == hashlib.sha256(cache.get("text", "").encode()).hexdigest():
            conditional = self.budget.get('conditional_requests', True)
            if conditional and cache.get("etag"):
                headers["If-None-Match"] = cache["etag"]
            if conditional and cache.get("last_modified"):
                headers["If-Modified-Since"] = cache["last_modified"]
        else:
            cache = None
        row = self.request(url, headers)
        if row["status_code"] in {301, 302, 303, 307, 308}:
            raise SourceFetchError("Source relocation requires publisher verification", state="relocated", location={k.lower(): v for k, v in row["headers"].items()}.get("location"), status=row["status_code"])
        if row["status_code"] == 410:
            raise SourceFetchError("Source has been withdrawn", state="withdrawn", status=410)
        if row["status_code"] in {429, 503}:
            raise SourceFetchError("Source is rate limited or unavailable", state="unreachable", next_due=retry_after(row["headers"]), status=row["status_code"])
        if row["truncated"] or not row["ok"]:
            raise ValueError("Source fetch failed or exceeded capture quota")
        if row["status_code"] == 304:
            if not cache or not any(h in headers for h in ('If-None-Match', 'If-Modified-Since')):
                fresh = self.request(url, {"Accept": headers["Accept"]})
                if fresh["status_code"] == 304:
                    raise ValueError("304 without a valid matching cached capture")
                row = fresh
            else:
                result = {**cache, "last_checked_at": now(), "http_status": 304}
        if row["status_code"] == 200:
            h = {k.lower(): v for k, v in row["headers"].items()}
            text = capture_text(row["text"], h.get("content-type", ""))
            if expected_version and str(expected_version) not in text:
                raise ValueError("Pinned version cannot be verified in the captured source")
            result = {"url": url, "selector": selector, "expected_version": expected_version, "text": text, "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "etag": h.get("etag"), "last_modified": h.get("last-modified"), "last_checked_at": now(), "retrieved_at": now(), "http_status": 200}
            result.update(version_metadata(url, row["text"], h.get("content-type", "")))
        elif row["status_code"] != 304:
            raise ValueError("Source redirects are not followed; enroll the canonical URL")
        documents=release_documents(url,result['text'])
        if documents:result['quotation_documents']=documents
        self.store.ledger.put("source_cache", key, result)
        return result

    def search(self, query):
        config = load_config(self.store.root)["evaluation"]["research"]
        if not config['search_url'] and config.get('search_backend') != 'official_index': return [], 'seed_sources_only'
        self.search_count += 1
        if self.search_count > self.budget.get("max_search_requests", 12):
            raise ValueError("Research search budget exhausted")
        if not config['search_url']:
            from iatest.evaluation.search import search_index
            return search_index(self, query)
        url = config["search_url"]
        headers, _ = resolve(self.store.root, config["connection_ref"], url, purpose="research_search")
        separator = "&" if "?" in url else "?"
        # Connection enrollment is checked before adding a caller-controlled query.
        executor = HTTPExecutor(NetworkScope(self.store.root, self.store.project, [url]), self.control)
        try:
            row = executor.request({"url": url + separator + urlencode({"q": query, "limit": 10}), "method": "GET", "follow_redirects": False, "timeout_seconds": 20, "expected_status": [200]}, headers=headers, max_bytes=1048576)
        finally:
            executor.close()
        if not row["ok"] or row["truncated"] or not isinstance(row["json"], dict):
            raise ValueError("Search backend failed")
        results = row["json"].get("results")
        if not isinstance(results, list) or len(results) > 10:
            raise ValueError("Search backend requires bounded results[{url,title,snippet}]")
        clean = []
        for result in results:
            endpoint_origin(result["url"], allow_http=True)
            clean.append({key: str(result.get(key, ""))[:2000] for key in ("url", "title", "snippet")})
        return clean, "searched"


def notify_source(root, project, reference, family_id, url, upstream_event_id):
    """A trusted local forwarder may submit a hint; only fetching verifies change."""
    from iatest.evaluation.contracts import bounded
    store = EvaluationStore(root, project)
    registry = store.resolve(reference)[1]
    family = next((f for f in registry['families'] if f['id'] == family_id), None)
    if not family or not publication_in_scope(url, [family]): raise ValueError('Notification is outside its registered source family')
    if not isinstance(upstream_event_id, str) or not 1 <= len(upstream_event_id) <= 240: raise ValueError('Notification needs a bounded upstream event ID')
    value = {'family_id': family_id, 'url': url, 'entry_id': digest(url), 'upstream_event_id': upstream_event_id, 'received_at': now(), 'verification': 'pending'}
    bounded(value)
    event_id = store.ledger.emit('source_hint', value, digest([family_id, url, upstream_event_id]))
    return {'event_id': event_id, 'verification': 'pending', 'verified_change': False}


def watch_sources(root, project, reference, *, budget=None, client_factory=ResearchClient, operation_id=None):
    store = EvaluationStore(root, project)
    if operation_id and (previous := store.ledger.get('operations', operation_id)) and previous.get('lifecycle') == 'completed': return previous
    manifest = store.freeze(reference)
    registry = manifest["assets"][reference]["value"]
    key = store.operation("source_watch", {"resource_ref": reference}, operation_id=operation_id)
    write_json(store.run_directory(key, operation=True) / 'manifest.json', manifest, immutable=True)
    client, rows = client_factory(store, budget), []
    try:
        with store.ledger.lease("source_watch:" + registry["id"]):
            for family in registry["families"]:
                urls = entries(family)
                for url in urls:
                    state_key = digest([family["id"], url])
                    previous = store.ledger.get("source_health", state_key, {})
                    if previous.get("next_due") and datetime.fromisoformat(previous["next_due"]) > datetime.now(UTC) and (budget or {}).get("respect_backoff", False):
                        rows.append(previous)
                        continue
                    status = {**previous, "id": state_key, "family_id": family["id"], "url": url, "last_attempt_at": now(), 'max_check_staleness_seconds': (budget or {}).get('max_check_staleness_seconds', 7200)}
                    try:
                        capture = client.fetch(url)
                        changed = previous.get("content_sha256") != capture["text_sha256"]
                        from datetime import timedelta
                        pinned = [source["version"] for registry in store.list("source_registry") for source in registry["sources"] if source.get("family_id") == family["id"]]
                        status.update(health="healthy" if capture.get("publication_state") != "withdrawn" else "withdrawn", monitoring_gap=False, last_checked_at=capture["last_checked_at"], last_successful_check_at=capture["last_checked_at"], content_sha256=capture["text_sha256"], error=None, latest_observed_version=capture.get("latest_observed_version"), pinned_used_versions=sorted(set(pinned)), version_adapter=capture.get("version_adapter"), next_due=(datetime.now(UTC) + timedelta(seconds=(budget or {}).get("check_interval_seconds", 3600))).isoformat())
                        published = capture.get('published_at')
                        status.update(upstream_published_at=published, publication_time_precision='timestamp' if published and 'T' in published else 'date' if published else 'unknown')
                        if changed:
                            status.update(detected_at=now(), change_state="detected")
                            status["event_id"] = store.ledger.emit("source_change_verified", {"family_id": family["id"], "url": url, 'entry_id': digest(url), 'old_version': previous.get('latest_observed_version'), 'new_version': capture.get('latest_observed_version'), 'old_sha256': previous.get('content_sha256'), "content_sha256": capture["text_sha256"], 'upstream_published_at': published, "detected_at": status["detected_at"]}, digest([family["id"], url, capture["text_sha256"]]))
                    except Exception as exc:
                        status.update(health=getattr(exc, "state", "unavailable"), error=type(exc).__name__, monitoring_gap=True, next_due=getattr(exc, "next_due", None), relocation=getattr(exc, "location", None))
                        if status['health'] == 'withdrawn':
                            status.update(last_checked_at=now(), monitoring_gap=False)
                            status['event_id'] = store.ledger.emit('source_change_verified', {'family_id': family['id'], 'url': url, 'change_kind': 'withdrawn', 'detected_at': now()}, digest([family['id'], url, 'withdrawn']))
                        if status['health'] == 'relocated' and status.get('relocation'):
                            destination = urljoin(url, status['relocation'])
                            if publication_in_scope(destination, [family]):
                                try:
                                    relocated = client.fetch(destination)
                                    status.update(health='healthy' if relocated.get('publication_state') != 'withdrawn' else 'withdrawn', canonical_url=destination, relocation_verified=True, last_checked_at=relocated['last_checked_at'], last_successful_check_at=relocated['last_checked_at'], monitoring_gap=False, latest_observed_version=relocated.get('latest_observed_version'), content_sha256=relocated['text_sha256'])
                                    status['event_id'] = store.ledger.emit('source_change_verified', {'family_id': family['id'], 'url': url, 'canonical_url': destination, 'change_kind': 'relocation_verified', 'content_sha256': relocated['text_sha256'], 'detected_at': now()}, digest([family['id'], url, destination, relocated['text_sha256']]))
                                except (ValueError, OSError, httpx.HTTPError, PermissionError, RunCancelled):
                                    status['relocation_verified'] = False
                    from iatest.evaluation.runtime_contracts import validate_runtime
                    validate_runtime('source_monitor_ledger', status)
                    store.ledger.put("source_health", state_key, status)
                    rows.append(status)
        gap = any(r.get('monitoring_gap') or r['health'] in {'unreachable', 'unavailable', 'relocated'} for r in rows)
        return store.save_operation(key, {"lifecycle": "error" if gap else "completed", "sources": rows, "monitoring_gap": gap})
    except Exception as exc:
        store.save_operation(key, {"lifecycle": "error", "error": type(exc).__name__})
        raise


def source_status(store, max_staleness=7200):
    stamp = datetime.now(UTC)
    result = []
    for row in store.ledger.list("source_health"):
        checked = row.get("last_checked_at")
        age = (stamp - datetime.fromisoformat(checked)).total_seconds() if checked else None
        limit = row.get('max_check_staleness_seconds', max_staleness)
        latency = None
        if row.get('publication_time_precision') == 'timestamp' and row.get('upstream_published_at') and row.get('detected_at'):
            try:
                published = datetime.fromisoformat(row['upstream_published_at'])
                if published.tzinfo: latency = max(0, (datetime.fromisoformat(row['detected_at'])-published).total_seconds())
            except ValueError: pass
        result.append({**row, 'published_to_detected_seconds': latency, "last_checked_age_seconds": age, "check_overdue": age is None or age > limit, "usable_for_freshness_gate": row['health'] == 'healthy' and age is not None and age <= limit, "monitoring_gap": bool(row.get('monitoring_gap')) or age is None or age > limit})
    return result


def refresh_template(root, project, reference, **kwargs):
    with EvaluationStore(root, project).ledger.lease("candidate:" + reference):
        return _refresh_template(root, project, reference, **kwargs)


def _refresh_template(root, project, reference, *, discover=False, activate=False, budget=None, gateway_factory=None, client_factory=ResearchClient, operation_id=None, target_summary=None, model_role=None, model_options=None, activation_channel='release', breaking_change_policy='preserve_current_release', regression_suite_ref=None):
    from iatest.evaluation.ai import AIRoles
    store = EvaluationStore(root, project)
    if breaking_change_policy not in {'preserve_current_release', 'validated_auto'}:
        raise ValueError('Unknown breaking change policy')
    if operation_id and (previous := store.ledger.get("operations", operation_id)) and previous.get("lifecycle") == "completed":
        return previous
    budget = budget or {"timeout_seconds": 900, "max_model_calls": 12, "max_tokens": 100000, "max_fetched_pages": 24, "max_search_requests": 12}
    operation_started = time.monotonic()
    manifest = store.freeze(reference, channel=activation_channel)
    template = copy.deepcopy(manifest["assets"][reference]["value"])
    registry = copy.deepcopy(manifest["assets"][template["source_registry_ref"]]["value"])
    key = store.operation("standards_refresh" if discover else "template_refresh", {"resource_ref": reference}, operation_id=operation_id)
    directory = store.run_directory(key, operation=True)
    write_json(directory / "manifest.json", manifest, immutable=True)
    client, evidence, search_state = client_factory(store, budget), [], "seed_sources_only"
    family_registry = copy.deepcopy(manifest['assets'].get(registry.get('family_registry_ref'), {}).get('value', {'families': []}))
    queries = ["agent evaluation benchmark task success tool use safety reliability measurement official papers"]
    if target_summary:
        query_limit = min(12, budget.get('max_search_requests', 12))
        plan_schema = obj({"queries": array(STRING, query_limit, min(1, query_limit)), "applicable_metric_ids": array(STRING, 100), "limitations": array(STRING, 100)}, ("queries", "applicable_metric_ids", "limitations"))
        try:
            plan = AIRoles(store, key, budget, gateway_factory=gateway_factory, model_roles={'standards_researcher': model_role} if model_role else None, model_options=model_options).ask("standards_researcher", "Plan source research for this target's actual public capabilities and business domain. Search queries must use public capability categories only, never task content, secrets or hidden oracle. Prefer official primary sources; distinguish benchmark definitions from local thresholds.", {"target": target_summary, "registered_metrics": REGISTRY}, plan_schema)
        except Exception as exc:
            store.candidate(key, {'state': 'validation_failed', 'error': type(exc).__name__})
            store.save_operation(key, {'lifecycle': 'error', 'error': type(exc).__name__})
            raise
        queries = plan["queries"]
        write_json(directory / "research-plan.json", plan, immutable=True)
    try:
        if discover:
            found, search_errors = [], []
            for query in queries[:budget.get('max_search_requests', 12)]:
                try:
                    page, search_state = client.search(query)
                    found.extend(page)
                except (ValueError, OSError, httpx.HTTPError, PermissionError, RunCancelled) as exc:
                    search_errors.append(type(exc).__name__)
            found = list({row['url']: row for row in found}.values())[:24]
            if search_errors and not found: search_state = 'search_unavailable'
            write_json(directory / 'discovery.json', {'results': found, 'errors': search_errors, 'search_state': search_state}, immutable=True)
            for row in found:
                try:
                    if not publication_in_scope(row['url'], family_registry['families']):
                        evidence.append({'kind': 'unregistered_discovery', **row, 'text': row.get('snippet', ''), 'fresh': False})
                        continue
                    fetched = client.fetch(row["url"])
                    evidence.append({"kind": "discovery", **row, "text": fetched["text"][:18000], "sha256": fetched["text_sha256"], 'quotation_documents':fetched.get('quotation_documents',[])})
                    store.ledger.emit("source_discovery_verified", {"url": row["url"], "content_sha256": fetched["text_sha256"]}, digest([row["url"], fetched["text_sha256"]]))
                except (ValueError, OSError, httpx.HTTPError, PermissionError, RunCancelled):
                    continue
        official_origins = set()
        for family in family_registry["families"]:
            for url in entries(family):
                official_origins.add(endpoint_origin(url, allow_http=True))
                try:
                    fetched = client.fetch(url)
                    evidence.append({"id": "latest-" + family["id"], "family_id": family["id"], "kind": "latest_monitor", "url": url, "text": fetched["text"][:24000], "sha256": fetched["text_sha256"], "fresh": True, 'quotation_documents':fetched.get('quotation_documents',[])})
                except (ValueError, OSError, httpx.HTTPError, PermissionError, RunCancelled):
                    continue
        for source in registry["sources"]:
            if source["kind"] == "local_policy":
                evidence.append({"id": source["id"], "kind": "local_policy", "claims": source["claims"], "text": source["excerpt"]})
                continue
            urls = [source["url"]]
            # Frozen excerpts remain usable offline, but never count as a fresh network check.
            item = {"id": source["id"], "claims": source["claims"], "url": source["url"], "text": source.get("excerpt", ""), "fresh": False}
            try:
                fetched = client.fetch(urls[0], expected_version=source.get("version") if source.get("capture_kind") == "full" else None)
                item.update(text=fetched["text"][:24000], sha256=fetched["text_sha256"], fresh=True,quotation_documents=fetched.get('quotation_documents',[]))
            except (ValueError, OSError, httpx.HTTPError, PermissionError, RunCancelled):
                pass
            evidence.append(item)
        write_json(directory / ("source-evidence-" + digest(evidence)[:16] + ".json"), evidence, immutable=True)
        model_evidence = copy.deepcopy(evidence)
        text_budget = min(48000, budget.get("max_tokens", 100000) // 2)
        for item in model_evidence:
            documents=item.pop('quotation_documents',[])
            if documents:
                # One JSON decoding layer, no paraphrasing/whitespace repair.
                item['text']=documents[0]['text']
                item['quotation_locator']='source_json:'+documents[0]['locator']
                item['quotation_text_sha256']=documents[0]['text_sha256']
            limit = min(2400, max(0, text_budget))
            item["text"] = item.get("text", "").encode()[:limit].decode(errors="ignore")
            text_budget -= len(item["text"].encode())
        store.candidate(key, {"id": key, "state": "analyzing", "analyzing_at": now(), "resource_ref": reference})
        additions_schema = obj({"id": STRING, "url": STRING, "title": STRING, "excerpt": {"type": "string", "minLength": 40, "maxLength": 2000}, "claims": array(obj({"id": STRING, "statement": STRING}, ("id", "statement")), 20, 1)}, ("id", "url", "title", "excerpt", "claims"))
        from iatest.evaluation.contracts import TEMPLATE_METRIC
        schema = obj({"metrics": array(TEMPLATE_METRIC, 200, 1), "summary": STRING, "source_additions": array(additions_schema, 20)}, ("metrics", "summary"))
        model_budget = {**budget, "timeout_seconds": budget.get("timeout_seconds", 900) - (time.monotonic() - operation_started)}
        if model_budget["timeout_seconds"] <= 0:
            raise ValueError("Research operation time budget exhausted")
        answer = AIRoles(store, key, model_budget, gateway_factory=gateway_factory, model_roles={'standards_researcher': model_role} if model_role else None, model_options=model_options).ask("standards_researcher", "Derive reusable agent metrics from frozen source claims and current official evidence. Return metrics with metric_id, source_claims (source_id/claim_id), adaptation, direction, threshold (null or {value,basis,source_claim}), version. Preserve applicable metrics. Metric version identifies the implemented local algorithm, not a cited benchmark release: preserve implemented algorithm versions and record upstream release changes in citations/adaptation. To cite a new/current document, include source_additions with id,url,title,excerpt and claims[{id,statement}]. Excerpt MUST be an exact contiguous quotation in supplied evidence; each claim statement MUST also be an exact quotation within that excerpt. Only official registered origins can become reusable sources. Other discoveries remain review evidence. Business thresholds must be labeled local_business_policy. Do not invent standards or imply papers prescribe a universal threshold.", {"current_template": template, "evidence": model_evidence, "implemented_metrics": REGISTRY}, schema)
        store.candidate(key, {"state": "candidate_created"})
        added = []
        for source in answer.get("source_additions", []):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", source["id"]) or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", c["id"]) for c in source["claims"]):
                raise ValueError("Invalid researched source/claim identity")
            if source["id"] in {s["id"] for s in registry["sources"]}:
                raise ValueError("Researched source cannot silently replace a frozen source ID")
            matching = [(e,locator) for e in evidence if e.get("url") == source["url"] and e.get("fresh", e.get("kind") == "discovery") and (locator:=excerpt_locator(e,source['excerpt']))]
            if endpoint_origin(source["url"], allow_http=True) not in official_origins or not publication_in_scope(source["url"], family_registry["families"]) or not matching:
                raise ValueError("New source needs a verified exact excerpt from a registered official origin")
            if any(c["statement"] not in source["excerpt"] for c in source["claims"]):
                raise ValueError("New claims require exact supporting excerpts")
            added.append({**source, "kind": "official_capture", "version": "capture-" + matching[0][0]["sha256"][:16], "published_on": None, "locator": matching[0][1], "retrieved_on": now(), "capture_kind": "excerpt", "excerpt_sha256": hashlib.sha256(source["excerpt"].encode()).hexdigest(), "family_id": matching[0][0].get("family_id")})
        if added:
            registry["sources"].extend(added)
            registry["version"] = "research-" + key[-16:]
        template.update(metrics=answer["metrics"], version="refresh-" + key[-16:], freshness={"checked_on": now(), "search_state": search_state, "network_verified_sources": sum(bool(e.get("fresh")) for e in evidence), "max_age_days": 30})
        store.candidate(key, {"state": "validating"})
        unknown = validate_template(template, registry)
        old = manifest["assets"][reference]["value"]
        comparable = lambda values: [{k: v for k, v in r.items() if k != "implementation_status"} for r in values]
        changed = comparable(template["metrics"]) != comparable(old["metrics"])
        old_metrics = {m["metric_id"]: m for m in old["metrics"]}
        from iatest.evaluation.dependencies import compatible_template
        breaking = not compatible_template(old, template)
        state = "needs_implementation" if unknown else "incompatible" if breaking else "validated" if changed else "no_metric_change"
        regression_validation = None
        if breaking and not unknown and breaking_change_policy == 'validated_auto':
            if regression_suite_ref:
                from iatest.evaluation.regression import validate_breaking_change
                regression_validation = validate_breaking_change(store, regression_suite_ref, template, registry, manifest, key, timeout_seconds=budget.get('timeout_seconds', 900) - (time.monotonic() - operation_started))
                state = 'validated' if regression_validation['passed'] else 'regression_failed'
                write_json(directory / 'validation-basis.json', manifest, immutable=True)
            else:
                regression_validation = {'passed': False, 'reason': 'additional_regression_suite_required'}
        stored = store.import_asset("metric_template", template, activate=False)
        registry_candidate = store.import_asset("source_registry", registry, activate=False) if added else None
        write_json(directory / "candidate.json", {"metric_template": template, "source_registry": registry}, immutable=True)
        if activate and state == "validated":
            store.candidate(key, {"state": "validated"})
            store.activate_bundle([*([("source_registry", registry)] if added else []), ("metric_template", template)], basis=manifest, channel=activation_channel)
            state = "activated"
        result = {"id": key, "state": state, 'activation_channel': activation_channel, "search_state": search_state, "needs_implementation": unknown, "breaking": breaking, "candidate": stored, "source_registry_candidate": registry_candidate, "summary": answer["summary"], "validated_at": now() if state in {"validated", "activated", "no_metric_change"} else None}
        result.update(breaking_change_policy=breaking_change_policy, regression_validation=regression_validation)
        store.candidate(key, result)
        health = store.ledger.get("template_health", reference, {})
        verified_network = sum(bool(e.get('fresh')) or e.get('kind') == 'discovery' for e in evidence)
        store.ledger.put("template_health", reference, {**health, "resource_ref": reference, 'last_attempt_at': now(), "last_checked_at": now() if verified_network else health.get('last_checked_at'), 'monitoring_gap': not bool(verified_network), 'network_verified_sources': verified_network, "last_metric_change_at": now() if changed else health.get("last_metric_change_at"), "last_activated_at": now() if state == "activated" else health.get("last_activated_at"), "state": state, "search_state": search_state, "operation_id": key})
        return store.save_operation(key, {"lifecycle": "completed", **result})
    except Exception as exc:
        store.candidate(key, {"id": key, "state": "validation_failed", "error": type(exc).__name__})
        store.save_operation(key, {"lifecycle": "error", "error": type(exc).__name__})
        raise
