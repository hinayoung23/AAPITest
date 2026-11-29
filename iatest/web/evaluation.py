"""External Agent evaluation workspace. Connection enrollment remains local."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

from iatest.evaluation.contracts import GROUPS, loads
from iatest.evaluation.storage import EvaluationStore, read_json


def render_evaluation(root, project, parsed):
    from iatest.web.evaluation_views import render_workspace
    return render_workspace(root, project, parsed)


def handle_evaluation_action(root, project, path, form, handler):
    from iatest.web.server import field, start_task, url_for
    from iatest.evaluation.cli import initialize
    from iatest.evaluation.workload import session_action
    store = EvaluationStore(root, project)
    action = path.removeprefix("/actions/eval-")
    try:
        from iatest.web.evaluation_editors import prepare_form
        form = prepare_form(store, action, form)
        if action == "init":
            initialize(store)
            start_task(root, project, "eval-bootstrap", "评测标准首次研究", kind="eval-bootstrap", payload={}, resumable=False)
        elif action == "import":
            store.import_asset(field(form, "asset_kind"), loads(field(form, "content")))
        elif action == "activate":
            from iatest.evaluation.candidates import activate
            activate(root, project, field(form, "operation_id"))
        elif action == 'domain':
            from iatest.evaluation.domains import initialize_domain
            initialize(store)
            initialize_domain(store, field(form, 'domain'), field(form, 'target_ref'))
        elif action == 'table-preview':
            from iatest.evaluation.importing import preview
            value = preview(root, project, field(form, 'content').encode(), field(form, 'content_filename') or 'cases.csv', field(form, 'dataset_id'), field(form, 'version'), defaults=loads(field(form, 'defaults') or '{}'), mapping=loads(field(form, 'mapping') or '{}'))
            handler.redirect(url_for('/evaluation', project, {'view': 'assets', 'mode': 'table-import', 'preview': value['id']})); return
        elif action == 'table-commit':
            from iatest.evaluation.importing import commit
            commit(root, project, field(form, 'operation_id'))
        elif action == 'trace-import':
            from iatest.evaluation.reporting import import_trace
            imported = import_trace(root, project, field(form, 'content').encode(), mapping=loads(field(form, 'mapping')) if field(form, 'mapping').strip() else None)
            handler.redirect(url_for('/evaluation', project, {'view': 'runs', 'mode': 'history', 'history_action': 'diagnose', 'message': '已导入：' + imported['id']})); return
        elif action == 'diagnose':
            from iatest.evaluation.reporting import diagnose
            value = diagnose(root, project, field(form, 'trace_id'), field(form, 'oracle_ref') or None, field(form, 'profile_ref'))
            handler.redirect(url_for('/evaluation', project, {'view': 'runs', 'mode': 'history', 'history_action': 'diagnose', 'diagnosis': value['id'], 'message': '历史轨迹诊断已完成。'})); return
        elif action == 'history':
            from iatest.evaluation.history import evaluate_receipt
            value = evaluate_receipt(root, project, loads(field(form, 'content')), purpose=field(form, 'purpose'), profile_ref=field(form, 'profile_ref') or None)
            handler.redirect(url_for('/evaluation', project, {'view': 'runs', 'run': value['run_id']})); return
        elif action == 'review':
            from iatest.evaluation.semantic import review_trial
            review_trial(root, project, field(form, 'run_id'), field(form, 'trial_id'), field(form, 'judge_operation_id'), loads(field(form, 'assessment')), actor=field(form, 'actor'), reason=field(form, 'reason'))
        elif action == 'calibrate':
            start_task(root, project, 'eval-calibrate', '校准语义裁判', kind='eval-calibrate', payload={'dataset_ref': field(form, 'dataset_ref'), 'rubric': loads(field(form, 'rubric')), 'model_role': field(form, 'model_role'),
                'minimum_agreement':float(field(form,'minimum_agreement') or '.9'),'severe_miss_max':int(field(form,'severe_miss_max') or '0'),
                'coverage_policy':{'require_severe_negative_coverage':field(form,'allow_unmeasured_severe_misses')!='true'}}, resumable=False)
        elif action == 'workload-reconcile':
            from iatest.evaluation.recovery import reconcile_workload
            reconcile_workload(root, project, field(form, 'session_id'), actor='console', reason='Explicit resource reconciliation from console')
        elif action == 'distributed-control':
            from iatest.evaluation.distributed import reconcile
            session_id = field(form, 'session_id')
            if field(form, 'action') == 'cancel':
                store.ledger.put('distributed_commands', session_id, {'action': 'cancel'})
            else:
                reconcile(root, project, session_id)
        elif action == "control":
            session_id, command = field(form, "session_id"), field(form, "action")
            session_action(root, project, session_id, command)
            if command == "resume":
                from iatest.evaluation.session_worker import request_resume
                request_resume(store, session_id)
        elif action == 'workload':
            from iatest.evaluation.session_worker import submit_workload
            reference = field(form, 'reference')
            if store.resolve(reference)[1].get('distribution'):
                from iatest.evaluation.distributed import submit
                submitted = submit(root, project, reference)
            else:
                submitted = submit_workload(root, project, reference)
            message = '长时会话已入队：' + submitted['session_id']
            handler.redirect(url_for('/evaluation', project, {'message': message})); return
        elif action == 'configure-run':
            import uuid
            from iatest.evaluation.service import preflight
            suite = store.resolve(field(form, 'reference'))[1]
            suite.update(id='web-' + uuid.uuid4().hex[:20], version='1', trials=int(field(form, 'trials')), concurrency=int(field(form, 'concurrency')), target_refs=[field(form, 'target_ref')], purpose=field(form, 'purpose'))
            suite['trial_budget']['timeout_ms'] = int(field(form, 'timeout_ms'))
            from iatest.web.evaluation_settings import configure_suite_budget
            configure_suite_budget(suite,lambda name:field(form,name))
            if field(form, 'case_ids'): suite['case_ids'] = [i.strip() for i in field(form, 'case_ids').split(',') if i.strip()]
            reference = 'assets/agent/suites/' + suite['id'] + '.json'
            preflight(store.freeze(reference, root_asset=('suite', suite)))
            store.import_asset('suite', suite)
            start_task(root, project, 'eval-run', '执行评测', kind='eval-run', payload={'reference': reference}, resumable=False)
        elif action == 'configure-refresh':
            from iatest.web.evaluation_settings import configure_refresh
            configure_refresh(store,lambda name:field(form,name))
        elif action == 'configure-workload':
            from iatest.web.evaluation_settings import configure_workload
            configured = configure_workload(store,lambda name:field(form,name))
            handler.redirect(url_for('/evaluation',project,{'view':'setup','mode':'workload','asset':configured['id'],'message':'负载配置已保存：'+configured['id']+'；尚未启动。'}));return
        elif action == 'worker':
            start_task(root, project, 'eval-worker', '周期更新与长时会话调度', kind='eval-worker', payload={'reference': field(form, 'reference')}, resumable=True)
        elif action == 'compare':
            from iatest.evaluation.reporting import compare
            compare(root, project, field(form, 'baseline'), field(form, 'candidate'), baseline_target=field(form, 'baseline_target') or None, candidate_target=field(form, 'candidate_target') or None, revision=field(form, 'revision') or 'original')
        elif action in {"run", "research", "generate", "tick", "analyze", 'check', 'prepare', 'judge'}:
            payload = {k: field(form, k) for k in ('reference', 'run_id', 'target_ref', 'template_ref', 'business_type', 'fixture_ref', 'model_role')}
            if action == 'judge' and field(form, 'rubric').strip(): payload['rubric'] = loads(field(form, 'rubric'))
            start_task(root, project, "eval-" + action, "Agent 评测 · " + action, kind="eval-" + action, payload=payload, resumable=False)
        else:
            raise ValueError("Unknown evaluation action")
        message = "操作已提交；后台进度可在任务列表查看。"
    except (ValueError, RuntimeError, PermissionError) as exc:
        message = str(exc)
    view = field(form, 'view')
    if view not in {'overview', 'setup', 'assets', 'runs', 'updates'}:
        view = 'overview'
    redirect = {'view': view, 'message': message}
    # Keep the editor and selected object available when validation fails.
    for name in ('mode', 'asset', 'kind', 'run', 'review_op', 'restricted', 'job', 'history_action', 'record_type'):
        if field(form, '_return_' + name):
            redirect[name] = field(form, '_return_' + name)
    handler.redirect(url_for("/evaluation", project, redirect))


def execute_evaluation_task(root, project, kind, payload, progress):
    from iatest.execution.control import ACTIVE_RUNTIME
    from iatest.evaluation.cli import first_research
    store = EvaluationStore(root, project)
    ref = payload.get("reference")
    progress("准备 Agent 评测任务", stage="execute")
    runtime = ACTIVE_RUNTIME.get()
    control = runtime.control if runtime else None
    if kind == "eval-bootstrap":
        first_research(store)
        result = store.ledger.get("bootstrap", "standards", store.ledger.get("bootstrap_status", "standards"))
    elif kind == "eval-run":
        from iatest.evaluation.service import run_suite
        first_research(store)
        value = run_suite(root, project, ref, control)
        store.engine.save_result(value)
        result = {"run_id": value.run_id, "verdict": value.verdict}
    elif kind == "eval-workload":
        from iatest.evaluation.workload import run_workload
        result = run_workload(root, project, ref, session_id=payload.get("session_id"), control=control)
    elif kind == "eval-research":
        from iatest.evaluation.sources import refresh_template
        result = refresh_template(root, project, ref, discover=True, model_role=payload.get('model_role') or None)
    elif kind == "eval-generate":
        from iatest.evaluation.generation import generate_dataset
        result = generate_dataset(root, project, ref)
    elif kind == "eval-tick":
        from iatest.evaluation.refresh import tick
        result = tick(root, project, ref)
    elif kind == "eval-analyze":
        from iatest.evaluation.ai import advisory
        result = advisory(root, project, "report_analyst", {"run_id": payload["run_id"]}, model_role=payload.get('model_role') or None)
    elif kind == 'eval-check':
        from iatest.evaluation.design import inspect_target
        result = inspect_target(root, project, ref)
    elif kind == 'eval-prepare':
        from iatest.evaluation.design import prepare_target
        result = prepare_target(root, project, payload['target_ref'], payload['template_ref'], business_type=payload['business_type'], fixture_ref=payload['fixture_ref'] or None)
    elif kind == 'eval-judge':
        from iatest.evaluation.semantic import judge_run
        result = judge_run(root, project, payload['run_id'], model_role=payload.get('model_role') or None, rubric_override=payload.get('rubric'))
    elif kind == 'eval-calibrate':
        from iatest.evaluation.semantic import calibrate_dataset
        result = calibrate_dataset(root, project, payload['dataset_ref'], payload['rubric'], model_role=payload['model_role'],
            minimum_agreement=payload.get('minimum_agreement',.9),severe_miss_max=payload.get('severe_miss_max',0),coverage_policy=payload.get('coverage_policy'))
    elif kind == 'eval-worker':
        import threading
        from iatest.evaluation.refresh import worker
        stop = threading.Event()
        def observe_cancel():
            while not stop.wait(1):
                if control and control.reason(): stop.set()
        watcher = threading.Thread(target=observe_cancel, daemon=True); watcher.start()
        try: worker(root, project, ref, stop=stop)
        finally: stop.set(); watcher.join(timeout=1)
        result = {'status': 'stopped'}
    else:
        raise ValueError("Unknown evaluation task")
    from iatest.evaluation.display import state_label
    if not isinstance(result, dict):
        return '评测操作已完成。'
    details = [str(result[key]) for key in ('run_id', 'id') if result.get(key)]
    details += [state_label(result[key]) for key in ('verdict', 'gate_verdict', 'status', 'lifecycle') if result.get(key)]
    return '评测操作已完成' + ('：' + ' · '.join(details) if details else '。')
