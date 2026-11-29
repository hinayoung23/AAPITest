"""Task-focused pages for the external Agent evaluation console."""
from __future__ import annotations

from html import escape as esc
from urllib.parse import parse_qs

from iatest.evaluation.contracts import GROUPS
from iatest.evaluation.display import badge, percent, render_table, render_value, stat_cards, state_label
from iatest.evaluation.storage import EvaluationStore, read_json
from iatest.web.evaluation_ui import (
    ASSET_TITLES, asset_summary, empty, field, file_field, form, help_box, hidden,
    href, link, model_field, panel, records,
)

VIEWS = (
    ('overview', '评测总览', '查看准备情况和近期结果，按步骤开始一次评测。'),
    ('setup', '开始评测', '选择评测对象与任务，再设置重复次数、并发和预算。'),
    ('assets', '评测资产', '集中管理可复用的目标、数据集、套件和评价标准。'),
    ('runs', '运行与报告', '先看质量与完成情况，再按需查看目标、案例和证据。'),
    ('updates', '来源与更新', '检查来源时效，管理更新周期并审阅候选版本。'),
)


class Workspace:
    def __init__(self, root, project, parsed):
        self.root, self.project = root, project
        self.query = parse_qs(parsed.query)
        self.store = EvaluationStore(root, project)
        self.cache = {}
        self.view = self.get('view') or ('runs' if self.get('run') else 'assets' if self.get('preview') else 'overview')
        if self.view not in {key for key, _, _ in VIEWS}:
            self.view = 'overview'

    def get(self, key, default=''):
        return self.query.get(key, [default])[0]

    def assets(self, kind):
        if kind not in self.cache:
            self.cache[kind] = self.store.list(kind)
        return self.cache[kind]

    def select(self, kind, name, title, *, value='', required=False, hint=''):
        options = [('', '请选择' + title)]
        options += [('assets/agent/' + GROUPS[kind] + '/' + asset['id'] + '.json', (asset.get('title') or asset['id']) + ' · ' + asset['version']) for asset in self.assets(kind)]
        return field(name, title, value, options=options, required=required, hint=hint)

    def form(self, action, fields, title, *, primary=False, view='', hint=''):
        for name in ('mode', 'asset', 'kind', 'run', 'review_op', 'restricted', 'job', 'history_action', 'record_type'):
            if self.get(name) and (not view or view == self.view):
                fields += hidden('_return_' + name, self.get(name))
        return form(self.project, action, fields, title, primary=primary, view=view or self.view, hint=hint)

    def subnav(self, entries, active):
        return '<nav class="eval-subnav" aria-label="当前功能">' + ''.join(
            '<a' + (' class="active" aria-current="page"' if active == key else '') + ' href="' + esc(href(self.project, view=self.view, mode=key)) + '">' + esc(title) + '</a>'
            for key, title in entries
        ) + '</nav>'

    def recent_runs(self):
        if '_runs' not in self.cache:
            runs = {row['run_id']: row for row in self.store.ledger.list('runs', 50)}
            for row in self.store.engine.runs(kind='agent'):
                runs.setdefault(row['run_id'], row)
            self.cache['_runs'] = list(runs.values())[:50]
        return self.cache['_runs']


def run_list(w, rows):
    if not rows:
        return empty('还没有评测记录', '完成目标、数据集和套件准备后，即可启动首次评测。', link(w.project, '准备一次评测', view='setup'))
    body = '<div class="eval-table-wrap"><table><thead><tr><th>运行 / 执行计划</th><th>执行状态</th><th>质量判定</th><th>任务进度</th><th></th></tr></thead><tbody>'
    for row in rows:
        identity = row['run_id']
        progress = str(row.get('trials_completed', '—')) + ' / ' + str(row.get('trials_planned', '—'))
        body += '<tr data-agent-run-id="' + esc(identity) + '"><td><strong>' + esc(row.get('plan_id') or identity) + '</strong><small>' + esc(identity) + '</small>'
        if row.get('error'):
            body += '<small class="eval-error">' + esc(row['error']) + '</small>'
        body += '</td><td>' + badge(row.get('lifecycle', 'unknown')) + '</td><td>' + badge(row.get('verdict', 'inconclusive')) + '</td><td>' + esc(progress) + '</td><td><a class="eval-text-link" href="' + esc(href(w.project, view='runs', run=identity)) + '">查看结果 →</a></td></tr>'
    return body + '</tbody></table></div>'


def overview(w):
    with w.store.engine.connection() as db:
        counts = {kind.removeprefix('agent_'): count for kind, count in db.execute("select kind,count(*) from artifacts where kind like 'agent_%' group by kind")}
    runs = w.recent_runs()
    body = stat_cards([
        ('待评测目标', counts.get('target', 0), '已保存的目标配置'),
        ('评测数据集', counts.get('dataset', 0), '可重复使用的任务集合'),
        ('评测套件', counts.get('suite', 0), '任务、目标与门槛的组合'),
        ('近期运行', len(runs), '最近保存的最多 50 次运行'),
    ])
    steps = [
        ('01', '准备目标与数据', '确认待评测 Agent 的连接，选择可复用任务和有依据的指标。', '管理评测资产', {'view': 'assets'}),
        ('02', '配置并启动评测', '先用少量案例检查链路，再调整重复次数、并发和累计预算。', '开始配置', {'view': 'setup'}),
        ('03', '查看结果与证据', '区分任务完成与质量通过，按案例排查失败和缺测。', '查看运行报告', {'view': 'runs'}),
    ]
    body += '<div class="eval-start-steps">' + ''.join('<article><span class="eval-step-number">' + number + '</span><h3>' + title + '</h3><p>' + hint + '</p><a href="' + esc(href(w.project, **query)) + '">' + caption + ' →</a></article>' for number, title, hint, caption, query in steps) + '</div>'
    if not counts:
        body += panel('首次使用', '可以导入已有资产，也可以先建立示例结构，再替换为自己的目标。', w.form('init', '', '建立示例资产', view='assets', hint='这一步会提交首次标准研究任务；模型尚未配置时会保留待配置状态。'))
    body += panel('近期评测', '这里只展示近期运行。完整结果和证据在“运行与报告”中查看。', run_list(w, runs[:5]))
    from iatest.evaluation.sources import source_status
    sources = source_status(w.store)
    overdue = sum(bool(row.get('check_overdue') or row.get('monitoring_gap')) for row in sources)
    if sources:
        body += '<aside class="eval-note"><strong>评价标准时效</strong><span>' + ('有 ' + str(overdue) + ' 个来源需要检查。' if overdue else '已有来源的检查状态正常。') + ' 更新策略决定检查周期。</span><a href="' + esc(href(w.project, view='updates')) + '">查看来源状态 →</a></aside>'
    return body


def setup(w):
    from iatest.web.evaluation_settings import suite_budget_fields, workload_form
    mode = w.get('mode', 'run')
    if mode not in {'run', 'prepare', 'workload'}:
        mode = 'run'
    body = w.subnav([('run', '任务评测'), ('prepare', '能力检查与指标研究'), ('workload', '并发与长时评测')], mode)
    if mode == 'prepare':
        fields = w.select('target', 'target_ref', '待评测目标', required=True)
        fields += w.select('metric_template', 'template_ref', '基础指标模板', required=True)
        fields += field('business_type', '业务范围', 'answer', hint='例如问答、文档检索或工具执行，帮助研究适用指标。')
        fields += w.select('fixture', 'fixture_ref', '可信环境', hint='没有可信业务环境时可以留空。')
        content = panel('检查目标并准备评价标准', '读取目标能力，研究适用指标；候选标准经过审阅后再采用。', w.form('prepare', fields, '检查并研究方案', primary=True, view='updates'))
        guide = help_box('这一步会做什么', ['先在评测资产中保存目标与基础模板。', '框架模型会结合业务范围研究有来源依据的评价标准。', '研究结果在来源与更新中审阅，不会自动开始评测。'])
    elif mode == 'workload':
        workloads = w.assets('workload')
        chosen = next((a for a in workloads if a['id'] == w.get('asset')), workloads[0] if workloads else None)
        chooser = '<div class="eval-asset-switch">' + ''.join('<a' + (' class="active"' if chosen and a['id'] == chosen['id'] else '') + ' href="' + esc(href(w.project, view='setup', mode='workload', asset=a['id'])) + '">' + esc(a.get('title') or a['id']) + '</a>' for a in workloads) + '</div>'
        content = panel('选择负载方案', '配置保存与启动是两个独立操作；先核对时长、并发及累计预算。', chooser or empty('还没有负载方案', '导入长时负载方案后即可在这里编辑。', link(w.project, '管理负载资产', view='assets', kind='workload')))
        if chosen:
            ref = 'assets/agent/workloads/' + chosen['id'] + '.json'
            content += panel('编辑负载方案', '阶段、时长与预算会保存为新版本，校验通过后再单独启动。', workload_form(chosen, ref, lambda action, fields, title: w.form(action, fields, title, view='setup')))
            content += panel('启动已保存方案', '启动前请再次核对上方选中方案。未保存的表单修改不会参与本次运行。', asset_summary('workload', chosen) + w.form('workload', hidden('reference', ref), '启动该负载方案', primary=True, view='runs'))
        guide = help_box('长时评测建议', ['先完成短时任务评测，确认目标连接和独立判定可用。', '阶段中分别设置预热与正式测量；时长与累计预算共同限制会话。', '运行后在报告页查看窗口指标、暂停与取消操作。'])
    else:
        suite = w.get('suite')
        target = w.get('target')
        fields = w.select('suite', 'reference', '基础评测套件', value=suite, required=True, hint='套件决定使用哪些案例、判定规则和质量门槛。')
        fields += w.select('target', 'target_ref', '待评测目标', value=target, required=True, hint='选择要参与本次评测的外部 Agent。')
        fields += field('purpose', '评测目的', 'diagnostic', options=[('diagnostic', '诊断：定位问题'), ('release_gate', '发布门禁：按固定门槛判定')])
        fields += field('case_ids', '指定案例（可选）', hint='多个编号用逗号分隔；留空沿用套件。')
        fields += '<div class="eval-fields eval-three eval-wide">'
        fields += field('trials', '每案例重复数', 1, kind='number', minimum=1, maximum=100, hint='重复执行以观察稳定性。')
        fields += field('concurrency', '完整任务并发', 1, kind='number', minimum=1, maximum=32, hint='同时执行的完整任务数。')
        fields += field('timeout_ms', '单任务时限（毫秒）', 60000, kind='number', minimum=1, maximum=3480000, hint='60000 毫秒等于 1 分钟。') + '</div>'
        fields += suite_budget_fields()
        content = panel('配置一次任务评测', '建议先以并发 1、每案例 1 次运行，确认结果与业务证据，再扩大规模。', w.form('configure-run', fields, '预检并开始评测', primary=True, view='runs', hint='预检通过后保存本次配置并提交后台运行。'), section_id='evaluation-setup')
        guide = help_box('开始前确认', ['目标连接已经登记，版本和能力与实际 Agent 一致。', '数据集含可验证的预期；任务完成不等于质量通过。', '先使用诊断模式排查链路，再使用发布门禁。'])
    return '<div class="eval-layout"><div>' + body + content + '</div>' + guide + '</div>'


def assets(w):
    from iatest.web.evaluation_editors import asset_import, table_import
    mode = w.get('mode')
    if w.get('preview'):
        mode = 'table-import'
    if mode in {'import', 'table-import', 'domain'}:
        body = '<a class="eval-back" href="' + esc(href(w.project, view='assets')) + '">← 返回资产库</a>'
        if mode == 'import':
            return body + asset_import(w)
        if mode == 'table-import':
            return body + table_import(w)
        fields = field('domain', '业务领域', 'facts', options=[('facts', '事实问答'), ('documents', '文档检索'), ('conversation', '多轮对话'), ('security', '安全与边界')]) + w.select('target', 'target_ref', '待评测目标', required=True)
        return body + panel('创建领域模板', '为选定业务领域建立可复用的评价方案与可信参考。', w.form('domain', fields, '创建领域模板', primary=True))
    kind = w.get('kind', 'target')
    if kind not in ASSET_TITLES:
        kind = 'target'
    inventory = [a for a in w.store.engine.plans() if a['kind'] == 'agent'] if kind == 'plan' else w.assets(kind)
    chosen = next((a for a in inventory if a['id'] == w.get('asset')), None)
    primary_kinds = {'target', 'dataset', 'suite', 'metric_template', 'profile', 'workload', 'generation_recipe', 'refresh_policy'}
    def type_links(keys):
        return ''.join('<a' + (' class="active" aria-current="page"' if key == kind else '') + ' href="' + esc(href(w.project, view='assets', kind=key)) + '">' + esc(title) + '</a>' for key, title in ASSET_TITLES.items() if key in keys)
    filters = '<nav class="eval-asset-types" aria-label="资产类型">' + type_links(primary_kinds) + '</nav>'
    filters += '<details class="eval-advanced"' + (' open' if kind not in primary_kinds else '') + '><summary>参考资料与高级资产</summary><nav class="eval-asset-types">' + type_links(set(ASSET_TITLES) - primary_kinds) + '</nav></details>'
    toolbar = '<div class="eval-toolbar"><p>选择资产类型，再查看或复用具体版本。</p><div>' + link(w.project, '导入资产文件', view='assets', mode='import') + link(w.project, '导入评测表格', view='assets', mode='table-import') + link(w.project, '创建领域模板', view='assets', mode='domain') + '</div></div>'
    if chosen:
        body = '<a class="eval-back" href="' + esc(href(w.project, view='assets', kind=kind)) + '">← 返回' + ASSET_TITLES[kind] + '</a>'
        body += asset_summary(kind, chosen)
        reference = 'assets/agent/' + GROUPS[kind] + '/' + chosen['id'] + '.json' if kind in GROUPS else ''
        if kind == 'dataset':
            body += '<h3>案例任务</h3>' + render_table(['案例', '名称', '案例组', '评价方案'], [[c['id'], c.get('title', ''), c.get('family_id'), c.get('profile_ref')] for c in chosen.get('cases', [])])
        if kind == 'target':
            body += w.form('check', hidden('reference', reference), '检查连接与能力', hint='只检查连接与声明能力，不启动整套评测。')
        elif kind in {'suite', 'workload'}:
            body += link(w.project, '配置并运行', view='setup', **({'suite': reference} if kind == 'suite' else {'mode': 'workload', 'asset': chosen['id']}))
            if kind == 'suite':
                body += w.form('run', hidden('reference', reference), '按已保存套件运行', view='runs', hint='保留套件内的全部目标、案例、重复数和预算，不使用尚未保存的表单修改。')
        elif kind == 'metric_template':
            body += w.form('research', hidden('reference', reference) + model_field(), '研究指标更新', view='updates', hint='提交联网研究，产生可审阅候选。')
        elif kind == 'generation_recipe':
            body += w.form('generate', hidden('reference', reference), '生成并独立复核数据集', hint='使用框架模型生成候选数据，复核通过后保存。')
        elif kind == 'refresh_policy':
            body += link(w.project, '管理更新周期', view='updates', mode='policies', asset=chosen['id'])
        return toolbar + filters + panel(chosen.get('title') or chosen['id'], ASSET_TITLES[kind] + ' · 版本 ' + str(chosen.get('version', '—')), body, section_id='evaluation-assets')
    try:
        page_number = max(1, min(10, int(w.get('page', '1'))))
    except ValueError:
        page_number = 1
    rows = inventory[(page_number - 1) * 20:page_number * 20]
    listing = '<div class="eval-table-wrap"><table><thead><tr><th>名称 / 标识</th><th>版本</th><th>内容摘要</th><th></th></tr></thead><tbody>'
    for asset in rows:
        summary = str(len(asset.get('cases', []))) + ' 个案例' if kind == 'dataset' else str(len(asset.get('jobs', []))) + ' 个更新任务' if kind == 'refresh_policy' else asset.get('description') or asset.get('adapter') or ASSET_TITLES[kind]
        listing += '<tr><td><strong>' + esc(asset.get('title') or asset['id']) + '</strong></td><td>' + esc(str(asset.get('version', '—'))) + '</td><td>' + esc(summary[:160]) + '</td><td><a href="' + esc(href(w.project, view='assets', kind=kind, asset=asset['id'])) + '">查看详情 →</a></td></tr>'
    listing += '</tbody></table></div>'
    if not inventory:
        listing = empty('还没有' + ASSET_TITLES[kind], '导入已有资产文件，或使用领域模板和数据生成策略准备评测材料。')
    if len(inventory) > 20:
        listing += '<nav class="eval-pagination" aria-label="资产分页">' + ''.join('<a href="' + esc(href(w.project, view='assets', kind=kind, page=p)) + '">' + str(p) + '</a>' for p in range(1, (len(inventory) + 19) // 20 + 1)) + '</nav>'
    return toolbar + filters + panel(ASSET_TITLES[kind], '共 ' + str(len(inventory)) + ' 项。版本化资产可复用；导入和查看不会执行目标。', listing, section_id='evaluation-assets')


def runs(w):
    from iatest.web.evaluation_editors import history_forms, review_form, rubric_fields
    from iatest.evaluation.report_views import report_sections, workload_sections, public_report
    mode = w.get('mode', 'tasks')
    body = w.subnav([('tasks', '任务评测'), ('workloads', '长时会话'), ('compare', '版本比较'), ('history', '历史任务')], mode)
    if mode == 'compare':
        options = [('', '请选择一次运行')] + [(r['run_id'], r['run_id'] + ' · ' + state_label(r.get('verdict', 'inconclusive'))) for r in w.recent_runs()]
        fields = field('baseline', '基线运行', options=options, required=True) + field('candidate', '候选运行', options=options, required=True)
        fields += field('baseline_target', '基线目标编号（可选）') + field('candidate_target', '候选目标编号（可选）')
        fields += field('revision', '比较的评分版本', 'original', options=[('original', '执行时评分'), ('latest', '最新评分修订')])
        from iatest.evaluation.report_views import comparison_sections
        return body + panel('配对比较', '只有可比的案例、版本和任务条件才会纳入比较；缺测会保留。', w.form('compare', fields, '比较两个版本', primary=True)) + ''.join(comparison_sections(r) for r in w.store.ledger.list('comparisons', 20))
    if mode == 'history':
        return body + history_forms(w)
    if mode == 'workloads':
        sessions = w.store.ledger.list('workloads', 50)
        distributed = w.store.ledger.list('distributed_jobs', 50)
        selected = next((s for s in sessions if s['id'] == w.get('session')), None)
        if selected:
            from iatest.evaluation.workload import workload_report
            from iatest.evaluation.workload_reports import select_workload_report, TERMINAL
            report = workload_report(w.store, selected['id'])
            content = workload_sections(report)
            if report['lifecycle'] in TERMINAL:
                latest = select_workload_report(w.store, selected['id'], revision='latest')
                if latest.get('report_revision', 1) > 1:
                    content += '<details><summary>资源对账后的修订</summary>' + workload_sections(latest) + '</details>'
                content += w.form('workload-reconcile', hidden('session_id', selected['id']), '核对资源并追加修订')
            else:
                for action, title in [('pause', '暂停接纳新任务'), ('resume', '恢复会话'), ('cancel', '取消会话')]:
                    content += w.form('control', hidden('session_id', selected['id']) + hidden('action', action), title)
            content += '<details class="eval-advanced"><summary>会话预算与窗口详情</summary>' + render_value(public_report({k: report[k] for k in ('session_budget', 'budget', 'capture', 'accounting', 'limitations') if k in report})) + '</details>'
            return body + content
        listing = '<div class="eval-records">' + ''.join('<article><h3>' + esc(s['id']) + '</h3>' + badge(s['lifecycle']) + link(w.project, '查看会话报告', view='runs', mode='workloads', session=s['id']) + '</article>' for s in sessions) + '</div>'
        for session in distributed:
            listing += panel('分布式会话 ' + session['id'], state_label(session['status']), render_value(public_report(w.store.ledger.get('distributed_workloads', session['id'], {'status': session['status']}))) + w.form('distributed-control', hidden('session_id', session['id']) + hidden('action', 'cancel'), '停止分布式会话') + w.form('distributed-control', hidden('session_id', session['id']) + hidden('action', 'reconcile'), '核对远端资源'))
        return body + (listing if sessions or distributed else empty('还没有长时会话', '在开始评测中配置负载方案，再单独启动。', link(w.project, '配置长时评测', view='setup', mode='workload')))
    selected = w.get('run')
    if not selected:
        return body + panel('评测运行', '点击一条运行后查看其质量判定、失败原因和证据。', run_list(w, w.recent_runs()), section_id='evaluation-runs')
    try:
        directory = w.store.run_directory(selected)
        saved = (directory / 'report.json').is_file()
        progress = w.store.ledger.get('runs', selected, {})
        wrapper = next((r for r in w.recent_runs() if r['run_id'] == selected), {})
        if not wrapper:
            try:
                candidate = w.store.engine.get_result(selected)
                if candidate.get('kind') == 'agent':
                    wrapper = candidate
            except ValueError:
                pass
        if saved:
            from iatest.evaluation.reporting import select_report
            revision = w.get('revision', 'original')
            report = select_report(w.store, selected, revision=revision)
        elif not progress:
            return body + panel('执行记录', '此运行尚未生成任务级报告。先处理执行或环境错误，再重新评测。', run_list(w, [wrapper]) if wrapper else empty('没有找到该运行'))
        else:
            report = {'run_id': selected, 'lifecycle': progress.get('lifecycle', 'running'), 'progress': progress, 'trials': []}
    except (ValueError, FileNotFoundError):
        return body + empty('未找到评测报告', '请返回运行列表选择当前项目中的记录。')
    revision_links = '<div class="eval-toolbar"><a href="' + esc(href(w.project, view='runs')) + '">← 返回运行列表</a><div>' + link(w.project, '执行时评分', view='runs', run=selected, revision='original') + link(w.project, '最新评分修订', view='runs', run=selected, revision='latest') + '</div></div>'
    def evidence_url(trial, name, restricted, download):
        from iatest.web.server import url_for
        return url_for('/evaluation-evidence', w.project, {'run': selected, 'trial': trial, 'name': name, 'restricted': '1' if restricted else '0', 'download': '1' if download else '0', 'view': 'raw' if download else 'html'})
    try:
        trial_page = max(1, int(w.get('page', '1')))
    except ValueError:
        trial_page = 1
    content = report_sections(report, evidence_url=evidence_url, trial_page=trial_page, page_url=lambda p: href(w.project, view='runs', run=selected, revision=w.get('revision', 'original'), page=p))
    if saved:
        content += '<details class="eval-advanced"><summary>AI 辅助分析与独立评分</summary>'
        content += w.form('analyze', hidden('run_id', selected) + model_field(), '解读已有证据', hint='辅助解读不修改原始质量判定。')
        content += w.form('judge', hidden('run_id', selected) + model_field() + rubric_fields(optional=True), '提交独立语义评分', hint='沿用冻结 Rubric，或明确选择新的评分维度；使用独立评分预算。') + '</details>'
        content += review_form(w, selected)
    return body + revision_links + content


def updates(w):
    from iatest.evaluation.sources import source_status
    from iatest.evaluation.report_views import calibration_sections, public_report
    from iatest.web.evaluation_settings import refresh_form
    from iatest.web.evaluation_editors import rubric_fields
    mode = w.get('mode', 'monitor')
    body = w.subnav([('monitor', '来源监测'), ('policies', '更新策略'), ('candidates', '候选版本'), ('calibration', '评分校准'), ('operations', '操作记录')], mode)
    if mode == 'policies':
        policies = w.assets('refresh_policy')
        chosen = next((p for p in policies if p['id'] == w.get('asset')), policies[0] if policies else None)
        if not chosen:
            return body + empty('还没有更新策略', '导入更新策略后可自定义周期、预算和候选采用方式。', link(w.project, '管理策略资产', view='assets', kind='refresh_policy'))
        reference = 'assets/agent/refresh-policies/' + chosen['id'] + '.json'
        body += '<nav class="eval-asset-switch">' + ''.join('<a href="' + esc(href(w.project, view='updates', mode='policies', asset=p['id'])) + '">' + esc(p['id']) + '</a>' for p in policies) + '</nav>'
        jobs = chosen['jobs']
        job = next((j for j in jobs if j['id'] == w.get('job')), jobs[0] if jobs else None)
        body += '<nav class="eval-asset-switch">' + ''.join('<a' + (' class="active"' if job and j['id'] == job['id'] else '') + ' href="' + esc(href(w.project, view='updates', mode='policies', asset=chosen['id'], job=j['id'])) + '">' + esc(j['id']) + '</a>' for j in jobs) + '</nav>'
        if job:
            body += panel('设置更新周期', '每次编辑保存为新版本。事件触发可设置周期兜底；候选采用和发布版本保护分别控制。', refresh_form({**chosen, 'jobs': [job]}, reference, w.form))
        body += panel('运行策略', '常驻调度期间才会按周期检查；手动检查只处理当前到期任务。', w.form('tick', hidden('reference', reference), '检查到期更新') + w.form('worker', hidden('reference', reference), '启动周期调度'))
        return body
    if mode == 'candidates':
        candidates = w.store.ledger.list('candidates', 50)
        for candidate in candidates:
            content = badge(candidate.get('state')) + render_value(public_report({k: candidate[k] for k in ('resource_ref', 'version', 'reason', 'errors', 'warnings', 'diff', 'created_at') if k in candidate}))
            if candidate.get('state') == 'validated':
                content += w.form('activate', hidden('operation_id', candidate['id']), '采用已验证候选')
            body += panel(candidate['id'], '审阅版本差异后再采用；验证状态不等于已经发布。', content)
        return body if candidates else body + empty('暂无更新候选', '研究、数据生成或周期更新产生候选后，会在这里展示。')
    if mode == 'calibration':
        fields = w.select('dataset', 'dataset_ref', '人工标注校准集', required=True) + model_field() + rubric_fields()
        fields += field('minimum_agreement', '最低一致率', .9, kind='number', minimum=0, maximum=1) + field('severe_miss_max', '严重漏判上限', 0, kind='number', minimum=0)
        fields += '<label class="eval-checkbox eval-wide"><input type="checkbox" name="allow_unmeasured_severe_misses" value="true"><span>允许未覆盖严重负例；报告仍会明确标为未测。</span></label>'
        return body + panel('校准语义裁判', '使用人工标注样本检查评分一致性；校准通过后才可用于门禁。', w.form('calibrate', fields, '提交校准任务', primary=True)) + ''.join(calibration_sections(r) for r in w.store.ledger.list('calibrations', 20))
    if mode == 'operations':
        namespaces = {'preparations': '方案准备', 'refresh_jobs': '更新任务', 'workers': '调度进程', 'template_health': '模板健康', 'judge_jobs': '语义评分', 'ai_usage': '模型用量'}
        selected = w.get('record_type', 'preparations')
        if selected not in namespaces:
            selected = 'preparations'
        body += '<nav class="eval-asset-switch">' + ''.join('<a href="' + esc(href(w.project, view='updates', mode='operations', record_type=k)) + '">' + v + '</a>' for k, v in namespaces.items()) + '</nav>'
        return body + panel(namespaces[selected], '按记录查看状态与关键结果。', records([public_report(row) for row in w.store.ledger.list(selected, 50)], [('status', '状态'), ('state', '状态'), ('resource_ref', '更新对象'), ('run_id', '运行'), ('result', '结果摘要'), ('error', '错误原因'), ('model_calls', '模型调用'), ('tokens', 'Token 用量'), ('updated_at', '更新时间')]))
    sources = source_status(w.store)
    overdue = sum(bool(s.get('check_overdue')) for s in sources)
    gaps = sum(bool(s.get('monitoring_gap')) for s in sources)
    body += stat_cards([('已登记来源', len(sources), '具有监测记录的来源'), ('检查逾期', overdue, '超过策略允许的检查间隔'), ('监测缺口', gaps, '存在未覆盖或中断的区间')])
    table = render_table(['来源', '状态', '最近检查', '检查逾期', '监测缺口'], [[s.get('source_id') or s.get('id') or s.get('url'), s.get('health'), s.get('last_checked_at'), s.get('check_overdue'), s.get('monitoring_gap')] for s in sources]) if sources else empty('尚无来源检查记录', '先研究指标模板，或在更新策略中启动来源监测。')
    body += panel('来源时效', '周期检查决定发现变化的延迟；“正常”表示当前检查范围内可用，不代表上游永不变化。', table)
    permits = w.store.ledger.permits()
    if permits:
        body += panel('待核对的远端任务', '远端资源尚未确认时保留记录，避免重复执行或误释放。', render_value(public_report(permits)))
    return body


def render_workspace(root, project, parsed):
    from iatest.web.server import page
    from iatest.web.workspace import label
    w = Workspace(root, project, parsed)
    from iatest.core.config import load_config
    maximum = int(load_config(root).get('web', {}).get('max_request_bytes', 20000000))
    body = '<div class="testing-workspace evaluation-workspace" data-module="agent-evaluation" data-eval-view="' + w.view + '" data-request-limit="' + str(maximum) + '">'
    body += '<nav class="eval-tabs" aria-label="Agent 评测功能">' + ''.join('<a' + (' class="active" aria-current="page"' if key == w.view else '') + ' href="' + esc(href(project, view=key)) + '">' + title + '</a>' for key, title, _ in VIEWS) + '</nav>'
    title, guidance = next((title, hint) for key, title, hint in VIEWS if key == w.view)
    body += '<header class="eval-view-heading"><h2>' + title + '</h2><p>' + guidance + '</p></header>'
    if message := w.get('message'):
        body += '<div class="eval-feedback" role="status">' + esc(message) + '</div>'
    body += {'overview': overview, 'setup': setup, 'assets': assets, 'runs': runs, 'updates': updates}[w.view](w)
    return page(root, project, label('evaluation'), body + '</div>', area='evaluation')
