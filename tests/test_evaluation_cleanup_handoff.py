"""Exit-time permission handoff is unknown until a bounded group probe settles."""
import errno
import json
import sys
from types import SimpleNamespace

import pytest

from iatest.evaluation import stdio
from iatest.execution.control import RunControl


def adapter(tmp_path):
    stdio.enroll_runner(tmp_path,'fake',[sys.executable])
    value=stdio.StdioAgent(tmp_path,'demo',{'launch':{'runner_ref':'fake'},'capabilities':{}},RunControl(timeout_seconds=1))
    value.process=SimpleNamespace(pid=12345,poll=lambda:0,wait=lambda **kwargs:0,stdin=None,stdout=None,stderr=None)
    return value


@pytest.mark.parametrize('which_probe',['after_term','after_wait'])
def test_exit_permission_handoff_on_group_probe_can_recover(tmp_path,monkeypatch,which_probe):
    if stdio.os.name=='nt':pytest.skip('POSIX process-group probe')
    value=adapter(tmp_path);calls=[];zeros=0
    def killpg(pid,number):
        nonlocal zeros
        assert pid==12345;calls.append(number)
        if number!=0:return
        zeros+=1
        fail_at=1 if which_probe=='after_term' else 2
        if zeros==fail_at:raise PermissionError(errno.EPERM,'private-path')
        raise ProcessLookupError()
    monkeypatch.setattr(stdio.os,'killpg',killpg)
    assert value._terminate() is True
    assert zeros>=3 and stdio.signal.SIGTERM in calls and stdio.signal.SIGKILL in calls


def test_persistent_probe_permission_is_not_a_release_and_keeps_safe_reason(tmp_path,monkeypatch):
    if stdio.os.name=='nt':pytest.skip('POSIX process-group probe')
    value=adapter(tmp_path);events=[]
    value.recorder=SimpleNamespace(emit=lambda kind,authority,payload:events.append({'kind':kind,'authority':authority,'payload':payload}))
    clock=iter(index/10 for index in range(1000))
    monkeypatch.setattr(stdio.time,'monotonic',lambda:next(clock))
    monkeypatch.setattr(stdio.time,'sleep',lambda _:None)
    def killpg(pid,number):
        if number==0:raise PermissionError(errno.EPERM,'private-secret')
    monkeypatch.setattr(stdio.os,'killpg',killpg)
    assert value.close() is False
    assert events and events[-1]['kind']=='process.cleanup_unconfirmed'
    assert events[-1]['authority']=='framework_observed'
    assert 'private-' not in json.dumps(events)
