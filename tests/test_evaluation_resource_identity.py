"""Crashes around durable process registration must not create unknown targets."""
from pathlib import Path
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from iatest.evaluation import stdio
from iatest.evaluation.contracts import digest
from iatest.evaluation.resource_audit import audit_resources
from iatest.evaluation.storage import EvaluationStore, Ledger, write_json
from iatest.execution.control import RunControl


def local_adapter(tmp_path):
    canary = tmp_path / 'target-started'
    stdio.enroll_runner(tmp_path, 'local', [sys.executable, '-c', f'from pathlib import Path; import time; Path({str(canary)!r}).write_text("started"); time.sleep(30)'])
    adapter = stdio.StdioAgent(tmp_path, 'demo', {'capabilities': {}, 'launch': {'runner_ref': 'local'}}, RunControl(timeout_seconds=5))
    adapter.request = {'trial_id': 'trial-owned'}
    return adapter, EvaluationStore(tmp_path, 'demo'), canary


@pytest.mark.parametrize('activation', ['eof', 'wrong', 'expired'])
def test_guard_never_executes_without_valid_timely_activation(tmp_path, activation):
    canary = tmp_path / 'executed'
    deadline = time.time() + (3 if activation != 'expired' else -1)
    command = [sys.executable, '-S', str(Path(stdio.__file__).with_name('launch_guard.py')), str(deadline), 'owned', sys.executable, '-c', f'from pathlib import Path; Path({str(canary)!r}).touch()']
    result = subprocess.run(command, input=b'' if activation == 'eof' else b'wrong\n', capture_output=True, timeout=5)
    assert result.returncode == 125
    assert not canary.exists()


def test_guard_preserves_first_protocol_frame_without_read_ahead():
    command = [sys.executable, '-S', str(Path(stdio.__file__).with_name('launch_guard.py')), str(time.time()+3), 'owned', sys.executable, '-c', 'import sys;sys.stdout.buffer.write(sys.stdin.buffer.readline())']
    result = subprocess.run(command, input=b'owned\n{"type":"run"}\n', capture_output=True, timeout=5)
    assert result.returncode == 0
    assert result.stdout == b'{"type":"run"}\n'


@pytest.mark.parametrize('failure', ['launch_intents', 'process_handles', 'commit', 'stamp'])
def test_registration_failure_never_starts_target(tmp_path, monkeypatch, failure):
    adapter, store, canary = local_adapter(tmp_path)
    put = Ledger.put
    def fail(ledger, namespace, key, value):
        if namespace == failure or (failure == 'commit' and namespace == 'launch_intents' and value['phase'] == 'committed'):
            raise RuntimeError('injected persistent store failure')
        return put(ledger, namespace, key, value)
    monkeypatch.setattr(Ledger, 'put', fail)
    if failure == 'stamp': monkeypatch.setattr(stdio, 'process_stamp', lambda pid: None)
    try:
        with pytest.raises((RuntimeError, stdio.EvaluationError)):
            adapter._launch()
        assert not canary.exists()
        if adapter.process: assert adapter.process.poll() is not None
    finally:
        adapter.close()
    assert not canary.exists()
    if failure != 'launch_intents': assert store.ledger.fact('launch_intents', 'trial-owned')


@pytest.mark.parametrize('stage', ['before_identity', 'after_identity', 'after_commit', 'after_activation'])
def test_real_parent_crash_during_registration_does_not_activate_target(tmp_path, stage):
    grace = 3 if sys.platform=='win32' else 1
    command = [sys.executable, "-c", f"from pathlib import Path;import time;Path({str(tmp_path / 'target-started')!r}).touch();time.sleep(30)"]
    script = tmp_path / 'crash.py'
    script.write_text(f'''import sys,os
from pathlib import Path
sys.path.insert(0,{str(Path.cwd())!r})
from iatest.evaluation import stdio
from iatest.evaluation.storage import Ledger
from iatest.execution.control import RunControl
stdio.LAUNCH_GRACE_SECONDS={grace}
root=Path({str(tmp_path)!r})
stdio.enroll_runner(root,'local',{command!r})
a=stdio.StdioAgent(root,'demo',{{'capabilities':{{}},'launch':{{'runner_ref':'local'}}}},RunControl(timeout_seconds=5))
a.request={{'trial_id':'trial-crash'}}
stage={stage!r}
lease=Ledger.lease
Ledger.lease=lambda ledger,key,seconds=30:lease(ledger,key,seconds=.1)
put=Ledger.put
def crash(ledger,namespace,key,value):
 result=put(ledger,namespace,key,value)
 if (stage=='after_identity' and namespace=='process_handles') or (stage=='after_commit' and namespace=='launch_intents' and value['phase']=='committed'):os._exit(77)
 return result
Ledger.put=crash
if stage=='before_identity':stdio.process_stamp=lambda pid:os._exit(77)
a._launch()
if stage=='after_activation':
 import time
 for _ in range(100):
  if (root/'target-started').exists():break
  time.sleep(.01)
 os._exit(77)
''', encoding="utf-8")
    result = subprocess.run([sys.executable, str(script)], capture_output=True, timeout=10)
    assert result.returncode == 77, result.stderr
    time.sleep(grace+.1)
    store = EvaluationStore(tmp_path, 'demo')
    assert store.ledger.fact('launch_intents', 'trial-crash')['phase'] == ('committed' if stage in {'after_commit','after_activation'} else 'prepared')
    assert bool(store.ledger.fact('process_handles', 'trial-crash')) == (stage != 'before_identity')
    if stage == 'after_activation':
        try:
            assert (tmp_path / 'target-started').exists()
        finally:
            assert stdio.reconcile_process(store, 'trial-crash', cancel=True)['resource_status'] == 'released'
    else:
        assert not (tmp_path / 'target-started').exists()


def test_cleanup_proof_survives_missing_index_and_reused_pid(tmp_path, monkeypatch):
    adapter, store, canary = local_adapter(tmp_path)
    store.ledger.reserve_permit('trial-owned', 'run', {})
    try:
        adapter._launch()
        for _ in range(100):
            if canary.exists(): break
            time.sleep(.01)
        assert canary.exists()
    finally:
        assert adapter.close()
    handle = store.ledger.fact('process_handles', 'trial-owned')
    assert handle['launch_id'] == store.ledger.fact('launch_intents', 'trial-owned')['launch_id']
    assert store.ledger.fact('cleanup_confirmations', 'trial-owned')['handle_sha256'] == digest(handle)
    with store.ledger.connection() as db:
        db.execute('delete from records where namespace in (?,?)', ('process_handles','cleanup_confirmations'))
    monkeypatch.setattr(stdio, 'process_stamp', lambda pid: pytest.fail('already confirmed identity was probed again'))
    result = stdio.reconcile_process(store, 'trial-owned')
    assert result['resource_status'] == 'released'
    assert result['reason_code'] == 'durable_cleanup_confirmation'
    assert not store.ledger.permits()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process group probes')
@pytest.mark.parametrize('failure', ['transient_probe', 'probe_only', 'term', 'kill'])
def test_group_permission_errors_preserve_cleanup_accounting(tmp_path, monkeypatch, failure):
    store = EvaluationStore(tmp_path, 'demo')
    trial = 'permission-probe'
    store.ledger.reserve_permit(trial, 'run', {})
    store.ledger.put('process_handles', trial, {
        'pid': 987654, 'host': socket.gethostname(), 'start_stamp': 'owned', 'isolation': 'process',
    })
    monkeypatch.setattr(stdio, 'process_stamp', lambda pid: 'owned')
    monkeypatch.setattr(stdio.time, 'sleep', lambda seconds: None)
    clock = [0]
    def monotonic():
        clock[0] += 1
        return clock[0]
    monkeypatch.setattr(stdio.time, 'monotonic', monotonic)
    probes, calls = [0], []
    def killpg(pid, sig):
        calls.append(sig)
        assert pid == 987654
        if sig == 0:
            probes[0] += 1
            if failure == 'transient_probe' and probes[0] > 2:
                raise ProcessLookupError()
            if failure == 'probe_only' or (failure == 'transient_probe' and probes[0] == 2):
                raise PermissionError()
        if (failure == 'term' and sig == signal.SIGTERM) or (failure == 'kill' and sig == signal.SIGKILL):
            raise PermissionError()
    monkeypatch.setattr(stdio.os, 'killpg', killpg)
    result = stdio.reconcile_process(store, trial, cancel=failure != 'probe_only')
    if failure == 'transient_probe':
        assert result['resource_status'] == 'released'
        assert not store.ledger.permits()
        assert store.ledger.fact('cleanup_confirmations', trial)
        assert signal.SIGKILL not in calls
    else:
        assert result['resource_status'] == 'pending_reconciliation'
        assert result['remote_status'] == 'unknown'
        assert store.ledger.permits()
        assert not store.ledger.fact('cleanup_confirmations', trial)
        assert 'permission_denied' in result['reason_code']


def test_prepared_launch_requires_deadline_and_keeps_unknown_children(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    intent = {'phase': 'prepared', 'host': socket.gethostname(), 'activation_deadline': time.time()+60}
    store.ledger.reserve_permit('trial', 'run', {})
    store.ledger.put('launch_intents', 'trial', intent)
    assert stdio.reconcile_process(store, 'trial')['reason_code'] == 'launch_guard_deadline_pending'
    store.ledger.put('launch_intents', 'trial', {**intent, 'activation_deadline': time.time()-1})
    store.ledger.reserve_permit('child', 'run', {'parent_trial_id': 'trial'})
    assert stdio.reconcile_process(store, 'trial')['resource_status'] == 'pending_reconciliation'
    store.ledger.release_permit('child', confirmed=True)
    result = stdio.reconcile_process(store, 'trial')
    assert result['resource_status'] == 'released' and result['reason_code'] == 'launch_never_committed'


def test_launch_lease_prevents_racing_reconciliation(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    store.ledger.reserve_permit('trial', 'run', {})
    with store.ledger.lease('launch:trial'):
        with pytest.raises(RuntimeError, match='live owner'):
            stdio.reconcile_process(store, 'trial')
    assert len(store.ledger.permits()) == 1


def test_launch_cannot_replay_or_confirm_an_old_process(tmp_path):
    adapter, store, canary = local_adapter(tmp_path)
    old = {'phase': 'committed', 'launch_id': 'old'}
    store.ledger.put('launch_intents', 'trial-owned', old)
    store.ledger.put('process_handles', 'trial-owned', {'launch_id': 'old', 'pid': 123})
    with pytest.raises(ValueError, match='instead of replaying'):
        adapter._launch()
    assert adapter.close()
    assert not store.ledger.fact('cleanup_confirmations', 'trial-owned')
    assert not canary.exists()


def test_legacy_container_binding_rejected_before_process_creation(tmp_path):
    write_json(tmp_path/'.iatest/eval-runners.json', {'runners': {'old': {'isolation': 'container'}}})
    with pytest.raises(ValueError, match='pinned local Docker endpoint'):
        stdio.runner_config(tmp_path, 'old')


def test_resource_audit_explains_missing_identity_without_mutating(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    store.ledger.reserve_permit('legacy-process', 'run', {})
    store.ledger.reserve_permit('legacy-container', 'run', {})
    store.ledger.put('process_handles', 'legacy-container', {'host': socket.gethostname(), 'pid': 123, 'start_stamp': 'old', 'isolation': 'container', 'container_name': 'old-container'})
    before = store.ledger.permits()
    report = audit_resources(store)
    assert report['pending_resources'] == 2 and not report['resources_modified']
    rows = {r['trial_id']: r for r in report['resources']}
    assert rows['legacy-process']['reason_code'] == 'missing_process_identity'
    assert rows['legacy-container']['missing_fields'] == ['docker_host']
    assert store.ledger.permits() == before


def test_remote_handle_write_failure_does_not_skip_actual_cleanup(tmp_path, monkeypatch):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    store, _, _ = reference_assets(tmp_path)
    put = Ledger.put
    writes = 0
    def fail(ledger, namespace, key, value):
        nonlocal writes
        if namespace == 'remote_handles':
            writes += 1
            if writes > 1: raise RuntimeError('injected remote handle failure')
        return put(ledger, namespace, key, value)
    monkeypatch.setattr(Ledger, 'put', fail)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.lifecycle == 'completed'
    assert store.ledger.fact('cleanup_confirmations', store.ledger.list('slots')[0]['trial_id'])
    assert not store.ledger.permits()


def test_exception_from_final_close_cannot_publish_pass(tmp_path, monkeypatch):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    store, _, _ = reference_assets(tmp_path)
    close = stdio.StdioAgent.close
    def fail(adapter):
        close(adapter)
        raise RuntimeError('injected final cleanup failure')
    monkeypatch.setattr(stdio.StdioAgent, 'close', fail)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    row = store.ledger.list('slots')[0]
    assert row['gate_verdict'] == result.verdict == 'inconclusive'
    assert store.ledger.permits()


@pytest.mark.parametrize('changed', ['daemon', 'label'])
def test_container_cleanup_refuses_changed_identity(monkeypatch, changed):
    monkeypatch.setattr(stdio.shutil, 'which', lambda name: '/trusted/docker')
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        assert 'rm' not in command
        if 'info' in command:
            return subprocess.CompletedProcess(command, 0, b'"different"' if changed == 'daemon' else b'"original"', b'')
        return subprocess.CompletedProcess(command, 0, ('{"id":"'+'a'*64+'","labels":{"io.iatest.launch_id":"another-launch"}}').encode(), b'')
    monkeypatch.setattr(stdio.subprocess, 'run', run)
    with pytest.raises(ValueError, match='daemon identity|ownership label'):
        stdio.remove_container('unix:///pinned/docker.sock', 'original-name', launch_id='original-launch', daemon_id='original')
    assert len(commands) == (1 if changed == 'daemon' else 2)


def test_container_removal_uses_authenticated_id_instead_of_reusable_name(monkeypatch):
    monkeypatch.setattr(stdio.shutil, 'which', lambda name: '/trusted/docker')
    container_id = 'a'*64
    def run(command, **kwargs):
        if 'info' in command: return subprocess.CompletedProcess(command, 0, b'"original"', b'')
        if 'inspect' in command:
            return subprocess.CompletedProcess(command, 0, ('{"id":"'+container_id+'","labels":{"io.iatest.launch_id":"owned"}}').encode(), b'')
        assert command[-3:] == ['rm', '-f', container_id]
        return subprocess.CompletedProcess(command, 0, b'', b'')
    monkeypatch.setattr(stdio.subprocess, 'run', run)
    assert stdio.remove_container('unix:///pinned/docker.sock', 'reusable-name', launch_id='owned', daemon_id='original')
