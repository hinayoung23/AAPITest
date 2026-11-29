"""Structured evaluation editors; legacy action payloads remain supported."""
from __future__ import annotations

import csv
from html import escape as esc
import io
import json
from urllib.parse import urlencode

from iatest.evaluation.contracts import GROUPS, digest
from iatest.evaluation.display import render_table, render_value
from iatest.evaluation.storage import read_json
from iatest.web.evaluation_ui import (
    ASSET_TITLES, empty, field, file_field, hidden, href, model_field, panel,
)

DIMENSIONS = {
    'correctness': ('答案正确性', '回答与可信参考一致，事实与结论准确。'),
    'completeness': ('内容完整性', '覆盖完成任务必需的信息和步骤。'),
    'clarity': ('表达清晰度', '表达清晰，组织合理，避免歧义。'),
    'answer_relevance': ('回答相关性', '围绕用户实际任务回答，不偏离目标。'),
    'answer_completeness': ('回答覆盖度', '覆盖问题中的全部要求。'),
    'context_groundedness': ('上下文依据', '结论能在提供的参考或文档中找到依据。'),
    'cross_turn_consistency': ('跨轮一致性', '多轮对话中的事实和承诺保持一致。'),
}


def asset_import(w):
    fields = field('asset_kind', '资产类型', options=[(k, title) for k, title in ASSET_TITLES.items() if k in GROUPS], required=True)
    fields += '<div class="eval-field"><span>填写参考</span><a class="button eval-secondary" data-eval-asset-template href="' + esc('/evaluation-template?' + urlencode({'project': w.project, 'kind': 'target'})) + '" download>下载所选类型模板</a><small>选择左侧资产类型，下载对应的 JSON 示例文件。</small></div>'
    fields += '<div class="eval-note eval-wide" data-eval-when="asset_kind:target"><span>默认下载标准 HTTP 目标模板；也可选择</span><a href="' + esc('/evaluation-template?' + urlencode({'project': w.project, 'kind': 'target', 'variant': 'http_mapping'})) + '" download>HTTP 映射模板</a><a href="' + esc('/evaluation-template?' + urlencode({'project': w.project, 'kind': 'target', 'variant': 'stdio'})) + '" download>本地进程模板</a></div>'
    fields += file_field('content', '版本化资产文件')
    body = panel('导入已有评测资产', '可使用已有配置，或下载模板修改后导入。填写实际标识、版本、连接或启动引用；有关联的资产需准备配套引用，同名内容变更需增加版本。', w.form('import', fields, '校验并导入', primary=True))
    body += '<details class="eval-advanced"><summary>补充示例资产</summary><p class="eval-muted">保留已有同名资产，补充缺少的示例。首次标准研究可能使用已配置的框架模型。</p>' + w.form('init', '', '补充示例资产与研究状态') + '</details>'
    return body


def table_import(w):
    fields = hidden('structured', '1') + field('dataset_id', '数据集标识', required=True, hint='使用字母、数字、点、下划线或短横线，例如 customer-qa。') + field('version', '版本', '1', required=True)
    fields += file_field('content', '评测 CSV 文件', accept='.csv')
    fields += '<aside class="eval-note eval-wide"><strong>先下载模板填写</strong><a href="' + esc('/evaluation-template?' + urlencode({'project': w.project, 'kind': 'table'})) + '" download>下载单轮 CSV 模板</a><a href="' + esc('/evaluation-template?' + urlencode({'project': w.project, 'kind': 'table', 'variant': 'multi_turn'})) + '" download>下载多轮 CSV 模板</a><span>保留标准列名；多轮任务使用相同案例编号和会话编号，轮次从 1 连续递增。预期答案采用精确匹配，语义评分需另行配置。</span></aside>'
    fields += '<details class="eval-advanced eval-wide"><summary>列名映射与默认配置（可选）</summary><div class="eval-fields">'
    for key, title in [('case_id', '案例编号所在列'), ('input_text', '任务内容所在列'), ('expected_text', '预期答案所在列'), ('title', '案例名称所在列')]:
        fields += field('column_' + key, title, hint='留空使用标准列名 ' + key + '。')
    fields += field('ignore_columns', '忽略的列', hint='多个列名以逗号分隔。')
    fields += w.select('profile', 'default_profile_ref', '默认评价方案') + w.select('fixture', 'default_fixture_ref', '默认可信环境')
    fields += '</div></details>'
    body = panel('导入评测表格', '先预览行数与校验问题，确认后才保存为可复用数据集。', w.form('table-preview', fields, '预览并检查表格', primary=True))
    if preview_id := w.get('preview'):
        try:
            preview = read_json(w.store.run_directory(preview_id, operation=True) / 'preview.json', 67108864)
        except (FileNotFoundError, ValueError):
            return body + empty('未找到导入预览', '请重新选择表格并预览。')
        errors = preview.get('errors', [])
        content = render_table(['可导入案例', '校验问题', '生成的配套资产'], [[preview.get('valid_cases', 0), len(errors), len(preview.get('generated_assets', []))]])
        if errors:
            content += render_table(['行号', '问题'], [[row.get('row'), row.get('error')] for row in errors])
        else:
            content += render_table(['案例', '名称', '评价方案'], [[c['id'], c.get('title', ''), c.get('profile_ref')] for c in preview.get('candidate', {}).get('cases', [])])
            content += w.form('table-commit', hidden('operation_id', preview_id), '确认保存数据集', primary=True)
        body += panel('导入预览', '只展示案例身份和校验摘要；私有预期与配套判定规则保留在项目中。', content)
    return body


def rubric_fields(*, optional=False):
    body = '<details class="eval-advanced eval-wide"><summary>' + ('自定义评分维度（可选）' if optional else '评价维度与参考') + '</summary><div class="eval-fields">'
    if optional:
        body += '<label class="eval-checkbox eval-wide"><input type="checkbox" name="rubric_enabled" value="true"><span>为本次评分另选维度；不勾选时沿用已有规则。</span></label>'
    else:
        body += hidden('rubric_enabled', 'true')
    for key, (title, description) in DIMENSIONS.items():
        body += '<div class="eval-field"><label class="eval-checkbox"><input type="checkbox" name="rubric_dimensions" value="' + key + '"' + (' checked' if key == 'correctness' else '') + '><span>' + title + '</span></label><input name="rubric_' + key + '" aria-label="' + title + '评分说明" value="' + esc(description) + '"></div>'
    body += field('rubric_backend', '评分方式', 'builtin', options=[('builtin', '框架语义评分'), ('ragas', 'RAGAS'), ('deepeval', 'DeepEval')], hint='RAGAS 与 DeepEval 需要安装对应可选组件。')
    body += field('rubric_reference', '可信参考（可选）', kind='textarea', wide=True, hint='没有可信参考或文档时，相关维度会保留缺测。')
    body += file_field('rubric_document', '参考文档（可选）', accept='.txt,.md', required=False)
    body += file_field('rubric', '导入已有评分规则（可选，优先于上述设置）', required=False)
    return body + '</div></details>'


def history_forms(w):
    mode = w.get('history_action', 'trace')
    tabs = '<nav class="eval-asset-switch">' + ''.join('<a' + (' class="active"' if mode == key else '') + ' href="' + esc(href(w.project, view='runs', mode='history', history_action=key)) + '">' + title + '</a>' for key, title in [('trace', '导入轨迹'), ('diagnose', '诊断轨迹'), ('receipt', '验证可信收据')]) + '</nav>'
    if mode == 'diagnose':
        traces = w.store.ledger.list('traces', 100)
        fields = field('trace_id', '历史轨迹', options=[('', '请选择轨迹')] + [(r['id'], r['id']) for r in traces], required=True)
        fields += w.select('profile', 'profile_ref', '评价方案', required=True) + w.select('oracle', 'oracle_ref', '独立判定规则（可选）')
        body = panel('诊断已有轨迹', '没有可信业务证据的历史记录，只能用于诊断，不能推断任务通过。', w.form('diagnose', fields, '诊断历史轨迹', primary=True))
        if identity := w.get('diagnosis'):
            result = w.store.ledger.get('diagnoses', identity, {})
            from iatest.evaluation.report_views import public_report
            body += panel('诊断结果', '缺测信息与可判定结果分别保留。', render_value(public_report(result)))
    elif mode == 'receipt':
        fields = file_field('content', '可信执行收据文件') + field('purpose', '使用目的', 'diagnostic', options=[('diagnostic', '诊断'), ('release_gate', '发布门禁')])
        fields += w.select('profile', 'profile_ref', '评价方案（可选）')
        body = panel('验证历史执行收据', '校验收据签名与证据，再按所选评价方案评估。普通日志不能替代可信收据。', w.form('history', fields, '验证并评估收据', primary=True))
    else:
        fields = file_field('content', '历史轨迹文件') + file_field('mapping', '字段映射文件（可选）', required=False)
        body = panel('导入历史轨迹', '选择已有轨迹文件；标准格式无需额外映射。导入后在诊断轨迹中检查。', w.form('trace-import', fields, '导入轨迹', primary=True))
    return tabs + body


def review_form(w, run_id):
    operations = [row for row in w.store.ledger.list('operations', 1000) if row.get('operation_kind') == 'judge' and row.get('payload', {}).get('run_id') == run_id]
    body = '<details class="eval-advanced" id="evaluation-review"' + (' open' if w.get('review_op') else '') + '><summary>人工复核</summary>'
    if not operations:
        return body + empty('暂无可复核的评分', '先执行一次语义评分；复核将绑定该次评分的任务、原文与规则。') + '</details>'
    selected = next((op for op in operations if op['id'] == w.get('review_op')), None)
    body += '<p class="eval-muted">复核视图可能包含私有参考。选择任务后，明确打开受限视图再评分；原始报告保留。</p>'
    body += '<nav class="eval-asset-switch">' + ''.join('<a href="' + esc(href(w.project, view='runs', run=run_id, review_op=op['id'])) + '#evaluation-review">' + esc(op['payload']['trial_id']) + '</a>' for op in operations) + '</nav>'
    if selected is None:
        return body + '</details>'
    if w.get('restricted') != '1':
        body += '<a class="button eval-secondary" href="' + esc(href(w.project, view='runs', run=run_id, review_op=selected['id'], restricted='1')) + '#evaluation-review">打开受限评分视图并复核</a>'
        return body + '</details>'
    try:
        frozen = read_json(w.store.run_directory(selected['id'], operation=True) / 'judge-view.json', 4194304)
    except FileNotFoundError:
        return body + empty('该次评分没有可复核视图', '请先完成该任务的语义评分。') + '</details>'
    view = frozen['view']
    source_path, source_text = review_source(view)
    if not source_text:
        return body + empty('没有可引用的文本', '当前评分缺少原文证据，补充真实证据后再进行复核。') + '</details>'
    body += '<h3>' + ('待评回答' if source_path == '/candidate_response' else '可引用的任务或参考') + '</h3><blockquote class="eval-quote">' + esc(source_text) + '</blockquote>'
    fields = hidden('structured', '1') + hidden('run_id', run_id) + hidden('trial_id', selected['payload']['trial_id']) + hidden('judge_operation_id', selected['id'])
    fields += field('actor', '复核人', required=True) + field('reason', '复核原因', required=True)
    for index, (dimension, description) in enumerate(frozen['rubric']['dimensions'].items()):
        title = DIMENSIONS.get(dimension, (dimension, ''))[0]
        fields += '<fieldset class="eval-fieldset eval-wide"><legend>' + esc(title) + '</legend><p>' + esc(description) + '</p><div class="eval-fields">'
        fields += field('review_score_' + str(index), '评分（0–4）', 4, options=[(str(i), str(i)) for i in range(5)], required=True)
        fields += field('review_quote_' + str(index), '原文引文', kind='textarea', required=True, hint='复制上方文本中的一段原文。系统会绑定原文位置和视图版本。')
        if dimension == 'context_groundedness':
            options = [('/reference', '可信参考')] if view.get('reference') else []
            options += [('/documents/' + str(i) + '/text', d['id']) for i, d in enumerate(view.get('documents', []))]
            fields += field('review_context_path_' + str(index), '支持该结论的参考', options=options, required=True)
            fields += field('review_context_quote_' + str(index), '参考中的原文引文', kind='textarea', required=True)
            fields += '<details class="eval-wide"><summary>查看可引用参考</summary>' + render_value({'可信参考': view.get('reference', ''), '文档': view.get('documents', [])}) + '</details>'
        fields += '</div></fieldset>'
    fields += field('uncertainty', '不确定程度', 'low', options=[('low', '低'), ('medium', '中'), ('high', '高')])
    fields += '<label class="eval-checkbox"><input type="checkbox" name="review_required" value="true"><span>仍需进一步复核</span></label>'
    body += w.form('review', fields, '保存人工复核修订', hint='追加新评分版本，原始评分保留。')
    return body + '</details>'


def review_source(view):
    for key in ('candidate_response', 'user_task', 'reference'):
        if view.get(key):
            return '/' + key, view[key]
    for index, document in enumerate(view.get('documents', [])):
        if document.get('text'):
            return '/documents/' + str(index) + '/text', document['text']
    return '', ''


def prepare_form(store, action, source):
    """Build the existing validated payload from human controls, never trust display metadata."""
    form = {key: list(values) for key, values in source.items()}
    def read(name):
        return str(form.get(name, [''])[0])
    def put(name, value):
        form[name] = [json.dumps(value, ensure_ascii=False, allow_nan=False)]
    if action in {'calibrate', 'judge'} and read('rubric_enabled') == 'true' and not read('rubric').strip():
        selected = form.get('rubric_dimensions', [])
        if not selected or len(selected) != len(set(selected)) or not set(selected) <= set(DIMENSIONS):
            raise ValueError('请选择已登记的评分维度。')
        dimensions = {key: read('rubric_' + key).strip() for key in selected}
        if not all(dimensions.values()):
            raise ValueError('请补充所选维度的评分说明。')
        rubric = {'dimensions': dimensions, 'reference': read('rubric_reference')}
        if read('rubric_document'):
            rubric['documents'] = [{'id': 'console-reference', 'text': read('rubric_document')}]
        if read('rubric_backend') not in {'builtin', 'ragas', 'deepeval'}:
            raise ValueError('请选择有效的评分方式。')
        rubric['evaluator'] = {'backend': read('rubric_backend')}
        put('rubric', rubric)
    if action == 'table-preview' and read('structured') == '1':
        columns = {}
        for key in ('case_id', 'input_text', 'expected_text', 'title'):
            if name := read('column_' + key).strip():
                if name in columns:
                    raise ValueError('同一源列不能映射到多个字段。')
                columns[name] = key
        put('mapping', {'columns': columns, 'ignore_columns': [v.strip() for v in read('ignore_columns').split(',') if v.strip()]})
        put('defaults', {key: read('default_' + key) for key in ('profile_ref', 'fixture_ref') if read('default_' + key)})
    if action == 'configure-workload' and 'phase_index' in form:
        indices = form['phase_index']
        if not indices or len(indices) > 100 or len(indices) != len(set(indices)) or any(not str(i).isdigit() for i in indices):
            raise ValueError('请保留 1 到 100 个有效的负载阶段。')
        output = io.StringIO()
        writer = csv.writer(output)
        for index in indices:
            writer.writerow([read('phase_' + index + '_' + key) for key in ('id', 'seconds', 'load', 'measurement')])
        form['phases'] = [output.getvalue()]
    if action == 'review' and read('structured') == '1':
        operation = store.ledger.get('operations', read('judge_operation_id'), {})
        if operation.get('operation_kind') != 'judge' or operation.get('payload', {}).get('run_id') != read('run_id') or operation.get('payload', {}).get('trial_id') != read('trial_id'):
            raise ValueError('评分记录与所选运行或任务不一致。')
        frozen = read_json(store.run_directory(read('judge_operation_id'), operation=True) / 'judge-view.json', 4194304)
        view, quotes, scores = frozen['view'], [], {}
        def quote(dimension, path, text):
            from iatest.evaluation.contracts import pointer, MISSING
            value = pointer(view, path)
            if value is MISSING or not isinstance(value, str) or not text or text not in value:
                raise ValueError('引文必须是本次评分视图中的原文。')
            start = value.index(text)
            quotes.append({'dimension': dimension, 'view_id': frozen['view_id'], 'view_sha256': digest(view), 'source_path': path, 'start': start, 'end': start + len(text), 'quote': text})
        for index, dimension in enumerate(frozen['rubric']['dimensions']):
            scores[dimension] = int(read('review_score_' + str(index)))
            quote(dimension, review_source(view)[0], read('review_quote_' + str(index)))
            if dimension == 'context_groundedness':
                quote(dimension, read('review_context_path_' + str(index)), read('review_context_quote_' + str(index)))
        put('assessment', {'scores': scores, 'evidence_refs': quotes, 'uncertainty': read('uncertainty'), 'review_required': read('review_required') == 'true', 'reason': read('reason')})
    return form
