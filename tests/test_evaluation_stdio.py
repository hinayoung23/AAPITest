from pathlib import Path
import sys
import pytest
from iatest.evaluation.stdio import enroll_runner
from iatest.evaluation.service import run_suite
from iatest.evaluation.storage import EvaluationStore
from test_agent_evaluation import assets


def test_registered_jsonl_target_is_a_real_isolated_process(tmp_path):
 store=assets(tmp_path,'http://127.0.0.1:9999')
 source=tmp_path/'runner.py'
 source.write_text('''import sys,json
for line in sys.stdin:
 f=json.loads(line)
 if f['type']=='cancel': break
 r=f['request']
 s={'protocol_version':'iatest-agent/1','run_id':'remote-1','request_id':r['request_id'],'trial_id':r['trial_id'],'session_id':r['session_id'],'snapshot_seq':1,'status':'completed','output':{'text':'answer','data':{}},'input_request':None,'usage':None,'error':None}
 print(json.dumps({'type':'result','snapshot':s}),flush=True)
''', encoding="utf-8")
 enroll_runner(tmp_path,'python-runner',[sys.executable,str(source)])
 target=store.get('target','order-A');target.update(adapter='stdio',version='stdio',launch={'runner_ref':'python-runner'})
 target.pop('endpoint');target.pop('auth')
 store.import_asset('target',target)
 # A fabricated completion must fail actual business conditions; a process exit is not quality success.
 result=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
 assert result.verdict=='failed'
 assert store.ledger.permits()==[]


def test_runner_cannot_be_injected_from_an_asset(tmp_path):
 store=assets(tmp_path,'http://127.0.0.1:9999')
 target=store.get('target','order-A');target.update(adapter='stdio',version='unregistered',launch={'runner_ref':'not-enrolled'})
 target.pop('endpoint');target.pop('auth');store.import_asset('target',target)
 result=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
 assert result.verdict=='inconclusive'
 assert store.ledger.permits()==[]
