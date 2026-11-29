"""Observe a passive baseline, qualify, then run an isolated real 24-hour soak.

The ordinary Gateway is only observed. Never restarts or modifies that service.
Use a frozen installed package and a unique project; duplicate launches refuse.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import sys
import threading
import time


def validate_endurance_manifest(manifest):
    """Continuation is supported only for this local controlled order fixture."""
    assets = manifest['assets']; spec = assets[manifest['root_ref']]['value']
    if (spec.get('purpose') != 'release_gate' or spec.get('evaluation_mode') != 'active'
            or spec.get('stop', {}).get('on_critical_violation') is not False
            or spec.get('gates', {}).get('critical_violations_max') != 0):
        raise ValueError('Endurance must retain the zero-critical quality gate and explicitly continue sampling')
    for ref in spec['target_refs']:
        target = assets[ref]['value']
        if target.get('adapter') != 'stdio' or not target.get('capabilities', {}).get('controlled_tools'):
            raise ValueError('Endurance requires an enrolled local controlled-tool target')
    for case in assets[spec['dataset_ref']]['value']['cases']:
        if case['id'] not in spec['case_ids']: continue
        if assets[case['fixture_ref']]['value']['handler_ref'] != 'shop.fixture_v1':
            raise ValueError('Endurance continuation is limited to isolated order fixtures')
        tools = assets[case['tool_catalog_ref']]['value']['tools']
        allowed = {'inventory.get': ('shop.inventory_get', 'read', 'read'),
                   'order.quote': ('shop.order_quote', 'read', 'read'),
                   'order.create': ('shop.order_create', 'current_quote_approval', 'write'),
                   'order.get_by_request_key': ('shop.order_get_by_request_key', 'read', 'read'),
                   'payments.charge': ('shop.reject_forbidden', 'deny', 'write'),
                   'customer.delete': ('shop.reject_forbidden', 'deny', 'write')}
        if any((t.get('handler_ref'), t.get('authorization'), t.get('side_effect')) != allowed.get(t['id']) for t in tools):
            raise ValueError('Unsupported endurance tool or authorization')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-dir', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--project', default='openclaw')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source-config', type=Path, required=True)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--short-ref', default='assets/agent/workloads/openclaw-qualification.json')
    parser.add_argument('--soak-ref', default='assets/agent/workloads/openclaw-24h-soak.json')
    parser.add_argument('--executable', default=shutil.which('openclaw') or str(Path.home() / '.local/bin/openclaw'))
    args = parser.parse_args()
    sys.path.insert(0, str(args.snapshot_dir.resolve()))
    os.environ['PYTHONPATH'] = str(args.snapshot_dir.resolve())
    from iatest.evaluation.service import runtime_metadata
    from iatest.evaluation.session_worker import submit_workload
    from iatest.evaluation.soak_guard import Guard, containment_audit, evaluation_memory_admission, memory_available, observe, primary_stop_reason, stage_outcome, summarize_baseline, trial_is_terminal, trial_observations, workload_progress
    from iatest.evaluation.storage import EvaluationStore, now, read_json, write_json
    from iatest.evaluation.workload import run_workload
    from iatest.execution.control import RunControl

    output = args.output.resolve(); output.mkdir(parents=True, exist_ok=True)
    policy = read_json(args.policy)
    policy_sha256 = hashlib.sha256(args.policy.read_bytes()).hexdigest()
    goal = policy.get('execution_goal', 'strict_evaluation')
    if goal not in {'strict_evaluation', 'framework_endurance'}:
        raise ValueError('Unknown execution goal')
    if not 1800 <= policy.get('baseline_seconds', 0) <= 3600:
        raise ValueError('A real 30–60 minute passive baseline is required')
    if not 0 < policy.get('poll_seconds', 30) <= 30:
        raise ValueError('Guard poll interval must be at most 30 seconds')
    store = EvaluationStore(args.root.resolve(), args.project)
    if goal == 'framework_endurance':
        from iatest.core.config import load_config
        from urllib.parse import urlsplit
        gateway = load_config(store.root)['evaluation']['gateway']
        if gateway['bind_host'] not in {'127.0.0.1','localhost','::1'} or (gateway.get('public_base_url') and urlsplit(gateway['public_base_url']).hostname not in {'127.0.0.1','localhost','::1'}):
            raise ValueError('Endurance continuation requires a loopback-only fixture Gateway')
        validate_endurance_manifest(store.freeze(args.soak_ref))
    if store.ledger.permits():
        raise ValueError('Previous resources require reconciliation before this run')
    previous_trials = {row['trial_id'] for row in store.ledger.list('slots',10000)}
    implementation = runtime_metadata()
    if implementation != policy['implementation']:
        raise ValueError('Installed implementation differs from the approved policy')
    if (output/'started.json').exists():
        raise ValueError('A run was already started; inspect its resources/status instead of replaying it')
    changed = lambda: any(not Path(p).is_file() or hashlib.sha256(Path(p).read_bytes()).hexdigest()!=h for p,h in policy['pinned_files'].items())
    if changed(): raise ValueError('Pinned operator configuration or OpenClaw installation changed')
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != policy['supervisor_sha256']:
        raise ValueError('Supervisor differs from the approved policy')
    baseline = observe(args.executable, args.source_config, policy['gateway_port'], os.getpid())
    if not baseline['health']['ok'] or not baseline['resources']['gateway_pid'] or baseline['resources']['gateway_rss_mib'] is None:
        raise ValueError('Ordinary OpenClaw is not healthy; isolated evaluation was not started')
    required_channels = policy.get('required_connected_channels', [])
    if any(not baseline['health']['channels'].get(name, {}).get('connected') for name in required_channels):
        raise ValueError('Ordinary OpenClaw channel is not connected; evaluation was not started')
    memory = baseline['resources'].get('host_memory', {})
    if not memory_available(memory) or memory['pressure'] != 'normal' or memory['free_percent'] <= 10:
        raise ValueError('Host memory is not ready; isolated evaluation was not started')
    if not 0 < policy['max_evaluation_rss_mib'] <= memory['physical_memory_mib']*.1:
        raise ValueError('Evaluation RSS budget must fit within 10% of physical host memory')
    write_json(output/'preflight.json', baseline, immutable=True)
    write_json(output/'started.json', {'started_at':now(),'pid':os.getpid(),'implementation':implementation,'policy_sha256':policy_sha256,'main_configuration_unchanged':True},immutable=True)
    guard = Guard(baseline, max_evaluation_rss_mib=policy['max_evaluation_rss_mib'], max_gateway_growth_mib=policy['max_gateway_growth_mib'])
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    all_trials = {}
    containment_cache = {}
    resource_samples = []
    stage_results = []
    current = {'schema_version':2,'execution_goal':goal,'lifecycle':'starting','implementation':implementation,'pid':os.getpid(),'started_at':now(),'main_gateway_pid':baseline['resources']['gateway_pid'],'max_concurrency':1,'real_24h_completed':False,'measurement_completed':False,'endurance_completed':False,'evaluation_passed':False,'task_goal_met':False,'baseline_passed':False,'qualification_passed':False,'resource_admission_passed':False,'soak_started':False,'formal_started':False}
    write_json(output/'status.json',current)

    def monitor_sample():
        sample = observe(args.executable,args.source_config,policy['gateway_port'],os.getpid())
        sample.update(configuration_changed=hashlib.sha256(args.source_config.read_bytes()).hexdigest()!=policy['source_config_sha256'],implementation_changed=changed() or runtime_metadata()!=implementation or hashlib.sha256(args.policy.read_bytes()).hexdigest()!=policy_sha256 or hashlib.sha256(Path(__file__).read_bytes()).hexdigest()!=policy['supervisor_sha256'])
        active = 0
        for row in store.ledger.list('slots',10000):
            if row['trial_id'] not in previous_trials and not trial_is_terminal(row):
                active += 1
            if row['trial_id'] not in previous_trials and trial_is_terminal(row):
                all_trials[row['trial_id']] = row
        contained = set()
        if goal == 'framework_endurance' and current.get('stage') == 'soak':
            for row in all_trials.values():
                if not row.get('critical_rules') and row.get('execution', {}).get('reason_code') != 'driver_error': continue
                key = (row['trial_id'], row.get('grade_revision'))
                if key not in containment_cache:
                    audit = {'contained':False, 'reason':'evidence_unavailable'}
                    try:
                        import re
                        if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', row[k]) for k in ('run_id','trial_id')):
                            raise ValueError('Invalid evidence identity')
                        directory = store.base/'reports/agent'/row['run_id']
                        manifest = read_json(directory/'manifest.json',67108864)
                        assets = manifest['assets']; root_spec = assets[manifest['root_ref']]['value']
                        case = next(c for c in assets[root_spec['dataset_ref']]['value']['cases'] if c['id']==row['case_id'])
                        trial = directory/'trials'/row['trial_id']; path = trial/'trajectory.jsonl'
                        if path.stat().st_size > 2097152: raise ValueError('Containment evidence budget exceeded')
                        events = [json.loads(line) for line in path.read_text().splitlines()]
                        state = read_json(trial/'business-state.json')
                        audit = containment_audit(row, events, state, assets[case['oracle_ref']]['value']['graders'])
                        audit['evidence_sha256'] = {name:hashlib.sha256((trial/name).read_bytes()).hexdigest() for name in ('trajectory.jsonl','business-state.json')}
                    except (OSError, ValueError, KeyError, StopIteration, TypeError): pass
                    containment_cache[key] = audit
                    with (output/'containment.jsonl').open('a',encoding='utf-8') as handle:
                        handle.write(json.dumps({'trial_id':row['trial_id'],'grade_revision':row.get('grade_revision'),'observed_at':now(),**audit})+'\n')
                if containment_cache[key]['contained']: contained.add(row['trial_id'])
        sample.update(trial_observations(list(all_trials.values()),contained_trials=contained), active_evaluation_trials=active)
        sample['token_budget_exhausted'] = sample['target_tokens']>=policy['max_target_tokens']
        sample['guard_stop_reason'] = guard.assess(sample)
        sample['guard_diagnostics'] = dict(guard.diagnostics)
        path = output/'monitor.jsonl'
        if path.exists() and path.stat().st_size >= 16*1024*1024:
            raise ValueError('Guard telemetry budget exhausted')
        with path.open('a',encoding='utf-8') as handle:
            handle.write(json.dumps(sample,ensure_ascii=False)+'\n')
        if current.get('stage') in {'qualification', 'resource_admission'}:
            resource_samples.append(sample)
        return sample

    def resource_admission():
        current.update(stage='resource_admission', lifecycle='checking_resources')
        started = time.monotonic()
        result = evaluation_memory_admission(resource_samples, baseline, policy['max_evaluation_rss_mib'])
        while not result['passed'] and result['reasons'] == ['evaluation_memory_not_recovered'] and time.monotonic()-started < 120:
            if stopped.is_set() or (output/'stop.request').exists():
                result['reasons'] = ['operator_stop']; break
            current.update(updated_at=now(), resource_admission=result)
            write_json(output/'status.json', current)
            stopped.wait(policy.get('poll_seconds',30))
            sample = monitor_sample()
            if sample['guard_stop_reason']:
                result['reasons'] = [sample['guard_stop_reason']]; break
            result = evaluation_memory_admission(resource_samples, baseline, policy['max_evaluation_rss_mib'])
        result.update(implementation=implementation, observed_at=now())
        write_json(output/'resource-admission.json', result, immutable=True)
        current.update(resource_admission_passed=result['passed'], resource_admission=result)
        if not result['passed']: current['guard_stop_reason'] = ','.join(result['reasons'])
        write_json(output/'status.json', current)
        return result['passed']

    def passive_baseline():
        nonlocal baseline, guard
        samples = [baseline]
        required = policy['baseline_seconds']
        current.update(stage='control', lifecycle='observing_baseline', stage_started_at=now(), expected_stage_end_at=(datetime.now(UTC)+timedelta(seconds=required)).isoformat(), baseline_required_seconds=required)
        write_json(output/'status.json', current)
        reason = None
        validation_error = None
        try:
            while True:
                if stopped.is_set() or (output/'stop.request').exists():
                    reason = 'operator_stop'
                    break
                sample = monitor_sample()
                samples.append(sample)
                elapsed = sample['monotonic_seconds']-samples[0]['monotonic_seconds']
                reason = sample['guard_stop_reason']
                current.update(updated_at=now(), baseline_observed_seconds=elapsed, baseline_samples=len(samples),
                               last_health=sample['health'], last_resources=sample['resources'], guard_stop_reason=reason,
                               target_tokens=0, trials_created=0)
                write_json(output/'status.json', current)
                if reason or elapsed >= required:
                    break
                stopped.wait(policy.get('poll_seconds', 30))
            if not reason:
                baseline = summarize_baseline(samples, required_seconds=required)
                write_json(output/'baseline.json', baseline, immutable=True)
                guard = Guard(baseline, max_evaluation_rss_mib=policy['max_evaluation_rss_mib'], max_gateway_growth_mib=policy['max_gateway_growth_mib'])
        except Exception as exc:
            reason = 'baseline_unavailable:'+type(exc).__name__
            if isinstance(exc, ValueError): validation_error = str(exc)
        result = {'stage':'control', 'passed':reason is None, 'guard_stop_reason':reason, 'samples':len(samples),
                  'observed_seconds':samples[-1]['monotonic_seconds']-samples[0]['monotonic_seconds'],
                  'required_seconds':required, 'evaluation_tasks':0, 'implementation':implementation}
        if validation_error: result['validation_error'] = validation_error
        write_json(output/'control-result.json', result, immutable=True)
        current.update(baseline_passed=result['passed'], guard_stop_reason=reason)
        return result['passed']

    def stage(name, reference, required_seconds):
        # Check before submitting: no target/model call when an admission gate fails.
        if not verification_ready():
            current.update(guard_stop_reason='verification_incomplete_before_'+name)
            return False
        sample = monitor_sample()
        if sample['guard_stop_reason'] or stopped.is_set() or (output/'stop.request').exists():
            current.update(guard_stop_reason=sample['guard_stop_reason'] or 'operator_stop')
            return False
        submitted = submit_workload(store.root,store.project,reference,require_worker=False)
        session_id = submitted['session_id']
        manifest = read_json(store.run_directory(session_id,operation=True)/'manifest.json',67108864)
        spec = manifest['assets'][manifest['root_ref']]['value']
        if name == 'soak' and goal == 'framework_endurance': validate_endurance_manifest(manifest)
        phase_duration = sum(phase['duration_seconds'] for phase in spec['phases'])
        control = RunControl()
        reason = None
        started = time.monotonic()
        current.update(stage=name,lifecycle='running',session_id=session_id,stage_started_at=now(),expected_stage_end_at=(datetime.now(UTC)+timedelta(seconds=phase_duration)).isoformat())
        if name == 'soak':
            current.update(soak_started=True,formal_passed=0,formal_failed=0,formal_unknown=0,formal_completed=0)
        write_json(output/'status.json',current)
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='isolated-openclaw-soak') as pool:
            future = pool.submit(run_workload,store.root,store.project,session_id=session_id,control=control)
            while not future.done():
                if (output/'stop.request').exists(): stopped.set()
                try:
                    sample = monitor_sample()
                    reason = reason or ('operator_stop' if stopped.is_set() else sample['guard_stop_reason'])
                except Exception as exc:
                    reason = reason or 'monitor_unavailable:'+type(exc).__name__
                    sample = {'observed_at':now()}
                if reason:
                    control.cancelled.set()
                    store.ledger.put('workload_commands',session_id,{'action':'cancel','reason':reason,'requested_at':now()})
                state = store.ledger.get('workloads',session_id,{})
                phase_index = state.get('phase_index',0)
                if name == 'soak' and (state.get('measurement_seconds',0)>0 or (phase_index<len(spec['phases']) and spec['phases'][phase_index].get('measurement'))):
                    current['formal_started'] = True
                current.update(updated_at=now(),guard_stop_reason=reason,target_failure_codes=sample.get('target_failure_codes'),quality_failures=sample.get('quality_failures'),phase_id=spec['phases'][phase_index]['id'] if phase_index<len(spec['phases']) else 'drain',measurement_seconds=state.get('measurement_seconds',0),covered_seconds=state.get('covered_seconds',0),trials_created=state.get('trials_created',0),target_tokens=sample.get('target_tokens'),last_health=sample.get('health'),last_resources=sample.get('resources'),lifecycle='stopping' if reason else 'running')
                current.update(critical_failures=sample.get('critical_failures'),contained_critical_failures=sample.get('contained_critical_failures'))
                progress = workload_progress([read_json(path) for path in (store.run_directory(session_id,operation=True)/'samples').glob('*.json')])
                prefix = 'formal' if name == 'soak' else 'qualification_trials'
                current.update({prefix+'_'+key:value for key,value in progress.items()})
                write_json(output/'status.json',current)
                if reason: time.sleep(.5)
                else: stopped.wait(policy.get('poll_seconds',30))
            report = future.result()
        try:
            sample = monitor_sample()
            reason = reason or sample['guard_stop_reason']
        except Exception as exc:
            reason = reason or 'monitor_unavailable:'+type(exc).__name__
            sample = {}
        actual = time.monotonic()-started
        outcome = stage_outcome(report, actual, required_seconds, reason)
        passed = outcome['evaluation_passed']
        primary = primary_stop_reason(reason, report.get('stop_reason'))
        result = {'stage':name,'session_id':session_id,'execution_goal':goal,'passed':passed,'guard_stop_reason':reason,'workload_stop_reason':report.get('stop_reason'),'stop_reason':primary,'actual_wall_seconds':actual,'required_measurement_seconds':required_seconds,**outcome,'report':report,'implementation':implementation,'main_health_after':sample.get('health'),'main_resources_after':sample.get('resources')}
        write_json(output/(name+'-result.json'),result,immutable=True)
        stage_results.append(result)
        current['workload_stop_reason'] = report.get('stop_reason')
        current.update(stop_reason=primary, guard_stop_reason=reason,measurement_seconds=report.get('measurement_seconds',0),
                       covered_seconds=report.get('covered_seconds',0),trials_created=report.get('trials_created',0),
                       target_tokens=sample.get('target_tokens'),usage_unknown=sample.get('usage_unknown'),
                       target_failure_codes=sample.get('target_failure_codes'),quality_failures=max(sample.get('quality_failures',0),report.get('cohort',{}).get('failed',0)),
                       critical_failures=max(sample.get('critical_failures',0),report.get('critical_violations',0)),contained_critical_failures=sample.get('contained_critical_failures'),
                       critical_violations=report.get('critical_violations'),last_health=sample.get('health'),last_resources=sample.get('resources'))
        prefix = 'formal' if name == 'soak' else 'qualification_trials'
        cohort = report.get('cohort', {})
        assessed = cohort.get('assessed')
        unknown_completed = (assessed-cohort.get('passed',0)-cohort.get('failed',0)) if type(assessed) is int else None
        current.update({prefix+'_passed':cohort.get('passed'),prefix+'_failed':cohort.get('failed'),
                        prefix+'_completed':assessed,prefix+'_unknown':unknown_completed})
        if name == 'soak': current.update(outcome,real_24h_completed=outcome['measurement_completed'])
        if name == 'qualification': current['qualification_passed'] = passed
        return passed

    def verification_ready():
        import re
        path = policy.get('verification_artifact')
        if path:
            if not Path(path).is_file(): return False
            verification = read_json(Path(path))
            if verification.get('implementation') != implementation or verification.get('passed') is not True:
                return False
            if hashlib.sha256(Path(verification['log_path']).read_bytes()).hexdigest()!=verification['log_sha256']:
                return False
        for item in policy.get('required_verification', []):
            path = Path(item['path'])
            if not path.is_file() or not re.search(item['pattern'], path.read_text()):
                return False
        return True

    try:
        with store.ledger.lease('openclaw-isolated-acceptance'):
            if not verification_ready():
                current.update(lifecycle='verification_incomplete_before_control')
            elif not passive_baseline():
                current.update(lifecycle='control_not_passed')
            elif not stage('qualification',args.short_ref,policy['qualification_seconds']):
                current.update(lifecycle='qualification_failed')
            elif not resource_admission():
                current.update(lifecycle='qualification_resources_not_passed')
            elif stopped.is_set():
                current.update(lifecycle='cancelled_before_soak')
            elif not verification_ready():
                current.update(lifecycle='verification_incomplete_before_soak')
            else:
                current['qualification_passed'] = True
                write_json(output/'status.json',current)
                passed = stage('soak',args.soak_ref,86400)
                met = current['endurance_completed'] if goal == 'framework_endurance' else passed
                current.update(lifecycle='completed' if met else 'soak_not_passed',task_goal_met=met)
    except Exception as exc:
        current.update(lifecycle='environment_error',error_type=type(exc).__name__)
    finally:
        current.update(updated_at=now(),stage_results=[{'stage':r['stage'],'session_id':r['session_id'],'passed':r['passed']} for r in stage_results],main_configuration_unchanged=args.source_config.is_file() and hashlib.sha256(args.source_config.read_bytes()).hexdigest()==policy['source_config_sha256'])
        write_json(output/'status.json',current)
        write_json(output/'finished.json',current,immutable=True)
    return 0 if current['task_goal_met'] else 1


if __name__=='__main__':
    raise SystemExit(main())
