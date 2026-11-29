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


def test_nonreading_runner_input_obeys_deadline_and_cancel_reaps_writer(tmp_path):
    import time
    from iatest.evaluation.stdio import StdioAgent
    from iatest.execution.control import RunCancelled, RunControl

    script = tmp_path / 'nonreading.py'
    script.write_text('import time; time.sleep(30)', encoding='utf-8')
    enroll_runner(tmp_path, 'nonreading', [sys.executable, str(script)])
    agent = StdioAgent(tmp_path, 'demo', {'adapter': 'stdio', 'capabilities': {}, 'launch': {'runner_ref': 'nonreading'}}, RunControl(timeout_seconds=20))
    agent.request = {'trial_id': 'nonreading-input'}
    try:
        agent._launch()
        # Isolate the input deadline from OS process/ACL startup time.
        agent.control = RunControl(timeout_seconds=.2)
        started = time.monotonic()
        with pytest.raises(RunCancelled):
            agent._send({'type': 'run', 'request': {'content': 'x' * 800000}})
        assert time.monotonic() - started < 3
        assert agent.cancel()
    finally:
        agent.close()
    assert agent.process.poll() is not None
    assert not agent.stdin_thread.is_alive()


@pytest.mark.parametrize('error_number', [22, 32, 5])
def test_closed_input_without_observed_output_keeps_delivery_unknown(error_number):
    from types import SimpleNamespace
    import threading
    from iatest.evaluation.control import EvaluationError
    from iatest.evaluation.stdio import StdioAgent
    from iatest.execution.control import RunControl

    writes = []
    def closed(raw):
        writes.append(bytes(raw))
        raise OSError(error_number, 'input unavailable')

    agent = object.__new__(StdioAgent)
    agent.process = SimpleNamespace(stdin=SimpleNamespace(write=closed))
    agent.control = RunControl(timeout_seconds=1)
    agent.stdin_done = threading.Event(); agent.stdin_done.set()
    agent.stdout_thread = None
    agent.reader_error = None
    with pytest.raises(EvaluationError) as error:
        agent._send({'type': 'run', 'request': {}})
    assert error.value.code == 'dispatch_unknown' and error.value.owner == 'harness'
    assert len(writes) == 1 and agent.control.request_count() == 1


def test_short_pipe_writes_preserve_the_complete_frame():
    from types import SimpleNamespace
    import threading
    from iatest.evaluation.stdio import StdioAgent
    from iatest.execution.control import RunControl

    accepted = bytearray()
    def partial(raw):
        accepted.extend(raw[:3])
        return min(3, len(raw))

    agent = object.__new__(StdioAgent)
    agent.process = SimpleNamespace(stdin=SimpleNamespace(write=partial, flush=lambda: None))
    agent.stdin_done = threading.Event(); agent.stdin_done.set()
    agent.reader_error = None
    frame = b'{"type":"cancel"}\n'
    agent._write(frame, RunControl(timeout_seconds=1))
    assert bytes(accepted) == frame
