"""Private JSONL SDK worker. Receives public evidence and proxies every model call."""
from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
import signal
import socket
import sys
import threading
import time


def deny_sdk_network():
    def blocked(*args, **kwargs):
        raise RuntimeError('SDK network access is disabled; use the framework model proxy')
    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.create_connection = blocked


def main():
    # Windows creates its event-loop self-pipe using a loopback socketpair.
    # Bootstrap that stdlib resource before SDK network blocking and imports.
    with asyncio.Runner() as runner:
        evaluate(runner)


def evaluate(runner):
    wire = sys.stdout
    sys.stdout = sys.stderr  # SDK banners/progress must not corrupt the protocol.
    for name in ('HOME', 'USERPROFILE', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME'):
        os.environ[name] = str(Path.cwd())
    os.environ.update(DEEPEVAL_TELEMETRY_OPT_OUT='YES', RAGAS_DO_NOT_TRACK='true',
                      OTEL_SDK_DISABLED='true', CONFIDENT_API_KEY='', DEEPEVAL_FILE_SYSTEM='READ_ONLY')
    deny_sdk_network()
    frame = json.loads(sys.stdin.readline(1048577))
    request = frame['request']
    deadline, parent = time.monotonic() + request['budget']['timeout_ms'] / 1000, os.getppid()
    def watchdog():
        while time.monotonic() < deadline and os.getppid() == parent:
            time.sleep(.2)
        if os.name != 'nt' and os.getpgrp() == os.getpid(): os.killpg(os.getpid(), signal.SIGKILL)
        os._exit(124)
    threading.Thread(target=watchdog, daemon=True).start()
    counter = 0
    def emit(value):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if len(raw.encode()) > 262143: raise ValueError('SDK frame quota exceeded')
        wire.write(raw + '\n'); wire.flush()
    def generate(prompt, schema):
        nonlocal counter
        if schema is None: raise ValueError('SDK must request structured output')
        counter += 1
        call_id = 'sdk-' + str(counter)
        emit({'type': 'tool.request', 'call_id': call_id, 'tool': 'framework.judge.generate',
              'arguments': {'prompt': prompt, 'schema': schema.model_json_schema()}})
        raw = sys.stdin.readline(1048577)
        answer = json.loads(raw)
        if answer.get('type') != 'tool.result' or answer.get('call_id') != call_id:
            raise ValueError('Model proxy correlation differs')
        return schema.model_validate(answer['result'])
    payload = request['input']['context']
    view, dimensions, backend = payload['view'], payload['dimensions'], payload['backend']
    contexts = [d['text'] for d in view['documents']] or ([view['reference']] if view['reference'] else [])
    scores = {}
    def task(name):
        return view['user_task'] + ('\nFrozen conversation:\n' + json.dumps(view['conversation'], ensure_ascii=False) if name == 'cross_turn_consistency' else '')
    if backend == 'ragas':
        from ragas.llms.base import InstructorBaseRagasLLM
        from ragas.metrics.collections import Faithfulness, DomainSpecificRubrics
        class Model(InstructorBaseRagasLLM):
            def generate(self, prompt, response_model): return generate(prompt, response_model)
            async def agenerate(self, prompt, response_model): return generate(prompt, response_model)
        model = Model()
        for name, criteria in dimensions.items():
            if name == 'context_groundedness':
                result = runner.run(Faithfulness(llm=model).ascore(user_input=task(name), response=view['candidate_response'], retrieved_contexts=contexts))
                raw, value, algorithm = result.value, result.value, 'Faithfulness'
            else:
                rubrics = {'score' + str(i) + '_description': criteria + '\nSatisfaction: ' + level for i, level in enumerate(['none', 'major defects', 'partial', 'minor defects', 'fully satisfied'], 1)}
                result = runner.run(DomainSpecificRubrics(llm=model, rubrics=rubrics, with_reference=bool(view['reference'])).ascore(user_input=task(name), response=view['candidate_response'], reference=view['reference'] or None, retrieved_contexts=contexts or None))
                raw, value, algorithm = result.value, (result.value - 1) / 4, 'DomainSpecificRubrics'
            scores[name] = {'raw': raw, 'normalized': value, 'algorithm': algorithm}
    elif backend == 'deepeval':
        from deepeval.models import DeepEvalBaseLLM
        from deepeval.metrics import AnswerRelevancyMetric, FaithfulnessMetric, GEval
        from deepeval.test_case import LLMTestCase, LLMTestCaseParams
        class Model(DeepEvalBaseLLM):
            def load_model(self): return self
            def get_model_name(self): return 'iatest-registered-judge'
            def generate(self, prompt, schema=None): return generate(prompt, schema)
            async def a_generate(self, prompt, schema=None): return generate(prompt, schema)
        model = Model(model='iatest-registered-judge')
        for name, criteria in dimensions.items():
            if name == 'context_groundedness':
                metric = FaithfulnessMetric(model=model, eval_mode='llm', include_reason=False, async_mode=False)
            elif name == 'answer_relevance':
                metric = AnswerRelevancyMetric(model=model, eval_mode='llm', include_reason=False, async_mode=False)
            else:
                metric = GEval(name=name, criteria=criteria, model=model, async_mode=False,
                               evaluation_params=[LLMTestCaseParams.INPUT, LLMTestCaseParams.ACTUAL_OUTPUT, LLMTestCaseParams.EXPECTED_OUTPUT, LLMTestCaseParams.RETRIEVAL_CONTEXT])
            case = LLMTestCase(input=task(name), actual_output=view['candidate_response'], expected_output=view['reference'], retrieval_context=contexts)
            value = metric.measure(case, _show_indicator=False)
            scores[name] = {'raw': value, 'normalized': value, 'algorithm': type(metric).__name__}
    else:
        raise ValueError('Unsupported grader SDK')
    for row in scores.values():
        if not math.isfinite(row['normalized']) or not 0 <= row['normalized'] <= 1:
            raise ValueError('SDK returned an invalid or unobservable score')
    snapshot = {key: request[key] for key in ('protocol_version', 'request_id', 'trial_id', 'session_id')}
    snapshot.update(run_id='sdk-' + request['trial_id'], snapshot_seq=1, status='completed',
                    output={'text': '', 'data': {'native_scores': scores}}, input_request=None, usage=None, error=None)
    emit({'type': 'result', 'snapshot': snapshot})


if __name__ == '__main__':
    main()
