"""Small server-rendered controls shared by the evaluation views."""
from html import escape
from urllib.parse import urlencode

from iatest.evaluation.display import render_value, state_label

ASSET_TITLES = {
    'target': '待评测目标', 'dataset': '评测数据集', 'oracle': '判定规则', 'suite': '评测套件',
    'profile': '评价方案', 'fixture': '可信环境', 'user_driver': '对话驱动', 'tool_catalog': '工具目录',
    'mapping': '历史字段映射', 'experiment': '对照实验', 'metric_template': '指标模板',
    'source_registry': '来源登记', 'source_family': '来源订阅', 'generation_recipe': '数据生成策略',
    'refresh_policy': '更新策略', 'workload': '长时负载方案', 'plan': '执行计划',
}


def href(project, **query):
    return '/evaluation?' + urlencode({'project': project, **query})


def link(project, title, *, primary=False, **query):
    return '<a class="button ' + ('eval-primary' if primary else 'eval-secondary') + '" href="' + escape(href(project, **query)) + '">' + escape(title) + '</a>'


def hidden(name, value):
    return '<input type="hidden" name="' + escape(name) + '" value="' + escape(str(value)) + '">'


def field(name, title, value='', *, kind='text', options=None, hint='', required=False, minimum=None, maximum=None, wide=False):
    attrs = (' required' if required else '')
    attrs += f' min="{minimum}"' if minimum is not None else ''
    attrs += f' max="{maximum}"' if maximum is not None else ''
    if kind == 'number':
        attrs += ' step="any"'
    common = ' name="' + escape(name) + '"' + attrs
    if options is not None:
        control = '<select' + common + '>' + ''.join('<option value="' + escape(str(key)) + '"' + (' selected' if str(key) == str(value) else '') + '>' + escape(str(label)) + '</option>' for key, label in options) + '</select>'
    elif kind == 'textarea':
        control = '<textarea' + common + ' rows="3">' + escape(str(value)) + '</textarea>'
    else:
        control = '<input type="' + escape(kind) + '"' + common + ' value="' + escape(str(value)) + '">'
    return '<label class="eval-field' + (' eval-wide' if wide else '') + '"><span>' + escape(title) + (' <span class="eval-required">*</span>' if required else '') + '</span>' + control + ('<small>' + escape(hint) + '</small>' if hint else '') + '</label>'


def file_field(name, title, *, accept='.json', required=True):
    return '<label class="eval-field eval-wide"><span>' + escape(title) + '</span><input type="file" data-eval-file="' + escape(name) + '" accept="' + escape(accept) + '"' + (' required' if required else '') + '><output class="eval-muted" aria-live="polite">选择本地文件，内容会在提交时校验。</output>' + hidden(name, '') + '</label>'


def form(project, action, fields, title, *, primary=False, view='', hint=''):
    return '<form method="post" class="eval-form" action="/actions/eval-' + escape(action) + '?' + escape(urlencode({'project': project})) + '">' + hidden('project', project) + hidden('view', view) + '<div class="eval-fields">' + fields + '</div><footer class="eval-form-footer"><button class="' + ('eval-primary' if primary else 'eval-secondary') + '">' + escape(title) + '</button>' + ('<small>' + escape(hint) + '</small>' if hint else '') + '</footer></form>'


def panel(title, hint, body, *, section_id=''):
    return '<section class="eval-panel"' + (' id="' + escape(section_id) + '"' if section_id else '') + '><header class="eval-panel-head"><h2>' + escape(title) + '</h2>' + ('<p>' + escape(hint) + '</p>' if hint else '') + '</header>' + body + '</section>'


def empty(title, hint='', action=''):
    return '<div class="eval-empty"><strong>' + escape(title) + '</strong><p>' + escape(hint) + '</p>' + action + '</div>'


def help_box(title, steps):
    return '<aside class="eval-help"><h3>' + escape(title) + '</h3><ol>' + ''.join('<li>' + escape(step) + '</li>' for step in steps) + '</ol></aside>'


def records(rows, fields):
    if not rows:
        return empty('暂无记录', '操作产生的记录会保存在当前项目中。')
    return '<div class="eval-records">' + ''.join('<article><h3>' + escape(str(row.get('title') or row.get('id') or row.get('run_id') or row.get('name') or '记录')) + '</h3>' + render_value({title: row[key] for key, title in fields if key in row}) + '</article>' for row in rows) + '</div>'


def model_field():
    return field('model_role', '框架模型', options=[('', '沿用已配置角色'), ('master', '主控模型'), ('case_generator', '测试准备模型'), ('analyzer', '复盘分析模型')], hint='主控负责标准与负载设计，测试准备负责评测数据，复盘分析负责复核、评分与总结；待评测 Agent 保持独立。')


def asset_summary(kind, asset):
    common = {'标识': asset.get('id'), '版本': asset.get('version')}
    fields = {
        'target': ('adapter', 'transport', 'remote_identity', 'endpoint', 'connection_ref', 'runner_ref', 'capabilities'),
        'dataset': ('description', 'tags'), 'suite': ('dataset_ref', 'target_refs', 'purpose', 'trials', 'concurrency', 'trial_budget', 'run_budget', 'gates'),
        'metric_template': ('title', 'description', 'metrics', 'source_refs', 'thresholds'),
        'profile': ('description', 'dimensions', 'selected_metrics'),
        'workload': ('mode', 'dataset_ref', 'target_refs', 'phases', 'max_inflight_remote', 'session_budget'),
        'oracle': ('case_id', 'graders'), 'refresh_policy': ('jobs',),
    }.get(kind, ('title', 'description', 'status'))
    from iatest.evaluation.report_views import public_report
    common.update(public_report({key: asset[key] for key in fields if key in asset}))
    return render_value(common)
