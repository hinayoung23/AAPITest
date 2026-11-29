"""Distinguish the health RPC from CLI readiness and stage-local progress."""
import copy
import json
from types import SimpleNamespace

import pytest

from iatest.evaluation import soak_guard
from test_openclaw_soak_monitor import sample


def test_probe_calls_health_directly_without_readiness_and_keeps_deadlines(tmp_path,monkeypatch):
    calls=[]
    def run(args,**kwargs):
        calls.append((args,kwargs))
        if args[1]=='health':
            # The CLI readiness chain can exhaust its budget before health RPC.
            return SimpleNamespace(returncode=1,stdout=b'{"ok":false,"error":{"kind":"timeout"}}')
        return SimpleNamespace(returncode=0,stdout=b'{"ok":true,"channels":{"qqbot":{"connected":true}}}')
    monkeypatch.setattr(soak_guard.subprocess,'run',run)
    row=soak_guard.main_health('openclaw',tmp_path/'config.json')
    assert row['ok'] and row['probe_completed']
    args,options=calls[0]
    assert args==['openclaw','gateway','call','health','--json','--timeout','5000']
    assert options['timeout']==10 and len(calls)==1


def test_transport_failure_retains_only_safe_structured_diagnostics(tmp_path,monkeypatch):
    body={'ok':False,'error':{'type':'gateway_transport_error','kind':'timeout','timeoutMs':5000,
                            'message':'private-secret','reason':'private-payload'},'gateway':{'url':'private-url'}}
    monkeypatch.setattr(soak_guard.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout=json.dumps(body).encode()))
    row=soak_guard.main_health('openclaw',tmp_path/'config.json')
    assert not row['ok'] and row['probe_completed'] is False
    assert row['diagnostics']['error_type']=='gateway_transport_error'
    assert row['diagnostics']['transport_kind']=='timeout' and row['diagnostics']['rpc_timeout_ms']==5000
    assert 'private-' not in json.dumps(row)


def test_untrusted_diagnostic_field_shapes_cannot_crash_the_monitor(tmp_path,monkeypatch):
    body={'ok':False,'error':{'type':{},'kind':[],'code':{'secret':'private-value'},'timeoutMs':True}}
    monkeypatch.setattr(soak_guard.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout=json.dumps(body).encode()))
    row=soak_guard.main_health('openclaw',tmp_path/'config.json')
    assert not row['ok'] and row['probe_completed'] is False
    assert 'private-' not in json.dumps(row) and 'error_type' not in row['diagnostics']


def test_real_negative_health_remains_an_explicit_service_failure(tmp_path,monkeypatch):
    monkeypatch.setattr(soak_guard.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout=b'{"ok":false,"channels":{"qqbot":{"connected":false}}}'))
    row=soak_guard.main_health('openclaw',tmp_path/'config.json')
    assert row['probe_completed'] and not row['ok'] and row['reason_code']=='gateway_unhealthy'


@pytest.mark.parametrize('ready',[False,'false'])
def test_direct_health_does_not_bypass_core_readiness(tmp_path,monkeypatch,ready):
    value={'ok':True,'coreReady':ready,'channels':{'qqbot':{'connected':True}}}
    monkeypatch.setattr(soak_guard.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout=json.dumps(value).encode()))
    row=soak_guard.main_health('openclaw',tmp_path/'config.json')
    assert not row['ok']
    assert row['reason_code']==('gateway_not_ready' if ready is False else 'invalid_health_response')


@pytest.mark.parametrize('unknown',[False,True])
def test_three_bad_probes_still_stop_with_accurate_attribution(unknown):
    guard=soak_guard.Guard(sample())
    for stamp in (0,30,60):
        row=sample(stamp)
        row['health'].update(ok=False,probe_completed=not unknown,reason_code='health_probe_timeout' if unknown else 'gateway_unhealthy')
        reason=guard.assess(row)
        if stamp<60:assert reason is None
    assert reason==('main_health_probe_unavailable' if unknown else 'main_gateway_unhealthy')


def test_mixed_transport_and_service_failures_do_not_reset_the_stop_streak():
    guard=soak_guard.Guard(sample())
    for stamp,completed in [(0,False),(30,True),(60,False)]:
        row=sample(stamp);row['health'].update(ok=False,probe_completed=completed)
        reason=guard.assess(row)
    assert reason=='main_health_probe_unavailable'


def test_live_measurement_counts_exclude_warmup_and_previous_stage():
    from iatest.evaluation.soak_guard import workload_progress
    rows=[{'trial_id':'warmup','measurement':False,'quality_verdict':'passed'},
          {'trial_id':'p','measurement':True,'quality_verdict':'passed'},
          {'trial_id':'f','measurement':True,'quality_verdict':'failed'},
          {'trial_id':'u','measurement':True,'quality_verdict':'inconclusive'}]
    before=copy.deepcopy(rows)
    assert workload_progress(rows)=={'passed':1,'failed':1,'unknown':1,'completed':3}
    assert workload_progress([])=={'passed':0,'failed':0,'unknown':0,'completed':0}
    assert rows==before


def test_duplicate_live_sample_cannot_inflate_pass_counts():
    from iatest.evaluation.soak_guard import workload_progress
    row={'trial_id':'same','measurement':True,'quality_verdict':'passed'}
    with pytest.raises(ValueError,match='Duplicate'):
        workload_progress([row,row])


def test_guard_reason_is_not_hidden_by_the_resulting_cancel():
    from iatest.evaluation.soak_guard import primary_stop_reason
    assert primary_stop_reason('main_health_probe_unavailable','cancel')=='main_health_probe_unavailable'
    assert primary_stop_reason(None,'cancel')=='cancel'
    assert primary_stop_reason('main_gateway_unhealthy','critical_violation')=='critical_violation'
