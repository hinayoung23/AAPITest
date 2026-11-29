"""Real Windows process-tree lifecycle checks; run on the Windows acceptance host."""
import base64
import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import time

import pytest

from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.stdio import StdioAgent, enroll_runner, process_stamp, reconcile_process
from iatest.execution.control import RunControl

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object acceptance')


@pytest.mark.parametrize('directory',[False,True])
def test_windows_private_acl_is_user_only_and_does_not_spawn_shells(tmp_path,monkeypatch,directory):
    from iatest.core.files import private_permissions
    from iatest.core.windows_permissions import api,current_user_sid
    path = tmp_path/'私有证据'
    if directory: path.mkdir()
    else: path.write_text('private',encoding='utf-8')
    with monkeypatch.context() as patch:
        patch.setattr(subprocess,'run',lambda *a,**k:pytest.fail('Private writes must not spawn a shell'))
        private_permissions(path)
    kernel,security = api(); sid = current_user_sid(kernel,security)
    # Independent OS reader verifies the effective DACL, not just our arguments.
    program = "$ErrorActionPreference='Stop'; $a=Get-Acl -LiteralPath '"+str(path).replace("'","''")+"'; @{protected=$a.AreAccessRulesProtected; rules=@($a.Access|ForEach-Object {@{sid=$_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value; inherited=$_.IsInherited; rights=[int]$_.FileSystemRights; flags=[int]$_.InheritanceFlags}})}|ConvertTo-Json -Compress -Depth 4"
    encoded = base64.b64encode(program.encode('utf-16-le')).decode('ascii')
    shell = shutil.which('pwsh') or shutil.which('powershell')
    assert shell, 'The independent ACL reader requires Windows PowerShell or PowerShell Core'
    result = subprocess.run([shell,'-NoProfile','-NonInteractive','-EncodedCommand',encoded],capture_output=True,check=True,timeout=10)
    acl = json.loads(result.stdout)
    assert acl['protected'] and len(acl['rules'])==1, (acl, result.stderr.decode('utf-8','replace'))
    rule = acl['rules'][0]
    assert rule['sid']==sid and not rule['inherited']
    assert rule['rights']==2032127 and rule['flags']==(3 if directory else 0)


def test_windows_acl_failure_keeps_existing_file_and_removes_temporary(tmp_path,monkeypatch):
    from iatest.core.files import atomic_write_text
    from iatest.core import windows_permissions
    path = tmp_path/'evidence.json';path.write_text('original',encoding='utf-8')
    kernel,security = windows_permissions.api()
    monkeypatch.setattr(security,'SetNamedSecurityInfoW',lambda *a:5)
    monkeypatch.setattr(windows_permissions,'api',lambda:(kernel,security))
    with pytest.raises(PermissionError): atomic_write_text(path,'replacement',private=True)
    assert path.read_text(encoding='utf-8')=='original'
    assert list(tmp_path.iterdir())==[path]


def test_windows_process_identity_uses_kernel_creation_time_not_a_shell(monkeypatch):
    from iatest.evaluation import stdio
    with monkeypatch.context() as patch:
        patch.setattr(stdio.subprocess,'run',lambda *a,**k:pytest.fail('Process identity must not spawn a shell'))
        first = process_stamp(os.getpid())
        assert first.startswith('win32-filetime:') and first == process_stamp(os.getpid())
    child = subprocess.Popen([sys.executable,'-c','pass'])
    child.wait(timeout=5)
    # A retained Popen HANDLE must not make an exited process appear alive.
    assert process_stamp(child.pid) is None


def test_windows_stdio_preserves_unicode_in_both_protocol_directions(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    store,_,_ = reference_assets(tmp_path)
    script = tmp_path/'answer.py'
    source = script.read_text(encoding='utf-8')
    source = source.replace("r=f['request'];", "r=f['request']; assert r['input']['messages'][0]['content']=='退款期限是多少天？';")
    source = source.replace("print(json.dumps({'type':'result','snapshot':s}),flush=True)","print(json.dumps({'type':'result','snapshot':s},ensure_ascii=False),flush=True)")
    script.write_text(source,encoding='utf-8')
    result = run_suite(tmp_path,'demo','assets/agent/suites/answer.json')
    assert result.verdict == 'passed'
    row = store.ledger.list('slots')[0]
    assert row['execution']['status'] == 'completed' and row['execution']['reason_code'] is None
    assert not store.ledger.permits()


def tree_script(root, *, exits=False):
    path = root/'tree-target.py'; pids = root/'tree-pids.json'
    path.write_text('import json,os,subprocess,sys,time\nfrom pathlib import Path\n'
                    'child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
                    f'Path({str(pids)!r}).write_text(json.dumps({{"parent":os.getpid(),"child":child.pid}}))\n'
                    + ('raise SystemExit(0)\n' if exits else 'time.sleep(60)\n'),encoding='utf-8')
    return path,pids


def wait_pids(path):
    deadline = time.monotonic()+10
    while not path.exists() and time.monotonic() < deadline: time.sleep(.02)
    return json.loads(path.read_text(encoding="utf-8"))


def agent_for(root, path, trial='windows-owned'):
    enroll_runner(root,'tree',[sys.executable,str(path)])
    store = EvaluationStore(root,'demo')
    assert store.ledger.reserve_permit(trial,'windows-test',{})
    target = {'adapter':'stdio','capabilities':{},'launch':{'runner_ref':'tree'}}
    agent = StdioAgent(root,'demo',target,RunControl(timeout_seconds=20))
    agent.request = {'trial_id':trial}
    return store,agent


@pytest.mark.parametrize('exits',[False,True])
def test_windows_close_cleans_descendants_even_after_target_and_guard_exit(tmp_path,exits):
    path,pids = tree_script(tmp_path,exits=exits)
    store,agent = agent_for(tmp_path,path)
    try:
        agent._launch(); ids = wait_pids(pids)
        if exits: assert agent.process.wait(timeout=5) == 0
        assert agent.close()
        assert process_stamp(ids['parent']) is None and process_stamp(ids['child']) is None
        handle = store.ledger.fact('process_handles','windows-owned')
        assert handle['windows_job_name'] and handle['platform'] == 'win32'
        assert store.ledger.fact('cleanup_confirmations','windows-owned')
        assert reconcile_process(store,'windows-owned')['resource_status'] == 'released'
        assert not store.ledger.permits()
    finally:
        agent.close()


def test_windows_cancel_terminates_the_owned_tree(tmp_path):
    path,pids = tree_script(tmp_path)
    store,agent = agent_for(tmp_path,path)
    try:
        agent._launch(); ids = wait_pids(pids)
        agent.control.cancelled.set()
        assert agent.cancel() and agent.close()
        assert process_stamp(ids['parent']) is None and process_stamp(ids['child']) is None
        assert reconcile_process(store,'windows-owned')['resource_status'] == 'released'
    finally:
        agent.close()


def test_windows_controller_crash_kills_tree_and_reconciliation_never_replays(tmp_path):
    path,pids = tree_script(tmp_path)
    code = f'''import os,time
from pathlib import Path
from iatest.evaluation.stdio import StdioAgent,enroll_runner
from iatest.evaluation.storage import EvaluationStore
from iatest.execution.control import RunControl
root=Path({str(tmp_path)!r})
enroll_runner(root,'tree',[{sys.executable!r},{str(path)!r}])
store=EvaluationStore(root,'demo');store.ledger.reserve_permit('crashed-tree','crash-test',{{}})
target={{'adapter':'stdio','capabilities':{{}},'launch':{{'runner_ref':'tree'}}}}
agent=StdioAgent(root,'demo',target,RunControl(timeout_seconds=20));agent.request={{'trial_id':'crashed-tree'}}
agent._launch()
deadline=time.monotonic()+10
while not Path({str(pids)!r}).exists() and time.monotonic()<deadline:time.sleep(.02)
os._exit(77)
'''
    result = subprocess.run([sys.executable,'-c',code],capture_output=True,timeout=20)
    assert result.returncode == 77
    ids = wait_pids(pids); original = pids.read_bytes()
    deadline = time.monotonic()+5
    while (process_stamp(ids['parent']) or process_stamp(ids['child'])) and time.monotonic()<deadline: time.sleep(.05)
    assert process_stamp(ids['parent']) is None and process_stamp(ids['child']) is None
    store = EvaluationStore(tmp_path,'demo')
    assert reconcile_process(store,'crashed-tree')['resource_status'] == 'released'
    assert not store.ledger.permits() and pids.read_bytes() == original


def test_windows_untracked_legacy_tree_is_not_falsely_released(tmp_path,monkeypatch):
    from iatest.evaluation import stdio
    store = EvaluationStore(tmp_path,'demo')
    store.ledger.reserve_permit('legacy-tree','legacy',{})
    store.ledger.put('process_handles','legacy-tree',{'pid':123,'start_stamp':'legacy','host':socket.gethostname(),'isolation':'process'})
    monkeypatch.setattr(stdio,'process_stamp',lambda _:pytest.fail('Legacy PID cannot prove descendant absence'))
    result = reconcile_process(store,'legacy-tree',cancel=True)
    assert result['reason_code'] == 'windows_job_identity_missing'
    assert result['resource_status'] == 'pending_reconciliation' and store.ledger.permits()
    from iatest.evaluation.resource_audit import audit_resources
    assert 'windows_job_name' in audit_resources(store)['resources'][0]['missing_fields']


def test_windows_job_assignment_failure_prevents_target_activation(tmp_path,monkeypatch):
    from iatest.evaluation.windows_job import WindowsJob
    path,pids = tree_script(tmp_path)
    store,agent = agent_for(tmp_path,path)
    def denied(*_): raise OSError('Synthetic assignment denial')
    monkeypatch.setattr(WindowsJob,'assign',denied)
    try:
        with pytest.raises(OSError,match='Synthetic assignment denial'): agent._launch()
        assert not pids.exists() and agent.close()
        assert store.ledger.fact('launch_intents','windows-owned')['phase'] == 'prepared'
        assert store.ledger.fact('process_handles','windows-owned') is None
    finally:
        agent.close()


def test_windows_trial_timeout_releases_the_real_target_tree(tmp_path):
    from test_agent_evaluation import assets
    from iatest.evaluation.service import run_suite
    path,pids = tree_script(tmp_path)
    store = assets(tmp_path,'http://127.0.0.1:9999')
    enroll_runner(tmp_path,'tree-timeout',[sys.executable,str(path)])
    target = store.get('target','order-A')
    target.update(adapter='stdio',version='windows-timeout',launch={'runner_ref':'tree-timeout'})
    target.pop('endpoint'); target.pop('auth'); store.import_asset('target',target)
    suite = store.get('suite','order-compare')
    suite.update(version='windows-timeout',case_ids=['ORDER-001'],concurrency=1)
    suite['trial_budget']['timeout_ms'] = 5000
    suite['run_budget']['timeout_seconds'] = 20
    store.import_asset('suite',suite)
    result = run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
    ids = wait_pids(pids)
    # The independently queried empty shop proves a business failure even though
    # target execution timed out; timeout must not erase that known hard failure.
    assert result.verdict == 'failed'
    assert process_stamp(ids['parent']) is None and process_stamp(ids['child']) is None
    rows = store.ledger.list('slots')
    assert len(rows) == 1 and rows[0]['execution']['reason_code'] == 'timeout'
    assert rows[0]['resource_status'] == 'released' and not store.ledger.permits()
