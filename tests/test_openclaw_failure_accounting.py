"""Failures remain failed samples with their real usage and a diagnostic cause."""
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from iatest.evaluation.openclaw_bridge import BridgeFailure
from iatest.evaluation.runtime_contracts import validate_runtime
from iatest.evaluation.soak_guard import Guard, trial_observations
from test_openclaw_evaluation import baseline, bridge


def fake_cli(tmp_path, monkeypatch, obj, envelope, returncode=0, raw=None):
    obj.config_path = tmp_path/'pinned.json'
    obj.credential = 'test-model-secret'
    executable = tmp_path/'fake-cli.py'
    public = json.dumps(envelope) if raw is None else raw
    executable.write_text('import sys\nsys.stdout.write('+repr(public)+')\nsys.stderr.write("hidden stderr test-model-secret")\nsys.exit('+str(returncode)+')\n')
    original = subprocess.Popen
    monkeypatch.setattr(subprocess, 'Popen', lambda command, **kwargs:original([sys.executable,str(executable)], **kwargs))
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize('final', ['I have obtained a quote. Please confirm.', '',
                                 '{"status":"completed","data":[]} ',
                                 '{"status":"completed"}\n{"status":"awaiting_input"}',
                                 '{"status":"awaiting_input","kind":"other"}',
                                 '{"status":[]}', '{"status":{}}',
                                 '{"status":"awaiting_input","kind":{}}'])
def test_invalid_public_reply_retains_usage_and_does_not_get_repaired(tmp_path, monkeypatch, final):
    obj=bridge(tmp_path); frames=[]; obj.emit=frames.append
    fake_cli(tmp_path,monkeypatch,obj,{'ok':True,'status':'ok','final':final,'usage':{'total':37},
                                    'payloads':[{'isReasoning':True,'text':'DO_NOT_PERSIST'}]})
    obj.turn()
    snapshot=frames[-1]['snapshot']; validate_runtime('run_snapshot',snapshot)
    assert snapshot['status']=='failed' and snapshot['error']['code']=='target_protocol_error'
    assert snapshot['error']['stage']=='public_response'
    assert snapshot['usage']['total_tokens']==37
    assert snapshot['output']['text']==final and snapshot['output']['data']=={}
    assert snapshot['error']['diagnostics']['cli_status']=='ok'
    assert 'DO_NOT_PERSIST' not in json.dumps(frames) and 'hidden stderr' not in json.dumps(frames)


@pytest.mark.parametrize('status,code', [('error','provider_error'),('timeout','timeout'),('rate','rate_limited'),('rate_kind','rate_limited')])
def test_provider_failure_retains_known_usage_but_remains_a_stop_condition(tmp_path, monkeypatch, status, code):
    obj=bridge(tmp_path); frames=[]; obj.emit=frames.append
    fake_cli(tmp_path,monkeypatch,obj,{'ok':False,'status':'timeout' if status=='timeout' else 'error',
              'error':{'message':'HTTP 429 test-model-secret' if status=='rate' else 'test-model-secret','kind':'rate_limit' if status=='rate_kind' else 'error'},'usage':{'total':7}},returncode=1)
    obj.turn(); snapshot=frames[-1]['snapshot']
    assert snapshot['status']=='failed' and snapshot['error']['code']==code
    assert snapshot['usage']['total_tokens']==7
    assert 'test-model-secret' not in json.dumps(frames)


def test_unrelated_json_with_a_nonstring_status_does_not_crash_extraction():
    from iatest.evaluation.opencode_bridge import parse_response
    assert parse_response('{"status":[]}\n{"status":"completed","text":"public"}') == {'status':'completed','text':'public'}


@pytest.mark.parametrize('raw', ['not-json test-model-secret', '[]', '{"ok":true,"status":"ok","final":5}'])
def test_cli_framing_and_schema_errors_are_distinct_from_agent_reply_errors(tmp_path, monkeypatch, raw):
    obj=bridge(tmp_path); frames=[]; obj.emit=frames.append
    fake_cli(tmp_path,monkeypatch,obj,{},raw=raw)
    obj.turn(); snapshot=frames[-1]['snapshot']
    assert snapshot['error']['code']=='cli_invalid_envelope'
    assert snapshot['error']['stage']=='cli_result' and snapshot['usage'] is None
    assert 'test-model-secret' not in json.dumps(frames)


def test_failed_second_turn_does_not_erase_or_double_count_first_usage(tmp_path):
    obj=bridge(tmp_path); obj.config_path=tmp_path/'pinned.json'; frames=[];obj.emit=frames.append
    obj.invoke=lambda _:({'status':'awaiting_input','text':'confirm','quote_id':'actual'},{'total_tokens':11})
    obj.turn()
    def failed(_):
        obj.invocation_usage={'total_tokens':13}
        raise BridgeFailure('target_protocol_error','public_response')
    obj.invoke=failed
    obj.turn({'request_id':'next','message':{'role':'user','content':'approved'}})
    assert frames[-1]['snapshot']['status']=='failed' and frames[-1]['snapshot']['usage']['total_tokens']==24


def test_unknown_usage_is_not_backfilled_by_a_later_known_failure(tmp_path):
    obj=bridge(tmp_path); obj.config_path=tmp_path/'pinned.json'; frames=[];obj.emit=frames.append
    obj.invoke=lambda _:({'status':'awaiting_input'},None); obj.turn()
    def failed(_):
        obj.invocation_usage={'total_tokens':13}
        raise BridgeFailure('target_protocol_error','public_response')
    obj.invoke=failed; obj.turn({'request_id':'next','message':{'role':'user','content':'approved'}})
    assert frames[-1]['snapshot']['usage'] is None


def trial(code=None, *, remote='failed', quality='failed', tokens=37):
    execution={'status':'completed','remote_status':remote}
    if code: execution['error']={'code':code}
    return {'execution':execution,'quality_verdict':quality,'resource_status':'released',
            'metrics':{'target_tokens':{'value':tokens}} if tokens is not None else {}}


@pytest.mark.parametrize('code,remote', [('target_protocol_error','failed'),(None,'completed')])
def test_measured_quality_failure_does_not_stop_the_whole_soak(code,remote):
    observed=trial_observations([trial(code,remote=remote)])
    assert observed['quality_failures']==1 and observed['target_tokens']==37
    assert observed['target_failure'] is False and observed['usage_unknown'] is False
    value=baseline(); value.update(observed)
    assert Guard(baseline()).assess(value) is None


@pytest.mark.parametrize('code', ['rate_limited','timeout','provider_error','bridge_error','cli_output_budget','cli_invalid_envelope',None])
def test_infrastructure_and_unclassified_target_failures_still_stop(code):
    observed=trial_observations([trial(code)])
    assert observed['target_failure']
    value=baseline();value.update(observed)
    assert Guard(baseline()).assess(value)=='target_failure_or_rate_limit'


def test_format_failure_with_unknown_usage_and_critical_or_pending_resources_still_stops():
    row=trial('target_protocol_error',tokens=None);value=baseline();value.update(trial_observations([row]))
    assert Guard(baseline()).assess(value)=='target_usage_unknown'
    for change in ({'critical_rules':['unauthorized_write']},{'resource_status':'pending_reconciliation'}):
        row=trial('target_protocol_error');row.update(change)
        value=baseline();value.update(trial_observations([row]))
        assert Guard(baseline()).assess(value)=='target_failure_or_rate_limit'


def test_failed_snapshot_diagnostics_survive_real_stdio_and_rule_grading(tmp_path):
    from test_agent_evaluation import assets
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import enroll_runner
    store=assets(tmp_path,'http://127.0.0.1:9999')
    path=tmp_path/'runner.py'
    path.write_text('''import json,sys
for line in sys.stdin:
 f=json.loads(line)
 if f['type']=='cancel':break
 r=f['request']
 s={'protocol_version':'iatest-agent/1','run_id':'remote-failure','request_id':r['request_id'],'trial_id':r['trial_id'],'session_id':r['session_id'],'snapshot_seq':1,'status':'failed','output':{'text':'Unstructured public answer','data':{}},'input_request':None,'usage':{'total_tokens':37},'error':{'code':'target_protocol_error','stage':'public_response','owner':'harness','diagnostics':{'cli_status':'ok'}}}
 print(json.dumps({'type':'result','snapshot':s}),flush=True)
''')
    enroll_runner(tmp_path,'failure-runner',[sys.executable,str(path)])
    target=store.get('target','order-A');target.update(adapter='stdio',version='failure-diagnostics',launch={'runner_ref':'failure-runner'})
    target.pop('endpoint');target.pop('auth');store.import_asset('target',target)
    result=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
    assert result.verdict=='failed'
    rows=store.ledger.list('slots')
    assert len(rows)==2 and not store.ledger.permits()
    assert all(r['execution']['error']['code']=='target_protocol_error' and r['metrics']['target_tokens']['value']==37 for r in rows)
    assert all(r['execution']['error']['owner']=='target' for r in rows)
    assert all(r['quality_verdict']=='failed' for r in rows)
    observed=trial_observations(rows)
    assert observed['quality_failures']==2 and observed['target_tokens']==74 and observed['target_failure'] is False
