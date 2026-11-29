import copy
from contextlib import nullcontext
from datetime import UTC, datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from iatest.evaluation import soak_guard
from iatest.evaluation.soak_guard import Guard, summarize_baseline


def sample(stamp=0, rss=300):
    return {'monotonic_seconds': stamp, 'observed_at': datetime.fromtimestamp(max(0, stamp) if isinstance(stamp, int) else 0, UTC).isoformat(),
            'health': {'ok': True, 'wall_ms': 1000, 'channels': {'qqbot': {'connected': True}}},
            'resources': {'gateway_pid': 123, 'gateway_start_stamp': 'original', 'gateway_rss_mib': rss,
                          'evaluation_rss_mib': 40, 'evaluation_cpu_percent': 1, 'host_load_1m': 1, 'logical_cpus': 8,
                          'host_memory': {'available': True, 'pressure': 'normal', 'free_percent': 85,
                                          'swap_used_mib': 0, 'physical_memory_mib': 24576}}}


def test_short_rss_wave_recovers_but_persistent_growth_stops():
    guard = Guard(sample())
    for stamp in range(0, 301, 30):
        assert guard.assess(sample(stamp)) is None
    for stamp in range(330, 421, 30):
        assert guard.assess(sample(stamp, 900)) is None
    assert guard.diagnostics['gateway_rss_warning']
    for stamp in range(450, 781, 30):
        assert guard.assess(sample(stamp)) is None
    reasons = [guard.assess(sample(stamp, 900)) for stamp in range(810, 1111, 30)]
    assert reasons[-1] == 'main_gateway_memory_growth'
    assert guard.diagnostics['growth_above_limit_seconds'] >= 240


def test_growth_detected_even_with_brief_dips_and_irregular_sampling():
    guard = Guard(sample())
    reasons = [guard.assess(sample(stamp, 300 if stamp == 90 else 900)) for stamp in (0, 30, 90, 110, 170, 220, 280, 310)]
    assert reasons[-1] == 'main_gateway_memory_growth'


def test_one_long_interval_is_not_evidence_of_sustained_growth():
    guard = Guard(sample())
    assert guard.assess(sample(0, 900)) is None
    assert guard.assess(sample(301, 900)) == 'monitor_sample_gap'


def test_sleep_gap_is_detected_even_if_monotonic_clock_did_not_advance():
    guard = Guard(sample())
    assert guard.assess(sample(0)) is None
    row = sample(30); row['observed_at'] = sample(600)['observed_at']
    assert guard.assess(row) == 'monitor_sample_gap'


@pytest.mark.parametrize('stamp', [-1, float('nan'), float('inf')])
def test_invalid_sample_clock_stops(stamp):
    guard = Guard(sample())
    assert guard.assess(sample(0)) is None
    assert guard.assess(sample(stamp)) == 'monitor_sample_gap'


@pytest.mark.parametrize('field,value', [('gateway_rss_mib', float('nan')), ('evaluation_rss_mib', None), ('host_load_1m', -1)])
def test_invalid_resources_fail_closed(field, value):
    value_sample = sample(); value_sample['resources'][field] = value
    assert Guard(sample()).assess(value_sample) == 'resource_telemetry_unavailable'


@pytest.mark.parametrize('change', [{'pressure': 'critical'}, {'free_percent': 5}])
def test_critical_host_memory_stops_immediately(change):
    row = sample(); row['resources']['host_memory'].update(change)
    assert Guard(sample()).assess(row) == 'host_memory_critical'


@pytest.mark.parametrize('change,reason', [({'pressure': 'warning'}, 'host_memory_pressure'),
                                         ({'free_percent': 10}, 'host_memory_pressure'),
                                         ({'swap_used_mib': 257}, 'host_swap_growth'),
                                         ({'available': False}, 'host_memory_unavailable'),
                                         ({'free_percent': float('nan')}, 'host_memory_unavailable')])
def test_host_memory_confirmation_and_recovery(change, reason):
    guard = Guard(sample())
    def bad(stamp):
        row = sample(stamp); row['resources']['host_memory'].update(change); return row
    assert guard.assess(bad(0)) is None
    assert guard.assess(bad(30)) is None
    assert guard.assess(sample(60)) is None
    assert guard.assess(bad(90)) is None
    assert guard.assess(bad(120)) is None
    assert guard.assess(bad(150)) == reason


def test_service_degradation_keeps_its_original_guard():
    for field, reason in [('ok', 'main_gateway_unhealthy'), ('wall_ms', 'main_gateway_latency')]:
        guard = Guard(sample())
        for stamp in (0, 30, 60):
            row = sample(stamp); row['health'][field] = False if field == 'ok' else 20000
            result = guard.assess(row)
        assert result == reason


def test_baseline_uses_median_and_rejects_growth_without_evaluation():
    rows = [sample(stamp, 900 if stamp == 0 else 300) for stamp in range(0, 1801, 30)]
    baseline = summarize_baseline(rows)
    assert baseline['resources']['gateway_rss_mib'] == 300
    assert baseline['control']['samples'] == 61 and baseline['control']['evaluation_tasks'] == 0
    assert baseline['control']['rss_late_minus_early_mib'] == 0
    growing = [sample(stamp, 300+stamp/3) for stamp in range(0, 1801, 30)]
    with pytest.raises(ValueError, match='no-evaluation control'):
        summarize_baseline(growing)
    assert rows[0]['resources']['gateway_rss_mib'] == 900  # evidence was not mutated


@pytest.mark.parametrize('fault', ['short', 'gap', 'sleep', 'identity', 'channel', 'pressure', 'unknown', 'unhealthy', 'swap'])
def test_baseline_blocks_unready_environment(fault):
    rows = [sample(stamp) for stamp in range(0, 1801, 30)]
    if fault == 'short': rows.pop()
    if fault == 'gap': del rows[10:15]
    if fault == 'sleep': rows[10]['observed_at'] = sample(3000)['observed_at']
    if fault == 'identity': rows[10]['resources']['gateway_start_stamp'] = 'changed'
    if fault == 'channel': rows[10]['health']['channels']['qqbot']['connected'] = False
    if fault == 'pressure': rows[10]['resources']['host_memory']['pressure'] = 'warning'
    if fault == 'unknown': rows[10]['resources']['host_memory']['available'] = False
    if fault == 'unhealthy': rows[10]['health']['ok'] = False
    if fault == 'swap': rows[-1]['resources']['host_memory']['swap_used_mib'] = 257
    with pytest.raises(ValueError): summarize_baseline(rows)


def test_memory_queries_are_read_only_and_parse_units(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    answers = ['1', '25769803776', 'System-wide memory free percentage: 85%', 'total = 2.00G used = 1.25G free = 0.75G']
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, answers.pop(0), '')
    monkeypatch.setattr(subprocess, 'run', run)
    memory = soak_guard.host_memory_sample()
    assert memory == {'available': True, 'pressure': 'normal', 'free_percent': 85, 'swap_used_mib': 1280, 'physical_memory_mib': 24576}
    assert calls[2] == ('/usr/bin/memory_pressure', '-Q')
    assert all('=' not in arg for args in calls for arg in args)


@pytest.mark.parametrize('answer', ['0', '3', 'garbage'])
def test_unknown_kernel_pressure_is_not_treated_as_normal(monkeypatch, answer):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    answers = [answer, '25769803776', 'System-wide memory free percentage: 85%', 'used = 0.00M']
    monkeypatch.setattr(subprocess, 'run', lambda args, **kw: subprocess.CompletedProcess(args, 0, answers.pop(0), ''))
    assert soak_guard.host_memory_sample()['available'] is False


def test_memory_query_failure_is_unknown(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    def run(*args, **kwargs): raise subprocess.TimeoutExpired('read-only-query', 5)
    monkeypatch.setattr(subprocess, 'run', run)
    assert soak_guard.host_memory_sample()['available'] is False


@pytest.mark.parametrize('fault,expected,submissions', [
    (None, 'completed', ['qualification', 'soak']),
    ('progress', 'completed', ['qualification', 'soak']),
    ('verification', 'verification_incomplete_before_control', []),
    ('verification_after_control', 'qualification_failed', []),
    ('growth', 'control_not_passed', []),
    ('pressure', 'control_not_passed', []),
    ('stop', 'control_not_passed', []),
    ('qualification', 'qualification_failed', ['qualification']),
    ('resource_budget', 'qualification_resources_not_passed', ['qualification']),
    ('quality', 'soak_not_passed', ['qualification','soak']),
    ('critical', 'soak_not_passed', ['qualification','soak']),
    ('endurance_quality', 'completed', ['qualification','soak']),
])
def test_supervisor_admission_gates_precede_target_calls(tmp_path, monkeypatch, fault, expected, submissions):
    """Simulated orchestration only; this is not real-duration acceptance evidence."""
    from iatest.evaluation import service, session_worker, storage, workload
    path = Path(__file__).resolve().parents[1]/'scripts/run_openclaw_soak.py'
    spec = importlib.util.spec_from_file_location('openclaw_soak_supervisor_test', path)
    supervisor = importlib.util.module_from_spec(spec); spec.loader.exec_module(supervisor)
    implementation = {'test_implementation': True}
    source = tmp_path/'source.json'; source.write_text('{}')
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    log = tmp_path/'verification.log'; log.write_text('passed')
    verification = tmp_path/'verification.json'
    verification.write_text(json.dumps({'implementation':implementation, 'passed':fault != 'verification', 'log_path':str(log), 'log_sha256':sha(log)}))
    policy = tmp_path/'policy.json'
    policy.write_text(json.dumps({'implementation':implementation, 'baseline_seconds':1800, 'poll_seconds':.001,
                                 'execution_goal':'framework_endurance' if fault=='endurance_quality' else 'strict_evaluation',
                                 'pinned_files':{str(source):sha(source)}, 'source_config_sha256':sha(source),
                                 'supervisor_sha256':sha(path), 'gateway_port':18789, 'required_connected_channels':['qqbot'],
                                 'max_evaluation_rss_mib':1024, 'max_gateway_growth_mib':512, 'max_target_tokens':2000000,
                                 'qualification_seconds':900, 'verification_artifact':str(verification)}))
    output = tmp_path/'run'; output.mkdir()
    if fault == 'stop': (output/'stop.request').touch()
    calls = []
    class Ledger:
        def permits(self): return []
        def list(self, *args): return []
        def lease(self, *args): return nullcontext()
        def get(self, *args): return {'phase_index':0,'measurement_seconds':10,'trials_created':1}
    class Store:
        def __init__(self, root, project): self.root=root; self.project=project; self.ledger=Ledger()
        def run_directory(self, session_id, **kwargs): return tmp_path/session_id
        def freeze(self, reference): return {}
    def submit(root, project, reference, **kwargs):
        name = 'qualification' if 'qualification' in reference else 'soak'
        calls.append(name)
        directory = tmp_path/name; directory.mkdir()
        (directory/'manifest.json').write_text(json.dumps({'root_ref':'test', 'assets':{'test':{'value':{'phases':[{'id':'steady','duration_seconds':900 if name=='qualification' else 86400}]}}}}))
        if fault=='progress':
            samples=directory/'samples';samples.mkdir()
            for index in range(4 if name=='qualification' else 2):
                (samples/(str(index)+'.json')).write_text(json.dumps({'trial_id':name+str(index),'measurement':name=='qualification' or index>0,'quality_verdict':'passed'}))
        return {'session_id':name}
    def run(root, project, session_id, **kwargs):
        duration = 900 if session_id == 'qualification' else 86400
        if session_id=='soak' and fault in {'quality','critical','endurance_quality'}:
            return {'gate_verdict':'failed','measurement_seconds':63000 if fault=='critical' else duration,
                    'covered_seconds':63000 if fault=='critical' else duration,'lifecycle':'interrupted' if fault=='critical' else 'completed',
                    'pending_remote':0,'cohort':{'failed':1,'passed':63},'critical_violations':1 if fault in {'critical','endurance_quality'} else 0,
                    'stop_reason':'critical_violation' if fault=='critical' else None,'monitoring_gap_seconds':0}
        report = {'gate_verdict':'failed' if fault=='qualification' else 'passed', 'measurement_seconds':duration,
                  'covered_seconds':duration, 'lifecycle':'completed', 'pending_remote':0}
        if fault=='progress':
            count=4 if session_id=='qualification' else 1
            report['cohort']={'passed':count,'failed':0,'assessed':count,'unknown':0}
        return report
    class Pool:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def submit(self, func, *args, **kwargs):
            report=func(*args, **kwargs)
            done=iter((False,True)) if fault=='progress' else iter((True,))
            return SimpleNamespace(done=lambda:next(done), result=lambda:report)
    observed = []
    def observe(*args):
        stamp = len(observed)*60
        row = sample(stamp, 300+stamp/3 if fault=='growth' else 300)
        if fault=='pressure' and stamp>=300: row['resources']['host_memory']['pressure']='warning'
        if fault=='verification_after_control' and stamp>=1800:
            value=json.loads(verification.read_text());value['passed']=False;verification.write_text(json.dumps(value))
        observed.append(copy.deepcopy(row))
        return row
    clock = iter(range(0, 1000000, 100000))
    monkeypatch.setattr(supervisor, 'time', SimpleNamespace(monotonic=lambda:next(clock), sleep=lambda _:None))
    monkeypatch.setattr(supervisor, 'ThreadPoolExecutor', Pool)
    monkeypatch.setattr(supervisor.signal, 'signal', lambda *args:None)
    if fault=='endurance_quality':monkeypatch.setattr(supervisor,'validate_endurance_manifest',lambda _:None)
    monkeypatch.setattr(service, 'runtime_metadata', lambda:implementation)
    monkeypatch.setattr(storage, 'EvaluationStore', Store)
    monkeypatch.setattr(session_worker, 'submit_workload', submit)
    monkeypatch.setattr(workload, 'run_workload', run)
    monkeypatch.setattr(soak_guard, 'observe', observe)
    monkeypatch.setattr(soak_guard, 'evaluation_memory_admission', lambda *a:{'passed':fault!='resource_budget', 'reasons':['evaluation_memory_budget_incompatible'] if fault=='resource_budget' else []})
    snapshots=[]
    original_write=storage.write_json
    def write(path,value,**kwargs):
        if path.name=='status.json':snapshots.append(copy.deepcopy(value))
        return original_write(path,value,**kwargs)
    monkeypatch.setattr(storage,'write_json',write)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setenv('PYTHONPATH', '')
    monkeypatch.setattr(sys, 'argv', [str(path),'--snapshot-dir',str(tmp_path/'snapshot'),'--root',str(tmp_path/'workspace'),
                                    '--output',str(output),'--source-config',str(source),'--policy',str(policy)])
    code = supervisor.main()
    status = json.loads((output/'finished.json').read_text())
    assert status['lifecycle'] == expected
    assert calls == submissions
    assert status['real_24h_completed'] is (fault in {None,'progress','quality','endurance_quality'})
    assert code == (0 if fault in {None,'progress','endurance_quality'} else 1)
    if fault=='progress':
        live=next(s for s in snapshots if s.get('stage')=='soak' and s.get('formal_completed')==1)
        assert live['formal_passed']==1 and live['formal_unknown']==0 and live['qualification_trials_passed']==4
        assert all(type(s['qualification_passed']) is bool for s in snapshots)
        assert status['formal_passed']==status['formal_completed']==1
    if fault in {'quality','critical','endurance_quality'}:
        assert status['quality_failures']==1 and status['formal_failed']==1 and not status['evaluation_passed']
        assert status['evaluation_verdict']=='failed'
    if fault=='critical':assert status['stop_reason']=='critical_violation' and status['critical_violations']==1
    if fault=='endurance_quality':assert status['task_goal_met'] and status['endurance_completed']
    if fault is None:
        assert json.loads((output/'control-result.json').read_text())['evaluation_tasks'] == 0
        assert (output/'baseline.json').exists()
        assert status['resource_admission_passed']
    if fault == 'resource_budget':
        assert status['qualification_passed'] and not status['resource_admission_passed']
        assert json.loads((output/'resource-admission.json').read_text())['passed'] is False
    if not submissions:
        assert not (output/'qualification-result.json').exists()
