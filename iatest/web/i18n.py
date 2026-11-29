from __future__ import annotations

import re
from contextvars import ContextVar
from html import escape
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from urllib.parse import parse_qs


DEFAULT_LOCALE = "en"
SUPPORTED_LOCALES = {
    "en": {"html_lang": "en", "label": "English"},
    "zh": {"html_lang": "zh-CN", "label": "中文"},
    "ja": {"html_lang": "ja", "label": "日本語"},
    "fr": {"html_lang": "fr", "label": "Français"},
    "ru": {"html_lang": "ru", "label": "Русский"},
}

_CURRENT_LOCALE: ContextVar[str] = ContextVar("iatest_web_locale", default="zh")


# Runtime labels are kept separate from the template catalog because they are
# produced from stored enum values and composed statistics rather than fixed
# HTML text nodes.
_RUNTIME_TRANSLATIONS: dict[str, dict[str, str]] = {
    "凭据来源": {"en": "Credential source", "ja": "認証情報の参照元", "fr": "Source des identifiants", "ru": "Источник учётных данных"},
    "环境变量引用": {"en": "Environment variable reference", "ja": "環境変数の参照", "fr": "Référence à une variable d’environnement", "ru": "Ссылка на переменную окружения"},
    "输入新凭据": {"en": "Enter a new credential", "ja": "新しい認証情報を入力", "fr": "Saisir de nouveaux identifiants", "ru": "Ввести новые учётные данные"},
    "已登记的凭据": {"en": "Enrolled credential", "ja": "登録済みの認証情報", "fr": "Identifiants enregistrés", "ru": "Зарегистрированные учётные данные"},
    "允许局域网设备访问 Mock 路由（请求历史和重置接口仍单独保护）": {"en": "Allow LAN devices to access Mock routes (history and reset remain protected)", "ja": "LAN デバイスの Mock ルートへのアクセスを許可（履歴とリセットは別途保護）", "fr": "Autoriser les appareils LAN à accéder aux routes Mock (historique et réinitialisation protégés)", "ru": "Разрешить устройствам LAN доступ к Mock (история и сброс защищены отдельно)"},
    "模型支持图像输入（启用局部视觉定位）": {"en": "Model supports image input (enable regional visual location)", "ja": "画像入力対応モデル（領域の視覚検索を有効化）", "fr": "Entrée image du modèle (recherche visuelle locale)", "ru": "Модель принимает изображения (локальный визуальный поиск)"},
    "统一管理 API、Web UI、性能、安全与移动端测试": {"en": "Manage API, Web UI, performance, security and mobile tests", "ja": "API・Web UI・性能・セキュリティ・モバイルテストを管理", "fr": "Gérer les tests API, Web UI, performance, sécurité et mobiles", "ru": "Управление тестами API, Web UI, производительности, безопасности и мобильных приложений"},
    "性能、安全与跨类型编排": {"en": "Performance, security and cross-type workflows", "ja": "性能・セキュリティ・複数種ワークフロー", "fr": "Performance, sécurité et workflows multi-types", "ru": "Производительность, безопасность и общие сценарии"},
    "多类型测试": {"en": "Multi-type testing", "ja": "複数種のテスト", "fr": "Tests multi-types", "ru": "Разные типы тестов"},
    "移动端测试": {"en": "Mobile testing", "ja": "モバイルテスト", "fr": "Tests mobiles", "ru": "Мобильные тесты"},
    "管理 API 与移动端测试、设备、计划和执行证据": {"en": "Manage API and mobile tests, devices, plans and execution evidence", "ja": "API・モバイルテスト、デバイス、計画と実行証拠を管理", "fr": "Gérer les tests API et mobiles, appareils, plans et preuves", "ru": "Управление API и мобильными тестами, устройствами, планами и результатами"},
    "设备、目标查询、原生执行与证据": {"en": "Devices, targeted queries, native execution and evidence", "ja": "デバイス、対象検索、ネイティブ実行と証拠", "fr": "Appareils, recherches ciblées, exécution native et preuves", "ru": "Устройства, целевой поиск, нативное выполнение и результаты"},
    "执行隔离": {"en": "Execution isolation", "ja": "実行の分離", "fr": "Isolation d’exécution", "ru": "Изоляция выполнения"},
    "使用项目配置": {"en": "Use project settings", "ja": "プロジェクト設定を使用", "fr": "Utiliser les paramètres du projet", "ru": "Использовать настройки проекта"},
    "独立进程": {"en": "Separate process", "ja": "独立プロセス", "fr": "Processus séparé", "ru": "Отдельный процесс"},
    "容器": {"en": "Container", "ja": "コンテナ", "fr": "Conteneur", "ru": "Контейнер"},
    "取消任务": {"en": "Cancel task", "ja": "タスクをキャンセル", "fr": "Annuler la tâche", "ru": "Отменить задачу"},
    "已请求取消任务": {"en": "Cancellation requested", "ja": "キャンセルを要求しました", "fr": "Annulation demandée", "ru": "Запрошена отмена"},
    "任务已结束或不存在，无需取消": {"en": "The task has ended or does not exist; no cancellation is needed", "ja": "タスクは終了済み、または存在しないため、キャンセルは不要です", "fr": "La tâche est terminée ou n’existe pas ; aucune annulation n’est nécessaire", "ru": "Задача завершена или не существует; отмена не требуется"},
    "任务已取消": {"en": "Task cancelled", "ja": "タスクをキャンセルしました", "fr": "Tâche annulée", "ru": "Задача отменена"},
    "接口 Mock 配置已保存": {"en": "API Mock settings saved", "ja": "API Mock 設定を保存しました", "fr": "Paramètres API Mock enregistrés", "ru": "Настройки API Mock сохранены"},
    "接口 Mock 已关闭": {"en": "API Mock stopped", "ja": "API Mock を停止しました", "fr": "API Mock arrêté", "ru": "API Mock остановлен"},
    "接口 Mock 当前未开启": {"en": "API Mock is not running", "ja": "API Mock は起動していません", "fr": "API Mock n’est pas actif", "ru": "API Mock не запущен"},
    "监听中": {"en": "Listening", "ja": "待受中", "fr": "À l’écoute", "ru": "Прослушивание"},
    "运行路由": {"en": "Active routes", "ja": "稼働中ルート", "fr": "Routes actives", "ru": "Активные маршруты"},
    "已配置路由": {"en": "Configured routes", "ja": "設定済みルート", "fr": "Routes configurées", "ru": "Настроенные маршруты"},
    "当前监听": {"en": "Listening on", "ja": "現在の待受先", "fr": "Adresse d’écoute", "ru": "Адрес прослушивания"},
    "配置地址": {"en": "Configured address", "ja": "設定アドレス", "fr": "Adresse configurée", "ru": "Настроенный адрес"},
    "接口分析": {"en": "API analysis", "ja": "API 分析", "fr": "Analyse API", "ru": "Анализ API"},
    "覆盖规划": {"en": "Coverage planning", "ja": "カバレッジ計画", "fr": "Planification de couverture", "ru": "Планирование покрытия"},
    "场景设计": {"en": "Scenario design", "ja": "シナリオ設計", "fr": "Conception de scénarios", "ru": "Проектирование сценариев"},
    "用例维护": {"en": "Case maintenance", "ja": "ケース保守", "fr": "Maintenance des cas", "ru": "Сопровождение сценариев"},
    "报告分析": {"en": "Report analysis", "ja": "レポート分析", "fr": "Analyse des rapports", "ru": "Анализ отчётов"},
    "质量审计": {"en": "Quality review", "ja": "品質監査", "fr": "Audit qualité", "ru": "Аудит качества"},
    "经验治理": {"en": "Knowledge governance", "ja": "ナレッジ管理", "fr": "Gouvernance des connaissances", "ru": "Управление знаниями"},
    "运行中": {"en": "Running", "ja": "実行中", "fr": "En cours", "ru": "Выполняется"},
    "进行中": {"en": "In progress", "ja": "進行中", "fr": "En cours", "ru": "В процессе"},
    "已完成": {"en": "Completed", "ja": "完了", "fr": "Terminé", "ru": "Завершено"},
    "失败": {"en": "Failed", "ja": "失敗", "fr": "Échec", "ru": "Ошибка"},
    "审计通过": {"en": "Review passed", "ja": "監査合格", "fr": "Audit réussi", "ru": "Аудит пройден"},
    "最高分安全候选": {"en": "Highest-scoring safe candidate", "ja": "最高得点の安全な候補", "fr": "Candidat sûr le mieux noté", "ru": "Лучший безопасный кандидат"},
    "最高分安全经验待确认": {"en": "Highest-scoring safe knowledge pending confirmation", "ja": "最高得点の安全なナレッジ（確認待ち）", "fr": "Connaissance sûre la mieux notée en attente", "ru": "Лучшее безопасное знание ожидает подтверждения"},
    "确定性产物兜底": {"en": "Deterministic artifact fallback", "ja": "決定論的成果物へのフォールバック", "fr": "Repli sur l’artéfact déterministe", "ru": "Резервный детерминированный артефакт"},
    "事实报告兜底": {"en": "Factual report fallback", "ja": "事実レポートへのフォールバック", "fr": "Repli sur le rapport factuel", "ru": "Резервный фактический отчёт"},
    "未写入经验": {"en": "Knowledge not stored", "ja": "ナレッジ未保存", "fr": "Connaissance non enregistrée", "ru": "Знание не сохранено"},
    "无安全产物": {"en": "No safe artifact", "ja": "安全な成果物なし", "fr": "Aucun artéfact sûr", "ru": "Нет безопасного артефакта"},
    "查看详情": {"en": "View details", "ja": "詳細を見る", "fr": "Voir les détails", "ru": "Подробнее"},
    "确认": {"en": "Confirm", "ja": "確認", "fr": "Confirmer", "ru": "Подтвердить"},
    "确认已解决": {"en": "Confirm resolved", "ja": "解決済みとして確認", "fr": "Confirmer la résolution", "ru": "Подтвердить решение"},
    "忽略": {"en": "Ignore", "ja": "無視", "fr": "Ignorer", "ru": "Игнорировать"},
    "停用全部": {"en": "Disable all", "ja": "すべて無効化", "fr": "Tout désactiver", "ru": "Отключить все"},
    "保留 A": {"en": "Keep A", "ja": "A を保持", "fr": "Conserver A", "ru": "Оставить A"},
    "保留 B": {"en": "Keep B", "ja": "B を保持", "fr": "Conserver B", "ru": "Оставить B"},
    "都保留": {"en": "Keep both", "ja": "両方保持", "fr": "Conserver les deux", "ru": "Оставить оба"},
    "都忽略": {"en": "Ignore both", "ja": "両方無視", "fr": "Ignorer les deux", "ru": "Игнорировать оба"},
    "合并到 A": {"en": "Merge into A", "ja": "A に統合", "fr": "Fusionner dans A", "ru": "Объединить с A"},
    "合并到 B": {"en": "Merge into B", "ja": "B に統合", "fr": "Fusionner dans B", "ru": "Объединить с B"},
    "保留两条": {"en": "Keep both entries", "ja": "両方の項目を保持", "fr": "Conserver les deux entrées", "ru": "Оставить обе записи"},
    "断言经验": {"en": "Assertion pattern", "ja": "アサーション知識", "fr": "Pratique d’assertion", "ru": "Шаблон проверки"},
    "数据依赖": {"en": "Data dependency", "ja": "データ依存", "fr": "Dépendance de données", "ru": "Зависимость данных"},
    "趋势发现": {"en": "Trend insight", "ja": "トレンド知見", "fr": "Observation de tendance", "ru": "Наблюдение тренда"},
    "候选已解决": {"en": "Resolution candidate", "ja": "解決候補", "fr": "Candidat résolu", "ru": "Кандидат на решение"},
    "重新出现": {"en": "Reopened", "ja": "再発", "fr": "Réapparu", "ru": "Возникло снова"},
    "已合并": {"en": "Merged", "ja": "統合済み", "fr": "Fusionné", "ru": "Объединено"},
    "未审核": {"en": "Unreviewed", "ja": "未レビュー", "fr": "Non vérifié", "ru": "Не проверено"},
    "已确认": {"en": "Confirmed", "ja": "確認済み", "fr": "Confirmé", "ru": "Подтверждено"},
    "已拒绝": {"en": "Rejected", "ja": "却下", "fr": "Rejeté", "ru": "Отклонено"},
    "已验证依赖": {"en": "Verified dependency", "ja": "検証済み依存", "fr": "Dépendance vérifiée", "ru": "Проверенная зависимость"},
    "依赖已失效": {"en": "Invalidated dependency", "ja": "無効化された依存", "fr": "Dépendance invalidée", "ru": "Недействительная зависимость"},
    "候选依赖": {"en": "Candidate dependency", "ja": "依存候補", "fr": "Dépendance candidate", "ru": "Кандидат зависимости"},
    "依赖组": {"en": "Dependency group", "ja": "依存グループ", "fr": "Groupe de dépendances", "ru": "Группа зависимостей"},
    "用例生成": {"en": "Case generation", "ja": "ケース生成", "fr": "Génération de cas", "ru": "Генерация сценариев"},
    "正常场景": {"en": "Happy path", "ja": "正常系", "fr": "Scénario nominal", "ru": "Позитивный сценарий"},
    "必填缺失": {"en": "Missing required field", "ja": "必須項目なし", "fr": "Champ obligatoire manquant", "ru": "Отсутствует обязательное поле"},
    "类型错误": {"en": "Type error", "ja": "型エラー", "fr": "Erreur de type", "ru": "Ошибка типа"},
    "路径参数异常": {"en": "Invalid path parameter", "ja": "パスパラメータ異常", "fr": "Paramètre de chemin invalide", "ru": "Недопустимый параметр пути"},
    "候选": {"en": "Candidate", "ja": "候補", "fr": "Candidat", "ru": "Кандидат"},
    "状态码": {"en": "Status code", "ja": "ステータスコード", "fr": "Code d’état", "ru": "Код состояния"},
    "冒烟": {"en": "Smoke", "ja": "スモーク", "fr": "Smoke", "ru": "Smoke"},
    "全量": {"en": "Full", "ja": "全件", "fr": "Complet", "ru": "Полный"},
    "不可直接比较": {"en": "Not directly comparable", "ja": "直接比較不可", "fr": "Non directement comparable", "ru": "Нельзя сравнивать напрямую"},
    "通过率上升": {"en": "Pass rate increased", "ja": "合格率が上昇", "fr": "Taux de réussite en hausse", "ru": "Доля успешных выросла"},
    "通过率下降": {"en": "Pass rate decreased", "ja": "合格率が低下", "fr": "Taux de réussite en baisse", "ru": "Доля успешных снизилась"},
    "通过率稳定": {"en": "Pass rate stable", "ja": "合格率は安定", "fr": "Taux de réussite stable", "ru": "Доля успешных стабильна"},
    "样本可比性": {"en": "Sample comparability", "ja": "サンプル比較可能性", "fr": "Comparabilité des échantillons", "ru": "Сопоставимость выборок"},
    "接口覆盖": {"en": "API coverage", "ja": "API カバレッジ", "fr": "Couverture API", "ru": "Покрытие API"},
    "与上次比较": {"en": "Compared with previous", "ja": "前回との比較", "fr": "Comparaison précédente", "ru": "Сравнение с предыдущим"},
    "两次执行规模接近": {"en": "The two runs are similar in size", "ja": "2 回の実行規模は同程度", "fr": "Les deux exécutions sont de taille similaire", "ru": "Размер двух запусков сопоставим"},
    "具体发现": {"en": "Findings", "ja": "具体的な所見", "fr": "Constats", "ru": "Наблюдения"},
    "建议动作": {"en": "Recommended actions", "ja": "推奨アクション", "fr": "Actions recommandées", "ru": "Рекомендуемые действия"},
}


# Editorial console copy, shared by native multi-page navigation.
_RUNTIME_TRANSLATIONS.update({
    "输入新凭据时不能为空": {'en': 'A new credential cannot be empty', 'ja': '新しい認証情報を空にすることはできません', 'fr': 'Le nouvel identifiant ne peut pas être vide', 'ru': 'Новые данные доступа не могут быть пустыми'},
    "统筹测试目标、策略与质量门禁，管理标准、风险和经验。": {'en': 'Manage test objectives, strategy, quality gates, standards, risks and knowledge.', 'ja': 'テスト目標、戦略、品質基準、標準、リスク、知見を統括します。', 'fr': 'Pilote les objectifs, la stratégie, la qualité, les normes, les risques et les connaissances.', 'ru': 'Управляет целями, стратегией, качеством, стандартами, рисками и знаниями.'},
    "生成测试用例与数据，规划环境、夹具及执行前准备。": {'en': 'Prepare test cases, data, environments, fixtures and execution prerequisites.', 'ja': 'テストケース、データ、環境、フィクスチャ、実行前の準備を担当します。', 'fr': 'Prépare les cas, les données, les environnements et les prérequis d’exécution.', 'ru': 'Готовит тесты, данные, окружения, фикстуры и условия выполнения.'},
    "复盘执行结果、分析原因、总结报告并生成经验候选。": {'en': 'Review results, analyze causes, summarize reports and produce knowledge candidates.', 'ja': '結果を振り返り、原因を分析し、報告と知見候補を作成します。', 'fr': 'Analyse les résultats et les causes, synthétise les rapports et propose des connaissances.', 'ru': 'Анализирует результаты и причины, подводит итоги и формирует кандидаты знаний.'},
    "主控模型统筹管理，测试准备模型负责用例、数据与环境准备，复盘分析模型负责结果总结与经验候选；三个模型共同参与用例质量和经验候选评审。": {'en': 'The primary model coordinates, the preparation model prepares tests, data and environments, and the retrospective model summarizes results and proposes knowledge. All three review test quality and knowledge candidates.', 'ja': '主控モデルが統括し、準備モデルがケース・データ・環境を準備し、振り返りモデルが結果と知見候補をまとめます。3モデルが品質と知見候補を共同レビューします。', 'fr': 'Le modèle principal pilote, celui de préparation prépare les tests, données et environnements, et celui de rétrospective synthétise les résultats. Les trois évaluent les cas et les connaissances proposées.', 'ru': 'Основная модель координирует, модель подготовки готовит тесты, данные и окружения, а модель ретроспективы обобщает результаты. Все три оценивают качество тестов и кандидаты знаний.'},
    "用例和经验候选由三个模型共同评审，主控模型负责治理与采用决策。低置信裁决进入人工确认，原始执行结果保持可追溯。": {'en': 'All three models review tests and knowledge candidates. The primary model governs adoption. Low-confidence decisions require human confirmation; execution facts remain traceable.', 'ja': '3モデルがケースと知見候補をレビューし、主控モデルが採用を管理します。低信頼の判断は人が確認し、実行事実を追跡可能に保ちます。', 'fr': 'Les trois modèles évaluent les cas et les connaissances proposées. Le modèle principal gère leur adoption. Les décisions incertaines sont confirmées par une personne et les faits restent traçables.', 'ru': 'Все три модели проверяют тесты и кандидаты знаний. Основная модель управляет принятием. Решения с низкой уверенностью требуют подтверждения; факты выполнения остаются проверяемыми.'},
    "新配置推荐环境变量：": {'en': 'Recommended environment variable for new configurations:', 'ja': '新しい設定の推奨環境変数：', 'fr': 'Variable recommandée pour une nouvelle configuration :', 'ru': 'Рекомендуемая переменная для новых настроек:'},
    "已有登记引用继续有效，更新旧凭据时沿用原引用。": {'en': 'Existing enrolled references remain valid and are retained when updating legacy credentials.', 'ja': '登録済みの参照は引き続き有効で、既存認証情報の更新時も維持されます。', 'fr': 'Les références enregistrées restent valides et sont conservées lors de la mise à jour des anciens identifiants.', 'ru': 'Зарегистрированные ссылки остаются действительными и сохраняются при обновлении старых данных доступа.'},
    "API 契约": {'en': 'API contracts', 'ja': 'API 契約', 'fr': 'Contrats API', 'ru': 'Контракты API'},
    "API 用例": {'en': 'API cases', 'ja': 'API ケース', 'fr': 'Cas API', 'ru': 'Сценарии API'},
    "测试工作台": {'en': 'Test workspace', 'ja': 'テスト', 'fr': 'Espace de test', 'ru': 'Тестирование'},
    "设备与环境": {'en': 'Devices & environments', 'ja': 'デバイスと環境', 'fr': 'Appareils et environnements', 'ru': 'Устройства и среды'},
    "选择测试场景": {'en': 'Choose a test scenario', 'ja': 'テストシナリオを選択', 'fr': 'Choisir un scénario de test', 'ru': 'Выбрать сценарий теста'},
    "管理测试资产": {'en': 'Manage test assets', 'ja': 'テスト資産を管理', 'fr': 'Gérer les ressources de test', 'ru': 'Управлять ресурсами тестов'},
    "设置": {'en': 'Settings', 'ja': '設定', 'fr': 'Paramètres', 'ru': 'Настройки'},
    "从一次操作到完整业务流程，用原生执行和可追溯证据，把测试连接起来。": {'en': 'Connect individual actions into complete business journeys with native execution and traceable evidence.', 'ja': '個々の操作から業務フロー全体まで、ネイティブ実行と追跡可能な証拠でテストをつなぎます。', 'fr': 'Reliez les actions aux parcours métier complets grâce à une exécution native et des preuves traçables.', 'ru': 'Объединяйте действия в бизнес-процессы с нативным выполнением и проверяемыми доказательствами.'},
    "查看测试资产": {'en': 'View test assets', 'ja': 'テスト資産を表示', 'fr': 'Voir les ressources de test', 'ru': 'Открыть тестовые ресурсы'},
    "测试计划": {'en': 'Test plans', 'ja': 'テスト計画', 'fr': 'Plans de test', 'ru': 'Планы тестов'},
    "设备配置": {'en': 'Device profiles', 'ja': 'デバイス設定', 'fr': 'Profils d’appareils', 'ru': 'Профили устройств'},
    "返回概览": {"en": "Back to overview", "ja": "概要に戻る", "fr": "Retour à la vue d’ensemble", "ru": "К обзору"},
    "概览": {"en": "Overview", "ja": "概要", "fr": "Vue d’ensemble", "ru": "Обзор"},
    "查看测试报告": {"en": "View test reports", "ja": "テストレポートを見る", "fr": "Voir les rapports", "ru": "Открыть отчёты"},
    "断言": {"en": "Assertions", "ja": "アサーション", "fr": "Assertions", "ru": "Проверки"},
    "主导航": {
        "en": "Main navigation",
        "ja": "メインナビゲーション",
        "fr": "Navigation principale",
        "ru": "Основная навигация"
    },
    "工作空间": {
        "en": "Workspace",
        "ja": "ワークスペース",
        "fr": "Espace de travail",
        "ru": "Рабочее пространство"
    },
    "跳到主要内容": {
        "en": "Skip to content",
        "ja": "メインコンテンツへ",
        "fr": "Aller au contenu",
        "ru": "Перейти к содержимому"
    },
    "展开导航": {
        "en": "Toggle navigation",
        "ja": "ナビゲーションを開閉",
        "fr": "Ouvrir la navigation",
        "ru": "Открыть навигацию"
    },
    "从目标到证据，让测试形成闭环。": {
        "en": "From intent to evidence. A complete testing loop.",
        "ja": "目標から証拠へ。テストをひとつの流れに。",
        "fr": "De l’objectif aux preuves. Une boucle de test complète.",
        "ru": "От цели к доказательствам. Полный цикл тестирования."
    },
    "让每一次验证，": {
        "en": "Every test,",
        "ja": "すべての検証を、",
        "fr": "Chaque test,",
        "ru": "Каждая проверка —"
    },
    "清晰可见。": {
        "en": "clearly understood.",
        "ja": "もっと明確に。",
        "fr": "en toute clarté.",
        "ru": "ясность в деталях."
    },
    "从一个接口到整个业务流程，用原生执行和可追溯证据，把测试连接起来。": {
        "en": "From a single API to an entire business journey. Native execution, connected by evidence.",
        "ja": "ひとつの API から業務フロー全体へ。ネイティブ実行と証拠でテストをつなぎます。",
        "fr": "D’une API à tout un parcours métier. Des tests reliés par l’exécution native et les preuves.",
        "ru": "От одного API до бизнес-процесса целиком. Нативное выполнение и прослеживаемые доказательства."
    },
    "开始测试": {
        "en": "Start testing",
        "ja": "テストを始める",
        "fr": "Commencer les tests",
        "ru": "Начать тестирование"
    },
    "查看用例": {
        "en": "View test cases",
        "ja": "ケースを見る",
        "fr": "Voir les cas",
        "ru": "Открыть сценарии"
    },
    "从测试计划到原生执行，再到证据的工作流示意": {
        "en": "Illustration of a workflow from plan to native execution and evidence",
        "ja": "計画からネイティブ実行、証拠までのフロー図",
        "fr": "Illustration du parcours du plan aux preuves par l’exécution native",
        "ru": "Схема процесса: план, нативное выполнение, доказательства"
    },
    "定义目标": {
        "en": "Define the goal",
        "ja": "目標を定義",
        "fr": "Définir l’objectif",
        "ru": "Определить цель"
    },
    "原生执行": {
        "en": "Native execution",
        "ja": "ネイティブ実行",
        "fr": "Exécution native",
        "ru": "Нативное выполнение"
    },
    "核对证据": {
        "en": "Verify evidence",
        "ja": "証拠を確認",
        "fr": "Vérifier les preuves",
        "ru": "Проверить доказательства"
    },
    "动作之后，": {
        "en": "Beyond the action,",
        "ja": "操作の先に、",
        "fr": "Après l’action,",
        "ru": "После действия —"
    },
    "还有验证。": {
        "en": "there is proof.",
        "ja": "確かな検証を。",
        "fr": "la vérification.",
        "ru": "ещё и проверка."
    },
    "工作流示意": {
        "en": "Workflow illustration",
        "ja": "フローのイメージ",
        "fr": "Schéma du workflow",
        "ru": "Иллюстрация процесса"
    },
    "当前项目概况": {
        "en": "Current project overview",
        "ja": "現在のプロジェクト概要",
        "fr": "Vue du projet actuel",
        "ru": "Обзор текущего проекта"
    },
    "项目正在这里生长。": {
        "en": "Your work, taking shape.",
        "ja": "プロジェクトが、ここで育つ。",
        "fr": "Votre projet prend forme.",
        "ru": "Ваш проект обретает форму."
    },
    "一个目标。": {
        "en": "One goal.",
        "ja": "ひとつの目標。",
        "fr": "Un objectif.",
        "ru": "Одна цель."
    },
    "完整的测试路径。": {
        "en": "One complete journey.",
        "ja": "すべてつながるテスト。",
        "fr": "Un parcours complet.",
        "ru": "Полный путь проверки."
    },
    "让规划、执行和结果互相连接。": {
        "en": "Connect planning, execution and results.",
        "ja": "計画、実行、結果をつなげます。",
        "fr": "Reliez planification, exécution et résultats.",
        "ru": "Свяжите планирование, выполнение и результаты."
    },
    "探索多类型测试": {
        "en": "Explore test types",
        "ja": "テストの種類を見る",
        "fr": "Explorer les types de tests",
        "ru": "Изучить виды тестов"
    },
    "先明确，": {
        "en": "First, define",
        "ja": "まずは明確に、",
        "fr": "Définissez d’abord",
        "ru": "Сначала определите,"
    },
    "要验证什么。": {
        "en": "what matters.",
        "ja": "検証することを。",
        "fr": "ce qui compte.",
        "ru": "что нужно проверить."
    },
    "导入接口、组织用例，或描述你的业务目标。AI 辅助规划，执行范围由你决定。": {
        "en": "Import APIs, organize cases or describe your goal. AI helps with planning. You choose the scope.",
        "ja": "API の取込、ケース整理、目標の記述。AI が計画を支援し、実行範囲はあなたが決めます。",
        "fr": "Importez des API, organisez les cas ou décrivez votre objectif. L’IA aide à planifier, vous décidez du périmètre.",
        "ru": "Импортируйте API, организуйте сценарии или опишите цель. ИИ помогает планировать, вы определяете границы."
    },
    "管理接口与用例": {
        "en": "Manage APIs and cases",
        "ja": "API とケースを管理",
        "fr": "Gérer API et cas",
        "ru": "Управлять API и сценариями"
    },
    "贴近真实，": {
        "en": "Closer to real life,",
        "ja": "実際の環境で、",
        "fr": "Au plus près du réel,",
        "ru": "Ближе к реальности,"
    },
    "走完每一步。": {
        "en": "every step of the way.",
        "ja": "一歩ずつ確かに。",
        "fr": "à chaque étape.",
        "ru": "на каждом шаге."
    },
    "在浏览器、桌面和手机上执行原生操作，把独立测试串成可重复的业务流程。": {
        "en": "Run native actions in browsers, desktops and phones. Connect individual tests into repeatable business journeys.",
        "ja": "ブラウザ、デスクトップ、スマートフォンでネイティブ操作を実行。独立したテストを再現可能な業務フローに。",
        "fr": "Exécutez des actions natives sur navigateur, ordinateur et mobile. Reliez les tests en parcours reproductibles.",
        "ru": "Выполняйте нативные действия в браузере, на компьютере и телефоне. Соединяйте тесты в повторяемые бизнес-процессы."
    },
    "连接移动设备": {
        "en": "Connect mobile devices",
        "ja": "モバイル端末を接続",
        "fr": "Connecter des appareils",
        "ru": "Подключить устройства"
    },
    "留下证据，": {
        "en": "Keep the evidence.",
        "ja": "証拠を残し、",
        "fr": "Gardez les preuves,",
        "ru": "Сохраняйте доказательства,"
    },
    "让结果有据可查。": {
        "en": "Know the result.",
        "ja": "結果を確かめる。",
        "fr": "comprenez les résultats.",
        "ru": "понимайте результаты."
    },
    "查看确定性断言、执行报告和截图，将确认后的业务规则沉淀到项目知识中。": {
        "en": "Review assertions, reports and screenshots. Keep confirmed business rules in your project knowledge.",
        "ja": "アサーション、レポート、スクリーンショットを確認。検証済みルールをプロジェクト知識として蓄積します。",
        "fr": "Consultez assertions, rapports et captures. Conservez les règles confirmées dans les connaissances du projet.",
        "ru": "Изучайте проверки, отчёты и снимки. Сохраняйте подтверждённые правила в знаниях проекта."
    },
    "项目知识": {
        "en": "Project knowledge",
        "ja": "プロジェクト知識",
        "fr": "Connaissances du projet",
        "ru": "Знания проекта"
    },
    "从你需要的地方开始。": {
        "en": "Start where you need to.",
        "ja": "必要なところから、始めよう。",
        "fr": "Commencez où vous en avez besoin.",
        "ru": "Начните с того, что нужно."
    },
    "浏览器、协议、数据、性能与安全。": {
        "en": "Browser, protocol, data, performance and security.",
        "ja": "ブラウザ、プロトコル、データ、性能、セキュリティ。",
        "fr": "Navigateur, protocoles, données, performance et sécurité.",
        "ru": "Браузер, протоколы, данные, производительность и безопасность."
    },
    "连接设备，观察目标，执行计划。": {
        "en": "Connect a device. Inspect a target. Run a plan.",
        "ja": "端末を接続し、対象を観察して計画を実行。",
        "fr": "Connectez un appareil, inspectez une cible, lancez un plan.",
        "ru": "Подключите устройство, изучите цель, выполните план."
    }
})

_FORMAT_TRANSLATIONS: dict[str, dict[str, str]] = {
    "接口 Mock 配置无效：{error}": {"en": "Invalid API Mock settings: {error}", "ja": "API Mock 設定が無効です：{error}", "fr": "Paramètres API Mock non valides : {error}", "ru": "Недопустимые настройки API Mock: {error}"},
    "接口 Mock 已开启：http://{host}:{port}，已加载 {count} 条路由": {"en": "API Mock started at http://{host}:{port}; {count} routes loaded", "ja": "API Mock を http://{host}:{port} で起動しました。{count} ルートを読み込みました", "fr": "API Mock démarré sur http://{host}:{port} ; {count} routes chargées", "ru": "API Mock запущен на http://{host}:{port}; загружено маршрутов: {count}"},
    "接口 Mock 启动失败：{error}": {"en": "Failed to start API Mock: {error}", "ja": "API Mock の起動に失敗しました：{error}", "fr": "Échec du démarrage d’API Mock : {error}", "ru": "Не удалось запустить API Mock: {error}"},
    "{endpoint} · 出现 {count} 次 · 标签：{tags}": {"en": "{endpoint} · Seen {count} times · Tags: {tags}", "ja": "{endpoint} · {count} 回出現 · タグ：{tags}", "fr": "{endpoint} · Observé {count} fois · Tags : {tags}", "ru": "{endpoint} · Встречалось раз: {count} · Теги: {tags}"},
    "查看 {count} 条具体依赖": {"en": "View {count} specific dependencies", "ja": "{count} 件の具体的な依存を表示", "fr": "Voir {count} dépendances précises", "ru": "Показать конкретные зависимости: {count}"},
    "聚合展示 · 底层保留 {count} 条可独立验证的依赖记录 · 标签：{tags}": {"en": "Grouped view · {count} independently verifiable dependency records retained · Tags: {tags}", "ja": "集約表示 · 個別に検証可能な依存レコードを {count} 件保持 · タグ：{tags}", "fr": "Vue groupée · {count} dépendances vérifiables séparément conservées · Tags : {tags}", "ru": "Сгруппировано · Сохранено независимо проверяемых зависимостей: {count} · Теги: {tags}"},
    "本次 {latest_scope} vs 上次 {previous_scope}，执行范围不同": {"en": "Current scope: {latest_scope}; previous: {previous_scope}. The execution scopes differ", "ja": "今回 {latest_scope}、前回 {previous_scope} で実行範囲が異なります", "fr": "Périmètre actuel : {latest_scope} ; précédent : {previous_scope}. Les périmètres diffèrent", "ru": "Текущий охват: {latest_scope}; предыдущий: {previous_scope}. Области запуска различаются"},
    "用例重合度 {overlap}，可以比较": {"en": "Case overlap is {overlap}; the runs are comparable", "ja": "ケース重複率は {overlap} で、比較可能です", "fr": "Le chevauchement des cas est de {overlap} ; comparaison possible", "ru": "Пересечение сценариев — {overlap}; запуски сопоставимы"},
    "用例重合度 {overlap}，仅做参考": {"en": "Case overlap is {overlap}; compare for reference only", "ja": "ケース重複率は {overlap} で、参考比較のみ可能です", "fr": "Le chevauchement des cas est de {overlap} ; comparaison indicative", "ru": "Пересечение сценариев — {overlap}; сравнение только ориентировочное"},
    "用例重合度仅 {overlap}，不可直接比较": {"en": "Case overlap is only {overlap}; the runs are not directly comparable", "ja": "ケース重複率は {overlap} のみで、直接比較できません", "fr": "Le chevauchement n’est que de {overlap} ; comparaison directe impossible", "ru": "Пересечение сценариев — лишь {overlap}; прямое сравнение невозможно"},
    "本次 {latest_total} 条 vs 上次 {previous_total} 条，样本量差异过大": {"en": "Current run: {latest_total} cases; previous: {previous_total}. Sample sizes differ too much", "ja": "今回 {latest_total} 件、前回 {previous_total} 件で、サンプル数の差が大きすぎます", "fr": "Exécution actuelle : {latest_total} cas ; précédente : {previous_total}. Écart d’échantillon trop important", "ru": "Текущий запуск: {latest_total}; предыдущий: {previous_total}. Выборки слишком различаются"},
    "本次 {latest_total} 条 vs 上次 {previous_total} 条，样本量有变化，通过率仅做参考": {"en": "Current run: {latest_total} cases; previous: {previous_total}. Sample size changed, so the pass rate is indicative only", "ja": "今回 {latest_total} 件、前回 {previous_total} 件でサンプル数が変化しているため、合格率は参考値です", "fr": "Exécution actuelle : {latest_total} cas ; précédente : {previous_total}. L’échantillon a changé ; taux indicatif", "ru": "Текущий запуск: {latest_total}; предыдущий: {previous_total}. Размер выборки изменился, доля успеха ориентировочная"},
    "两次执行规模接近（{latest_total} vs {previous_total}），可以比较": {"en": "The two runs are similar in size ({latest_total} vs {previous_total}) and are comparable", "ja": "2 回の実行規模は同程度（{latest_total} vs {previous_total}）で、比較可能です", "fr": "Les deux exécutions sont de taille similaire ({latest_total} vs {previous_total}) et comparables", "ru": "Размер двух запусков сопоставим ({latest_total} и {previous_total}); их можно сравнивать"},
    "{note}，通过率变化可能主要来自样本差异而非质量变化。": {"en": "{note}. The pass-rate change may reflect sample differences rather than a quality change.", "ja": "{note}。合格率の変化は品質ではなくサンプル差による可能性があります。", "fr": "{note}. La variation du taux de réussite peut venir de l’échantillon plutôt que de la qualité.", "ru": "{note}. Изменение доли успешных может быть связано с выборкой, а не с качеством."},
    "{passed}/{total} 通过，{failed} 失败": {"en": "{passed}/{total} passed, {failed} failed", "ja": "{passed}/{total} 合格、{failed} 失敗", "fr": "{passed}/{total} réussis, {failed} en échec", "ru": "Успешно {passed}/{total}, ошибок: {failed}"},
    "新增失败 {new} · 恢复 {recovered} · 持续失败 {persistent}": {"en": "New failures {new} · Recovered {recovered} · Persistent failures {persistent}", "ja": "新規失敗 {new} · 回復 {recovered} · 継続失敗 {persistent}", "fr": "Nouveaux échecs {new} · Rétablis {recovered} · Échecs persistants {persistent}", "ru": "Новых ошибок: {new} · Восстановлено: {recovered} · Постоянных ошибок: {persistent}"},
    "上次通过率 {rate}": {"en": "Previous pass rate {rate}", "ja": "前回の合格率 {rate}", "fr": "Taux précédent {rate}", "ru": "Предыдущая доля успешных: {rate}"},
    "最近 {count} 次执行": {"en": "Latest {count} runs", "ja": "直近 {count} 回の実行", "fr": "{count} dernières exécutions", "ru": "Последние запуски: {count}"},
    "本次 {total} 条用例与上次样本差异过大，不建议直接比较通过率。": {"en": "The current {total} cases differ too much from the previous sample; direct pass-rate comparison is not recommended.", "ja": "今回の {total} 件は前回のサンプルとの差が大きいため、合格率の直接比較は推奨されません。", "fr": "Les {total} cas actuels diffèrent trop de l’échantillon précédent ; comparaison directe déconseillée.", "ru": "Текущие {total} сценариев слишком отличаются от прошлой выборки; напрямую сравнивать долю успеха не рекомендуется."},
    "新增失败接口：{names}{suffix}，优先确认是否真实回归。": {"en": "Newly failing APIs: {names}{suffix}. First confirm whether this is a real regression.", "ja": "新規失敗 API：{names}{suffix}。実際のリグレッションかを優先確認してください。", "fr": "API nouvellement en échec : {names}{suffix}. Vérifiez d’abord s’il s’agit d’une régression réelle.", "ru": "Новые ошибки API: {names}{suffix}. Сначала проверьте, является ли это реальной регрессией."},
    "检查 {names}{suffix} 的接口文档是否变更，或环境数据是否异常。": {"en": "Check whether the API documentation for {names}{suffix} changed or whether environment data is abnormal.", "ja": "{names}{suffix} の API ドキュメント変更または環境データ異常を確認してください。", "fr": "Vérifiez si la documentation de {names}{suffix} a changé ou si les données d’environnement sont anormales.", "ru": "Проверьте изменения документации {names}{suffix} и аномалии данных окружения."},
    "持续失败接口：{names}{suffix}，建议标记为已知问题或修正前置数据。": {"en": "Persistently failing APIs: {names}{suffix}. Mark them as known issues or fix prerequisite data.", "ja": "継続失敗 API：{names}{suffix}。既知の問題として記録するか、前提データを修正してください。", "fr": "API en échec persistant : {names}{suffix}. Marquez-les comme problèmes connus ou corrigez les prérequis.", "ru": "Постоянно падающие API: {names}{suffix}. Отметьте как известные проблемы или исправьте исходные данные."},
    "将 {names}{suffix} 的失败原因沉淀为项目上下文，避免 AI 反复生成不合预期的断言。": {"en": "Store the failure causes for {names}{suffix} in project context so AI does not repeatedly generate incorrect assertions.", "ja": "{names}{suffix} の失敗原因をプロジェクトコンテキストに保存し、AI が不適切なアサーションを繰り返さないようにしてください。", "fr": "Enregistrez les causes d’échec de {names}{suffix} dans le contexte projet afin d’éviter des assertions IA incorrectes répétées.", "ru": "Сохраните причины ошибок {names}{suffix} в контексте проекта, чтобы ИИ не создавал повторно неверные проверки."},
    "恢复通过接口：{names}{suffix}，可回顾之前失败原因是否已消除。": {"en": "Recovered APIs: {names}{suffix}. Review whether the previous failure causes are gone.", "ja": "回復した API：{names}{suffix}。以前の失敗原因が解消されたか確認できます。", "fr": "API rétablies : {names}{suffix}. Vérifiez si les causes précédentes ont disparu.", "ru": "Восстановленные API: {names}{suffix}. Проверьте, устранены ли прежние причины ошибок."},
    "如果 {names}{suffix} 之前是已知问题，建议执行一次验证确认解决。": {"en": "If {names}{suffix} were known issues, run a verification to confirm resolution.", "ja": "{names}{suffix} が既知の問題だった場合は、検証を実行して解決を確認してください。", "fr": "Si {names}{suffix} étaient des problèmes connus, lancez une vérification pour confirmer leur résolution.", "ru": "Если {names}{suffix} были известными проблемами, запустите проверку решения."},
    "失败集中：{name} 失败 {failed}/{total}，集中度 {rate}。": {"en": "Failure concentration: {name} failed {failed}/{total}, concentration {rate}.", "ja": "失敗集中：{name} は {failed}/{total} 失敗、集中度 {rate}。", "fr": "Concentration des échecs : {name} a échoué {failed}/{total}, concentration {rate}.", "ru": "Концентрация ошибок: {name} — {failed}/{total}, уровень {rate}."},
    "优先排查 {name} 的断言预期，可能是用例生成时对返回格式理解有误。": {"en": "Prioritize the expected assertions for {name}; case generation may have misunderstood the response format.", "ja": "{name} の期待アサーションを優先確認してください。ケース生成時に応答形式を誤解した可能性があります。", "fr": "Vérifiez en priorité les assertions de {name} ; la génération a peut-être mal interprété le format de réponse.", "ru": "Сначала проверьте ожидаемые проверки {name}; генератор мог неверно понять формат ответа."},
    "本次执行 {total} 条用例，通过 {passed} 条，失败 {failed} 条。": {"en": "This run executed {total} cases: {passed} passed and {failed} failed.", "ja": "今回は {total} 件を実行し、{passed} 件合格、{failed} 件失敗しました。", "fr": "Cette exécution comprend {total} cas : {passed} réussis et {failed} en échec.", "ru": "В этом запуске выполнено {total} сценариев: успешно {passed}, ошибок {failed}."},
    "查看最新报告中的 {failed} 条失败用例，逐一确认失败原因。": {"en": "Review the {failed} failed cases in the latest report and confirm each cause.", "ja": "最新レポートの失敗 {failed} 件を確認し、原因を一つずつ特定してください。", "fr": "Examinez les {failed} cas en échec du dernier rapport et confirmez chaque cause.", "ru": "Проверьте {failed} неуспешных сценариев в последнем отчёте и подтвердите каждую причину."},
    "响应延迟 P50={p50}ms P95={p95}ms": {"en": "Response latency P50={p50}ms P95={p95}ms", "ja": "応答遅延 P50={p50}ms P95={p95}ms", "fr": "Latence de réponse P50={p50} ms P95={p95} ms", "ru": "Задержка ответа P50={p50} мс P95={p95} мс"},
    "等 {count} 个": {"en": " and {count} total", "ja": " など計 {count} 件", "fr": " et {count} au total", "ru": ", всего {count}"},
}

_RUNTIME_TRANSLATIONS.update(
    {
        "高": {"en": "High", "ja": "高", "fr": "Élevée", "ru": "Высокая"},
        "中": {"en": "Medium", "ja": "中", "fr": "Moyenne", "ru": "Средняя"},
        "低": {"en": "Low", "ja": "低", "fr": "Faible", "ru": "Низкая"},
        "通过": {"en": "Passed", "ja": "合格", "fr": "Réussis", "ru": "Успешно"},
        "高置信": {"en": "High confidence", "ja": "高信頼度", "fr": "Confiance élevée", "ru": "Высокая уверенность"},
        "中置信": {"en": "Medium confidence", "ja": "中信頼度", "fr": "Confiance moyenne", "ru": "Средняя уверенность"},
        "低置信": {"en": "Low confidence", "ja": "低信頼度", "fr": "Confiance faible", "ru": "Низкая уверенность"},
        "最近通过率在上升，说明接口稳定性、测试数据或用例预期正在改善。": {"en": "The recent pass rate is rising, indicating that API stability, test data, or case expectations are improving.", "ja": "最近の合格率は上昇しており、API の安定性、テストデータ、またはケースの期待値が改善しています。", "fr": "Le taux de réussite récent progresse, signe d’une amélioration de la stabilité, des données ou des attentes.", "ru": "Доля успешных растёт: стабильность API, тестовые данные или ожидания сценариев улучшаются."},
        "最近通过率下降，需要优先判断是接口真实回归、测试数据失效，还是用例预期不准确。": {"en": "The recent pass rate is falling. First determine whether this is an API regression, invalid test data, or inaccurate case expectations.", "ja": "最近の合格率が低下しています。API の実際のリグレッション、テストデータの無効化、ケース期待値の誤りを優先して判定してください。", "fr": "Le taux de réussite baisse. Déterminez d’abord s’il s’agit d’une régression, de données invalides ou d’attentes incorrectes.", "ru": "Доля успешных снижается. Сначала определите: регрессия API, устаревшие данные или неверные ожидания сценариев."},
        "最近通过率变化不大，重点应放在长期重复失败和待复核经验上。": {"en": "The recent pass rate is stable; focus on recurring long-term failures and knowledge pending review.", "ja": "最近の合格率はほぼ安定しています。長期的な繰り返し失敗とレビュー待ちのナレッジに注目してください。", "fr": "Le taux récent est stable ; concentrez-vous sur les échecs récurrents et les connaissances à revoir.", "ru": "Доля успешных стабильна; сосредоточьтесь на повторяющихся ошибках и знаниях, ожидающих проверки."},
        "使用相同的执行范围（全量/冒烟）再执行一次，以便准确判断趋势。": {"en": "Run again with the same scope (full/smoke) to assess the trend accurately.", "ja": "同じ実行範囲（全件／スモーク）でもう一度実行し、トレンドを正確に判断してください。", "fr": "Relancez avec le même périmètre (complet/smoke) pour évaluer précisément la tendance.", "ru": "Повторите запуск с тем же охватом (полный/smoke), чтобы точно оценить тренд."},
        "本次全部通过，当前无可关注风险。": {"en": "All cases passed in this run; there are no current risks to highlight.", "ja": "今回はすべて合格し、現在注目すべきリスクはありません。", "fr": "Tous les cas ont réussi ; aucun risque actuel à signaler.", "ru": "Все сценарии прошли; рисков, требующих внимания, нет."},
        "保持当前执行策略，可关注覆盖率是否有提升空间。": {"en": "Keep the current execution strategy and look for opportunities to improve coverage.", "ja": "現在の実行戦略を維持し、カバレッジ向上の余地を確認してください。", "fr": "Conservez la stratégie actuelle et recherchez des possibilités d’améliorer la couverture.", "ru": "Сохраните текущую стратегию и оцените возможности расширения покрытия."},
        "把确认后的业务规则沉淀到项目上下文，避免下次生成相同错误预期。": {"en": "Store confirmed business rules in project context to avoid generating the same incorrect expectations next time.", "ja": "確認済みのビジネスルールをプロジェクトコンテキストに保存し、次回同じ誤った期待値が生成されないようにしてください。", "fr": "Enregistrez les règles confirmées dans le contexte projet pour éviter les mêmes attentes incorrectes.", "ru": "Сохраните подтверждённые бизнес-правила в контексте проекта, чтобы не создавать снова неверные ожидания."},
        "保持当前执行策略，后续关注新增失败类别。": {"en": "Keep the current execution strategy and monitor new failure categories.", "ja": "現在の実行戦略を維持し、今後の新しい失敗カテゴリを監視してください。", "fr": "Conservez la stratégie actuelle et surveillez les nouvelles catégories d’échec.", "ru": "Сохраните текущую стратегию и отслеживайте новые категории ошибок."},
    }
)


def normalize_locale(value: str | None, *, default: str = DEFAULT_LOCALE) -> str:
    raw = str(value or "").strip().lower().replace("_", "-")
    aliases = {
        "en-us": "en",
        "en-gb": "en",
        "zh-cn": "zh",
        "zh-hans": "zh",
        "ja-jp": "ja",
        "fr-fr": "fr",
        "ru-ru": "ru",
    }
    normalized = aliases.get(raw, raw.split("-", 1)[0])
    return normalized if normalized in SUPPORTED_LOCALES else default


def locale_from_request(query: str = "", cookie_header: str = "") -> str:
    query_locale = (parse_qs(query).get("lang") or [""])[0]
    if query_locale:
        return normalize_locale(query_locale)
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header or "")
    except Exception:
        return DEFAULT_LOCALE
    item = cookie.get("iatest_lang")
    return normalize_locale(item.value if item else "")


def set_current_locale(locale: str) -> str:
    normalized = normalize_locale(locale)
    _CURRENT_LOCALE.set(normalized)
    return normalized


def current_locale() -> str:
    return _CURRENT_LOCALE.get()


def current_html_lang() -> str:
    return str(SUPPORTED_LOCALES[current_locale()]["html_lang"])


def language_options(locale: str | None = None) -> str:
    active = normalize_locale(locale or current_locale())
    return "".join(
        f'<option value="{code}" {"selected" if code == active else ""}>{escape(str(item["label"]))}</option>'
        for code, item in SUPPORTED_LOCALES.items()
    )


# The server still uses its original Chinese source strings internally. This
# catalog translates only HTML text nodes and UI attributes, so project data,
# API descriptions, test cases and report evidence are not rewritten.
_EN: dict[str, str] = {
    "值": "Value",
    "及": "and",
    "产物": "Artifact",
    "作用": "Purpose",
    "依赖": "Dependencies",
    "保存": "Save",
    "修改": "Edit",
    "编辑": "Edit",
    "停用": "Disable",
    "全部": "All",
    "关闭": "Close",
    "决策": "Decision",
    "删除": "Delete",
    "单次": "Once",
    "取消": "Cancel",
    "启用": "Enable",
    "报告": "Report",
    "推荐": "Recommended",
    "描述": "Description",
    "搜索": "Search",
    "操作": "Actions",
    "方法": "Method",
    "时间": "Time",
    "来源": "Source",
    "模型": "Model",
    "每天": "Daily",
    "测试": "Test",
    "状态": "Status",
    "用例": "Cases",
    "示例": "Example",
    "策略": "Strategy",
    "筛选": "Filter",
    "类型": "Type",
    "语言": "Language",
    "能力": "Capability",
    "范围": "Scope",
    "表单": "Form",
    "角色": "Role",
    "详情": "Details",
    "说明": "Description",
    "路径": "Path",
    "隐藏": "Hide",
    "显示": "Show",
    "上一页": "Previous",
    "下一页": "Next",
    "仪表盘": "Dashboard",
    "处理中": "Processing",
    "已关闭": "Stopped",
    "已启用": "Enabled",
    "已归档": "Archived",
    "已忽略": "Ignored",
    "已解决": "Resolved",
    "已验证": "Verified",
    "并行数": "Parallelism",
    "待复核": "Pending review",
    "待确认": "Pending confirmation",
    "总开关": "Master switch",
    "成功率": "Success rate",
    "报告级": "Report",
    "接口级": "Endpoint",
    "提供者": "Provider",
    "最终分": "Final score",
    "未设置": "Not set",
    "未配置": "Not configured",
    "用例级": "Case",
    "经验库": "Knowledge base",
    "请求体": "Request body",
    "边界值": "Boundary values",
    "配置项": "Setting",
    "项目级": "Project",
    "业务规则": "Business rules",
    "主控模型": "Primary model",
    "任务名称": "Task name",
    "依赖链路": "Dependency chain",
    "保存证据": "Stored evidence",
    "保存配置": "Save settings",
    "候选轮数": "Candidate rounds",
    "全部经验": "All knowledge",
    "全量用例": "All cases",
    "兼容回滚": "Compatibility fallback",
    "冲突裁决": "Conflict decisions",
    "切换主题": "Change theme",
    "切换项目": "Switch project",
    "可选参数": "Optional parameters",
    "启用状态": "Enabled",
    "唯一模型": "Unique models",
    "失败模式": "Failure pattern",
    "定时任务": "Scheduled tasks",
    "审计日志": "Audit log",
    "工具调用": "Tool calls",
    "已知问题": "Known issue",
    "并行审计": "Parallel review",
    "开始补充": "Add cases",
    "执行动作": "Action",
    "执行时间": "Run time",
    "执行模式": "Execution mode",
    "执行范围": "Execution scope",
    "批量删除": "Delete selected",
    "报告标题": "Report title",
    "报告详情": "Report details",
    "报告明细": "Report details",
    "返回报告列表": "Back to reports",
    "AI 分析上下文": "AI analysis context",
    "接口信息": "API information",
    "接口列表": "Endpoints",
    "接口名称": "Endpoint name",
    "接口路径": "Endpoint path",
    "数据依赖": "Data dependency",
    "文件路径": "File path",
    "断言模式": "Assertion pattern",
    "新增接口": "Add endpoint",
    "新建项目": "New project",
    "无请求体": "No request body",
    "暂无报告": "No reports yet",
    "暂无接口": "No endpoints yet",
    "暂无用例": "No cases yet",
    "服务状态": "Service status",
    "本地文件": "Local file",
    "来源类型": "Source type",
    "正常场景": "Happy path",
    "测试报告": "Test reports",
    "测试用例": "Test cases",
    "用例信息": "Test cases",
    "用例名称": "Case name",
    "用例等级": "Priority",
    "监听地址": "Bind address",
    "监听端口": "Listening port",
    "目标接口": "Target endpoint",
    "相似合并": "Similar-item merge",
    "策略名称": "Strategy name",
    "策略描述": "Strategy description",
    "类型错误": "Type errors",
    "经验候选": "Knowledge candidates",
    "补充用例": "Add cases",
    "请求方法": "Request method",
    "趋势发现": "Trend insight",
    "路由字段": "Route field",
    "运行审计": "Run audit",
    "配置中心": "Settings",
    "配置地址": "Configured address",
    "重复方式": "Recurrence",
    "重新识别": "Run discovery again",
    "项目信息": "Project information",
    "项目名称": "Project name",
    "项目根目录/iatest.json": "<project-root>/iatest.json",
    "默认策略": "Default strategy",
    "上下文保护": "Context safeguards",
    "上下文恢复": "Context recovery",
    "任务进行中": "Task in progress",
    "保存并识别": "Save and discover",
    "健康检查：": "Health check:",
    "创建并切换": "Create and switch",
    "后台处理中": "Running in background",
    "大模型配置": "Model settings",
    "已配置路由": "Configured routes",
    "并行线程数": "Parallel workers",
    "待裁决冲突": "Pending conflicts",
    "批次与修订": "Batches and revisions",
    "标签/条件": "Tags / conditions",
    "治理总开关": "Governance master switch",
    "自定义策略": "Custom strategies",
    "请求体类型": "Request body type",
    "返回仪表盘": "Back to dashboard",
    "配置文件：": "Configuration file:",
    "项目上下文": "Project context",
    "；正常值为": "; normal value:",
    "+ 新建项目": "+ New project",
    "▶ 执行用例": "▶ Run cases",
    "上次执行时间": "Last run",
    "上次执行结果": "Last result",
    "主控治理配置": "Governance settings",
    "修改主控模型": "Edit primary model",
    "原生工具协议": "Native tool protocol",
    "可靠性最低分": "Minimum reliability score",
    "完整性最低分": "Minimum completeness score",
    "当前运行状态": "Current runtime status",
    "执行全量用例": "Run all cases",
    "执行冒烟用例": "Run smoke cases",
    "执行用例条数": "Cases executed",
    "报告质量审查": "Report quality review",
    "接口文档来源": "API document source",
    "新增定时任务": "Add scheduled task",
    "暂无定时任务": "No scheduled tasks",
    "暂无审计日志": "No audit log entries",
    "最多生成条数": "Maximum cases",
    "最近质量审计": "Recent quality reviews",
    "核心冒烟测试": "Core smoke test",
    "模型最大分差": "Maximum score spread",
    "添加定时任务": "Add scheduled task",
    "测试准备模型": "Test preparation model",
    "用例编号 ▴": "Case ID ▴",
    "用例质量审查": "Case quality review",
    "疑似冲突裁决": "Potential conflict decisions",
    "相似经验合并": "Similar knowledge merge",
    "经验候选治理": "Knowledge candidate governance",
    "复盘分析模型": "Retrospective model",
    "补充场景说明": "Additional scenario",
    "计划执行时间": "Scheduled time",
    "路径参数异常": "Path parameter errors",
    "运行链路回滚": "Runtime fallback",
    "选择本地文件": "Choose local file",
    "选择本地文档": "Choose local document",
    "重新生成用例": "Regenerate cases",
    "，请求记录：": ", request log:",
    "📊 执行报告": "📊 Test reports",
    "📋 用例信息": "📋 Test cases",
    "📡 接口信息": "📡 API information",
    "▶️ 快速执行": "▶️ Quick run",
    "⚙️ 项目配置": "⚙️ Project settings",
    "上次执行通过率": "Last run pass rate",
    "交付物质量审计": "Artifact quality review",
    "产出/审计轮数": "Candidate / review rounds",
    "单批经验候选数": "Candidates per batch",
    "参数 JSON": "Parameters JSON",
    "固定测试数据和": "static test data and",
    "已生成用例总数": "Generated cases",
    "已识别接口数量": "Discovered endpoints",
    "报告后同步治理": "Synchronous governance after reports",
    "按配置顺序匹配": "Matched in configuration order",
    "接口 Mock": "API Mock",
    "新增自定义策略": "Add custom strategy",
    "暂无上下文经验": "No project knowledge yet",
    "暂无自定义策略": "No custom strategies",
    "本地测试工作台": "Local test workspace",
    "模拟上游用户服务异常": "Simulate an upstream user service failure",
    "请求失败": "Request failed",
    "跨站请求已拒绝，请刷新控制台页面后重试": "Cross-site request rejected. Refresh the console and try again.",
    "本地编译与门禁": "Local compilation and quality gates",
    "请求路径；支持": "Request path; supports",
    "调用超时（秒）": "Timeout (seconds)",
    "身份与工具隔离": "Role and tool isolation",
    "默认仅本机访问": "Local access only by default",
    "🧠 项目上下文": "🧠 Project context",
    "AI 接口自动化": "IATest API Automation",
    "Agent 模式": "Agent mode",
    "低置信度人工确认": "Manual review for low confidence",
    "保存外部测试能力": "Save external test capability",
    "保存质量审计配置": "Save quality review settings",
    "修改接口文档来源": "Edit API document source",
    "修改测试准备模型": "Edit test preparation model",
    "修改复盘分析模型": "Edit retrospective model",
    "接口文档 URL": "API document URL",
    "提供者 JSON": "Provider JSON",
    "暂无质量审计记录": "No quality review records",
    "模拟上游服务异常": "Simulate an upstream failure",
    "每日执行冒烟用例": "Run smoke cases daily",
    "用例执行策略配置": "Execution strategies",
    "用例生成策略配置": "Case generation strategies",
    "请求记录保留条数": "Request log retention",
    "Legacy 模式": "Legacy mode",
    "为空时复用主控模型": "Uses the primary model when empty",
    "便于识别的路由名称": "A recognizable route name",
    "切换深色/浅色主题": "Switch dark/light theme",
    "单模型审计最多尝试": "Maximum attempts per reviewer",
    "字段结构 / 示例": "Field schema / example",
    "执行验证通过的事实": "Verified execution facts",
    "接口变更后需要处理": "Requires action after endpoint changes",
    "暂无待合并相似经验": "No similar knowledge awaiting merge",
    "暂无待裁决疑似冲突": "No potential conflicts awaiting decision",
    "请等待当前操作完成": "Please wait for the current operation",
    "选择当前页全部报告": "Select all reports on this page",
    "选择当前页全部用例": "Select all cases on this page",
    "项目方外部测试能力": "External test capabilities",
    "主控模型连通性测试中": "Testing primary model connectivity",
    "保存 Mock 配置": "Save Mock settings",
    "当前页已选择 0 条": "0 selected on this page",
    "标题、内容或接口路径": "Title, content, or endpoint path",
    "编辑外部测试能力配置": "Edit external test capability",
    "，故障回滚时临时改为": "; temporarily switch to",
    "smoke, 用户模块": "smoke, user-module",
    "单次请求体上限（字节）": "Request body limit (bytes)",
    "平均分门槛（严格高于）": "Average score threshold (strictly above)",
    "必填，作为默认降级模型": "Required; also used as the fallback model",
    "是否启用该路由，可省略": "Whether the route is enabled; optional",
    "未配置 API Key": "API key not configured",
    "自动匹配 / 全部接口": "Auto-match / all endpoints",
    "跳转到用例页面执行测试": "Open the cases page to run tests",
    "，表示仅本机可以访问。": ", which allows local access only.",
    "AI 提取后等待人工确认": "Extracted by AI and awaiting manual review",
    "Mock 路由 JSON": "Mock routes JSON",
    "Multipart 表单": "Multipart form",
    "开启 Mock 端口监听": "Enable Mock port listener",
    "测试准备模型连通性测试中": "Testing test preparation model connectivity",
    "由当前 Web 进程管理": "Managed by this Web process",
    "复盘分析模型连通性测试中": "Testing retrospective model connectivity",
    "编辑接口 Mock 配置": "Edit API Mock settings",
    "；密钥不要直接写入配置。": "; do not store secrets directly in configuration.",
    "冲突关系数量，不是经验数量": "Number of conflict relations, not knowledge items",
    "尚未配置项目方外部测试能力": "No external test capabilities configured",
    "当前项目累计保存的经验总数": "Total knowledge stored for this project",
    "暂无 Agent 运行记录": "No Agent runs",
    "最近 Agent 运行审计": "Recent Agent run audit",
    "标签筛选（逗号分隔，可选）": "Tag filter (comma-separated, optional)",
    "需要匹配的 HTTP 方法": "HTTP method to match",
    "API Key 或环境变量名": "API key or environment variable name",
    "优先级筛选（逗号分隔，可选）": "Priority filter (comma-separated, optional)",
    "关闭后暂停全部主控治理流程。": "Disabling this pauses all governance workflows.",
    "可填写 1–65535；填写": "Enter 1–65535; enter",
    "高级参数改用 JSON 配置": "Advanced settings are configured in JSON",
    "后台任务正在执行，请稍作等待。": "A background task is running. Please wait.",
    "时由系统临时分配一个空闲端口。": "to let the system assign an available port.",
    "v1.0.3 · 项目：demo": "v1.0.3 · Project: demo",
    "待确认 0 条 · 经验库与审计": "0 pending · knowledge and audit",
    "Provider 支持原生工具调用": "Provider supports native tool calls",
    "返回的状态码、响应头、响应体和延迟": "Returned status, headers, body, and delay",
    "这里只展示运行结果，不属于配置项。": "Runtime results are shown here and are not settings.",
    "HTTP 提供者可使用环境变量，例如": "HTTP providers can use environment variables such as",
    "未配置大模型服务 · 生成与执行策略": "No model service configured · generation and execution strategies",
    "查看可直接修改的路由 JSON 示例": "View an editable route JSON example",
    "框架只负责调用项目方提供的能力。支持": "The framework invokes capabilities supplied by the project. It supports",
    "Mock 服务绑定的网络地址。一般保持": "Network address used by the Mock service. Normally keep",
    "低置信度裁决不自动生效，转入人工确认。": "Low-confidence decisions require manual confirmation.",
    "准备/清理接口；执行过程不调用大模型。": "prepare/cleanup endpoints; execution does not call a model.",
    "下的恢复水位、目标水位、熔断和安全余量。": "recovery thresholds, target level, circuit breaker, and safety margin.",
    "当前全部使用 Agent Runtime": "All workflows currently use Agent Runtime",
    "冒烟用例（happy_path + 链路）": "Smoke cases (happy_path + dependency chains)",
    "审查覆盖计划及最终用例，并在需要时定向修订。": "Reviews the coverage plan and final cases, with targeted revisions when needed.",
    "执行所有 runnable=true 的用例": "Runs every case with runnable=true",
    "核对报告结论、归因和建议是否与执行结果一致。": "Checks that report conclusions, attribution, and recommendations match execution evidence.",
    "裁决待确认经验的创建、合并、拒绝或冲突状态。": "Decides whether pending knowledge is created, merged, rejected, or marked conflicting.",
    "记录上下文确认、编辑、注入和提取等关键操作。": "Records confirmation, editing, injection, and extraction operations.",
    "每轮主控治理处理的候选上限，范围 1–100。": "Maximum candidates handled per governance round, from 1 to 100.",
    "不同任务只开放对应角色允许的数据读取和提交工具。": "Each task exposes only the data and submission tools allowed for its role.",
    "语义相近但未完全重复的经验需要人工确认是否合并。": "Semantically similar knowledge requires manual confirmation before merging.",
    "模型提交语义结果，框架负责格式编译、校验和质量拦截。": "Models submit semantic results; the framework compiles, validates, and applies quality gates.",
    "用于生成请求 Body、负向用例和执行时的默认请求内容": "Used to generate request bodies, negative cases, and default execution payloads",
    "管理 AI 从用例、报告和人工修正中沉淀的可复用经验。": "Manage reusable knowledge learned from cases, reports, and manual corrections.",
    "管理接口、用例、报告与配置，一站式 API 自动化测试": "Manage APIs, cases, reports, and settings in one API automation workspace",
    "可选的 Query、Header 或 JSON 请求条件": "Optional Query, Header, or JSON request conditions",
    "记录角色、模型、Token、工具调用、上下文恢复和证据数量。": "Records roles, models, tokens, tool calls, context recovery, and evidence counts.",
    "。 运行中保存的新配置将在关闭并重新开启后生效；也可以单独运行": ". Saved changes take effect after restarting the listener; you can also run",
    "pending 经验不会自动注入；确认后才会参与后续生成和分析。": "Pending knowledge is not injected until it has been confirmed.",
    "例如 demo、order-service、crm-api": "For example: demo, order-service, crm-api",
    "例如：补充 prefix 包含中文、特殊字符、重复前缀时的异常用例": "Example: add negative cases for Unicode, special characters, and repeated prefixes",
    "Web 页面只读展示运行架构；模式切换仅允许通过项目 JSON 完成。": "The Web UI shows runtime architecture as read-only; modes can only be changed in project JSON.",
    "接口识别、用例生成、报告分析、治理和用例维护均使用推荐的受限角色与工具链。": "Discovery, generation, analysis, governance, and maintenance use restricted roles and tools.",
    "创建后会在 projects 目录下生成独立的接口、用例、报告和上下文数据。": "Creates isolated API, case, report, and context data under the projects directory.",
    "执行 happy_path 和 dependency_chain 中可运行用例": "Runs executable happy_path and dependency_chain cases",
    "规则引擎先发现疑似冲突；配置分析模型后会由 AI 复核语义，最终仍由人工裁决。": "Rules detect potential conflicts first; AI can review semantics, but people make the final decision.",
    "任务会在后台继续执行。你可以关闭此提示并查看其它功能；同类任务完成前不能重复发起。": "The task continues in the background. You may close this notice; another task of the same type cannot start yet.",
    "在内存中保留最近多少条 Mock 请求，范围 1–5000；超过后自动移除最早的记录。": "Keeps the latest 1–5000 Mock requests in memory and removes the oldest entries when full.",
    "开启后报告生成会继续串行执行冲突、报告和经验治理；默认关闭以避免多次模型调用阻塞报告。": "When enabled, report generation also runs governance serially; disabled by default to avoid blocking reports.",
    "必须填写 JSON 数组。数组中的每个对象代表一条 Mock 路由，按照从上到下的顺序匹配请求。": "Enter a JSON array. Each object is a Mock route, matched from top to bottom.",
    "当前接口识别产物尚未形成可测试业务规则目录；重新识别接口后，框架会在这里展示规则到用例的完整覆盖血缘。": "Discovery has not produced a testable business-rule catalog yet. Run discovery again to see rule-to-case coverage.",
    "限制 Mock 接收的单个请求体大小，超出后返回 413。默认 1000000 字节，约为 1 MB。": "Limits each Mock request body; larger requests return 413. The default is about 1 MB.",
    "批处理数量、语义修订次数和上下文恢复水位不再通过 Web 修改，避免误调导致调用次数、成本或稳定性异常。": "Batch sizes, semantic revision counts, and recovery thresholds are JSON-only to prevent costly or unstable settings.",
    "主控模型（master）在用例生成和报告分析后自动进行质量审查，输出结构化裁决。低置信裁决自动进入人工确认。": "The primary model reviews generated cases and report analyses. Low-confidence decisions require manual confirmation.",
    "按任务分配受限角色，通过多轮工具读取证据并提交结构化结果，再由本地编译器和质量门禁校验；运行过程可审计、可恢复。": "Tasks use restricted roles to read evidence and submit structured results, then local compilers and quality gates validate them.",
    "Mock 服务用于替代被测系统依赖的上游接口、构造错误响应或验证重试逻辑； 不会替换被测接口本身，也不参与断言判定。": "Mock replaces upstream dependencies, creates error responses, and verifies retries. It never replaces the system under test or decides assertions.",
    "绕过 Agent Runtime，使用旧版直接提示词和结果解析链路；仅在模型不兼容工具调用或新版链路异常时临时使用。": "Bypasses Agent Runtime and uses the legacy prompt/parser path; use only as a temporary compatibility fallback.",
    "控制大模型如何以受限身份、工具和本地门禁完成接口识别、用例生成及报告分析。页面只保留运行链路选择，高级参数统一在项目 JSON 中维护。": "Controls how restricted model roles and local gates perform discovery, case generation, and report analysis. Advanced settings live in project JSON.",
    "固定准入规则：全部唯一模型必须完成；存在有证据的 critical 问题直接否决； 四维权重为可靠性 40%、完整性 30%、合理性 20%、非冗余性 10%。": "Fixed admission rules: every unique model must finish; evidenced critical issues veto delivery; dimensions are weighted 40/30/20/10.",
    "每个产物由配置中的唯一模型分别审计。唯一模型按 provider、规范化 base_url 和 model 去重； 每个模型票权相同，使用独立的 quality_reviewer 身份和全新上下文。": "Each artifact is reviewed by every unique configured model. Models are deduplicated by provider, normalized base URL, and model, with equal voting weight.",
}


_JA = {
    "语言": "言語",
    "仪表盘": "ダッシュボード",
    "接口信息": "API情報",
    "用例信息": "テストケース",
    "测试报告": "テストレポート",
    "项目上下文": "プロジェクトコンテキスト",
    "配置中心": "設定",
    "切换项目": "プロジェクト切替",
    "切换主题": "テーマ切替",
    "切换深色/浅色主题": "ダーク／ライトテーマを切替",
    "+ 新建项目": "+ 新規プロジェクト",
    "项目名称": "プロジェクト名",
    "创建并切换": "作成して切替",
    "关闭": "閉じる",
    "取消": "キャンセル",
    "保存": "保存",
    "修改": "編集",
    "编辑": "編集",
    "删除": "削除",
    "详情": "詳細",
    "搜索": "検索",
    "筛选": "絞り込み",
    "状态": "状態",
    "类型": "種類",
    "范围": "範囲",
    "操作": "操作",
    "启用": "有効化",
    "停用": "無効化",
    "全部": "すべて",
    "返回仪表盘": "ダッシュボードに戻る",
    "项目信息": "プロジェクト情報",
    "接口文档来源": "APIドキュメントのソース",
    "重新识别": "再検出",
    "保存并识别": "保存して検出",
    "接口列表": "エンドポイント",
    "新增接口": "エンドポイント追加",
    "接口名称": "エンドポイント名",
    "接口路径": "エンドポイントパス",
    "请求方法": "HTTPメソッド",
    "重新生成用例": "ケースを再生成",
    "执行模式": "実行モード",
    "并行数": "並列数",
    "▶ 执行用例": "▶ ケースを実行",
    "定时任务": "スケジュールタスク",
    "批量删除": "選択項目を削除",
    "报告标题": "レポート名",
    "报告详情": "レポート詳細",
    "报告明细": "レポート詳細",
    "返回报告列表": "レポート一覧に戻る",
    "AI 分析上下文": "AI分析コンテキスト",
    "请求失败": "リクエスト失敗",
    "跨站请求已拒绝，请刷新控制台页面后重试": "クロスサイトリクエストを拒否しました。画面を更新して再試行してください。",
    "成功率": "成功率",
    "经验库": "ナレッジベース",
    "审计日志": "監査ログ",
    "大模型配置": "モデル設定",
    "交付物质量审计": "成果物品質レビュー",
    "用例生成策略配置": "ケース生成戦略",
    "用例执行策略配置": "実行戦略",
    "项目方外部测试能力": "外部テスト機能",
    "接口 Mock": "API Mock",
    "主控治理配置": "ガバナンス設定",
    "服务状态": "サービス状態",
    "已关闭": "停止中",
    "开启 Mock 端口监听": "Mockポートを有効化",
    "编辑接口 Mock 配置": "API Mock設定を編集",
    "保存 Mock 配置": "Mock設定を保存",
    "处理中": "処理中",
    "请等待当前操作完成": "処理が完了するまでお待ちください",
    "任务进行中": "タスク実行中",
    "后台处理中": "バックグラウンドで実行中",
    "本地测试工作台": "ローカルテストワークスペース",
    "AI 接口自动化": "IATest API自動化",
}

_FR = {
    "语言": "Langue",
    "仪表盘": "Tableau de bord",
    "接口信息": "Informations API",
    "用例信息": "Cas de test",
    "测试报告": "Rapports de test",
    "项目上下文": "Contexte du projet",
    "配置中心": "Paramètres",
    "切换项目": "Changer de projet",
    "切换主题": "Changer de thème",
    "切换深色/浅色主题": "Basculer thème sombre/clair",
    "+ 新建项目": "+ Nouveau projet",
    "项目名称": "Nom du projet",
    "创建并切换": "Créer et ouvrir",
    "关闭": "Fermer",
    "取消": "Annuler",
    "保存": "Enregistrer",
    "修改": "Modifier",
    "编辑": "Modifier",
    "删除": "Supprimer",
    "详情": "Détails",
    "搜索": "Rechercher",
    "筛选": "Filtrer",
    "状态": "État",
    "类型": "Type",
    "范围": "Portée",
    "操作": "Actions",
    "启用": "Activer",
    "停用": "Désactiver",
    "全部": "Tous",
    "返回仪表盘": "Retour au tableau de bord",
    "项目信息": "Informations du projet",
    "接口文档来源": "Source de la documentation API",
    "重新识别": "Relancer la découverte",
    "保存并识别": "Enregistrer et découvrir",
    "接口列表": "Points de terminaison",
    "新增接口": "Ajouter un point de terminaison",
    "接口名称": "Nom du point de terminaison",
    "接口路径": "Chemin du point de terminaison",
    "请求方法": "Méthode HTTP",
    "重新生成用例": "Régénérer les cas",
    "执行模式": "Mode d’exécution",
    "并行数": "Parallélisme",
    "▶ 执行用例": "▶ Exécuter les cas",
    "定时任务": "Tâches planifiées",
    "批量删除": "Supprimer la sélection",
    "报告标题": "Titre du rapport",
    "报告详情": "Détails du rapport",
    "报告明细": "Détails du rapport",
    "返回报告列表": "Retour aux rapports",
    "AI 分析上下文": "Contexte d’analyse IA",
    "请求失败": "Échec de la requête",
    "跨站请求已拒绝，请刷新控制台页面后重试": "Requête intersite refusée. Actualisez la console et réessayez.",
    "成功率": "Taux de réussite",
    "经验库": "Base de connaissances",
    "审计日志": "Journal d’audit",
    "大模型配置": "Paramètres des modèles",
    "交付物质量审计": "Revue qualité des livrables",
    "用例生成策略配置": "Stratégies de génération",
    "用例执行策略配置": "Stratégies d’exécution",
    "项目方外部测试能力": "Capacités de test externes",
    "接口 Mock": "Mock API",
    "主控治理配置": "Paramètres de gouvernance",
    "服务状态": "État du service",
    "已关闭": "Arrêté",
    "开启 Mock 端口监听": "Activer l’écoute Mock",
    "编辑接口 Mock 配置": "Modifier le Mock API",
    "保存 Mock 配置": "Enregistrer le Mock",
    "处理中": "Traitement en cours",
    "请等待当前操作完成": "Veuillez attendre la fin de l’opération",
    "任务进行中": "Tâche en cours",
    "后台处理中": "Exécution en arrière-plan",
    "本地测试工作台": "Espace de test local",
    "AI 接口自动化": "Automatisation API IATest",
}

_RU = {
    "语言": "Язык",
    "仪表盘": "Панель управления",
    "接口信息": "Информация об API",
    "用例信息": "Тестовые сценарии",
    "测试报告": "Отчёты о тестировании",
    "项目上下文": "Контекст проекта",
    "配置中心": "Настройки",
    "切换项目": "Сменить проект",
    "切换主题": "Сменить тему",
    "切换深色/浅色主题": "Переключить тёмную/светлую тему",
    "+ 新建项目": "+ Новый проект",
    "项目名称": "Название проекта",
    "创建并切换": "Создать и открыть",
    "关闭": "Закрыть",
    "取消": "Отмена",
    "保存": "Сохранить",
    "修改": "Изменить",
    "编辑": "Изменить",
    "删除": "Удалить",
    "详情": "Подробнее",
    "搜索": "Поиск",
    "筛选": "Фильтр",
    "状态": "Состояние",
    "类型": "Тип",
    "范围": "Область",
    "操作": "Действия",
    "启用": "Включить",
    "停用": "Отключить",
    "全部": "Все",
    "返回仪表盘": "Вернуться на панель",
    "项目信息": "Информация о проекте",
    "接口文档来源": "Источник документации API",
    "重新识别": "Повторить обнаружение",
    "保存并识别": "Сохранить и обнаружить",
    "接口列表": "Конечные точки",
    "新增接口": "Добавить конечную точку",
    "接口名称": "Название конечной точки",
    "接口路径": "Путь конечной точки",
    "请求方法": "Метод HTTP",
    "重新生成用例": "Пересоздать сценарии",
    "执行模式": "Режим выполнения",
    "并行数": "Параллелизм",
    "▶ 执行用例": "▶ Запустить сценарии",
    "定时任务": "Задачи по расписанию",
    "批量删除": "Удалить выбранное",
    "报告标题": "Название отчёта",
    "报告详情": "Сведения об отчёте",
    "报告明细": "Сведения об отчёте",
    "返回报告列表": "Назад к отчётам",
    "AI 分析上下文": "Контекст анализа ИИ",
    "请求失败": "Ошибка запроса",
    "跨站请求已拒绝，请刷新控制台页面后重试": "Межсайтовый запрос отклонён. Обновите консоль и повторите попытку.",
    "成功率": "Успешность",
    "经验库": "База знаний",
    "审计日志": "Журнал аудита",
    "大模型配置": "Настройки моделей",
    "交付物质量审计": "Проверка качества результатов",
    "用例生成策略配置": "Стратегии генерации",
    "用例执行策略配置": "Стратегии выполнения",
    "项目方外部测试能力": "Внешние возможности тестирования",
    "接口 Mock": "Mock API",
    "主控治理配置": "Настройки управления",
    "服务状态": "Состояние сервиса",
    "已关闭": "Остановлен",
    "开启 Mock 端口监听": "Включить порт Mock",
    "编辑接口 Mock 配置": "Изменить Mock API",
    "保存 Mock 配置": "Сохранить Mock",
    "处理中": "Обработка",
    "请等待当前操作完成": "Дождитесь завершения операции",
    "任务进行中": "Задача выполняется",
    "后台处理中": "Выполняется в фоне",
    "本地测试工作台": "Локальная тестовая среда",
    "AI 接口自动化": "Автоматизация API IATest",
}

_EN.update(
    {
        "编辑接口": "Edit endpoint",
        "确认删除": "Confirm deletion",
        "确认删除接口": "Delete endpoint",
        "接口描述": "Endpoint description",
        "鉴权要求": "Authentication requirements",
        "弃用状态": "Deprecation status",
        "已弃用": "Deprecated",
        "正常": "Active",
        "标签": "Tags",
        "参数": "Parameters",
        "响应": "Responses",
        "编辑用例": "Edit case",
        "删除用例": "Delete case",
        "确认删除用例": "Delete case",
        "保存修改": "Save changes",
        "优先级": "Priority",
        "设计方法": "Design method",
        "风险": "Risk",
        "可信契约覆盖": "Trusted contract coverage",
        "前置条件": "Preconditions",
        "用例步骤": "Test steps",
        "预期结果": "Expected result",
        "请求数据": "Request data",
        "断言列表": "Assertions",
        "前置准备步骤": "Setup steps",
        "链路步骤": "Dependency steps",
        "清理步骤": "Cleanup steps",
        "AI 生成依据与经验": "AI generation evidence and knowledge",
        "可执行": "Executable",
        "不可执行": "Not executable",
        "外部能力已接入，可执行": "External capability connected; executable",
        "负向用例": "Negative case",
        "无特殊风险": "No special risk",
        "负向行为": "Negative behavior",
        "破坏性操作": "Destructive operation",
        "依赖测试数据": "Requires test data",
        "缺少数据准备": "Missing test data setup",
        "依赖环境行为": "Depends on environment behavior",
        "依赖环境": "Depends on environment",
        "文档契约（缺少安全触发数据）": "Documented contract (safe trigger data missing)",
        "共享环境限流": "Shared-environment rate limit",
        "依赖项目方外部测试能力": "Requires external project capability",
        "主流程": "Happy path",
        "可选字段": "Optional field",
        "必填字段": "Required field",
        "路径参数异常": "Path parameter error",
        "依赖链": "Dependency chain",
        "鉴权异常": "Authentication error",
        "等价类": "Equivalence class",
        "状态码覆盖": "Status-code coverage",
        "未关联结构化业务规则": "No structured business rule linked",
        "已接入，执行时自动准备并清理": "Connected; prepared and cleaned up automatically",
        "未接入": "Not connected",
        "不需要": "Not required",
        "无特殊前置条件。": "No special preconditions.",
        "按请求数据发送接口请求。": "Send the API request with the configured data.",
        "检查实际响应是否满足断言。": "Check the actual response against the assertions.",
        "以断言列表为准。": "See the assertion list.",
        "标签（逗号或换行分隔）": "Tags (comma- or newline-separated)",
        "前置条件（每行一条）": "Preconditions (one per line)",
        "用例步骤（每行一条）": "Test steps (one per line)",
        "请求与断言": "Request and assertions",
        "请求数据 JSON": "Request data JSON",
        "断言列表 JSON": "Assertions JSON",
        "准备、链路与清理步骤": "Setup, dependency, and cleanup steps",
        "前置准备步骤 JSON": "Setup steps JSON",
        "链路步骤 JSON": "Dependency steps JSON",
        "清理步骤 JSON": "Cleanup steps JSON",
        "趋势概览": "Trend overview",
        "与上次比较": "Compared with previous run",
        "上次通过率": "Previous pass rate",
        "最新通过率": "Latest pass rate",
        "通过率": "Pass rate",
        "总数": "Total",
        "确认删除该报告？": "Delete this report?",
        "用例总数": "Total cases",
        "当前用例文件": "Current case file",
        "契约规则，不是用例数": "Contract rules, not case count",
        "已覆盖": "Covered",
        "含外部能力依赖项": "Includes external-capability dependencies",
        "当前可直接运行": "Runnable now",
        "外部依赖": "External dependencies",
        "需项目方提供，不伪造为失败": "Must be supplied by the project; not reported as a false failure",
        "缺失": "Missing",
        "生成门禁会阻止交付": "Generation gate blocks delivery",
        "查看规则—用例覆盖明细": "View rule-to-case coverage",
        "规则 ID": "Rule ID",
        "接口": "Endpoint",
        "业务场景": "Business scenario",
        "处置": "Disposition",
        "项目方需提供": "Required from project",
        "保存时会重新执行接口引用、请求契约、断言语义和链路变量门禁；不符合交付标准的修改不会写入文件。": "Saving reruns endpoint-reference, request-contract, assertion, and dependency-variable gates. Invalid changes are not written.",
        "最近执行趋势概览，数据同步用于 AI 报告分析上下文。": "Recent execution trends; the same data is used as context for AI report analysis.",
    }
)

_JA.update(
    {
        "编辑接口": "エンドポイント編集", "确认删除": "削除を確認", "确认删除接口": "エンドポイント削除",
        "编辑用例": "ケース編集", "删除用例": "ケース削除", "确认删除用例": "ケース削除", "保存修改": "変更を保存",
        "优先级": "優先度", "设计方法": "設計方法", "风险": "リスク", "可信契约覆盖": "信頼済み契約のカバレッジ",
        "前置条件": "前提条件", "用例步骤": "テスト手順", "预期结果": "期待結果", "请求数据": "リクエストデータ",
        "断言列表": "アサーション", "前置准备步骤": "セットアップ手順", "链路步骤": "依存関係手順", "清理步骤": "クリーンアップ手順",
        "AI 生成依据与经验": "AI生成の根拠とナレッジ", "可执行": "実行可能", "不可执行": "実行不可",
        "外部能力已接入，可执行": "外部機能接続済み・実行可能", "负向用例": "ネガティブケース",
        "标签": "タグ", "参数": "パラメータ", "响应": "レスポンス", "接口描述": "エンドポイント説明",
        "鉴权要求": "認証要件", "弃用状态": "非推奨状態", "已弃用": "非推奨", "正常": "有効", "趋势概览": "傾向の概要",
        "管理接口、用例、报告与配置，一站式 API 自动化测试": "API、ケース、レポート、設定を一元管理するAPI自動テスト環境",
        "📡 接口信息": "📡 API情報", "已识别接口数量": "検出済みエンドポイント", "📋 用例信息": "📋 テストケース",
        "已生成用例总数": "生成済みケース", "📊 执行报告": "📊 テストレポート", "上次执行通过率": "前回の合格率",
        "🧠 项目上下文": "🧠 プロジェクトコンテキスト", "⚙️ 项目配置": "⚙️ プロジェクト設定", "▶️ 快速执行": "▶️ クイック実行",
        "跳转到用例页面执行测试": "ケースページを開いてテストを実行", "新建项目": "新規プロジェクト", "未设置": "未設定", "未配置": "未設定",
        "来源": "ソース", "来源类型": "ソース種別", "本地文件": "ローカルファイル", "选择本地文档": "ローカルドキュメントを選択",
        "接口文档 URL": "APIドキュメントURL", "方法": "メソッド", "路径": "パス", "暂无接口": "エンドポイントはまだありません",
        "参数 JSON": "パラメータJSON", "请求体": "リクエスト本文", "请求体类型": "本文タイプ", "无请求体": "本文なし",
        "表单": "フォーム", "Multipart 表单": "Multipartフォーム", "文件路径": "ファイルパス", "字段结构 / 示例": "フィールド構造／例",
        "选择本地文件": "ローカルファイルを選択", "目标接口": "対象エンドポイント", "补充场景说明": "追加シナリオ",
        "最多生成条数": "最大生成数", "开始补充": "ケースを追加", "执行冒烟用例": "スモークケースを実行", "执行全量用例": "全ケースを実行",
        "任务名称": "タスク名", "执行时间": "実行時刻", "执行范围": "実行範囲", "全量用例": "全ケース",
        "重复方式": "繰り返し", "每天": "毎日", "单次": "1回", "新增定时任务": "スケジュールタスク追加",
        "暂无定时任务": "スケジュールタスクはありません", "添加定时任务": "スケジュールタスクを追加", "用例名称": "ケース名",
        "用例等级": "優先度", "上次执行时间": "前回実行", "上次执行结果": "前回結果", "暂无用例": "ケースはまだありません",
        "报告标题": "レポート名", "时间": "時刻", "执行用例条数": "実行ケース数", "暂无报告": "レポートはまだありません",
        "业务规则": "ビジネスルール", "经验候选": "ナレッジ候補", "待确认": "確認待ち", "待复核": "要レビュー",
        "冲突裁决": "競合の判定", "审计日志": "監査ログ", "暂无上下文经验": "プロジェクトナレッジはありません",
        "保存配置": "設定を保存", "主控模型": "プライマリモデル", "角色": "ロール", "模型": "モデル", "提供者": "プロバイダー",
        "状态": "状態", "操作": "操作", "启用状态": "有効", "总开关": "マスタースイッチ", "推荐": "推奨",
        "当前运行状态": "現在の実行状態", "运行审计": "実行監査", "高级参数改用 JSON 配置": "詳細設定はJSONで構成",
        "测试准备模型": "テスト準備モデル", "复盘分析模型": "振り返り分析モデル", "为空时复用主控模型": "未設定時はプライマリモデルを使用",
        "必填，作为默认降级模型": "必須。既定のフォールバックモデルとして使用", "提供者": "プロバイダー", "工具调用": "ツール呼び出し",
        "原生工具协议": "ネイティブツールプロトコル", "测试": "テスト", "身份与工具隔离": "ロールとツールの分離",
        "本地编译与门禁": "ローカルコンパイルと品質ゲート", "用例总数": "ケース総数", "当前用例文件": "現在のケースファイル",
        "契约规则，不是用例数": "契約ルール数（ケース数ではありません）", "已覆盖": "カバー済み", "含外部能力依赖项": "外部機能依存を含む",
        "当前可直接运行": "現在実行可能", "外部依赖": "外部依存", "需项目方提供，不伪造为失败": "プロジェクト側が提供。疑似失敗にはしません",
        "缺失": "不足", "生成门禁会阻止交付": "生成ゲートが提供を停止", "查看规则—用例覆盖明细": "ルールとケースのカバレッジを表示",
        "规则 ID": "ルールID", "接口": "エンドポイント", "业务场景": "ビジネスシナリオ", "处置": "処置", "项目方需提供": "プロジェクト側の提供項目",
        "控制大模型如何以受限身份、工具和本地门禁完成接口识别、用例生成及报告分析。页面只保留运行链路选择，高级参数统一在项目 JSON 中维护。": "制限されたロール、ツール、ローカル品質ゲートを使って、API検出・ケース生成・レポート分析を行う方法を制御します。詳細設定はプロジェクトJSONで管理します。",
        "不同任务只开放对应角色允许的数据读取和提交工具。": "各タスクでは、ロールに許可されたデータ参照と送信ツールのみを公開します。",
        "模型提交语义结果，框架负责格式编译、校验和质量拦截。": "モデルは意味的な結果を送信し、フレームワークが形式変換・検証・品質ゲートを行います。",
        "记录角色、模型、Token、工具调用、上下文恢复和证据数量。": "ロール、モデル、トークン、ツール呼び出し、コンテキスト復元、証拠数を記録します。",
    }
)

_FR.update(
    {
        "编辑接口": "Modifier le point de terminaison", "确认删除": "Confirmer la suppression", "确认删除接口": "Supprimer le point de terminaison",
        "编辑用例": "Modifier le cas", "删除用例": "Supprimer le cas", "确认删除用例": "Supprimer le cas", "保存修改": "Enregistrer les modifications",
        "优先级": "Priorité", "设计方法": "Méthode de conception", "风险": "Risque", "可信契约覆盖": "Couverture du contrat fiable",
        "前置条件": "Préconditions", "用例步骤": "Étapes du cas", "预期结果": "Résultat attendu", "请求数据": "Données de requête",
        "断言列表": "Assertions", "前置准备步骤": "Étapes de préparation", "链路步骤": "Étapes de dépendance", "清理步骤": "Étapes de nettoyage",
        "AI 生成依据与经验": "Justificatifs et connaissances de génération IA", "可执行": "Exécutable", "不可执行": "Non exécutable",
        "外部能力已接入，可执行": "Capacité externe connectée ; exécutable", "负向用例": "Cas négatif",
        "标签": "Étiquettes", "参数": "Paramètres", "响应": "Réponses", "接口描述": "Description du point de terminaison",
        "鉴权要求": "Exigences d’authentification", "弃用状态": "État d’obsolescence", "已弃用": "Obsolète", "正常": "Actif", "趋势概览": "Aperçu des tendances",
        "管理接口、用例、报告与配置，一站式 API 自动化测试": "Gérez les API, cas, rapports et paramètres dans un espace d’automatisation unique",
        "📡 接口信息": "📡 Informations API", "已识别接口数量": "Points de terminaison détectés", "📋 用例信息": "📋 Cas de test",
        "已生成用例总数": "Cas générés", "📊 执行报告": "📊 Rapports de test", "上次执行通过率": "Taux de réussite précédent",
        "🧠 项目上下文": "🧠 Contexte du projet", "⚙️ 项目配置": "⚙️ Paramètres du projet", "▶️ 快速执行": "▶️ Exécution rapide",
        "跳转到用例页面执行测试": "Ouvrir la page des cas pour exécuter les tests", "新建项目": "Nouveau projet", "未设置": "Non défini", "未配置": "Non configuré",
        "来源": "Source", "来源类型": "Type de source", "本地文件": "Fichier local", "选择本地文档": "Choisir un document local",
        "接口文档 URL": "URL de la documentation API", "方法": "Méthode", "路径": "Chemin", "暂无接口": "Aucun point de terminaison",
        "参数 JSON": "Paramètres JSON", "请求体": "Corps de requête", "请求体类型": "Type du corps", "无请求体": "Aucun corps",
        "表单": "Formulaire", "Multipart 表单": "Formulaire multipart", "文件路径": "Chemin du fichier", "字段结构 / 示例": "Structure des champs / exemple",
        "选择本地文件": "Choisir un fichier local", "目标接口": "Point de terminaison cible", "补充场景说明": "Scénario supplémentaire",
        "最多生成条数": "Nombre maximal de cas", "开始补充": "Ajouter les cas", "执行冒烟用例": "Exécuter les cas smoke", "执行全量用例": "Exécuter tous les cas",
        "任务名称": "Nom de la tâche", "执行时间": "Heure d’exécution", "执行范围": "Portée d’exécution", "全量用例": "Tous les cas",
        "重复方式": "Récurrence", "每天": "Tous les jours", "单次": "Une fois", "新增定时任务": "Ajouter une tâche planifiée",
        "暂无定时任务": "Aucune tâche planifiée", "添加定时任务": "Ajouter la tâche", "用例名称": "Nom du cas",
        "用例等级": "Priorité", "上次执行时间": "Dernière exécution", "上次执行结果": "Dernier résultat", "暂无用例": "Aucun cas",
        "时间": "Heure", "执行用例条数": "Cas exécutés", "暂无报告": "Aucun rapport",
        "业务规则": "Règles métier", "经验候选": "Connaissances candidates", "待确认": "En attente de confirmation", "待复核": "À réviser",
        "冲突裁决": "Décisions de conflit", "审计日志": "Journal d’audit", "暂无上下文经验": "Aucune connaissance de projet",
        "保存配置": "Enregistrer les paramètres", "主控模型": "Modèle principal", "角色": "Rôle", "模型": "Modèle", "提供者": "Fournisseur",
        "状态": "État", "操作": "Actions", "启用状态": "Activé", "总开关": "Interrupteur principal", "推荐": "Recommandé",
        "当前运行状态": "État d’exécution actuel", "运行审计": "Audit d’exécution", "高级参数改用 JSON 配置": "Paramètres avancés dans le JSON",
        "测试准备模型": "Modèle de préparation des tests", "复盘分析模型": "Modèle de rétrospective", "为空时复用主控模型": "Utilise le modèle principal si vide",
        "必填，作为默认降级模型": "Obligatoire ; sert de modèle de secours", "提供者": "Fournisseur", "工具调用": "Appels d’outils",
        "原生工具协议": "Protocole d’outils natif", "测试": "Tester", "身份与工具隔离": "Isolation des rôles et des outils",
        "本地编译与门禁": "Compilation locale et contrôles qualité", "用例总数": "Nombre total de cas", "当前用例文件": "Fichier de cas actuel",
        "契约规则，不是用例数": "Règles du contrat, pas nombre de cas", "已覆盖": "Couvert", "含外部能力依赖项": "Inclut les dépendances externes",
        "当前可直接运行": "Exécutable maintenant", "外部依赖": "Dépendances externes", "需项目方提供，不伪造为失败": "À fournir par le projet ; aucun faux échec",
        "缺失": "Manquant", "生成门禁会阻止交付": "Le contrôle de génération bloque la livraison", "查看规则—用例覆盖明细": "Voir la couverture règles–cas",
        "规则 ID": "ID de règle", "接口": "Point de terminaison", "业务场景": "Scénario métier", "处置": "Traitement", "项目方需提供": "Requis du projet",
        "控制大模型如何以受限身份、工具和本地门禁完成接口识别、用例生成及报告分析。页面只保留运行链路选择，高级参数统一在项目 JSON 中维护。": "Définit comment les rôles limités, les outils et les contrôles locaux réalisent la découverte, la génération des cas et l’analyse des rapports. Les paramètres avancés sont gérés dans le JSON du projet.",
        "不同任务只开放对应角色允许的数据读取和提交工具。": "Chaque tâche n’expose que les outils de lecture et d’envoi autorisés pour son rôle.",
        "模型提交语义结果，框架负责格式编译、校验和质量拦截。": "Les modèles envoient des résultats sémantiques ; le framework compile, valide et applique les contrôles qualité.",
        "记录角色、模型、Token、工具调用、上下文恢复和证据数量。": "Enregistre les rôles, modèles, jetons, appels d’outils, restaurations de contexte et preuves.",
    }
)

_RU.update(
    {
        "编辑接口": "Изменить конечную точку", "确认删除": "Подтвердить удаление", "确认删除接口": "Удалить конечную точку",
        "编辑用例": "Изменить сценарий", "删除用例": "Удалить сценарий", "确认删除用例": "Удалить сценарий", "保存修改": "Сохранить изменения",
        "优先级": "Приоритет", "设计方法": "Метод проектирования", "风险": "Риск", "可信契约覆盖": "Покрытие доверенного контракта",
        "前置条件": "Предварительные условия", "用例步骤": "Шаги сценария", "预期结果": "Ожидаемый результат", "请求数据": "Данные запроса",
        "断言列表": "Проверки", "前置准备步骤": "Шаги подготовки", "链路步骤": "Шаги зависимостей", "清理步骤": "Шаги очистки",
        "AI 生成依据与经验": "Обоснование и знания генерации ИИ", "可执行": "Можно выполнить", "不可执行": "Нельзя выполнить",
        "外部能力已接入，可执行": "Внешняя возможность подключена; можно выполнить", "负向用例": "Негативный сценарий",
        "标签": "Теги", "参数": "Параметры", "响应": "Ответы", "接口描述": "Описание конечной точки",
        "鉴权要求": "Требования аутентификации", "弃用状态": "Статус устаревания", "已弃用": "Устарело", "正常": "Активно", "趋势概览": "Обзор тенденций",
        "管理接口、用例、报告与配置，一站式 API 自动化测试": "Управляйте API, сценариями, отчётами и настройками в единой среде автоматизации",
        "📡 接口信息": "📡 Информация об API", "已识别接口数量": "Обнаружено конечных точек", "📋 用例信息": "📋 Тестовые сценарии",
        "已生成用例总数": "Создано сценариев", "📊 执行报告": "📊 Отчёты о тестировании", "上次执行通过率": "Успешность прошлого запуска",
        "🧠 项目上下文": "🧠 Контекст проекта", "⚙️ 项目配置": "⚙️ Настройки проекта", "▶️ 快速执行": "▶️ Быстрый запуск",
        "跳转到用例页面执行测试": "Открыть страницу сценариев для запуска тестов", "新建项目": "Новый проект", "未设置": "Не задано", "未配置": "Не настроено",
        "来源": "Источник", "来源类型": "Тип источника", "本地文件": "Локальный файл", "选择本地文档": "Выбрать локальный документ",
        "接口文档 URL": "URL документации API", "方法": "Метод", "路径": "Путь", "暂无接口": "Конечных точек пока нет",
        "参数 JSON": "Параметры JSON", "请求体": "Тело запроса", "请求体类型": "Тип тела", "无请求体": "Без тела запроса",
        "表单": "Форма", "Multipart 表单": "Форма multipart", "文件路径": "Путь к файлу", "字段结构 / 示例": "Структура полей / пример",
        "选择本地文件": "Выбрать локальный файл", "目标接口": "Целевая конечная точка", "补充场景说明": "Дополнительный сценарий",
        "最多生成条数": "Максимум сценариев", "开始补充": "Добавить сценарии", "执行冒烟用例": "Запустить smoke-сценарии", "执行全量用例": "Запустить все сценарии",
        "任务名称": "Название задачи", "执行时间": "Время запуска", "执行范围": "Область выполнения", "全量用例": "Все сценарии",
        "重复方式": "Повторение", "每天": "Ежедневно", "单次": "Один раз", "新增定时任务": "Добавить задачу по расписанию",
        "暂无定时任务": "Задач по расписанию нет", "添加定时任务": "Добавить задачу", "用例名称": "Название сценария",
        "用例等级": "Приоритет", "上次执行时间": "Последний запуск", "上次执行结果": "Последний результат", "暂无用例": "Сценариев пока нет",
        "时间": "Время", "执行用例条数": "Выполнено сценариев", "暂无报告": "Отчётов пока нет",
        "业务规则": "Бизнес-правила", "经验候选": "Кандидаты знаний", "待确认": "Ожидает подтверждения", "待复核": "Требует проверки",
        "冲突裁决": "Решения конфликтов", "审计日志": "Журнал аудита", "暂无上下文经验": "Знаний проекта пока нет",
        "保存配置": "Сохранить настройки", "主控模型": "Основная модель", "角色": "Роль", "模型": "Модель", "提供者": "Провайдер",
        "状态": "Состояние", "操作": "Действия", "启用状态": "Включено", "总开关": "Главный переключатель", "推荐": "Рекомендуется",
        "当前运行状态": "Текущее состояние", "运行审计": "Аудит выполнения", "高级参数改用 JSON 配置": "Расширенные настройки в JSON",
        "测试准备模型": "Модель подготовки тестов", "复盘分析模型": "Модель ретроспективы", "为空时复用主控模型": "Если не задано, используется основная модель",
        "必填，作为默认降级模型": "Обязательно; используется как резервная модель", "提供者": "Провайдер", "工具调用": "Вызовы инструментов",
        "原生工具协议": "Нативный протокол инструментов", "测试": "Проверить", "身份与工具隔离": "Изоляция ролей и инструментов",
        "本地编译与门禁": "Локальная компиляция и контроль качества", "用例总数": "Всего сценариев", "当前用例文件": "Текущий файл сценариев",
        "契约规则，不是用例数": "Правила контракта, не число сценариев", "已覆盖": "Покрыто", "含外部能力依赖项": "Включая внешние зависимости",
        "当前可直接运行": "Можно запустить сейчас", "外部依赖": "Внешние зависимости", "需项目方提供，不伪造为失败": "Предоставляет проект; ложная ошибка не создаётся",
        "缺失": "Отсутствует", "生成门禁会阻止交付": "Контроль генерации блокирует выдачу", "查看规则—用例覆盖明细": "Показать покрытие правил сценариями",
        "规则 ID": "ID правила", "接口": "Конечная точка", "业务场景": "Бизнес-сценарий", "处置": "Обработка", "项目方需提供": "Требуется от проекта",
        "控制大模型如何以受限身份、工具和本地门禁完成接口识别、用例生成及报告分析。页面只保留运行链路选择，高级参数统一在项目 JSON 中维护。": "Определяет, как ограниченные роли, инструменты и локальные проверки выполняют обнаружение API, генерацию сценариев и анализ отчётов. Расширенные настройки хранятся в JSON проекта.",
        "不同任务只开放对应角色允许的数据读取和提交工具。": "Каждая задача предоставляет только разрешённые для её роли инструменты чтения и отправки данных.",
        "模型提交语义结果，框架负责格式编译、校验和质量拦截。": "Модели отправляют семантические результаты, а фреймворк компилирует формат, проверяет и применяет контроль качества.",
        "记录角色、模型、Token、工具调用、上下文恢复和证据数量。": "Записывает роли, модели, токены, вызовы инструментов, восстановление контекста и количество доказательств.",
    }
)

_JA.update(
    {
        "AI 提取后等待人工确认": "AI抽出後に人の確認を待機",
        "API Key 或环境变量名": "APIキーまたは環境変数名",
        "Agent 模式": "Agentモード",
        "HTTP 提供者可使用环境变量，例如": "HTTPプロバイダーでは環境変数を使用できます。例：",
        "Legacy 模式": "Legacyモード",
        "Mock 服务用于替代被测系统依赖的上游接口、构造错误响应或验证重试逻辑； 不会替换被测接口本身，也不参与断言判定。": "Mockサービスは、テスト対象が依存する上流APIの代替、エラー応答の生成、再試行ロジックの検証に使用します。テスト対象API自体を置き換えず、アサーション判定にも関与しません。",
        "Mock 服务绑定的网络地址。一般保持": "Mockサービスをバインドするアドレス。通常は",
        "Mock 路由 JSON": "MockルートJSON",
        "Provider 支持原生工具调用": "プロバイダーはネイティブツール呼び出しに対応",
        "Web 页面只读展示运行架构；模式切换仅允许通过项目 JSON 完成。": "Web画面では実行構成を読み取り専用で表示します。モード切替はプロジェクトJSONでのみ行えます。",
        "模拟上游用户服务异常": "上流ユーザーサービス障害をシミュレート",
        "pending 经验不会自动注入；确认后才会参与后续生成和分析。": "pendingのナレッジは自動注入されません。確認後に生成と分析へ使用されます。",
        "。 运行中保存的新配置将在关闭并重新开启后生效；也可以单独运行": "。実行中に保存した設定はリスナーの再起動後に反映されます。単独で実行することもできます：",
        "上一页": "前へ", "下一页": "次へ", "上下文保护": "コンテキスト保護", "上下文恢复": "コンテキスト復元",
        "下的恢复水位、目标水位、熔断和安全余量。": "配下の復元しきい値、目標水位、サーキットブレーカー、安全余裕。",
        "主控模型（master）在用例生成和报告分析后自动进行质量审查，输出结构化裁决。低置信裁决自动进入人工确认。": "プライマリモデル（master）はケース生成とレポート分析後に品質レビューを行い、構造化された判定を出力します。低信頼の判定は人の確認へ送られます。",
        "产出/审计轮数": "生成／監査ラウンド", "产物": "成果物",
        "任务会在后台继续执行。你可以关闭此提示并查看其它功能；同类任务完成前不能重复发起。": "タスクはバックグラウンドで続行します。この通知は閉じられますが、同種のタスクは完了まで再実行できません。",
        "优先级筛选（逗号分隔，可选）": "優先度フィルター（カンマ区切り・任意）",
        "低置信度人工确认": "低信頼度の人による確認", "低置信度裁决不自动生效，转入人工确认。": "低信頼の判定は自動適用せず、人の確認へ送ります。",
        "作用": "用途", "依赖": "依存関係", "依赖链路": "依存関係チェーン",
        "便于识别的路由名称": "識別しやすいルート名", "保存外部测试能力": "外部テスト機能を保存", "保存证据": "保存済み証拠",
        "保存质量审计配置": "品質レビュー設定を保存", "修改主控模型": "プライマリモデルを編集", "修改接口文档来源": "APIドキュメントソースを編集",
        "修改测试准备模型": "テスト準備モデルを編集", "修改复盘分析模型": "振り返り分析モデルを編集", "候选轮数": "候補ラウンド",
        "值": "値", "健康检查：": "ヘルスチェック：", "全部经验": "すべてのナレッジ",
        "关闭后暂停全部主控治理流程。": "無効にすると、すべてのガバナンス処理を停止します。", "兼容回滚": "互換フォールバック",
        "冒烟用例（happy_path + 链路）": "スモークケース（happy_path＋依存チェーン）", "冲突关系数量，不是经验数量": "ナレッジ数ではなく競合関係数",
        "决策": "判定", "准备/清理接口；执行过程不调用大模型。": "準備／クリーンアップAPI。実行時にモデルは呼び出しません。",
        "创建后会在 projects 目录下生成独立的接口、用例、报告和上下文数据。": "作成すると、projectsディレクトリに独立したAPI、ケース、レポート、コンテキストデータを生成します。",
        "单批经验候选数": "バッチごとのナレッジ候補数", "单模型审计最多尝试": "レビューモデルごとの最大試行回数",
        "单次请求体上限（字节）": "1リクエストの本文上限（バイト）", "及": "および", "可填写 1–65535；填写": "1～65535を入力できます。",
        "可选参数": "任意パラメータ", "可选的 Query、Header 或 JSON 请求条件": "任意のQuery、Header、JSON条件",
        "可靠性最低分": "信頼性の最低スコア", "后台任务正在执行，请稍作等待。": "バックグラウンドタスクを実行中です。お待ちください。",
        "唯一模型": "一意なモデル", "固定准入规则：全部唯一模型必须完成；存在有证据的 critical 问题直接否决； 四维权重为可靠性 40%、完整性 30%、合理性 20%、非冗余性 10%。": "固定の合格規則：すべての一意なモデルが完了すること。証拠のあるcritical問題は却下します。重みは信頼性40%、完全性30%、妥当性20%、非冗長性10%です。",
        "固定测试数据和": "固定テストデータと", "在内存中保留最近多少条 Mock 请求，范围 1–5000；超过后自动移除最早的记录。": "直近のMockリクエストを1～5000件メモリに保持し、上限超過時は古い記録から削除します。",
        "失败模式": "失敗パターン", "完整性最低分": "完全性の最低スコア", "审查覆盖计划及最终用例，并在需要时定向修订。": "カバレッジ計画と最終ケースをレビューし、必要に応じて修正します。",
        "尚未配置项目方外部测试能力": "プロジェクト側の外部テスト機能は未設定", "已启用": "有効", "已归档": "アーカイブ済み",
        "已忽略": "無視済み", "已知问题": "既知の問題", "已解决": "解決済み", "已配置路由": "設定済みルート", "已验证": "検証済み",
        "平均分门槛（严格高于）": "平均スコアしきい値（超える必要あり）", "并行审计": "並列レビュー",
        "开启后报告生成会继续串行执行冲突、报告和经验治理；默认关闭以避免多次模型调用阻塞报告。": "有効にすると、レポート生成後に競合・レポート・ナレッジのガバナンスを順番に実行します。複数のモデル呼び出しでレポートが遅延しないよう既定では無効です。",
        "当前全部使用 Agent Runtime": "すべての処理でAgent Runtimeを使用中",
        "当前接口识别产物尚未形成可测试业务规则目录；重新识别接口后，框架会在这里展示规则到用例的完整覆盖血缘。": "現在のAPI検出結果にはテスト可能なビジネスルール一覧がありません。再検出後、ルールからケースまでのカバレッジを表示します。",
        "当前项目累计保存的经验总数": "このプロジェクトに保存されたナレッジ総数", "待裁决冲突": "判定待ちの競合",
        "必须填写 JSON 数组。数组中的每个对象代表一条 Mock 路由，按照从上到下的顺序匹配请求。": "JSON配列を入力してください。各オブジェクトが1つのMockルートを表し、上から順に照合します。",
        "执行 happy_path 和 dependency_chain 中可运行用例": "happy_pathとdependency_chainの実行可能ケースを実行", "执行动作": "アクション",
        "执行所有 runnable=true 的用例": "runnable=trueのすべてのケースを実行", "执行验证通过的事实": "実行で検証済みの事実",
        "批处理数量、语义修订次数和上下文恢复水位不再通过 Web 修改，避免误调导致调用次数、成本或稳定性异常。": "バッチ数、意味修正回数、コンテキスト復元しきい値はWebでは変更できません。誤設定による呼び出し回数・コスト・安定性の問題を防ぎます。",
        "批次与修订": "バッチと修正", "报告后同步治理": "レポート後の同期ガバナンス", "报告级": "レポート単位", "报告质量审查": "レポート品質レビュー",
        "按任务分配受限角色，通过多轮工具读取证据并提交结构化结果，再由本地编译器和质量门禁校验；运行过程可审计、可恢复。": "タスクごとに制限ロールを割り当て、複数回のツール操作で証拠を読み取り、構造化結果を提出します。ローカルコンパイラーと品質ゲートが検証し、実行は監査・復元可能です。",
        "按配置顺序匹配": "設定順に照合", "接口 Mock": "API Mock", "接口变更后需要处理": "API変更後に対応が必要", "接口级": "エンドポイント単位",
        "接口识别、用例生成、报告分析、治理和用例维护均使用推荐的受限角色与工具链。": "API検出、ケース生成、レポート分析、ガバナンス、ケース保守は推奨の制限ロールとツールチェーンを使用します。",
        "描述": "説明", "提供者 JSON": "プロバイダーJSON", "数据依赖": "データ依存", "断言模式": "アサーションパターン", "新增自定义策略": "カスタム戦略を追加",
        "时由系统临时分配一个空闲端口。": "を指定すると、空きポートを自動割り当てします。", "是否启用该路由，可省略": "ルートを有効にするか。省略可能",
        "暂无 Agent 运行记录": "Agent実行記録はありません", "暂无审计日志": "監査ログはありません", "暂无待合并相似经验": "マージ待ちの類似ナレッジはありません",
        "暂无待裁决疑似冲突": "判定待ちの競合候補はありません", "暂无自定义策略": "カスタム戦略はありません", "暂无质量审计记录": "品質レビュー記録はありません",
        "最终分": "最終スコア", "最近 Agent 运行审计": "最近のAgent実行監査", "最近质量审计": "最近の品質レビュー",
        "未配置大模型服务 · 生成与执行策略": "モデルサービス未設定・生成／実行戦略", "查看可直接修改的路由 JSON 示例": "編集可能なルートJSON例を表示",
        "标签/条件": "タグ／条件", "标签筛选（逗号分隔，可选）": "タグフィルター（カンマ区切り・任意）",
        "核对报告结论、归因和建议是否与执行结果一致。": "レポートの結論、原因、提案が実行結果と一致するか確認します。",
        "框架只负责调用项目方提供的能力。支持": "フレームワークはプロジェクト側が提供する機能の呼び出しのみを担当します。対応：",
        "模型最大分差": "モデル間の最大スコア差", "模拟上游服务异常": "上流サービス障害をシミュレート", "正常场景": "正常系",
        "每个产物由配置中的唯一模型分别审计。唯一模型按 provider、规范化 base_url 和 model 去重； 每个模型票权相同，使用独立的 quality_reviewer 身份和全新上下文。": "各成果物は設定された一意なモデルで個別にレビューします。provider、正規化base_url、modelで重複排除し、各モデルは同じ票数、独立したquality_reviewerロール、新しいコンテキストを使用します。",
        "每轮主控治理处理的候选上限，范围 1–100。": "ガバナンス1ラウンドで処理する候補上限（1～100）。", "治理总开关": "ガバナンスのマスタースイッチ",
        "测试用例": "テストケース", "用于生成请求 Body、负向用例和执行时的默认请求内容": "リクエスト本文、ネガティブケース、実行時の既定リクエスト生成に使用",
        "用例级": "ケース単位", "用例编号 ▴": "ケースID ▴", "用例质量审查": "ケース品質レビュー", "由当前 Web 进程管理": "現在のWebプロセスが管理",
        "疑似冲突裁决": "競合候補の判定", "监听地址": "バインドアドレス", "监听端口": "待受ポート", "相似合并": "類似項目のマージ",
        "相似经验合并": "類似ナレッジのマージ", "示例": "例", "策略": "戦略", "策略名称": "戦略名",
        "管理 AI 从用例、报告和人工修正中沉淀的可复用经验。": "ケース、レポート、人による修正からAIが学習した再利用可能なナレッジを管理します。",
        "类型错误": "型エラー", "经验候选治理": "ナレッジ候補ガバナンス",
        "绕过 Agent Runtime，使用旧版直接提示词和结果解析链路；仅在模型不兼容工具调用或新版链路异常时临时使用。": "Agent Runtimeを迂回し、旧版の直接プロンプトと結果解析を使用します。モデルがツール呼び出しに非対応、または新経路に障害がある場合の一時的な互換用です。",
        "编辑外部测试能力配置": "外部テスト機能設定を編集", "能力": "機能", "自动匹配 / 全部接口": "自動照合／すべてのエンドポイント", "自定义策略": "カスタム戦略",
        "补充用例": "ケースを追加", "裁决待确认经验的创建、合并、拒绝或冲突状态。": "確認待ちナレッジの作成、マージ、却下、競合状態を判定します。",
        "规则引擎先发现疑似冲突；配置分析模型后会由 AI 复核语义，最终仍由人工裁决。": "ルールエンジンが競合候補を検出し、分析モデル設定時はAIが意味を再確認します。最終判断は人が行います。",
        "计划执行时间": "予定実行時刻", "记录上下文确认、编辑、注入和提取等关键操作。": "コンテキストの確認、編集、注入、抽出などの重要操作を記録します。",
        "语义相近但未完全重复的经验需要人工确认是否合并。": "意味が近いものの完全一致しないナレッジは、人がマージ可否を確認します。",
        "说明": "説明", "请求记录保留条数": "リクエスト履歴の保持数", "请求路径；支持": "リクエストパス。対応：", "调用超时（秒）": "タイムアウト（秒）",
        "趋势发现": "傾向の検出", "路径参数异常": "パスパラメータエラー", "路由字段": "ルートフィールド", "边界值": "境界値",
        "运行链路回滚": "実行経路フォールバック", "返回的状态码、响应头、响应体和延迟": "返却するステータス、ヘッダー、本文、遅延",
        "这里只展示运行结果，不属于配置项。": "ここには実行結果のみを表示し、設定項目ではありません。", "配置地址": "設定済みアドレス", "配置文件：": "設定ファイル：",
        "配置项": "設定項目", "限制 Mock 接收的单个请求体大小，超出后返回 413。默认 1000000 字节，约为 1 MB。": "Mockが受け取る1リクエストの本文サイズを制限し、超過時は413を返します。既定値は約1MBです。",
        "隐藏": "非表示", "需要匹配的 HTTP 方法": "照合するHTTPメソッド", "项目根目录/iatest.json": "<project-root>/iatest.json", "项目级": "プロジェクト単位",
        "默认仅本机访问": "既定ではローカルのみ", "默认策略": "既定戦略", "，故障回滚时临时改为": "。障害時は一時的に",
        "，表示仅本机可以访问。": "。ローカルホストからのみアクセスできます。", "，请求记录：": "、リクエスト履歴：", "；密钥不要直接写入配置。": "。シークレットを設定へ直接保存しないでください。",
        "；正常值为": "。通常値：",
    }
)

_FR.update(
    {
        "AI 提取后等待人工确认": "Extrait par l’IA, en attente de confirmation humaine",
        "API Key 或环境变量名": "Clé API ou nom de variable d’environnement",
        "Agent 模式": "Mode Agent", "HTTP 提供者可使用环境变量，例如": "Les fournisseurs HTTP peuvent utiliser des variables d’environnement, par exemple",
        "Legacy 模式": "Mode Legacy",
        "Mock 服务用于替代被测系统依赖的上游接口、构造错误响应或验证重试逻辑； 不会替换被测接口本身，也不参与断言判定。": "Le service Mock remplace les API amont, produit des réponses d’erreur et vérifie les nouvelles tentatives. Il ne remplace jamais l’API testée et n’évalue pas les assertions.",
        "Mock 服务绑定的网络地址。一般保持": "Adresse réseau du service Mock. Conservez généralement",
        "Mock 路由 JSON": "Routes Mock JSON", "Provider 支持原生工具调用": "Le fournisseur prend en charge les appels d’outils natifs",
        "Web 页面只读展示运行架构；模式切换仅允许通过项目 JSON 完成。": "La page Web affiche l’architecture d’exécution en lecture seule. Le mode ne peut être changé que dans le JSON du projet.",
        "模拟上游用户服务异常": "Simuler une panne du service utilisateur amont",
        "pending 经验不会自动注入；确认后才会参与后续生成和分析。": "Les connaissances pending ne sont pas injectées automatiquement. Elles seront utilisées après confirmation.",
        "。 运行中保存的新配置将在关闭并重新开启后生效；也可以单独运行": ". Les modifications prennent effet après le redémarrage de l’écouteur ; vous pouvez aussi exécuter",
        "上一页": "Précédent", "下一页": "Suivant", "上下文保护": "Protection du contexte", "上下文恢复": "Restauration du contexte",
        "下的恢复水位、目标水位、熔断和安全余量。": "pour les seuils de restauration, la cible, le disjoncteur et la marge de sécurité.",
        "主控模型（master）在用例生成和报告分析后自动进行质量审查，输出结构化裁决。低置信裁决自动进入人工确认。": "Le modèle principal (master) vérifie la qualité après la génération et l’analyse des rapports. Les décisions peu fiables passent en confirmation humaine.",
        "产出/审计轮数": "Cycles de production / audit", "产物": "Livrable",
        "任务会在后台继续执行。你可以关闭此提示并查看其它功能；同类任务完成前不能重复发起。": "La tâche continue en arrière-plan. Vous pouvez fermer ce message ; une tâche identique ne pourra pas démarrer avant sa fin.",
        "优先级筛选（逗号分隔，可选）": "Filtre de priorité (séparé par des virgules, facultatif)",
        "低置信度人工确认": "Confirmation humaine des faibles confiances", "低置信度裁决不自动生效，转入人工确认。": "Les décisions peu fiables ne sont pas appliquées automatiquement et passent en confirmation humaine.",
        "作用": "Objectif", "依赖": "Dépendances", "依赖链路": "Chaîne de dépendances", "便于识别的路由名称": "Nom de route facile à identifier",
        "保存外部测试能力": "Enregistrer la capacité de test externe", "保存证据": "Preuves enregistrées", "保存质量审计配置": "Enregistrer les paramètres de revue qualité",
        "修改主控模型": "Modifier le modèle principal", "修改接口文档来源": "Modifier la source de documentation API", "修改测试准备模型": "Modifier le modèle de préparation",
        "修改复盘分析模型": "Modifier le modèle de rétrospective", "候选轮数": "Cycles de candidats", "值": "Valeur", "健康检查：": "Contrôle de santé :", "全部经验": "Toutes les connaissances",
        "关闭后暂停全部主控治理流程。": "La désactivation suspend tous les processus de gouvernance.", "兼容回滚": "Repli de compatibilité",
        "冒烟用例（happy_path + 链路）": "Cas smoke (happy_path + dépendances)", "冲突关系数量，不是经验数量": "Nombre de relations conflictuelles, pas de connaissances",
        "决策": "Décision", "准备/清理接口；执行过程不调用大模型。": "API de préparation/nettoyage ; aucun modèle n’est appelé pendant l’exécution.",
        "创建后会在 projects 目录下生成独立的接口、用例、报告和上下文数据。": "Crée des API, cas, rapports et données de contexte isolés dans le répertoire projects.",
        "单批经验候选数": "Connaissances candidates par lot", "单模型审计最多尝试": "Tentatives maximales par modèle de revue",
        "单次请求体上限（字节）": "Limite du corps par requête (octets)", "及": "et", "可填写 1–65535；填写": "Saisissez une valeur de 1 à 65535 ; saisissez",
        "可选参数": "Paramètres facultatifs", "可选的 Query、Header 或 JSON 请求条件": "Conditions Query, Header ou JSON facultatives",
        "可靠性最低分": "Score minimal de fiabilité", "后台任务正在执行，请稍作等待。": "Une tâche s’exécute en arrière-plan. Veuillez patienter.",
        "唯一模型": "Modèles uniques",
        "固定准入规则：全部唯一模型必须完成；存在有证据的 critical 问题直接否决； 四维权重为可靠性 40%、完整性 30%、合理性 20%、非冗余性 10%。": "Règles d’admission fixes : tous les modèles uniques doivent terminer ; un problème critical étayé bloque la livraison. Pondérations : fiabilité 40 %, exhaustivité 30 %, cohérence 20 %, non-redondance 10 %.",
        "固定测试数据和": "données de test fixes et", "在内存中保留最近多少条 Mock 请求，范围 1–5000；超过后自动移除最早的记录。": "Conserve en mémoire les 1 à 5000 dernières requêtes Mock et supprime les plus anciennes au-delà de la limite.",
        "失败模式": "Schéma d’échec", "完整性最低分": "Score minimal d’exhaustivité", "审查覆盖计划及最终用例，并在需要时定向修订。": "Vérifie le plan de couverture et les cas finaux, puis les corrige si nécessaire.",
        "尚未配置项目方外部测试能力": "Aucune capacité de test externe configurée", "已启用": "Activé", "已归档": "Archivé", "已忽略": "Ignoré",
        "已知问题": "Problème connu", "已解决": "Résolu", "已配置路由": "Routes configurées", "已验证": "Vérifié",
        "平均分门槛（严格高于）": "Seuil du score moyen (strictement supérieur)", "并行审计": "Revue parallèle",
        "开启后报告生成会继续串行执行冲突、报告和经验治理；默认关闭以避免多次模型调用阻塞报告。": "Si activé, la génération du rapport enchaîne les gouvernances des conflits, du rapport et des connaissances. Désactivé par défaut pour éviter de bloquer le rapport par plusieurs appels de modèle.",
        "当前全部使用 Agent Runtime": "Tous les processus utilisent Agent Runtime",
        "当前接口识别产物尚未形成可测试业务规则目录；重新识别接口后，框架会在这里展示规则到用例的完整覆盖血缘。": "La découverte actuelle n’a pas encore produit de catalogue de règles métier testables. Relancez-la pour afficher la couverture complète des règles aux cas.",
        "当前项目累计保存的经验总数": "Nombre total de connaissances enregistrées pour ce projet", "待裁决冲突": "Conflits en attente de décision",
        "必须填写 JSON 数组。数组中的每个对象代表一条 Mock 路由，按照从上到下的顺序匹配请求。": "Saisissez un tableau JSON. Chaque objet représente une route Mock, évaluée de haut en bas.",
        "执行 happy_path 和 dependency_chain 中可运行用例": "Exécute les cas utilisables de happy_path et dependency_chain", "执行动作": "Action",
        "执行所有 runnable=true 的用例": "Exécute tous les cas avec runnable=true", "执行验证通过的事实": "Faits vérifiés par l’exécution",
        "批处理数量、语义修订次数和上下文恢复水位不再通过 Web 修改，避免误调导致调用次数、成本或稳定性异常。": "Les tailles de lot, révisions sémantiques et seuils de restauration ne sont plus modifiables sur le Web afin d’éviter des coûts ou une instabilité dus à un mauvais réglage.",
        "批次与修订": "Lots et révisions", "报告后同步治理": "Gouvernance synchrone après rapport", "报告级": "Niveau rapport", "报告质量审查": "Revue qualité du rapport",
        "按任务分配受限角色，通过多轮工具读取证据并提交结构化结果，再由本地编译器和质量门禁校验；运行过程可审计、可恢复。": "Attribue des rôles limités par tâche, lit les preuves avec plusieurs appels d’outils et soumet des résultats structurés. Les compilateurs et contrôles locaux valident un processus auditable et récupérable.",
        "按配置顺序匹配": "Évalué dans l’ordre de configuration", "接口 Mock": "Mock API", "接口变更后需要处理": "Action requise après modification d’API", "接口级": "Niveau point de terminaison",
        "接口识别、用例生成、报告分析、治理和用例维护均使用推荐的受限角色与工具链。": "La découverte, la génération, l’analyse, la gouvernance et la maintenance utilisent les rôles et outils limités recommandés.",
        "描述": "Description", "提供者 JSON": "Fournisseurs JSON", "数据依赖": "Dépendance de données", "断言模式": "Schéma d’assertion", "新增自定义策略": "Ajouter une stratégie personnalisée",
        "时由系统临时分配一个空闲端口。": "pour laisser le système attribuer un port libre.", "是否启用该路由，可省略": "Indique si la route est active ; facultatif",
        "暂无 Agent 运行记录": "Aucune exécution Agent", "暂无审计日志": "Aucune entrée d’audit", "暂无待合并相似经验": "Aucune connaissance similaire à fusionner",
        "暂无待裁决疑似冲突": "Aucun conflit potentiel en attente", "暂无自定义策略": "Aucune stratégie personnalisée", "暂无质量审计记录": "Aucune revue qualité",
        "最终分": "Score final", "最近 Agent 运行审计": "Audits Agent récents", "最近质量审计": "Revues qualité récentes",
        "未配置大模型服务 · 生成与执行策略": "Aucun service de modèle · stratégies de génération et d’exécution", "查看可直接修改的路由 JSON 示例": "Voir un exemple JSON de route modifiable",
        "标签/条件": "Étiquettes / conditions", "标签筛选（逗号分隔，可选）": "Filtre d’étiquettes (séparé par des virgules, facultatif)",
        "核对报告结论、归因和建议是否与执行结果一致。": "Vérifie que les conclusions, causes et recommandations du rapport correspondent aux résultats d’exécution.",
        "框架只负责调用项目方提供的能力。支持": "Le framework appelle uniquement les capacités fournies par le projet. Pris en charge :",
        "模型最大分差": "Écart maximal entre modèles", "模拟上游服务异常": "Simuler une panne du service amont", "正常场景": "Parcours nominal",
        "每个产物由配置中的唯一模型分别审计。唯一模型按 provider、规范化 base_url 和 model 去重； 每个模型票权相同，使用独立的 quality_reviewer 身份和全新上下文。": "Chaque livrable est vérifié séparément par les modèles uniques configurés. Ils sont dédupliqués par fournisseur, base_url normalisée et modèle, avec un vote égal, un rôle quality_reviewer isolé et un contexte neuf.",
        "每轮主控治理处理的候选上限，范围 1–100。": "Nombre maximal de candidats traités par cycle de gouvernance, de 1 à 100.", "治理总开关": "Interrupteur principal de gouvernance",
        "测试用例": "Cas de test", "用于生成请求 Body、负向用例和执行时的默认请求内容": "Utilisé pour générer les corps, cas négatifs et requêtes par défaut",
        "用例级": "Niveau cas", "用例编号 ▴": "ID du cas ▴", "用例质量审查": "Revue qualité des cas", "由当前 Web 进程管理": "Géré par le processus Web actuel",
        "疑似冲突裁决": "Décision sur les conflits potentiels", "监听地址": "Adresse d’écoute", "监听端口": "Port d’écoute", "相似合并": "Fusion des éléments similaires",
        "相似经验合并": "Fusion des connaissances similaires", "示例": "Exemple", "策略": "Stratégie", "策略名称": "Nom de la stratégie",
        "管理 AI 从用例、报告和人工修正中沉淀的可复用经验。": "Gère les connaissances réutilisables apprises par l’IA à partir des cas, rapports et corrections humaines.",
        "类型错误": "Erreurs de type", "经验候选治理": "Gouvernance des connaissances candidates",
        "绕过 Agent Runtime，使用旧版直接提示词和结果解析链路；仅在模型不兼容工具调用或新版链路异常时临时使用。": "Contourne Agent Runtime avec l’ancien flux d’invite et d’analyse. À utiliser temporairement si le modèle ne gère pas les outils ou si le nouveau flux échoue.",
        "编辑外部测试能力配置": "Modifier les capacités de test externes", "能力": "Capacité", "自动匹配 / 全部接口": "Correspondance automatique / tous les points de terminaison", "自定义策略": "Stratégies personnalisées",
        "补充用例": "Ajouter des cas", "裁决待确认经验的创建、合并、拒绝或冲突状态。": "Décide de créer, fusionner, rejeter ou marquer en conflit les connaissances en attente.",
        "规则引擎先发现疑似冲突；配置分析模型后会由 AI 复核语义，最终仍由人工裁决。": "Le moteur de règles détecte d’abord les conflits ; l’IA peut revoir leur sens, mais la décision finale reste humaine.",
        "计划执行时间": "Heure planifiée", "记录上下文确认、编辑、注入和提取等关键操作。": "Enregistre les confirmations, modifications, injections et extractions du contexte.",
        "语义相近但未完全重复的经验需要人工确认是否合并。": "Les connaissances proches mais non identiques nécessitent une confirmation humaine avant fusion.",
        "说明": "Description", "请求记录保留条数": "Conservation du journal de requêtes", "请求路径；支持": "Chemin de requête ; accepte", "调用超时（秒）": "Délai d’appel (secondes)",
        "趋势发现": "Analyse de tendance", "路径参数异常": "Erreur de paramètre de chemin", "路由字段": "Champ de route", "边界值": "Valeurs limites",
        "运行链路回滚": "Repli du flux d’exécution", "返回的状态码、响应头、响应体和延迟": "Code d’état, en-têtes, corps et délai renvoyés",
        "这里只展示运行结果，不属于配置项。": "Affiche uniquement le résultat d’exécution ; ce n’est pas un paramètre.", "配置地址": "Adresse configurée", "配置文件：": "Fichier de configuration :",
        "配置项": "Paramètre", "限制 Mock 接收的单个请求体大小，超出后返回 413。默认 1000000 字节，约为 1 MB。": "Limite la taille d’un corps reçu par le Mock ; renvoie 413 au-delà. La valeur par défaut est d’environ 1 Mo.",
        "隐藏": "Masquer", "需要匹配的 HTTP 方法": "Méthode HTTP à faire correspondre", "项目根目录/iatest.json": "<racine-du-projet>/iatest.json", "项目级": "Niveau projet",
        "默认仅本机访问": "Accès local uniquement par défaut", "默认策略": "Stratégie par défaut", "，故障回滚时临时改为": " ; basculez temporairement vers",
        "，表示仅本机可以访问。": ", ce qui limite l’accès à la machine locale.", "，请求记录：": ", journal de requêtes :", "；密钥不要直接写入配置。": " ; n’enregistrez pas les secrets directement dans la configuration.",
        "；正常值为": " ; valeur normale :",
    }
)

_RU.update(
    {
        "AI 提取后等待人工确认": "Извлечено ИИ, ожидает подтверждения",
        "API Key 或环境变量名": "API-ключ или имя переменной окружения",
        "Agent 模式": "Режим Agent", "HTTP 提供者可使用环境变量，例如": "HTTP-провайдеры могут использовать переменные окружения, например",
        "Legacy 模式": "Режим Legacy",
        "Mock 服务用于替代被测系统依赖的上游接口、构造错误响应或验证重试逻辑； 不会替换被测接口本身，也不参与断言判定。": "Mock-сервис заменяет вышестоящие API, создаёт ответы с ошибками и проверяет повторные попытки. Он не заменяет тестируемый API и не оценивает проверки.",
        "Mock 服务绑定的网络地址。一般保持": "Сетевой адрес Mock-сервиса. Обычно оставьте",
        "Mock 路由 JSON": "Маршруты Mock в JSON", "Provider 支持原生工具调用": "Провайдер поддерживает нативные вызовы инструментов",
        "Web 页面只读展示运行架构；模式切换仅允许通过项目 JSON 完成。": "Веб-страница показывает архитектуру выполнения только для чтения. Режим меняется только в JSON проекта.",
        "模拟上游用户服务异常": "Имитировать сбой вышестоящего сервиса пользователей",
        "pending 经验不会自动注入；确认后才会参与后续生成和分析。": "Знания pending не добавляются автоматически. Они используются после подтверждения.",
        "。 运行中保存的新配置将在关闭并重新开启后生效；也可以单独运行": ". Изменения вступят в силу после перезапуска слушателя; также можно запустить",
        "上一页": "Назад", "下一页": "Далее", "上下文保护": "Защита контекста", "上下文恢复": "Восстановление контекста",
        "下的恢复水位、目标水位、熔断和安全余量。": "для порогов восстановления, целевого уровня, предохранителя и запаса безопасности.",
        "主控模型（master）在用例生成和报告分析后自动进行质量审查，输出结构化裁决。低置信裁决自动进入人工确认。": "Основная модель (master) проверяет качество после генерации и анализа отчёта. Решения с низкой уверенностью требуют подтверждения человеком.",
        "产出/审计轮数": "Раунды создания / аудита", "产物": "Результат",
        "任务会在后台继续执行。你可以关闭此提示并查看其它功能；同类任务完成前不能重复发起。": "Задача продолжится в фоне. Уведомление можно закрыть; аналогичную задачу нельзя запустить до завершения.",
        "优先级筛选（逗号分隔，可选）": "Фильтр приоритетов (через запятую, необязательно)",
        "低置信度人工确认": "Проверка низкой уверенности человеком", "低置信度裁决不自动生效，转入人工确认。": "Решения с низкой уверенностью не применяются автоматически и требуют проверки человеком.",
        "作用": "Назначение", "依赖": "Зависимости", "依赖链路": "Цепочка зависимостей", "便于识别的路由名称": "Понятное название маршрута",
        "保存外部测试能力": "Сохранить внешнюю тестовую возможность", "保存证据": "Сохранённые доказательства", "保存质量审计配置": "Сохранить настройки проверки качества",
        "修改主控模型": "Изменить основную модель", "修改接口文档来源": "Изменить источник документации API", "修改测试准备模型": "Изменить модель генерации",
        "修改复盘分析模型": "Изменить модель анализа", "候选轮数": "Раунды кандидатов", "值": "Значение", "健康检查：": "Проверка состояния:", "全部经验": "Все знания",
        "关闭后暂停全部主控治理流程。": "Отключение приостанавливает все процессы управления.", "兼容回滚": "Резервный режим совместимости",
        "冒烟用例（happy_path + 链路）": "Smoke-сценарии (happy_path + зависимости)", "冲突关系数量，不是经验数量": "Число конфликтных связей, не записей знаний",
        "决策": "Решение", "准备/清理接口；执行过程不调用大模型。": "API подготовки/очистки; модель не вызывается при выполнении.",
        "创建后会在 projects 目录下生成独立的接口、用例、报告和上下文数据。": "Создаёт изолированные API, сценарии, отчёты и контекст в каталоге projects.",
        "单批经验候选数": "Кандидатов знаний в пакете", "单模型审计最多尝试": "Максимум попыток на модель проверки",
        "单次请求体上限（字节）": "Лимит тела одного запроса (байты)", "及": "и", "可填写 1–65535；填写": "Введите значение от 1 до 65535; введите",
        "可选参数": "Необязательные параметры", "可选的 Query、Header 或 JSON 请求条件": "Необязательные условия Query, Header или JSON",
        "可靠性最低分": "Минимальная надёжность", "后台任务正在执行，请稍作等待。": "Фоновая задача выполняется. Подождите.",
        "唯一模型": "Уникальные модели",
        "固定准入规则：全部唯一模型必须完成；存在有证据的 critical 问题直接否决； 四维权重为可靠性 40%、完整性 30%、合理性 20%、非冗余性 10%。": "Фиксированные правила: все уникальные модели должны завершиться; подтверждённая проблема critical блокирует результат. Веса: надёжность 40 %, полнота 30 %, обоснованность 20 %, отсутствие повторов 10 %.",
        "固定测试数据和": "фиксированные тестовые данные и", "在内存中保留最近多少条 Mock 请求，范围 1–5000；超过后自动移除最早的记录。": "Хранит в памяти от 1 до 5000 последних Mock-запросов и удаляет самые старые при переполнении.",
        "失败模式": "Шаблон сбоя", "完整性最低分": "Минимальная полнота", "审查覆盖计划及最终用例，并在需要时定向修订。": "Проверяет план покрытия и итоговые сценарии, при необходимости исправляет их.",
        "尚未配置项目方外部测试能力": "Внешние тестовые возможности проекта не настроены", "已启用": "Включено", "已归档": "Архивировано", "已忽略": "Игнорируется",
        "已知问题": "Известная проблема", "已解决": "Решено", "已配置路由": "Настроенные маршруты", "已验证": "Проверено",
        "平均分门槛（严格高于）": "Порог среднего балла (строго выше)", "并行审计": "Параллельная проверка",
        "开启后报告生成会继续串行执行冲突、报告和经验治理；默认关闭以避免多次模型调用阻塞报告。": "Если включено, после отчёта последовательно выполняется управление конфликтами, отчётом и знаниями. По умолчанию отключено, чтобы вызовы моделей не задерживали отчёт.",
        "当前全部使用 Agent Runtime": "Все процессы используют Agent Runtime",
        "当前接口识别产物尚未形成可测试业务规则目录；重新识别接口后，框架会在这里展示规则到用例的完整覆盖血缘。": "Текущее обнаружение ещё не создало каталог тестируемых бизнес-правил. Повторите обнаружение, чтобы увидеть покрытие правил сценариями.",
        "当前项目累计保存的经验总数": "Всего знаний, сохранённых для проекта", "待裁决冲突": "Конфликты без решения",
        "必须填写 JSON 数组。数组中的每个对象代表一条 Mock 路由，按照从上到下的顺序匹配请求。": "Введите массив JSON. Каждый объект представляет Mock-маршрут; сопоставление выполняется сверху вниз.",
        "执行 happy_path 和 dependency_chain 中可运行用例": "Выполняет доступные сценарии happy_path и dependency_chain", "执行动作": "Действие",
        "执行所有 runnable=true 的用例": "Выполняет все сценарии с runnable=true", "执行验证通过的事实": "Факты, подтверждённые выполнением",
        "批处理数量、语义修订次数和上下文恢复水位不再通过 Web 修改，避免误调导致调用次数、成本或稳定性异常。": "Размеры пакетов, число семантических исправлений и пороги восстановления нельзя менять в Web, чтобы избежать лишних вызовов, затрат и нестабильности.",
        "批次与修订": "Пакеты и исправления", "报告后同步治理": "Синхронное управление после отчёта", "报告级": "Уровень отчёта", "报告质量审查": "Проверка качества отчёта",
        "按任务分配受限角色，通过多轮工具读取证据并提交结构化结果，再由本地编译器和质量门禁校验；运行过程可审计、可恢复。": "Для задач назначаются ограниченные роли, инструменты читают доказательства и отправляют структурированные результаты. Локальный компилятор и проверки обеспечивают аудит и восстановление.",
        "按配置顺序匹配": "Сопоставление в порядке настройки", "接口 Mock": "Mock API", "接口变更后需要处理": "Требует действий после изменения API", "接口级": "Уровень конечной точки",
        "接口识别、用例生成、报告分析、治理和用例维护均使用推荐的受限角色与工具链。": "Обнаружение, генерация, анализ, управление и обслуживание используют рекомендуемые ограниченные роли и инструменты.",
        "描述": "Описание", "提供者 JSON": "Провайдеры JSON", "数据依赖": "Зависимость данных", "断言模式": "Шаблон проверки", "新增自定义策略": "Добавить пользовательскую стратегию",
        "时由系统临时分配一个空闲端口。": "чтобы система назначила свободный порт.", "是否启用该路由，可省略": "Включён ли маршрут; необязательно",
        "暂无 Agent 运行记录": "Запусков Agent пока нет", "暂无审计日志": "Записей аудита пока нет", "暂无待合并相似经验": "Нет похожих знаний для объединения",
        "暂无待裁决疑似冲突": "Нет потенциальных конфликтов без решения", "暂无自定义策略": "Пользовательских стратегий пока нет", "暂无质量审计记录": "Проверок качества пока нет",
        "最终分": "Итоговый балл", "最近 Agent 运行审计": "Недавние аудиты Agent", "最近质量审计": "Недавние проверки качества",
        "未配置大模型服务 · 生成与执行策略": "Сервис модели не настроен · стратегии генерации и выполнения", "查看可直接修改的路由 JSON 示例": "Показать редактируемый пример JSON маршрута",
        "标签/条件": "Теги / условия", "标签筛选（逗号分隔，可选）": "Фильтр тегов (через запятую, необязательно)",
        "核对报告结论、归因和建议是否与执行结果一致。": "Проверяет соответствие выводов, причин и рекомендаций отчёта результатам выполнения.",
        "框架只负责调用项目方提供的能力。支持": "Фреймворк только вызывает возможности, предоставленные проектом. Поддерживается:",
        "模型最大分差": "Максимальная разница баллов моделей", "模拟上游服务异常": "Имитировать сбой вышестоящего сервиса", "正常场景": "Основной сценарий",
        "每个产物由配置中的唯一模型分别审计。唯一模型按 provider、规范化 base_url 和 model 去重； 每个模型票权相同，使用独立的 quality_reviewer 身份和全新上下文。": "Каждый результат проверяется уникальными настроенными моделями. Они дедуплицируются по провайдеру, нормализованному base_url и модели, имеют равный голос, отдельную роль quality_reviewer и новый контекст.",
        "每轮主控治理处理的候选上限，范围 1–100。": "Максимум кандидатов за раунд управления: от 1 до 100.", "治理总开关": "Главный переключатель управления",
        "测试用例": "Тестовые сценарии", "用于生成请求 Body、负向用例和执行时的默认请求内容": "Используется для генерации тела, негативных сценариев и запросов по умолчанию",
        "用例级": "Уровень сценария", "用例编号 ▴": "ID сценария ▴", "用例质量审查": "Проверка качества сценариев", "由当前 Web 进程管理": "Управляется текущим Web-процессом",
        "疑似冲突裁决": "Решение потенциальных конфликтов", "监听地址": "Адрес прослушивания", "监听端口": "Порт прослушивания", "相似合并": "Объединение похожих элементов",
        "相似经验合并": "Объединение похожих знаний", "示例": "Пример", "策略": "Стратегия", "策略名称": "Название стратегии",
        "管理 AI 从用例、报告和人工修正中沉淀的可复用经验。": "Управляет повторно используемыми знаниями, полученными ИИ из сценариев, отчётов и ручных исправлений.",
        "类型错误": "Ошибки типа", "经验候选治理": "Управление кандидатами знаний",
        "绕过 Agent Runtime，使用旧版直接提示词和结果解析链路；仅在模型不兼容工具调用或新版链路异常时临时使用。": "Обходит Agent Runtime и использует старый поток запросов и разбора. Временно применяйте, если модель не поддерживает инструменты или новый поток неисправен.",
        "编辑外部测试能力配置": "Изменить внешние тестовые возможности", "能力": "Возможность", "自动匹配 / 全部接口": "Автосопоставление / все конечные точки", "自定义策略": "Пользовательские стратегии",
        "补充用例": "Добавить сценарии", "裁决待确认经验的创建、合并、拒绝或冲突状态。": "Решает, создать, объединить, отклонить или пометить конфликтом ожидающие знания.",
        "规则引擎先发现疑似冲突；配置分析模型后会由 AI 复核语义，最终仍由人工裁决。": "Механизм правил обнаруживает конфликты, ИИ может проверить их смысл, но окончательное решение принимает человек.",
        "计划执行时间": "Запланированное время", "记录上下文确认、编辑、注入和提取等关键操作。": "Записывает подтверждение, изменение, добавление и извлечение контекста.",
        "语义相近但未完全重复的经验需要人工确认是否合并。": "Похожие, но не идентичные знания требуют подтверждения человеком перед объединением.",
        "说明": "Описание", "请求记录保留条数": "Хранение журнала запросов", "请求路径；支持": "Путь запроса; поддерживает", "调用超时（秒）": "Тайм-аут вызова (секунды)",
        "趋势发现": "Анализ тенденций", "路径参数异常": "Ошибка параметра пути", "路由字段": "Поле маршрута", "边界值": "Граничные значения",
        "运行链路回滚": "Резервный поток выполнения", "返回的状态码、响应头、响应体和延迟": "Возвращаемый статус, заголовки, тело и задержка",
        "这里只展示运行结果，不属于配置项。": "Здесь показан только результат выполнения, это не настройка.", "配置地址": "Настроенный адрес", "配置文件：": "Файл конфигурации:",
        "配置项": "Настройка", "限制 Mock 接收的单个请求体大小，超出后返回 413。默认 1000000 字节，约为 1 MB。": "Ограничивает размер тела Mock-запроса; при превышении возвращается 413. По умолчанию около 1 МБ.",
        "隐藏": "Скрыть", "需要匹配的 HTTP 方法": "HTTP-метод для сопоставления", "项目根目录/iatest.json": "<корень-проекта>/iatest.json", "项目级": "Уровень проекта",
        "默认仅本机访问": "По умолчанию только локальный доступ", "默认策略": "Стратегия по умолчанию", "，故障回滚时临时改为": "; при сбое временно переключите на",
        "，表示仅本机可以访问。": ", что разрешает доступ только с локального компьютера.", "，请求记录：": ", журнал запросов:", "；密钥不要直接写入配置。": "; не записывайте секреты непосредственно в конфигурацию.",
        "；正常值为": "; обычное значение:",
    }
)

_JA.update(
    {
        "smoke, 用户模块": "smoke, user-module", "v1.0.3 · 项目：demo": "v1.0.3 · プロジェクト：demo",
        "上次通过率": "前回の合格率", "不需要": "不要", "与上次比较": "前回との比較", "主控模型连通性测试中": "プライマリモデルの接続をテスト中",
        "主流程": "正常系", "以断言列表为准。": "アサーション一覧を参照してください。", "例如 demo、order-service、crm-api": "例：demo、order-service、crm-api",
        "例如：补充 prefix 包含中文、特殊字符、重复前缀时的异常用例": "例：Unicode、特殊文字、重複prefixの異常ケースを追加",
        "依赖测试数据": "テストデータが必要", "依赖环境": "環境に依存", "依赖环境行为": "環境動作に依存", "依赖链": "依存関係チェーン",
        "依赖项目方外部测试能力": "プロジェクト側の外部テスト機能が必要", "保存时会重新执行接口引用、请求契约、断言语义和链路变量门禁；不符合交付标准的修改不会写入文件。": "保存時にAPI参照、リクエスト契約、アサーション、依存変数の品質ゲートを再実行し、無効な変更は書き込みません。",
        "共享环境限流": "共有環境のレート制限", "准备、链路与清理步骤": "準備・依存関係・クリーンアップ手順", "前置准备步骤 JSON": "準備手順JSON",
        "前置条件（每行一条）": "前提条件（1行に1件）", "可选字段": "任意フィールド", "已接入，执行时自动准备并清理": "接続済み。実行時に自動準備・クリーンアップ",
        "并行线程数": "並列ワーカー数", "当前页已选择 0 条": "このページで0件選択", "待确认 0 条 · 经验库与审计": "確認待ち0件・ナレッジと監査",
        "必填字段": "必須フィールド", "总数": "合計", "报告": "レポート", "按请求数据发送接口请求。": "設定したデータでAPIリクエストを送信します。",
        "文档契约（缺少安全触发数据）": "ドキュメント契約（安全なトリガーデータ不足）", "断言列表 JSON": "アサーションJSON", "无特殊前置条件。": "特別な前提条件はありません。",
        "无特殊风险": "特別なリスクなし", "显示": "表示", "最新通过率": "最新の合格率", "最近执行趋势概览，数据同步用于 AI 报告分析上下文。": "最近の実行傾向。このデータはAIレポート分析のコンテキストにも使用されます。",
        "未关联结构化业务规则": "構造化ビジネスルール未関連付け", "未接入": "未接続", "未配置 API Key": "APIキー未設定", "标签（逗号或换行分隔）": "タグ（カンマまたは改行区切り）",
        "标题、内容或接口路径": "タイトル、内容、APIパス", "核心冒烟测试": "コアスモークテスト", "检查实际响应是否满足断言。": "実際の応答がアサーションを満たすか確認します。",
        "每日执行冒烟用例": "毎日スモークケースを実行", "清理步骤 JSON": "クリーンアップ手順JSON", "状态码覆盖": "ステータスコード網羅", "用例": "ケース",
        "用例步骤（每行一条）": "ケース手順（1行に1件）", "测试准备模型连通性测试中": "テスト準備モデルの接続をテスト中", "破坏性操作": "破壊的操作",
        "确认删除该报告？": "このレポートを削除しますか？", "等价类": "同値クラス", "策略描述": "戦略の説明", "复盘分析模型连通性测试中": "振り返り分析モデルの接続をテスト中",
        "缺少数据准备": "テストデータ準備不足", "请求与断言": "リクエストとアサーション", "请求数据 JSON": "リクエストデータJSON", "负向行为": "ネガティブ動作",
        "选择当前页全部报告": "このページの全レポートを選択", "选择当前页全部用例": "このページの全ケースを選択", "通过率": "合格率", "鉴权异常": "認証エラー",
        "链路步骤 JSON": "依存関係手順JSON",
    }
)

_FR.update(
    {
        "smoke, 用户模块": "smoke, module-utilisateur", "v1.0.3 · 项目：demo": "v1.0.3 · Projet : demo",
        "上次通过率": "Taux de réussite précédent", "不需要": "Non requis", "与上次比较": "Comparaison précédente", "主控模型连通性测试中": "Test de connexion du modèle principal",
        "主流程": "Parcours nominal", "以断言列表为准。": "Voir la liste des assertions.", "例如 demo、order-service、crm-api": "Par exemple : demo, order-service, crm-api",
        "例如：补充 prefix 包含中文、特殊字符、重复前缀时的异常用例": "Exemple : ajouter des cas négatifs pour Unicode, caractères spéciaux et préfixes répétés",
        "依赖测试数据": "Données de test requises", "依赖环境": "Dépend de l’environnement", "依赖环境行为": "Dépend du comportement de l’environnement", "依赖链": "Chaîne de dépendances",
        "依赖项目方外部测试能力": "Capacité de test externe du projet requise", "保存时会重新执行接口引用、请求契约、断言语义和链路变量门禁；不符合交付标准的修改不会写入文件。": "L’enregistrement relance les contrôles des références API, contrats, assertions et variables de dépendance. Les modifications invalides ne sont pas écrites.",
        "共享环境限流": "Limite de débit de l’environnement partagé", "准备、链路与清理步骤": "Préparation, dépendances et nettoyage", "前置准备步骤 JSON": "Étapes de préparation JSON",
        "前置条件（每行一条）": "Préconditions (une par ligne)", "可选字段": "Champ facultatif", "已接入，执行时自动准备并清理": "Connecté ; préparation et nettoyage automatiques",
        "并行线程数": "Workers parallèles", "当前页已选择 0 条": "0 sélectionné sur cette page", "待确认 0 条 · 经验库与审计": "0 en attente · connaissances et audit",
        "必填字段": "Champ obligatoire", "总数": "Total", "报告": "Rapport", "按请求数据发送接口请求。": "Envoyer la requête API avec les données configurées.",
        "文档契约（缺少安全触发数据）": "Contrat documenté (données de déclenchement sûres manquantes)", "断言列表 JSON": "Assertions JSON", "无特殊前置条件。": "Aucune précondition particulière.",
        "无特殊风险": "Aucun risque particulier", "显示": "Afficher", "最新通过率": "Dernier taux de réussite", "最近执行趋势概览，数据同步用于 AI 报告分析上下文。": "Tendances d’exécution récentes ; ces données servent aussi de contexte à l’analyse IA.",
        "未关联结构化业务规则": "Aucune règle métier structurée associée", "未接入": "Non connecté", "未配置 API Key": "Clé API non configurée", "标签（逗号或换行分隔）": "Étiquettes (séparées par virgule ou nouvelle ligne)",
        "标题、内容或接口路径": "Titre, contenu ou chemin API", "核心冒烟测试": "Test smoke principal", "检查实际响应是否满足断言。": "Vérifier la réponse réelle par rapport aux assertions.",
        "每日执行冒烟用例": "Exécuter les cas smoke chaque jour", "清理步骤 JSON": "Étapes de nettoyage JSON", "状态码覆盖": "Couverture des codes d’état", "用例": "Cas",
        "用例步骤（每行一条）": "Étapes du cas (une par ligne)", "测试准备模型连通性测试中": "Test de connexion du modèle de préparation", "破坏性操作": "Opération destructive",
        "确认删除该报告？": "Supprimer ce rapport ?", "等价类": "Classe d’équivalence", "策略描述": "Description de la stratégie", "复盘分析模型连通性测试中": "Test de connexion du modèle de rétrospective",
        "缺少数据准备": "Préparation des données manquante", "请求与断言": "Requête et assertions", "请求数据 JSON": "Données de requête JSON", "负向行为": "Comportement négatif",
        "选择当前页全部报告": "Sélectionner tous les rapports de cette page", "选择当前页全部用例": "Sélectionner tous les cas de cette page", "通过率": "Taux de réussite", "鉴权异常": "Erreur d’authentification",
        "链路步骤 JSON": "Étapes de dépendance JSON",
    }
)

_RU.update(
    {
        "smoke, 用户模块": "smoke, модуль-пользователей", "v1.0.3 · 项目：demo": "v1.0.3 · Проект: demo",
        "上次通过率": "Предыдущая успешность", "不需要": "Не требуется", "与上次比较": "Сравнение с прошлым запуском", "主控模型连通性测试中": "Проверка подключения основной модели",
        "主流程": "Основной сценарий", "以断言列表为准。": "См. список проверок.", "例如 demo、order-service、crm-api": "Например: demo, order-service, crm-api",
        "例如：补充 prefix 包含中文、特殊字符、重复前缀时的异常用例": "Пример: добавить негативные сценарии для Unicode, специальных символов и повторных префиксов",
        "依赖测试数据": "Требуются тестовые данные", "依赖环境": "Зависит от среды", "依赖环境行为": "Зависит от поведения среды", "依赖链": "Цепочка зависимостей",
        "依赖项目方外部测试能力": "Требуется внешняя тестовая возможность проекта", "保存时会重新执行接口引用、请求契约、断言语义和链路变量门禁；不符合交付标准的修改不会写入文件。": "При сохранении повторно проверяются ссылки API, контракты, проверки и переменные зависимостей. Недопустимые изменения не записываются.",
        "共享环境限流": "Ограничение скорости общей среды", "准备、链路与清理步骤": "Подготовка, зависимости и очистка", "前置准备步骤 JSON": "Шаги подготовки JSON",
        "前置条件（每行一条）": "Предварительные условия (по одному в строке)", "可选字段": "Необязательное поле", "已接入，执行时自动准备并清理": "Подключено; автоматическая подготовка и очистка",
        "并行线程数": "Параллельные workers", "当前页已选择 0 条": "Выбрано на странице: 0", "待确认 0 条 · 经验库与审计": "Ожидают подтверждения: 0 · знания и аудит",
        "必填字段": "Обязательное поле", "总数": "Всего", "报告": "Отчёт", "按请求数据发送接口请求。": "Отправить API-запрос с настроенными данными.",
        "文档契约（缺少安全触发数据）": "Документированный контракт (нет безопасных данных запуска)", "断言列表 JSON": "Проверки JSON", "无特殊前置条件。": "Особых предварительных условий нет.",
        "无特殊风险": "Особых рисков нет", "显示": "Показать", "最新通过率": "Последняя успешность", "最近执行趋势概览，数据同步用于 AI 报告分析上下文。": "Недавние тенденции выполнения; эти данные также используются как контекст анализа ИИ.",
        "未关联结构化业务规则": "Структурированное бизнес-правило не связано", "未接入": "Не подключено", "未配置 API Key": "API-ключ не настроен", "标签（逗号或换行分隔）": "Теги (через запятую или новую строку)",
        "标题、内容或接口路径": "Название, содержимое или путь API", "核心冒烟测试": "Основной smoke-тест", "检查实际响应是否满足断言。": "Проверить фактический ответ по списку проверок.",
        "每日执行冒烟用例": "Ежедневно запускать smoke-сценарии", "清理步骤 JSON": "Шаги очистки JSON", "状态码覆盖": "Покрытие кодов состояния", "用例": "Сценарии",
        "用例步骤（每行一条）": "Шаги сценария (по одному в строке)", "测试准备模型连通性测试中": "Проверка подключения модели подготовки тестов", "破坏性操作": "Разрушительная операция",
        "确认删除该报告？": "Удалить этот отчёт?", "等价类": "Класс эквивалентности", "策略描述": "Описание стратегии", "复盘分析模型连通性测试中": "Проверка подключения модели ретроспективы",
        "缺少数据准备": "Нет подготовки тестовых данных", "请求与断言": "Запрос и проверки", "请求数据 JSON": "Данные запроса JSON", "负向行为": "Негативное поведение",
        "选择当前页全部报告": "Выбрать все отчёты на странице", "选择当前页全部用例": "Выбрать все сценарии на странице", "通过率": "Успешность", "鉴权异常": "Ошибка аутентификации",
        "链路步骤 JSON": "Шаги зависимостей JSON",
    }
)

_LOCAL_OVERRIDES = {"ja": _JA, "fr": _FR, "ru": _RU}
_TRANSLATED_ATTRIBUTES = {
    "aria-label",
    "data-bulk-item-label",
    "data-loading-message",
    "placeholder",
    "title",
}
_SKIP_ELEMENTS = {"code", "pre", "script", "style", "textarea"}


def missing_translation_keys(locale: str) -> list[str]:
    active = normalize_locale(locale)
    if active in {"en", "zh"}:
        return []
    missing = set(_EN) - set(_LOCAL_OVERRIDES[active])
    missing.update(
        source
        for source, translations in (*_RUNTIME_TRANSLATIONS.items(), *_FORMAT_TRANSLATIONS.items())
        if active not in translations
    )
    return sorted(missing)


def translate_text(value: str, locale: str | None = None) -> str:
    active = normalize_locale(locale or current_locale())
    if active == "zh" or not value:
        return value
    compact = " ".join(value.split())
    runtime = _RUNTIME_TRANSLATIONS.get(compact, {})
    if active in runtime:
        return runtime[active]
    catalog = _LOCAL_OVERRIDES.get(active, {})
    translated = catalog.get(compact)
    if translated:
        return translated
    patterns = (
        (r"^项目：(.+)$", {"en": "Project: {0}", "ja": "プロジェクト：{0}", "fr": "Projet : {0}", "ru": "Проект: {0}"}),
        (r"^v([^·]+) · 项目：(.+)$", {"en": "v{0} · Project: {1}", "ja": "v{0} · プロジェクト：{1}", "fr": "v{0} · Projet : {1}", "ru": "v{0} · Проект: {1}"}),
        (r"^(.+) · 测试工作台$", {"en": "{0} · Test workspace", "ja": "{0} · テストワークスペース", "fr": "{0} · Espace de test", "ru": "{0} · Тестовая среда"}),
        (r"^待确认 (\d+) 条 · 经验库与审计$", {"en": "{0} pending · knowledge and audit", "ja": "確認待ち {0} 件 · ナレッジと監査", "fr": "{0} en attente · connaissances et audit", "ru": "Ожидают проверки: {0} · знания и аудит"}),
        (r"^选择报告 (.+)$", {"en": "Select report {0}", "ja": "レポート {0} を選択", "fr": "Sélectionner le rapport {0}", "ru": "Выбрать отчёт {0}"}),
        (r"^选择用例 (.+)$", {"en": "Select case {0}", "ja": "ケース {0} を選択", "fr": "Sélectionner le cas {0}", "ru": "Выбрать сценарий {0}"}),
        (r"^当前页已选择 (\d+) 条$", {"en": "{0} selected on this page", "ja": "このページで {0} 件選択", "fr": "{0} sélectionné(s) sur cette page", "ru": "Выбрано на странице: {0}"}),
        (r"^(\d+) 条$", {"en": "{0} items", "ja": "{0} 件", "fr": "{0} éléments", "ru": "Элементов: {0}"}),
        (r"^(\d+) 条/页$", {"en": "{0} per page", "ja": "1ページ {0} 件", "fr": "{0} par page", "ru": "{0} на странице"}),
        (r"^共 (\d+) 条$", {"en": "{0} total", "ja": "合計 {0} 件", "fr": "{0} au total", "ru": "Всего: {0}"}),
        (r"^(\d+) 个$", {"en": "{0}", "ja": "{0} 件", "fr": "{0}", "ru": "{0}"}),
        (r"^业务规则：(.+)$", {"en": "Business rules: {0}", "ja": "ビジネスルール：{0}", "fr": "Règles métier : {0}", "ru": "Бизнес-правила: {0}"}),
        (r"^覆盖分区：(.+)$", {"en": "Coverage partitions: {0}", "ja": "カバレッジ区分：{0}", "fr": "Partitions de couverture : {0}", "ru": "Разделы покрытия: {0}"}),
        (r"^项目方需提供的外部测试能力：(.+)$", {"en": "External project capabilities required: {0}", "ja": "プロジェクト側に必要な外部テスト機能：{0}", "fr": "Capacités externes requises du projet : {0}", "ru": "Необходимые внешние возможности проекта: {0}"}),
        (r"^接入状态：(.+)$", {"en": "Connection status: {0}", "ja": "接続状態：{0}", "fr": "État de connexion : {0}", "ru": "Состояние подключения: {0}"}),
        (r"^确认删除 (.+)？执行报告中的历史结果不会被删除。$", {"en": "Delete {0}? Historical report results will be kept.", "ja": "{0} を削除しますか？レポートの履歴結果は保持されます。", "fr": "Supprimer {0} ? Les résultats historiques des rapports seront conservés.", "ru": "Удалить {0}? Исторические результаты отчётов будут сохранены."}),
        (r"^删除后该接口不会参与后续用例生成。确认删除 (.+)？$", {"en": "After deletion, this endpoint will no longer be used to generate cases. Delete {0}?", "ja": "削除後、このエンドポイントはケース生成に使用されません。{0} を削除しますか？", "fr": "Après suppression, ce point de terminaison ne servira plus à générer des cas. Supprimer {0} ?", "ru": "После удаления конечная точка больше не будет участвовать в генерации сценариев. Удалить {0}?"}),
        (r"^(.+) — AI 接口自动化$", {"en": "{0} — IATest API Automation", "ja": "{0} — IATest API自動化", "fr": "{0} — Automatisation API IATest", "ru": "{0} — Автоматизация API IATest"}),
        (r"^请求失败（(\d+)）$", {"en": "Request failed ({0})", "ja": "リクエスト失敗（{0}）", "fr": "Échec de la requête ({0})", "ru": "Ошибка запроса ({0})"}),
    )
    for pattern, outputs in patterns:
        matched = re.fullmatch(pattern, compact)
        if matched:
            parts = [translate_text(item, active) for item in matched.groups()]
            return outputs.get(active, outputs["en"]).format(*parts)
    return _EN.get(compact, compact)


def translate_format(source: str, locale: str | None = None, **values: object) -> str:
    active = normalize_locale(locale or current_locale())
    if active == "zh":
        return source.format(**values)
    translations = _FORMAT_TRANSLATIONS.get(source, {})
    template = translations.get(active) or translations.get("en") or source
    return template.format(**values)


def translate_embedded(value: str, locale: str | None = None) -> str:
    active = normalize_locale(locale or current_locale())
    if active == "zh" or not re.search(r"[\u3400-\u9fff]", value):
        return value
    direct = translate_text(value, active)
    if direct != " ".join(value.split()):
        return direct
    catalog = {**_EN, **_LOCAL_OVERRIDES.get(active, {})}
    translated = value
    for source in sorted(catalog, key=len, reverse=True):
        if source in translated:
            translated = translated.replace(source, catalog[source])
    return translated


class _HTMLLocalizer(HTMLParser):
    def __init__(self, locale: str):
        super().__init__(convert_charrefs=False)
        self.locale = locale
        self.output: list[str] = []
        self.stack: list[tuple[str, bool]] = []

    def _skipping(self) -> bool:
        return any(skip for _tag, skip in self.stack)

    def handle_decl(self, decl: str) -> None:
        self.output.append(f"<!{decl}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        inherited_skip = self._skipping()
        skip = inherited_skip or tag in _SKIP_ELEMENTS or any(name == "data-i18n-skip" for name, _ in attrs)
        self.stack.append((tag, skip))
        parts = []
        for name, value in attrs:
            if value is None:
                parts.append(name)
                continue
            localized = translate_embedded(value, self.locale) if name in _TRANSLATED_ATTRIBUTES or name == "onsubmit" else value
            parts.append(f'{name}="{escape(localized, quote=True)}"')
        suffix = (" " + " ".join(parts)) if parts else ""
        self.output.append(f"<{tag}{suffix}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parts = []
        for name, value in attrs:
            if value is None:
                parts.append(name)
            else:
                localized = translate_embedded(value, self.locale) if name in _TRANSLATED_ATTRIBUTES else value
                parts.append(f'{name}="{escape(localized, quote=True)}"')
        suffix = (" " + " ".join(parts)) if parts else ""
        self.output.append(f"<{tag}{suffix}/>")

    def handle_endtag(self, tag: str) -> None:
        self.output.append(f"</{tag}>")
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self._skipping() or not re.search(r"[\u3400-\u9fff]", data):
            self.output.append(data)
            return
        leading = data[: len(data) - len(data.lstrip())]
        trailing = data[len(data.rstrip()) :]
        self.output.append(leading + translate_text(data.strip(), self.locale) + trailing)

    def handle_entityref(self, name: str) -> None:
        self.output.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.output.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.output.append(f"<!--{data}-->")

    def handle_pi(self, data: str) -> None:
        self.output.append(f"<?{data}>")


def localize_html(content: str, locale: str | None = None) -> str:
    active = normalize_locale(locale or current_locale())
    if active == "zh":
        return content
    parser = _HTMLLocalizer(active)
    parser.feed(content)
    parser.close()
    return "".join(parser.output)


def localize_task_payload(tasks: list[dict], locale: str | None = None) -> list[dict]:
    active = normalize_locale(locale or current_locale())
    if active == "zh":
        return tasks
    localized = []
    for task in tasks:
        item = dict(task)
        for key in ("label", "detail", "message"):
            if item.get(key):
                item[key] = translate_embedded(str(item[key]), active)
        localized.append(item)
    return localized
