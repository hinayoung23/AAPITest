"""Canonical trace construction and bounded, declarative historical normalization."""
from __future__ import annotations

import copy
from iatest.evaluation.contracts import digest, pointer, MISSING
from iatest.evaluation.runtime_contracts import validate_runtime


def normalize(raw, *, run_id, trial_id, mapping=None, collector='generic-json', trusted_events=False, evidence_refs=()):
    mapping = mapping or {}
    from iatest.evaluation.contracts import trace_mapping_fields
    fields = trace_mapping_fields(mapping)
    def field(name, default):
        name = {'tool_events': 'events', 'output': 'final_output'}.get(name, name)
        path = fields.get(name, '/' + name)
        if name == 'completeness' and isinstance(path, dict):
            return copy.deepcopy(path)
        return pointer(raw, path, default)
    source_events = field('events', raw.get('tool_events', []))
    if not isinstance(source_events, list):
        raise ValueError('Trace events must be an array')
    events, messages, gaps = [], [], []
    remote_messages = {}
    snapshot_messages = set()
    for index, event in enumerate(source_events):
        if not isinstance(event, dict):
            raise ValueError('Trace event must be an object')
        authority = event.get('authority') if trusted_events else 'target_reported'
        authority = authority if authority in {'framework_observed', 'gateway_observed', 'target_reported'} else 'target_reported'
        item = {'schema_version': 1, 'trial_id': trial_id, 'observed_seq': index + 1,
                'type': str(event.get('type', 'external.event')), 'authority': authority,
                'observed_at': event.get('observed_at') or '', 'elapsed_ms': event.get('elapsed_ms', 0),
                'payload': copy.deepcopy(event.get('payload', {}))}
        validate_runtime('event', item)
        events.append(item)
        if item['type'] in {'user.message', 'input.message'}:
            messages.append({'role': item['payload'].get('role', 'user'), 'content': item['payload'].get('content', ''), 'observed_seq': item['observed_seq'], 'authority': authority, 'id': item['payload'].get('message_id'), 'delivery_status': item['payload'].get('delivery_status'), 'requirement_revision': item['payload'].get('requirement_revision')})
        elif item['type'] == 'agent.output':
            text, key = item['payload'].get('text', ''), item['payload'].get('message_id')
            if text:
                if key and key in remote_messages:
                    remote_messages[key]['content'] = text
                else:
                    row = {'role': 'assistant', 'content': text, 'observed_seq': item['observed_seq'], 'authority': authority, 'request_id': key, 'source_kind': 'snapshot'}
                    messages.append(row)
                    if key: remote_messages[key] = row
                if key: snapshot_messages.add(key)
        elif item['type'] == 'remote.text':
            key = item['payload']['message_id']
            if key not in remote_messages:
                remote_messages[key] = {'role': 'assistant', 'content': '', 'id': key, 'request_id': item['payload'].get('request_id'), 'source_kind': 'remote_event', 'observed_seq': item['observed_seq'], 'authority': 'target_reported'}
                messages.append(remote_messages[key])
            row = remote_messages[key]
            if key not in snapshot_messages:
                row['content'] = row['content'] + item['payload']['text'] if item['payload']['delta'] else item['payload']['text']
    imported_messages = field('messages', [])
    seen, unique_messages = {}, []
    for row in messages:
        key = (row.get('request_id'), row.get('content'))
        if row.get('request_id') and row.get('role') == 'assistant':
            if key in seen and seen[key] != row.get('source_kind'): continue
            seen[key] = row.get('source_kind')
        unique_messages.append(row)
    messages = unique_messages
    if not messages and isinstance(imported_messages, list):
        messages = [{**m, 'authority': 'target_reported'} for m in imported_messages if isinstance(m, dict)]
    closed = trusted_events and any(e['type'] == 'tool_trace.closed' and e['authority'] == 'gateway_observed' for e in events)
    handoff_closed = trusted_events and any(e['type'] == 'handoff_trace.closed' and e['authority'] == 'framework_observed' for e in events)
    complete = field('completeness', {})
    if not isinstance(complete, dict):
        raise ValueError('Trace completeness must be an object')
    output = field('final_output', None)
    if output is None:
        output = raw.get('output', {})
    if isinstance(output, str):
        output = {'text': output, 'data': {}}
    if not isinstance(output, dict):
        raise ValueError('Final output must be an object or text')
    timing, usage = field('timing', {}), field('usage', {})
    if timing is None: timing = {}
    if usage is None: usage = {}
    if not isinstance(timing, dict) or not isinstance(usage, dict):
        raise ValueError('Timing and usage must be objects')
    completeness = {'messages': complete.get('messages', 'complete' if messages and trusted_events else 'partial' if messages else 'unknown'),
                    'tools': 'complete' if closed else 'partial' if any(e['type'].startswith('tool.') for e in events) else 'unavailable',
                    'usage': complete.get('usage', 'partial' if usage else 'unavailable'),
                    'timing': complete.get('timing', 'partial' if timing else 'unavailable'),
                    'handoffs': 'complete' if handoff_closed else 'partial' if field('handoffs', []) else 'unavailable'}
    for name, status in completeness.items():
        if status != 'complete': gaps.append(name + ':' + status)
    provenance = {name: {'authority': 'gateway_observed' if name == 'tools' and closed else 'framework_observed' if trusted_events and name in {'messages', 'timing'} else 'target_reported', 'collector': collector, 'observed_at': None, 'mapping_version': str(mapping.get('version', '1'))} for name in completeness}
    if handoff_closed: provenance['handoffs']['authority'] = 'framework_observed'
    value = {'schema_version': 1, 'trace_id': 'trace-' + digest([run_id, trial_id])[:24], 'run_id': run_id, 'trial_id': trial_id,
             'session_id': field('session_id', None), 'mapping_version': str(mapping.get('version', '1')), 'raw_sha256': digest(raw),
             'messages': messages, 'final_output': output, 'tool_events': [e for e in events if e['type'].startswith(('tool.', 'late_event', 'remote.tool.'))],
             'handoffs': field('handoffs', []), 'timing': timing, 'usage': usage,
             'evidence_refs': list(evidence_refs), 'provenance': provenance, 'completeness': completeness, 'gaps': gaps}
    return validate_runtime('canonical_trace', value)


def active_trace(slot, snapshot, events, metrics, *, trace_complete, evidence_refs=()):
    raw = {'events': events, 'final_output': (snapshot or {}).get('output', {}), 'handoffs': [e['payload'] for e in events if e['type'] == 'handoff.result' and e['authority'] == 'framework_observed'],
           'session_id': (snapshot or {}).get('session_id'), 'usage': (snapshot or {}).get('usage') or {},
           'timing': {'agent_e2e_ms': metrics.get('agent_e2e_ms'), 'ttft_ms': metrics.get('ttft_ms'), 'queued_ms': metrics.get('queued_ms'), 'phases': metrics.get('phase_timings', {}), 'source': 'framework_monotonic', 'ttft_observation': 'first collected public text event; includes event polling delay'},
           'completeness': {'messages': 'complete' if snapshot and snapshot.get('status') == 'completed' else 'partial',
                            'timing': 'complete' if metrics.get('agent_e2e_ms') is not None else 'unknown'}}
    trace = normalize(raw, run_id=slot['run_id'], trial_id=slot['trial_id'], collector='iatest-active-v1', trusted_events=True, evidence_refs=evidence_refs)
    if not trace_complete:
        trace['completeness']['tools'] = 'partial' if trace['tool_events'] else 'unavailable'
    return trace
