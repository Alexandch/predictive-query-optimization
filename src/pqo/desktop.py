"""PyQt6 desktop application for prediction and index recommendations."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import faulthandler
import json
import math
import os
from pathlib import Path
import sys
import traceback
from threading import Thread

from PyQt6.QtCore import QLocale, QObject, QSettings, Qt, QTimer, pyqtSignal, pyqtSlot, qInstallMessageHandler
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .i18n import LANGUAGES, set_language, tr
from .analysis_service import QueryAnalysis, analyze_query, analyze_query_adaptive
from .app_paths import resource_root, writable_root
from .model_trial import activate_trial, rollback_trial, materialize_trial, trial_state
from .calibration import (
    MINIMUM_ACTIVE_SAMPLES,
    calibrate_query,
    calibrate_workload,
    load_profile,
    parse_calibration_workload,
    record_measured_observation,
    suggested_profile_path,
)
from .charts import AccuracyBarChart, ScatterChart
from .config import DatabaseSettings
from .dqn import train_dqn
from .experiments import (
    ExperimentReport,
    assess_candidate,
    build_experiment_report,
    export_experiment_report,
    export_history_records,
    promote_candidate_model,
)
from .history import check_database_connection, load_analysis_history, format_candidate_trial_history
from .recommendation_status import decide_verified_index, set_index_recommendation_status
from .index_actions import IndexActionKind
from .managed_indexes import (
    ManagedIndexDeployment,
    apply_verified_indexes,
    load_deployment,
    rollback_verified_indexes,
)
from .sequential_recommendation import (
    SequentialRecommendationPlan,
    SequentialRecommendationStep,
    recommend_sequential_indexes,
)
from .sql_rewrite import (
    SQLRewritePlan,
    evaluate_sql_rewrites,
    evaluate_sql_variant,
    generate_sql_rewrites,
    sql_rewrite_rules,
)
from .rewrite_journal import journal_summary, export_rewrite_journal
from .structural_feedback import (
    RecommendationDecision,
    record_recommendation_decision,
    record_recommendation_measurement,
)
from .structural_advisor import RecommendationPriority
from .structural_validation import (
    automatic_validation_supported,
    validate_and_save_structural_recommendation,
)
from .training import train_xgboost
from .transaction_desktop import TransactionTabMixin
from .desktop_session import DesktopSessionMixin
from .desktop_connections import DesktopConnectionsMixin
from .desktop_workflow import DesktopWorkflowMixin
from .desktop_preferences import open_preferences, read_number
from .sql_diff_view import SQLDiffView


PROJECT_ROOT = resource_root()
WRITABLE_ROOT = writable_root()
ARTIFACT_ROOT = WRITABLE_ROOT / "artifacts"
APP_ICON = PROJECT_ROOT / "assets" / "pqo.ico"
DEFAULT_XGB_MODEL = PROJECT_ROOT / "models" / "xgboost" / "trial" / "xgboost_query_time.joblib"
DEFAULT_DQN_MODEL = PROJECT_ROOT / "models" / "dqn" / "dqn_index_advisor.pt"
DEFAULT_SEQUENTIAL_DQN_MODEL = (
    PROJECT_ROOT / "models" / "sequential_dqn" / "sequential_dqn_index_advisor.pt"
)
DEFAULT_STRATEGY_MODEL = PROJECT_ROOT / "models" / "strategy" / "strategy_selector.joblib"
DEFAULT_DATASET = PROJECT_ROOT / "dataset" / "postgresql" / "aviation_dataset.csv"
DEFAULT_DQN_DATASET = (
    PROJECT_ROOT / "dataset" / "postgresql" / "multidomain_dqn_augmented.jsonl"
)
DEFAULT_DQN_STRESS_METRICS = (
    PROJECT_ROOT
    / "models"
    / "control"
    / "negative_augmented"
    / "logistics"
    / "dqn_control_metrics.json"
)


class WorkerSignals(QObject):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(str)
    prediction_ready = pyqtSignal(object, float)
    completed = pyqtSignal(object)


def _log_desktop_exception(exc_type, exc_value, exc_traceback) -> str:
    message = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    try:
        ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
        with (ARTIFACT_ROOT / "desktop-errors.log").open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")
    except OSError:
        pass
    return message


def _qt_message_handler(message_type, context, message):
    try:
        with (ARTIFACT_ROOT / "desktop-qt.log").open("a", encoding="utf-8") as stream:
            stream.write(f"{message_type.name}: {message}\n")
    except OSError:
        pass


def _enable_desktop_fault_handler(stream):
    # Windows COM/Qt may raise handled first-chance exceptions while model
    # imports run in a different thread. On CPython 3.13.3, walking that other
    # thread's changing frames from the native handler itself can crash.
    # Keep the faulting thread's trace; never traverse live worker frames here.
    faulthandler.enable(stream, all_threads=sys.platform != "win32")


def _gui_exception_handler(exc_type, exc_value, exc_traceback):
    """Do not let an uncaught Python slot exception trigger Qt's process abort."""
    _log_desktop_exception(exc_type, exc_value, exc_traceback)
    application = QApplication.instance()
    if application is None:
        return
    for widget in application.topLevelWidgets():
        if isinstance(widget, MainWindow):
            widget._set_query_actions_enabled(True)
            widget.recommendation_text.setPlainText(
                tr("Не удалось отобразить результат рекомендаций. "
                "Прогноз сохранён на экране; подробности записаны в desktop-errors.log.")
            )
            widget.statusBar().showMessage(tr('Ошибка интерфейса: {0}: {1}', exc_type.__name__, exc_value))
            break


def _warm_inference_models(xgboost_path, dqn_path, strategy_path):
    from .model_cache import load_joblib_model
    from .dqn import dqn_action_encoding_version

    load_joblib_model(xgboost_path)
    load_joblib_model(strategy_path)
    dqn_action_encoding_version(dqn_path)


class Worker:
    def __init__(self, function, *args, **kwargs):
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            result = self.function(*self.args, **self.kwargs)
        except Exception as exc:  # GUI boundary: show a safe, useful error
            traceback.print_exc()
            try:
                ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
                with (ARTIFACT_ROOT / "desktop-errors.log").open(
                    "a", encoding="utf-8"
                ) as stream:
                    stream.write(traceback.format_exc() + "\n")
            except OSError:
                pass
            notes = "\n".join(getattr(exc, "__notes__", []))
            self.signals.failed.emit(f"{type(exc).__name__}: {exc}" + (f"\n{notes}" if notes else ""))
        else:
            self.signals.succeeded.emit(result)
        finally:
            self.signals.completed.emit(self)


def _format_index_action(action) -> str:
    keys = ", ".join(f'"{name}"' for name in action.key_columns)
    ddl = f'CREATE INDEX ON "{action.schema_name}"."{action.table_name}" ({keys})'
    if action.include_columns:
        includes = ", ".join(f'"{name}"' for name in action.include_columns)
        ddl += f" INCLUDE ({includes})"
    return ddl + ";"


def _format_structural_recommendations(recommendations) -> str:
    if not recommendations:
        return tr("Структурные рекомендации: обоснованных гипотез не найдено.")
    categories = {
        "aggregation": tr("Агрегация"),
        "join": "JOIN",
        "sort": tr("Сортировка"),
        "materialized_view": tr("Материализованное представление"),
    }
    priorities = {"high": tr("высокий"), "medium": tr("средний"), "low": tr("низкий")}
    lines = [
        tr("СТРУКТУРНЫЕ РЕКОМЕНДАЦИИ — гипотезы, требуют отдельной проверки:")
    ]
    for position, item in enumerate(recommendations, start=1):
        lines.extend(
            (
                tr('{0}. [{1}; приоритет: {2}] {3}', position, categories[item.category.value], priorities[item.priority.value], item.title),
                tr('   Основание: {0}', item.evidence),
                tr('   Действие: {0}', item.action),
                tr('   Проверка: {0}', item.verification),
            )
        )
        if item.suggested_sql:
            lines.append(tr('   Шаблон SQL:\n{0}', item.suggested_sql))
    return "\n".join(lines)


def _sql_editor_identity(sql_text: str) -> str:
    """Normalize harmless formatting and a trailing semicolon for UI state checks."""
    from sqlglot import parse_one

    normalized = sql_text.strip().removesuffix(";").strip()
    try:
        return parse_one(normalized, read="postgres").sql(dialect="postgres")
    except Exception:
        return " ".join(normalized.split())


def _format_prediction(prediction) -> str:
    if prediction.estimate_source == "exact_history":
        return tr('{0:.2f} мс\nоценка по предыдущим\nизмерениям этого SQL', prediction.predicted_time_ms)
    source = (
        tr("ML + профиль БД")
        if prediction.estimate_source == "database_profile"
        else tr("ML-модель")
    )
    return tr('{0:.2f} мс\nориентир: {1}', prediction.predicted_time_ms, source)


def _prediction_tooltip(prediction) -> str:
    if prediction.estimate_source == "exact_history":
        return tr("Оценка основана на предыдущих измерениях этого SQL.")
    message = tr("Время оценено по плану PostgreSQL без выполнения запроса.")
    if prediction.unseen_template_test:
        count, rate = prediction.unseen_template_test
        message += (tr(' В контрольной выборке базовой модели из {0} запросов с новыми шаблонами доля прогнозов с ошибкой до ±20% составила {1:.1f}%.', count, rate))
    return message


def _format_index_impact(step: SequentialRecommendationStep) -> str:
    index_mib = step.index_size_bytes / 1024 / 1024
    relation_mib = step.target_relation_size_bytes / 1024 / 1024
    storage_ratio = (
        step.index_size_bytes / step.target_relation_size_bytes
        if step.target_relation_size_bytes > 0
        else None
    )
    storage_text = tr('+{0:.2f} МиБ', index_mib)
    if storage_ratio is not None:
        storage_text += (
            tr(' ({0:.1%} от текущего полного размера таблицы {1:.2f} МиБ)', storage_ratio, relation_mib)
        )
        if storage_ratio >= 0.25:
            storage_risk = tr("заметный")
        elif storage_ratio >= 0.10:
            storage_risk = tr("умеренный")
        else:
            storage_risk = tr("небольшой")
    else:
        storage_risk = tr("не определён")
    writes = (
        step.target_insert_count
        + step.target_update_count
        + step.target_delete_count
    )
    if writes:
        activity = (
            tr('статистика PostgreSQL: INSERT={0:,}, UPDATE={1:,}, DELETE={2:,}', step.target_insert_count, step.target_update_count, step.target_delete_count)
        )
    else:
        activity = (
            tr("PostgreSQL не зарегистрировал операции записи после последнего "
            "сброса статистики")
        )
    overlap = (
        tr('   • Пересечение: {0} существующих индексов с такими ведущими ключами, но без полного покрытия кандидата. Новый индекс будет дополнительным; старые индексы автоматически не удаляются.', step.target_key_overlap_count)
        if step.target_key_overlap_count else
        tr("   • Пересечение: подходящий обычный B-tree с такими ведущими ключами не найден.")
    )
    if step.target_key_overlap_count is None:
        overlap = tr("   • Пересечение: сведения о существующих ведущих ключах не сохранены.")
    payload = (
        "   • INCLUDE: " + ", ".join(step.action.include_columns) +
        tr(". Это хранимые данные, не ключи поиска или сортировки; index-only scan "
        "зависит также от видимости строк. Обновление этих столбцов может препятствовать HOT.")
        if step.action.include_columns else tr("   • INCLUDE: дополнительных столбцов нет.")
    )
    gain = step.before_time_ms - step.after_time_ms
    payback = (
        tr('   • Только стоимость построения: около {0} повторений этого SELECT при сохранении измеренной экономии. Это грубый ориентир без стоимости записи, хранения и изменения нагрузки.', max(1, math.ceil(step.creation_time_ms / gain)))
        if gain > 0 and step.creation_time_ms > 0 else
        tr("   • Окупаемость построения не оценена: недостаточно измерений.")
    )
    return "\n".join(
        (
            tr("   Оценка влияния на другие операции:"),
            tr("   • Ключи B-tree: ") + ", ".join(step.action.key_columns) + ".",
            payload,
            overlap,
            tr('   • Диск: {0}.', storage_text),
            (
                tr('   • Индексов на таблице: сейчас {0}, после применения будет {1}.', step.target_existing_index_count, step.target_existing_index_count + 1)
            ),
            (
                tr("   • Запись: INSERT обслуживает ещё один B-tree; UPDATE индексируемых "
                "ключей и INCLUDE-столбцов может препятствовать HOT. DELETE и последующая "
                "очистка также добавляют работу; фактическая "
                "задержка записи этим тестом не измерялась.")
            ),
            tr('   • Наблюдаемая активность таблицы: {0}. Это счётчики, не частота и не прогноз нагрузки.', activity),
            (
                tr('   • Построение в тесте: {0:.2f} мс; обычный CREATE INDEX может блокировать запись, поэтому в production нужно окно обслуживания или CREATE INDEX CONCURRENTLY.', step.creation_time_ms)
            ),
            payback,
            (
                tr("   • Другие SELECT: PostgreSQL может не использовать индекс, "
                "но дополнительный индекс занимает диск и кэш. Ускорение доказано "
                "только для текущего SQL; влияние на общую нагрузку не измерено.")
            ),
            (
                tr('   • Итог риска: влияние на хранилище — {0}; влияние на задержку записи — не определено без отдельного теста репрезентативной нагрузки.', storage_risk)
            ),
        )
    )


def _format_index_candidate_checks(plan: SequentialRecommendationPlan) -> str:
    if not plan.candidate_checks:
        return ""
    reasons = {
        "index_not_used": tr("PostgreSQL не использовал индекс"),
        "non_positive_reward": tr("наградой не компенсированы издержки"),
        "absolute_gain_too_small": tr("недостаточная абсолютная экономия"),
        "relative_gain_too_small": tr("недостаточный относительный выигрыш"),
        "budget_exceeded": tr("превышен бюджет размера"),
        "statement_timeout": tr("проверка остановлена по тайм-ауту"),
    }
    lines = [tr('Фактически проверено кандидатов: {0} (лимит {1} на шаг).', len(plan.candidate_checks), plan.max_candidates_per_step),
             tr("Это ограниченная проверка по рейтингу модели, не полный перебор всех индексов.")]
    for number, check in enumerate(plan.candidate_checks, 1):
        status = tr("принят в проверенный план") if check.accepted else reasons.get(check.rejection_reason, check.rejection_reason or tr("отклонён"))
        time = (tr('{0:.2f} → {1:.2f} мс', check.before_time_ms, check.after_time_ms)
                if check.after_time_ms is not None else tr("замер с индексом не завершён"))
        lines.append(tr('{0}. Шаг {1}: {2}\n   {3}; {4}.', number, check.plan_step, _format_index_action(check.action), status, time))
    lines.append(tr("Отклонённые индексы удалялись перед следующей пробой; по завершении теста откатан и принятый план."))
    return "\n".join(lines)


def _format_verified_index_summary(
    plan: SequentialRecommendationPlan | None,
) -> str:
    if plan is None or not plan.steps:
        return ""
    lines = [
        tr("ПРОВЕРЕННЫЙ ИНДЕКСНЫЙ ПЛАН — остаётся действующей рекомендацией:"),
        (
            tr('Фактическое время: {0:.2f} → {1:.2f} мс ({2:+.1%}).', plan.baseline_time_ms, plan.final_time_ms, plan.measured_improvement_ratio)
        ),
    ]
    for number, step in enumerate(plan.steps, start=1):
        lines.extend(
            (
                f"{number}. {_format_index_action(step.action)}",
                _format_index_impact(step),
            )
        )
    return "\n".join(lines)


class MainWindow(DesktopWorkflowMixin, DesktopConnectionsMixin, DesktopSessionMixin, TransactionTabMixin, QMainWindow):
    reopen_requested = pyqtSignal()

    def __init__(self, *, language=None, demo=False) -> None:
        super().__init__()
        ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
        self.preferences = open_preferences(QSettings)
        # A demo uses its own profile and a fixed language for all stages.
        self._fixed_language = demo
        code = language or self.preferences.value("ui_language", "ru")
        self.ui_language = "en" if code == "en" else "ru"
        set_language(self.ui_language)
        if self.ui_language == "en":
            self.setLocale(QLocale("en_US"))
        self.language_selectors = []
        self._active_workers: set[Worker] = set()
        self.history_records = []
        self._rewrite_choice_plan: SQLRewritePlan | None = None
        self.last_prediction_ms: float | None = None
        self.last_prediction_source = "ml"
        self.last_uncalibrated_prediction_ms: float | None = None
        self.last_query_run_id: int | None = None
        self.last_analyzed_sql: str | None = None
        self.last_structural_recommendations = ()
        self.last_sequential_plan: SequentialRecommendationPlan | None = None
        self.managed_index_deployment: ManagedIndexDeployment | None = None
        self.structural_feedback_state: dict[int, str] = {}
        self.verified_rewrite_original_sql: str | None = None
        self.verified_rewrite_sql: str | None = None
        self.applied_rewrite_original_sql: str | None = None
        self.applied_rewrite_sql: str | None = None
        self.verified_rewrite_title: str | None = None
        self.verified_rewrite_baseline_ms: float | None = None
        self.verified_rewrite_candidate_ms: float | None = None
        self.rewrite_measurement_operation: str | None = None
        self._rewrite_check_active = False
        self._rewrite_journal_source = "desktop"
        self._query_operation_active = False
        self.experiment_report: ExperimentReport | None = None
        self.candidate_directories: dict[str, Path] = {}
        self.setWindowTitle("Predictive Query Optimization")
        if APP_ICON.is_file():
            self.setWindowIcon(QIcon(str(APP_ICON)))
        self.resize(1180, 760)

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self._build_analysis_tab()
        self._build_history_tab()
        self._build_settings_tab()
        self._build_experiments_tab()
        self._build_training_tab()
        self._build_transaction_tab()
        self._build_session_controls()
        self._build_workflow()
        self._refresh_calibration_status()
        self._refresh_managed_index_state()
        self._apply_style()
        self.statusBar().showMessage(tr("Готово"))

    def _language_selector(self):
        selector = QComboBox()
        selector.setAccessibleName("Язык / Language")
        for code, name in LANGUAGES.items():
            selector.addItem(name, code)
        selector.setCurrentIndex(selector.findData(self.ui_language))
        selector.activated.connect(lambda _: self._choose_language(selector.currentData()))
        self.language_selectors.append(selector)
        return selector

    def _choose_language(self, code):
        for selector in self.language_selectors:
            selector.setCurrentIndex(selector.findData(self.ui_language))
        if self._fixed_language or code not in LANGUAGES or code == self.ui_language:
            return
        if not self._user_action_ready(database=False):
            return
        answer = QMessageBox.question(
            self, "Язык / Language",
            "Reopen the workspace in English? Unsaved edits, results and session passwords will be cleared."
            if code == "en" else
            "Открыть рабочее окно заново на русском? Несохранённые правки, результаты и пароли сеанса будут сброшены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.preferences.setValue("ui_language", code)
        self.preferences.sync()
        if self.preferences.status() != QSettings.Status.NoError:
            QMessageBox.warning(self, "Язык / Language", tr("Не удалось сохранить выбранный язык."))
            return
        self.reopen_requested.emit()

    def _start_worker(self, worker: Worker) -> None:
        """Use Python-owned thread states; deliver results to Qt only via signals."""
        self._active_workers.add(worker)
        self._sync_application_availability()
        self._refresh_trial_controls()
        self._sync_transaction_controls()
        self._sync_history_decision_controls()
        worker.signals.completed.connect(
            self._worker_completed, Qt.ConnectionType.QueuedConnection
        )
        Thread(target=worker.run, name="pqo-worker", daemon=True).start()

    @pyqtSlot(object)
    def _worker_completed(self, worker):
        self._active_workers.discard(worker)
        self._sync_application_availability()
        self._refresh_trial_controls()
        self._sync_transaction_controls()
        self._sync_history_decision_controls()

    def closeEvent(self, event):
        if self._active_workers:
            self.statusBar().showMessage(tr("Дождитесь завершения фоновой операции перед закрытием."))
            event.ignore()
            return
        super().closeEvent(event)

    def _set_query_actions_enabled(self, enabled: bool) -> None:
        self._query_operation_active = not enabled
        enabled = enabled and not self._active_workers
        self._sync_transaction_controls()
        self._refresh_trial_controls()
        self._sync_history_decision_controls()
        self.sql_editor.setReadOnly(not enabled)
        self.analyze_button.setEnabled(enabled)
        self.deep_analyze_button.setEnabled(enabled)
        self.rewrite_analyze_button.setEnabled(enabled)
        self.rewrite_editor.setReadOnly(not enabled)
        self.rewrite_candidate_combo.setEnabled(enabled and self._rewrite_choice_plan is not None)
        self.rewrite_journal_check.setEnabled(enabled)
        for control in (self.threshold_spin, self.minimum_gain_spin,
                        self.minimum_gain_percent_spin, self.persist_check,
                        self.calibrate_button, self.batch_calibrate_button):
            control.setEnabled(enabled)
        self._sync_variant_button()
        if not enabled:
            self.apply_indexes_button.setEnabled(False)
            self.rollback_indexes_button.setEnabled(False)
            self.apply_rewrite_button.setEnabled(False)
            self.rollback_rewrite_button.setEnabled(False)
            return
        self.apply_indexes_button.setEnabled(
            self.managed_index_deployment is None
            and self.last_sequential_plan is not None
            and bool(self.last_sequential_plan.steps)
        )
        self.rollback_indexes_button.setEnabled(
            self.managed_index_deployment is not None
        )
        self._sync_rewrite_apply_button()
        self.rollback_rewrite_button.setEnabled(self.applied_rewrite_sql is not None)

    def _query_action_failed(self, message: str) -> None:
        self._finish_deep_operation()
        self._set_query_actions_enabled(True)
        if self._rewrite_check_active:
            self._rewrite_check_active = False
            self.variant_status.setText(tr('Проверка не завершена: {0}', message))
            self.rewrite_notice.setText(tr('Проверка переписывания не завершена: {0}', message))
            self.rewrite_notice.show()
            if self.rewrite_journal_check.isChecked():
                self._refresh_rewrite_journal()
        if self.rewrite_measurement_operation is not None:
            self.rewrite_measurement_operation = None
            self.rewrite_management_status.setText(
                tr("Текст SQL изменён, но контрольный замер завершился ошибкой. "
                "Можно повторить анализ или вернуть исходный SQL.")
            )
        self._task_failed(message)

    def _build_analysis_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)

        title = QLabel(tr("Анализ SQL-запроса"))
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        self.analysis_database_target = QLabel()
        self.analysis_database_target.setTextFormat(Qt.TextFormat.PlainText)
        self.analysis_database_target.setWordWrap(True)
        layout.addWidget(self.analysis_database_target)

        self.rewrite_notice = QLabel()
        self.rewrite_notice.setWordWrap(True)
        self.rewrite_notice.setTextFormat(Qt.TextFormat.PlainText)
        self.rewrite_notice.setStyleSheet("background: #1e293b; color: #f8fafc; padding: 10px; border: 1px solid #60a5fa;")
        self.rewrite_notice.hide()
        layout.addWidget(self.rewrite_notice)

        self.sql_editor = QPlainTextEdit()
        self.sql_editor.setPlaceholderText(tr("Введите один SELECT или WITH-запрос…"))
        self.sql_editor.setPlainText(
            "SELECT flight_id, scheduled_departure\n"
            "FROM aviation.flights\n"
            "WHERE departure_airport = 'MSQ'\n"
            "ORDER BY scheduled_departure"
        )
        self.sql_editor.setMinimumHeight(210)
        self.sql_editor.setFont(QFont("Cascadia Mono", 10))
        self.sql_editor.textChanged.connect(self._sync_rewrite_apply_button)
        self.sql_editor.textChanged.connect(self._sync_variant_button)
        self.sql_editor.textChanged.connect(self._invalidate_rewrite_candidates)
        self.sql_splitter = QSplitter(Qt.Orientation.Horizontal)
        source_group = QGroupBox(tr("Исходный / текущий SQL"))
        source_layout = QVBoxLayout(source_group)
        source_layout.addWidget(self.sql_editor)
        self.sql_splitter.addWidget(source_group)
        variant_group = QGroupBox(tr("Вариант SQL — отдельно от исходного"))
        variant_layout = QVBoxLayout(variant_group)
        self.rewrite_candidate_combo = QComboBox()
        self.rewrite_candidate_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.rewrite_candidate_combo.setMinimumContentsLength(24)
        self.rewrite_candidate_combo.setPlaceholderText(tr("Проверенные варианты появятся после анализа"))
        self.rewrite_candidate_combo.setEnabled(False)
        self.rewrite_candidate_combo.setVisible(False)
        self.rewrite_candidate_combo.currentIndexChanged.connect(self._select_rewrite_candidate)
        variant_layout.addWidget(self.rewrite_candidate_combo)
        self.rewrite_candidate_details = QPlainTextEdit()
        self.rewrite_candidate_details.setReadOnly(True)
        self.rewrite_candidate_details.setVisible(False)
        self.rewrite_candidate_details.setMaximumHeight(105)
        self.rewrite_candidate_details.setPlaceholderText(tr("Статус и замеры выбранного варианта"))
        variant_layout.addWidget(self.rewrite_candidate_details)
        self.rewrite_editor = QPlainTextEdit()
        self.rewrite_editor.setFont(QFont("Cascadia Mono", 10))
        self.rewrite_editor.setMinimumHeight(210)
        self.rewrite_editor.setPlaceholderText(
            tr("Здесь появится автоматический вариант. Можно изменить текст или "
            "вставить свой SELECT, затем отдельно проверить его и измерить.")
        )
        variant_layout.addWidget(self.rewrite_editor)
        self.compare_variant_button = QPushButton(tr("Проверить вариант и измерить оба SQL"))
        self.compare_variant_button.setEnabled(False)
        self.compare_variant_button.clicked.connect(self._start_variant_comparison)
        variant_layout.addWidget(self.compare_variant_button)
        self.rewrite_journal_check = QCheckBox(tr("Сохранять проверки SQL в локальный журнал"))
        self.rewrite_journal_check.setChecked(
            str(self.preferences.value("rewrite_journal_enabled", "true")).lower() in {"1", "true", "yes"}
        )
        self.rewrite_journal_check.setToolTip(
            tr("Локально сохраняются оба SQL, включая литералы, планы и замеры. "
            "Пароль подключения не сохраняется. Независимо от истории pqo; "
            "данные не отправляются наружу и не используются для обучения автоматически.")
        )
        self.rewrite_journal_check.toggled.connect(
            lambda checked: self.preferences.setValue("rewrite_journal_enabled", checked)
        )
        variant_layout.addWidget(self.rewrite_journal_check)
        self.variant_status = QLabel(tr("Исходный SQL слева не меняется при сравнении."))
        self.variant_status.setWordWrap(True)
        variant_layout.addWidget(self.variant_status)
        self.rewrite_editor.textChanged.connect(self._variant_edited)
        self.sql_diff_view = SQLDiffView(self.sql_editor, self.rewrite_editor)
        self.sql_splitter.addWidget(variant_group)
        self.sql_splitter.setSizes([600, 600])
        layout.addWidget(self.sql_splitter)

        controls = QHBoxLayout()
        self.analyze_button = QPushButton(tr("Быстрый ML-прогноз"))
        self.analyze_button.setObjectName("primaryButton")
        self.analyze_button.setToolTip(
            tr("Строит оценочный EXPLAIN-план, собирает признаки SQL и БД и "
            "выдаёт ML-прогноз без выполнения запроса.")
        )
        self.analyze_button.clicked.connect(self._start_analysis)
        controls.addWidget(self.analyze_button)
        self.deep_analyze_button = QPushButton(tr("Глубокий анализ индексов"))
        self.deep_analyze_button.setToolTip(
            tr("Выполняет SELECT через EXPLAIN ANALYZE и проверяет до двух "
            "временных индексов с полным откатом.")
        )
        self.deep_analyze_button.clicked.connect(self._start_sequential_analysis)
        controls.addWidget(self.deep_analyze_button)
        self.cancel_deep_button = QPushButton(tr("Отменить анализ"))
        self.cancel_deep_button.setVisible(False)
        self.cancel_deep_button.clicked.connect(self._cancel_deep_analysis)
        controls.addWidget(self.cancel_deep_button)
        self.rewrite_analyze_button = QPushButton(
            tr("Проверить безопасное переписывание SQL")
        )
        self.rewrite_analyze_button.setToolTip(
            tr("Формирует безопасные варианты SQL, доказывает эквивалентность "
            "результатов и измеряет фактическое время выполнения.")
        )
        self.rewrite_analyze_button.clicked.connect(self._start_rewrite_analysis)
        controls.addWidget(self.rewrite_analyze_button)
        self.persist_check = QCheckBox(tr("Сохранять в служебную историю"))
        self.persist_check.setChecked(
            str(self.preferences.value("persist_analysis", "false")).lower()
            in {"1", "true", "yes"}
        )
        self.persist_check.setToolTip(
            tr("История сохраняется через отдельное служебное подключение в настройках. "
            "Установка pqo в исследуемой БД не требуется.")
        )
        controls.addWidget(self.persist_check)
        controls.addStretch()
        controls.addWidget(QLabel(tr("Порог рекомендации, мс:")))
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0, 1_000_000)
        self.threshold_spin.setDecimals(1)
        self.threshold_spin.setValue(
            read_number(self.preferences, "threshold_ms", 50.0, minimum=0, maximum=1_000_000)
        )
        controls.addWidget(self.threshold_spin)
        layout.addLayout(controls)

        evidence_controls = QHBoxLayout()
        evidence_controls.addWidget(QLabel(tr("Минимальный фактический выигрыш:")))
        self.minimum_gain_spin = QDoubleSpinBox()
        self.minimum_gain_spin.setRange(0, 1_000_000)
        self.minimum_gain_spin.setDecimals(1)
        self.minimum_gain_spin.setSuffix(tr(" мс"))
        self.minimum_gain_spin.setValue(
            read_number(self.preferences, "minimum_gain_ms", 5.0, minimum=0, maximum=1_000_000)
        )
        evidence_controls.addWidget(self.minimum_gain_spin)
        self.minimum_gain_percent_spin = QDoubleSpinBox()
        self.minimum_gain_percent_spin.setRange(0, 100)
        self.minimum_gain_percent_spin.setDecimals(1)
        self.minimum_gain_percent_spin.setSuffix(" %")
        self.minimum_gain_percent_spin.setValue(
            read_number(self.preferences, "minimum_gain_percent", 5.0, minimum=0, maximum=100)
        )
        evidence_controls.addWidget(self.minimum_gain_percent_spin)
        evidence_hint = QLabel(
            tr("Совет принимается, только если выполнены порог времени и оба условия выигрыша.")
        )
        evidence_hint.setObjectName("mutedLabel")
        evidence_controls.addWidget(evidence_hint)
        evidence_controls.addStretch()
        layout.addLayout(evidence_controls)

        calibration_controls = QHBoxLayout()
        self.use_calibration_check = QCheckBox(tr("Использовать калибровку этой БД"))
        self.use_calibration_check.setChecked(True)
        self.use_calibration_check.setVisible(False)
        calibration_controls.addWidget(self.use_calibration_check)
        self.calibrate_button = QPushButton(tr("Добавить текущий SQL в калибровку"))
        self.calibrate_button.clicked.connect(self._start_calibration)
        self.calibrate_button.setVisible(False)
        calibration_controls.addWidget(self.calibrate_button)
        self.batch_calibrate_button = QPushButton(
            tr("Предварительно калибровать по файлу SQL")
        )
        self.batch_calibrate_button.setToolTip(
            tr("Выполняет до 30 разделённых точкой с запятой SELECT/WITH-запросов "
            "и сравнивает MAE до и после калибровки.")
        )
        self.batch_calibrate_button.clicked.connect(self._start_batch_calibration)
        calibration_controls.addWidget(self.batch_calibrate_button)
        self.calibration_status = QLabel(tr("Калибровка: профиль не создан"))
        self.calibration_status.setObjectName("mutedLabel")
        calibration_controls.addWidget(self.calibration_status)
        calibration_controls.addStretch()
        layout.addLayout(calibration_controls)

        metrics = QGridLayout()
        self.predicted_value = self._metric_card(
            metrics, 0, tr("ML-прогноз (без выполнения SQL)"), "—"
        )
        self.predicted_value.setToolTip(
            tr("Оценка строится по EXPLAIN без ANALYZE, признакам SQL, "
            "плана и подключённой БД. Сам SELECT не выполняется.")
        )
        self.cost_value = self._metric_card(metrics, 1, tr("Стоимость плана"), "—")
        self.rows_value = self._metric_card(metrics, 2, tr("Строки плана"), "—")
        self.node_value = self._metric_card(metrics, 3, tr("Корневой узел"), "—")
        layout.addLayout(metrics)

        recommendation_group = QGroupBox(tr("Рекомендации по оптимизации"))
        recommendation_layout = QVBoxLayout(recommendation_group)
        self.recommendation_text = QPlainTextEdit()
        self.recommendation_text.setReadOnly(True)
        self.recommendation_text.setMaximumHeight(300)
        self.recommendation_text.setPlaceholderText(
            tr("Рекомендация появится после анализа достаточно долгого запроса.")
        )
        recommendation_layout.addWidget(self.recommendation_text)

        index_management_row = QHBoxLayout()
        self.apply_indexes_button = QPushButton(
            tr("Создать индексы в выбранной БД")
        )
        self.apply_indexes_button.setEnabled(False)
        self.apply_indexes_button.setToolTip(
            tr("Создаёт только индексы из последнего глубокого анализа, фиксирует "
            "их в PostgreSQL и повторяет фактический замер.")
        )
        self.apply_indexes_button.clicked.connect(self._start_apply_indexes)
        index_management_row.addWidget(self.apply_indexes_button)
        self.rollback_indexes_button = QPushButton(tr("Откатить применённые индексы"))
        self.rollback_indexes_button.setEnabled(False)
        self.rollback_indexes_button.setToolTip(
            tr("Удаляет только индексы, созданные приложением и записанные в "
            "локальном журнале управляемых индексов.")
        )
        self.rollback_indexes_button.clicked.connect(self._start_rollback_indexes)
        index_management_row.addWidget(self.rollback_indexes_button)
        self.index_management_status = QLabel(
            tr("Сначала выполните глубокий анализ индексов.")
        )
        self.index_management_status.setObjectName("mutedLabel")
        index_management_row.addWidget(self.index_management_status, 2)
        recommendation_layout.addLayout(index_management_row)

        rewrite_management_row = QHBoxLayout()
        self.apply_rewrite_button = QPushButton(
            tr("Заменить SQL в редакторе и измерить")
        )
        self.apply_rewrite_button.setEnabled(False)
        self.apply_rewrite_button.setToolTip(
            tr("Заменяет текст в редакторе на доказанно эквивалентный вариант и "
            "повторяет фактический анализ. Схема и данные БД не изменяются.")
        )
        self.apply_rewrite_button.clicked.connect(self._apply_verified_rewrite)
        rewrite_management_row.addWidget(self.apply_rewrite_button)
        self.rollback_rewrite_button = QPushButton(
            tr("Вернуть исходный SQL и измерить")
        )
        self.rollback_rewrite_button.setEnabled(False)
        self.rollback_rewrite_button.setToolTip(
            tr("Возвращает исходный текст запроса в редактор и повторяет измерение.")
        )
        self.rollback_rewrite_button.clicked.connect(self._rollback_applied_rewrite)
        rewrite_management_row.addWidget(self.rollback_rewrite_button)
        self.rewrite_management_status = QLabel(
            tr("Сначала выполните проверку переписывания SQL.")
        )
        self.rewrite_management_status.setObjectName("mutedLabel")
        self.rewrite_management_status.setWordWrap(True)
        rewrite_management_row.addWidget(self.rewrite_management_status, 2)
        recommendation_layout.addLayout(rewrite_management_row)

        self.structural_management_group = QGroupBox(
            tr("Структурные рекомендации — отдельная проверка")
        )
        structural_management_layout = QVBoxLayout(
            self.structural_management_group
        )
        feedback_explanation = QLabel(
            tr("Обратная связь по структурным советам (не управление индексами). "
            "Становится доступна только для рекомендаций, сохранённых в истории pqo.")
        )
        feedback_explanation.setObjectName("mutedLabel")
        feedback_explanation.setWordWrap(True)
        structural_management_layout.addWidget(feedback_explanation)

        feedback_row = QHBoxLayout()
        self.structural_recommendation_combo = QComboBox()
        self.structural_recommendation_combo.setEnabled(False)
        self.structural_recommendation_combo.currentIndexChanged.connect(
            self._sync_structural_feedback_controls
        )
        feedback_row.addWidget(self.structural_recommendation_combo, 2)
        self.structural_feedback_note = QLineEdit()
        self.structural_feedback_note.setPlaceholderText(tr("Комментарий (необязательно)"))
        feedback_row.addWidget(self.structural_feedback_note, 2)
        self.accept_structural_button = QPushButton(tr("Принять"))
        self.accept_structural_button.setEnabled(False)
        self.accept_structural_button.clicked.connect(
            lambda: self._submit_structural_decision(
                RecommendationDecision.ACCEPTED
            )
        )
        feedback_row.addWidget(self.accept_structural_button)
        self.reject_structural_button = QPushButton(tr("Отклонить"))
        self.reject_structural_button.setEnabled(False)
        self.reject_structural_button.clicked.connect(
            lambda: self._submit_structural_decision(
                RecommendationDecision.REJECTED
            )
        )
        feedback_row.addWidget(self.reject_structural_button)
        structural_management_layout.addLayout(feedback_row)

        measurement_row = QHBoxLayout()
        measurement_row.addWidget(QLabel(tr("Фактический замер, мс: до")))
        self.structural_before_spin = QDoubleSpinBox()
        self.structural_before_spin.setRange(0, 1_000_000_000)
        self.structural_before_spin.setDecimals(3)
        self.structural_before_spin.setSpecialValueText("—")
        self.structural_before_spin.setEnabled(False)
        measurement_row.addWidget(self.structural_before_spin)
        measurement_row.addWidget(QLabel(tr("после")))
        self.structural_after_spin = QDoubleSpinBox()
        self.structural_after_spin.setRange(0, 1_000_000_000)
        self.structural_after_spin.setDecimals(3)
        self.structural_after_spin.setSpecialValueText("—")
        self.structural_after_spin.setEnabled(False)
        measurement_row.addWidget(self.structural_after_spin)
        self.save_structural_measurement_button = QPushButton(tr("Сохранить замер"))
        self.save_structural_measurement_button.setEnabled(False)
        self.save_structural_measurement_button.clicked.connect(
            self._submit_structural_measurement
        )
        measurement_row.addWidget(self.save_structural_measurement_button)
        self.validate_structural_button = QPushButton(tr("Проверить автоматически"))
        self.validate_structural_button.setEnabled(False)
        self.validate_structural_button.setToolTip(
            tr("Выполняет исходный и пробный варианты внутри транзакции с полным откатом.")
        )
        self.validate_structural_button.clicked.connect(
            self._start_structural_validation
        )
        measurement_row.addWidget(self.validate_structural_button)
        self.structural_feedback_status = QLabel(
            tr("Сохраните анализ в историю, чтобы оставить обратную связь.")
        )
        self.structural_feedback_status.setObjectName("mutedLabel")
        measurement_row.addWidget(self.structural_feedback_status, 2)
        structural_management_layout.addLayout(measurement_row)
        recommendation_layout.addWidget(self.structural_management_group)
        layout.addWidget(recommendation_group)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        self.analysis_scroll = scroll
        self.tabs.addTab(scroll, tr("Анализ"))

    def _metric_card(self, layout: QGridLayout, column: int, caption: str, value: str):
        box = QGroupBox(caption)
        box_layout = QVBoxLayout(box)
        label = QLabel(value)
        label.setObjectName("metricValue")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box_layout.addWidget(label)
        layout.addWidget(box, 0, column)
        return label

    def _build_history_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        header = QHBoxLayout()
        title = QLabel(tr("История анализа"))
        title.setObjectName("pageTitle")
        header.addWidget(title)
        header.addStretch()
        refresh = self.history_refresh_button = QPushButton(tr("Обновить"))
        refresh.clicked.connect(self._refresh_history)
        header.addWidget(refresh)
        self.history_export_button = QPushButton(tr("Экспорт CSV/JSON"))
        self.history_export_button.setEnabled(False)
        self.history_export_button.clicked.connect(self._export_history)
        header.addWidget(self.history_export_button)
        layout.addLayout(header)

        self.history_table = QTableWidget(0, 12)
        self.history_table.setHorizontalHeaderLabels(
            [
                "ID", tr("Время"), "SQL", tr("ML-прогноз"), tr("План"),
                tr("Рекомендация"), "Q/Reward", tr("Факт до → после"),
                tr("Выигрыш"), tr("Итог глубокого анализа"), tr("Структурная ОС"), tr("БД источника"),
            ]
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header_view = self.history_table.horizontalHeader()
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.history_table)
        decisions = QHBoxLayout()
        self.history_accept_index_button = QPushButton(tr("Принять индексный кандидат"))
        self.history_reject_index_button = QPushButton(tr("Отклонить индексный кандидат"))
        self.history_accept_index_button.clicked.connect(lambda: self._record_history_index_decision("accepted"))
        self.history_reject_index_button.clicked.connect(lambda: self._record_history_index_decision("rejected"))
        decisions.addWidget(self.history_accept_index_button)
        decisions.addWidget(self.history_reject_index_button)
        self.history_index_decision_status = QLabel(tr("Решение сохраняется в истории. Индексы применяются на вкладке «Анализ»."))
        self.history_index_decision_status.setWordWrap(True)
        decisions.addWidget(self.history_index_decision_status, 1)
        layout.addLayout(decisions)
        self.history_candidate_details = QPlainTextEdit()
        self.history_candidate_details.setReadOnly(True)
        self.history_candidate_details.setPlaceholderText(tr("Выберите запись истории для просмотра индексных проб."))
        self.history_candidate_details.setMaximumHeight(200)
        layout.addWidget(self.history_candidate_details)
        self.history_table.itemSelectionChanged.connect(self._show_history_candidate_details)
        self._sync_history_decision_controls()
        journal_group = QGroupBox(tr("Локальный журнал переписываний — без служебной схемы pqo"))
        journal_layout = QVBoxLayout(journal_group)
        journal_controls = QHBoxLayout()
        self.rewrite_journal_refresh_button = QPushButton(tr("Обновить журнал"))
        self.rewrite_journal_refresh_button.clicked.connect(self._refresh_rewrite_journal)
        journal_controls.addWidget(self.rewrite_journal_refresh_button)
        self.rewrite_journal_export_button = QPushButton(tr("Экспорт журнала JSON/CSV"))
        self.rewrite_journal_export_button.clicked.connect(self._export_rewrite_journal)
        journal_controls.addWidget(self.rewrite_journal_export_button)
        journal_controls.addStretch()
        journal_layout.addLayout(journal_controls)
        self.rewrite_journal_status = QLabel(str(ARTIFACT_ROOT / "rewrite-journal"))
        self.rewrite_journal_status.setWordWrap(True)
        self.rewrite_journal_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        journal_layout.addWidget(self.rewrite_journal_status)
        self.rewrite_journal_table = QTableWidget(0, 8)
        self.rewrite_journal_table.setHorizontalHeaderLabels([
            tr("Время"), tr("Проверка / вариант"), tr("Правило"), tr("Строки совпали"), tr("До → после, мс"),
            tr("Выигрыш"), tr("Применим"), tr("Причина / этап"),
        ])
        self.rewrite_journal_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.rewrite_journal_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.rewrite_journal_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.rewrite_journal_table.setMinimumHeight(170)
        journal_layout.addWidget(self.rewrite_journal_table)
        layout.addWidget(journal_group)
        self.tabs.addTab(page, tr("История"))

    def _rewrite_journal_directory(self):
        return ARTIFACT_ROOT / "rewrite-journal" if self.rewrite_journal_check.isChecked() else None

    def _refresh_rewrite_journal(self):
        self.rewrite_journal_refresh_button.setEnabled(False)
        worker = Worker(journal_summary, ARTIFACT_ROOT / "rewrite-journal")
        worker.signals.succeeded.connect(self._show_rewrite_journal)
        worker.signals.failed.connect(self._rewrite_journal_failed)
        self._start_worker(worker)

    @pyqtSlot(object)
    def _show_rewrite_journal(self, rows):
        self.rewrite_journal_refresh_button.setEnabled(True)
        self.rewrite_journal_table.setRowCount(len(rows))
        states = {"completed": tr("завершено"), "running": tr("не завершено"), "failed": tr("ошибка"),
                  "unreadable": tr("повреждён файл"), "pending": tr("ожидает"), "not_checked": tr("не проверялся"), "error": tr("ошибка")}
        reasons = {"recommended": tr("выигрыш подтверждён"), "no_candidates": tr("нет вариантов"),
                   "below_runtime_threshold": tr("ниже порога"), "no_measured_improvement": tr("нет достаточного выигрыша"),
                   "improvement_too_small": tr("нет достаточного выигрыша"), "result_mismatch": tr("строки различаются"),
                   "verification_failed": tr("проверка не завершена"), "run_failed": tr("ошибка операции"), "error": tr("ошибка")}
        stages = {"baseline_probe": tr("исходный запрос"), "equivalence": tr("сравнение строк"), "measurement": tr("замеры"),
                  "estimated_plans": "EXPLAIN", "connection": tr("подключение"), "validation": tr("валидация"), "finished": tr("готово"), "pending": tr("ожидание")}
        for index, row in enumerate(rows):
            before, after = row["baseline_time_ms"], row["rewritten_time_ms"]
            reason = row["rejection_reason"] or row["terminal_reason"] or "—"
            reason = tr("тайм-аут") if (row.get("error") or {}).get("timed_out") else reasons.get(reason, reason)
            values = [row["started_at"] or "—", f"{states.get(row['status'], row['status'])} / {states.get(row['candidate_status'], row['candidate_status']) or '—'}",
                      row["rule_id"] or "—",
                      "—" if row["equivalence"] is None else tr("да") if row["equivalence"] else tr("нет"),
                      f"{before:.2f} → {after:.2f}" if before is not None and after is not None else "—",
                      f"{row['improvement_ratio']:+.1%}" if row["improvement_ratio"] is not None else "—",
                      tr("да") if row["accepted"] else tr("нет"),
                      f"{reason} / {stages.get(row.get('stage'), row.get('stage')) or '—'}"]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(tr('ID: {0}\nИсточник: {1}\nИсходный SQL:\n{2}\n\nВариант:\n{3}\n\nОшибка: {4}', row['run_id'], row.get('source'), row.get('original_sql') or '—', row.get('variant_sql') or '—', row.get('error') or '—'))
                self.rewrite_journal_table.setItem(index, column, item)
        self.rewrite_journal_status.setText(
            tr('Показано вариантов: {0} (последние 200 проверок). Планы и все прогоны — в JSON. Каталог: {1}', len(rows), ARTIFACT_ROOT / 'rewrite-journal')
        )

    def _rewrite_journal_failed(self, message):
        self.rewrite_journal_refresh_button.setEnabled(True)
        self.rewrite_journal_status.setText(message)

    def _export_rewrite_journal(self):
        selected, _ = QFileDialog.getSaveFileName(
            self, tr("Экспорт локального журнала"), str(ARTIFACT_ROOT / "rewrite-journal-export.json"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if not selected:
            return
        self.rewrite_journal_export_button.setEnabled(False)
        worker = Worker(export_rewrite_journal, ARTIFACT_ROOT / "rewrite-journal", selected)
        worker.signals.succeeded.connect(self._rewrite_journal_exported)
        worker.signals.failed.connect(self._rewrite_journal_export_failed)
        self._start_worker(worker)

    def _rewrite_journal_exported(self, path):
        self.rewrite_journal_export_button.setEnabled(True)
        self.rewrite_journal_status.setText(tr('Экспорт сохранён: {0}', path))

    def _rewrite_journal_export_failed(self, message):
        self.rewrite_journal_export_button.setEnabled(True)
        self.rewrite_journal_status.setText(message)

    def _build_settings_tab(self) -> None:
        page = self.settings_page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel(tr("Настройки"))
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        if not self._fixed_language:
            language_row = QHBoxLayout()
            language_row.addWidget(QLabel("Язык / Language"))
            language_row.addWidget(self._language_selector())
            language_row.addStretch()
            layout.addLayout(language_row)
        self._build_profile_header(layout)
        form = self.settings_form = QFormLayout()
        self._advanced_settings_rows = []

        defaults = DatabaseSettings.from_env()
        self.host_edit = QLineEdit(str(self.preferences.value("db_host", defaults.host)))
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(read_number(self.preferences, "db_port", defaults.port,
                                           minimum=1, maximum=65535, integer=True))
        self.database_edit = QLineEdit(
            str(self.preferences.value("db_name", defaults.dbname))
        )
        self.user_edit = QLineEdit(str(self.preferences.value("db_user", defaults.user)))
        self.allowed_schemas_edit = QLineEdit(
            str(
                self.preferences.value(
                    "allowed_schemas",
                    ",".join(sorted(defaults.allowed_schemas)),
                )
            )
        )
        local_credentials = (self.host_edit.text().strip().lower(), self.port_spin.value(), self.user_edit.text().strip())
        default_credentials = (defaults.host.lower(), defaults.port, defaults.user)
        self.password_edit = QLineEdit(defaults.password if local_credentials == default_credentials else "")
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.xgb_model_edit = QLineEdit(
            str(self.preferences.value("xgb_model", str(DEFAULT_XGB_MODEL)))
        )
        self.dqn_model_edit = QLineEdit(
            str(self.preferences.value("dqn_model", str(DEFAULT_DQN_MODEL)))
        )
        self.sequential_dqn_model_edit = QLineEdit(
            str(
                self.preferences.value(
                    "sequential_dqn_model", str(DEFAULT_SEQUENTIAL_DQN_MODEL)
                )
            )
        )
        self.strategy_model_edit = QLineEdit(
            str(
                self.preferences.value(
                    "strategy_model", str(DEFAULT_STRATEGY_MODEL)
                )
            )
        )
        form.addRow(tr("Хост"), self.host_edit)
        form.addRow(tr("Порт"), self.port_spin)
        form.addRow(tr("Исследуемая база"), self.database_edit)
        form.addRow(tr("Пользователь"), self.user_edit)
        form.addRow(tr("Пароль"), self.password_edit)
        self.allowed_schemas_edit.setPlaceholderText(tr("Можно ввести имена через запятую"))
        form.addRow(tr("Схемы для анализа"), self.allowed_schemas_edit)
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(tr("Модель XGBoost"), self._path_row(self.xgb_model_edit, False))
        trial_actions = QHBoxLayout()
        self.activate_trial_button = QPushButton(tr("Подключить plan-v1"))
        self.restore_model_button = QPushButton(tr("Вернуть прежние веса"))
        self.activate_trial_button.clicked.connect(self._activate_model_trial)
        self.restore_model_button.clicked.connect(self._rollback_model_trial)
        trial_actions.addWidget(self.activate_trial_button)
        trial_actions.addWidget(self.restore_model_button)
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(tr("Смена модели"), trial_actions)
        self.trial_model_status = QLabel()
        self.trial_model_status.setWordWrap(True)
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(tr("Активная модель"), self.trial_model_status)
        self.xgb_model_edit.textChanged.connect(self._refresh_trial_controls)
        self._refresh_trial_controls()
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(tr("Модель DQN"), self._path_row(self.dqn_model_edit, False))
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(
            tr("Последовательная DQN"),
            self._path_row(self.sequential_dqn_model_edit, False),
        )
        self._advanced_settings_rows.append(form.rowCount())
        form.addRow(
            tr("Селектор стратегии"),
            self._path_row(self.strategy_model_edit, False),
        )
        layout.addLayout(form)

        note = QLabel(
            tr("Пароль используется только в памяти текущего процесса и не сохраняется.")
        )
        note.setObjectName("mutedLabel")
        layout.addWidget(note)
        actions = QHBoxLayout()
        save_button = QPushButton(tr("Сохранить настройки"))
        save_button.clicked.connect(self._save_settings)
        home_button = QPushButton(tr("К шагам проверки"))
        home_button.clicked.connect(self._workflow_show_home)
        actions.addWidget(save_button)
        actions.addWidget(home_button)
        actions.addStretch()
        self._build_connection_manager(layout, actions)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, tr("Настройки"))
        for editor in (self.host_edit, self.database_edit, self.user_edit,
                       self.password_edit, self.allowed_schemas_edit):
            editor.textChanged.connect(self._sync_history_decision_controls)
        self.port_spin.valueChanged.connect(self._sync_history_decision_controls)

    def _refresh_trial_controls(self):
        if not hasattr(self, "activate_trial_button"):
            return
        busy = bool(self._active_workers) or getattr(self, "_query_operation_active", False)
        try:
            current = Path(self.xgb_model_edit.text()).resolve()
            state = trial_state(self.preferences)
            selected = bool(state and current == Path(state["trial_path"]).resolve())
            bundled = current == (PROJECT_ROOT / "models/xgboost/trial/xgboost_query_time.joblib").resolve()
        except (ValueError, TypeError, KeyError, OSError) as exc:
            self.activate_trial_button.setEnabled(False)
            self.restore_model_button.setEnabled(False)
            self.trial_model_status.setText(
                tr('Запись отката повреждена: {0}. Выбранные веса не изменены.', exc)
            )
            return
        available = (PROJECT_ROOT / "models/xgboost/trial/xgboost_query_time.joblib").is_file()
        self.activate_trial_button.setEnabled(not busy and available and not selected and not bundled)
        self.restore_model_button.setEnabled(not busy and selected)
        self.trial_model_status.setText(
            tr("XGBoost plan-v1 активна. Прежние веса сохранены для отката. "
            "Контроль: aviation/retail; точность на других БД не гарантирована.")
            if selected else
            tr("XGBoost plan-v1 из комплекта поставки. Прежняя модель не переключалась; откат не требуется. "
            "Контроль: aviation/retail; точность на других БД не гарантирована.")
            if bundled else tr('Выбрана XGBoost: {0}. Смена модели доступна в расширенном режиме.', current.name)
        )

    def _switch_model_trial(self, restore=False):
        if self._active_workers or getattr(self, "_query_operation_active", False):
            self.statusBar().showMessage(tr("Дождитесь завершения текущей операции."))
            return
        try:
            current = Path(self.xgb_model_edit.text())
            if restore:
                target = rollback_trial(self.preferences, current)
            else:
                trial = materialize_trial(
                    PROJECT_ROOT / "models/xgboost/trial/xgboost_query_time.joblib",
                    WRITABLE_ROOT / "models/xgboost/trial",
                )
                target = activate_trial(self.preferences, trial, current,
                                        ARTIFACT_ROOT / "model-trial-backups")
            self.xgb_model_edit.setText(str(target))
            self.last_prediction_ms = None
            self.last_uncalibrated_prediction_ms = None
            self.last_prediction_source = "ml"
            self.predicted_value.setText("—")
            self._refresh_calibration_status()
            self._refresh_trial_controls()
            self.statusBar().showMessage(tr("Модель изменена. Запустите новый быстрый прогноз."))
        except Exception as exc:
            QMessageBox.warning(self, tr("Переключение модели"), str(exc))

    def _activate_model_trial(self):
        self._switch_model_trial()

    def _rollback_model_trial(self):
        self._switch_model_trial(restore=True)

    def _build_experiments_tab(self) -> None:
        page = self.experiments_page = QWidget()
        layout = QVBoxLayout(page)
        header = QHBoxLayout()
        title = QLabel(tr("Эксперименты"))
        title.setObjectName("pageTitle")
        header.addWidget(title)
        header.addStretch()
        self.load_experiments_button = QPushButton(tr("Загрузить и пересчитать"))
        self.load_experiments_button.setObjectName("primaryButton")
        self.load_experiments_button.clicked.connect(self._load_experiments)
        header.addWidget(self.load_experiments_button)
        self.experiment_export_button = QPushButton(tr("Экспорт CSV/JSON"))
        self.experiment_export_button.setEnabled(False)
        self.experiment_export_button.clicked.connect(self._export_experiments)
        header.addWidget(self.experiment_export_button)
        layout.addLayout(header)

        cards = QGridLayout()
        self.xgb_parameter_value = self._metric_card(cards, 0, "XGBoost parameter", "—")
        self.xgb_stress_value = self._metric_card(cards, 1, "XGBoost stress", "—")
        self.dqn_parameter_value = self._metric_card(cards, 2, "DQN parameter", "—")
        self.dqn_stress_value = self._metric_card(cards, 3, "DQN stress", "—")
        layout.addLayout(cards)

        charts = QHBoxLayout()
        self.prediction_chart = ScatterChart()
        self.accuracy_chart = AccuracyBarChart()
        charts.addWidget(self.prediction_chart, 3)
        charts.addWidget(self.accuracy_chart, 2)
        layout.addLayout(charts)

        self.experiment_table = QTableWidget(0, 2)
        self.experiment_table.setHorizontalHeaderLabels([tr("Метрика"), tr("Значение")])
        self.experiment_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.experiment_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.experiment_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.experiment_table.setMaximumHeight(190)
        layout.addWidget(self.experiment_table)
        self.tabs.insertTab(2, page, tr("Эксперименты"))

    def _build_training_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel(tr("Обучение моделей"))
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        xgb_group = QGroupBox("XGBoost")
        xgb_form = QFormLayout(xgb_group)
        self.xgb_dataset_edit = QLineEdit(
            str(DEFAULT_DATASET)
        )
        self.xgb_output_edit = QLineEdit(
            str(ARTIFACT_ROOT / "models" / "desktop_xgboost")
        )
        self.xgb_tune_check = QCheckBox(tr("Подбирать гиперпараметры"))
        self.xgb_tune_check.setChecked(True)
        xgb_form.addRow(tr("Датасет"), self._path_row(self.xgb_dataset_edit, False))
        xgb_form.addRow(tr("Каталог результата"), self._path_row(self.xgb_output_edit, True))
        xgb_form.addRow("", self.xgb_tune_check)
        self.xgb_train_button = QPushButton(tr("Обучить XGBoost"))
        self.xgb_train_button.clicked.connect(self._start_xgb_training)
        xgb_form.addRow("", self.xgb_train_button)
        self.xgb_progress = QProgressBar()
        self.xgb_progress.setRange(0, 100)
        self.xgb_progress.setValue(0)
        xgb_form.addRow(tr("Прогресс"), self.xgb_progress)
        self.promote_xgb_button = QPushButton(tr("Назначить кандидата основным"))
        self.promote_xgb_button.setEnabled(False)
        self.promote_xgb_button.clicked.connect(
            lambda: self._promote_candidate("xgboost")
        )
        xgb_form.addRow("", self.promote_xgb_button)
        layout.addWidget(xgb_group)

        dqn_group = QGroupBox("DQN")
        dqn_form = QFormLayout(dqn_group)
        self.dqn_dataset_edit = QLineEdit(
            str(DEFAULT_DQN_DATASET)
        )
        self.dqn_output_edit = QLineEdit(
            str(ARTIFACT_ROOT / "models" / "desktop_dqn")
        )
        self.dqn_epochs_spin = QSpinBox()
        self.dqn_epochs_spin.setRange(50, 20_000)
        self.dqn_epochs_spin.setValue(2000)
        self.dqn_split_combo = QComboBox()
        self.dqn_split_combo.addItem("Parameter holdout", "parameter")
        self.dqn_split_combo.addItem(tr("Stress: новые шаблоны"), "unseen-template")
        dqn_form.addRow(tr("Опыт JSONL"), self._path_row(self.dqn_dataset_edit, False))
        dqn_form.addRow(tr("Каталог результата"), self._path_row(self.dqn_output_edit, True))
        dqn_form.addRow(tr("Эпохи"), self.dqn_epochs_spin)
        dqn_form.addRow(tr("Режим оценки"), self.dqn_split_combo)
        self.dqn_train_button = QPushButton(tr("Обучить DQN"))
        self.dqn_train_button.clicked.connect(self._start_dqn_training)
        dqn_form.addRow("", self.dqn_train_button)
        self.dqn_progress = QProgressBar()
        self.dqn_progress.setRange(0, 100)
        self.dqn_progress.setValue(0)
        dqn_form.addRow(tr("Прогресс"), self.dqn_progress)
        self.promote_dqn_button = QPushButton(tr("Назначить кандидата основным"))
        self.promote_dqn_button.setEnabled(False)
        self.promote_dqn_button.clicked.connect(
            lambda: self._promote_candidate("dqn")
        )
        dqn_form.addRow("", self.promote_dqn_button)
        layout.addWidget(dqn_group)

        self.training_log = QPlainTextEdit()
        self.training_log.setReadOnly(True)
        self.training_log.setPlaceholderText(tr("Здесь появятся метрики обучения."))
        layout.addWidget(self.training_log)
        self.training_page = QScrollArea()
        self.training_page.setWidgetResizable(True)
        self.training_page.setFrameShape(QFrame.Shape.NoFrame)
        self.training_page.setWidget(page)
        self.tabs.addTab(self.training_page, tr("Обучение"))

    def _path_row(self, editor: QLineEdit, directory: bool) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(editor)
        button = QPushButton(tr("Обзор…"))
        button.clicked.connect(lambda: self._choose_path(editor, directory))
        layout.addWidget(button)
        return widget

    def _choose_path(self, editor: QLineEdit, directory: bool) -> None:
        if directory:
            selected = QFileDialog.getExistingDirectory(self, tr("Выберите каталог"))
        else:
            selected, _ = QFileDialog.getOpenFileName(self, tr("Выберите файл"))
        if selected:
            editor.setText(selected)

    def _database_settings(self) -> DatabaseSettings:
        return DatabaseSettings(
            dbname=self.database_edit.text().strip(),
            user=self.user_edit.text().strip(),
            password=self.password_edit.text(),
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            allowed_schemas=frozenset(
                schema.strip()
                for schema in self.allowed_schemas_edit.text().split(",")
                if schema.strip()
            ),
            sslmode=self.source_ssl_combo.currentData() if hasattr(self, "source_ssl_combo") else None,
            sslrootcert=(self.source_cert_edit.text().strip() or None) if hasattr(self, "source_cert_edit") else None,
        )

    def _calibration_path(self) -> Path:
        return suggested_profile_path(
            ARTIFACT_ROOT / "calibration",
            self._database_settings(),
            Path(self.xgb_model_edit.text()),
        )

    def _managed_index_path(self) -> Path:
        return ARTIFACT_ROOT / "managed-indexes" / "active-plan.json"

    def _refresh_managed_index_state(self) -> None:
        target = self._managed_index_path()
        self.managed_index_deployment = None
        self.rollback_indexes_button.setEnabled(False)
        if not target.is_file():
            self.index_management_status.setText(
                tr("Сначала выполните глубокий анализ индексов.")
            )
            return
        try:
            deployment = load_deployment(target)
            settings = self._database_settings()
            identity = f"{settings.host.lower()}:{settings.port}/{settings.dbname}"
            if deployment.database_identity != identity:
                self.index_management_status.setText(
                    tr("Есть применённый план для другой БД; переключите настройки для отката.")
                )
                return
        except Exception as exc:
            self.index_management_status.setText(
                tr('Не удалось прочитать журнал индексов: {0}: {1}', type(exc).__name__, exc)
            )
            return
        self.managed_index_deployment = deployment
        self.rollback_indexes_button.setEnabled(True)
        self.index_management_status.setText(
            tr('Применено индексов: {0}; замер {1:.2f} → {2:.2f} мс. Можно откатить.', len(deployment.indexes), deployment.baseline_time_ms, deployment.indexed_time_ms)
        )

    def _refresh_calibration_status(self) -> None:
        try:
            path = self._calibration_path()
            if not path.is_file():
                self.calibration_status.setText(
                    tr("Автокалибровка: профиль создастся при первом анализе")
                )
                return
            profile = load_profile(path)
        except Exception as exc:
            self.calibration_status.setText(tr('Калибровка недоступна: {0}', exc))
            return
        state = (
            tr("активна, MAE улучшена")
            if profile.improves_mae
            else (
                tr("общая MAE улучшена недостаточно; точечная автокалибровка активна")
                if profile.ready
                else (
                    tr('точечная автокалибровка активна; для общего профиля нужно {0} разных SQL', MINIMUM_ACTIVE_SAMPLES)
                )
            )
        )
        self.calibration_status.setText(
            tr('Калибровка: {0} SQL / {1} измер., {2} шабл., {3} активн. групп ({4})', profile.unique_query_count, profile.sample_count, profile.seen_shape_count, profile.active_segment_count, state)
        )

    def _start_calibration(self) -> None:
        if not self._user_action_ready():
            return
        sql_text = self.sql_editor.toPlainText().strip()
        model_path = Path(self.xgb_model_edit.text())
        if not sql_text:
            QMessageBox.warning(self, tr("Нет SQL"), tr("Введите SELECT или WITH-запрос."))
            return
        if not model_path.is_file():
            QMessageBox.warning(
                self,
                tr("Модель не найдена"),
                tr("Проверьте путь к XGBoost-модели."),
            )
            return
        answer = QMessageBox.question(
            self,
            tr("Выполнить запрос для калибровки?"),
            tr("PostgreSQL реально выполнит этот SELECT через EXPLAIN ANALYZE: "
            "один прогревочный запуск и пять измерений. В профиль попадут "
            "медиана и диапазон. Все запуски read-only и ограничены таймаутом. "
            "Продолжить?"),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        profile_path = self._calibration_path()
        self.calibrate_button.setEnabled(False)
        self.statusBar().showMessage(tr("Измерение запроса для калибровки…"))
        worker = Worker(
            calibrate_query,
            sql_text,
            model_path,
            profile_path,
            self._database_settings(),
        )
        worker.signals.succeeded.connect(self._calibration_finished)
        worker.signals.failed.connect(
            lambda message: self._task_failed(message, self.calibrate_button)
        )
        self._start_worker(worker)

    def _calibration_finished(self, result) -> None:
        self.calibrate_button.setEnabled(True)
        self._refresh_calibration_status()
        self.statusBar().showMessage(
            tr('Калибровочное измерение добавлено: прогноз {0:.2f} мс, медиана {1:.2f} мс из {2} замеров ({3:.2f}–{4:.2f} мс)', result.observation.predicted_time_ms, result.observation.actual_time_ms, result.observation.measurement_count, result.observation.actual_min_time_ms, result.observation.actual_max_time_ms)
        )

    def _start_batch_calibration(self) -> None:
        if not self._user_action_ready():
            return
        selected, _ = QFileDialog.getOpenFileName(
            self,
            tr("Выберите набор запросов для калибровки"),
            str(PROJECT_ROOT / "examples"),
            tr("SQL workload (*.sql *.txt);;Все файлы (*)"),
        )
        if not selected:
            return
        model_path = Path(self.xgb_model_edit.text())
        if not model_path.is_file():
            QMessageBox.warning(
                self, tr("Модель не найдена"), tr("Проверьте путь к XGBoost-модели.")
            )
            return
        try:
            queries = parse_calibration_workload(
                Path(selected).read_text(encoding="utf-8")
            )
        except Exception as exc:
            QMessageBox.warning(
                self, tr("Неверный набор SQL"), f"{type(exc).__name__}: {exc}"
            )
            return
        answer = QMessageBox.question(
            self,
            tr("Запустить пакетную калибровку?"),
            tr('Будут последовательно выполнены {0} read-only запросов через EXPLAIN ANALYZE. Для каждого: один прогрев и пять измерений; операция может занять заметное время. Каждый запуск ограничен statement_timeout. Продолжить?', len(queries)),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.calibrate_button.setEnabled(False)
        self.batch_calibrate_button.setEnabled(False)
        self.statusBar().showMessage(
            tr('Пакетная калибровка: выполняются {0} запросов…', len(queries))
        )
        worker = Worker(
            calibrate_workload,
            queries,
            model_path,
            self._calibration_path(),
            self._database_settings(),
        )
        worker.signals.succeeded.connect(self._batch_calibration_finished)
        worker.signals.failed.connect(self._batch_calibration_failed)
        self._start_worker(worker)

    def _batch_calibration_finished(self, result) -> None:
        self.calibrate_button.setEnabled(True)
        self.batch_calibrate_button.setEnabled(True)
        self._refresh_calibration_status()
        if result.profile.improves_mae:
            verdict = tr("профиль активирован")
        else:
            verdict = (
                tr("общий профиль не активирован: MAE не улучшена; "
                "точечные устойчивые замеры всё равно применяются")
            )
        improvement = (
            "—"
            if result.mae_improvement_percent is None
            else f"{result.mae_improvement_percent:+.1f}%"
        )
        QMessageBox.information(
            self,
            tr("Пакетная калибровка завершена"),
            tr('Добавлено запросов: {0}\nРазных SQL в профиле: {1}\nMAE до: {2:.2f} мс\nMAE после: {3:.2f} мс\nИзменение MAE: {4}\n\n{5}.', result.added_query_count, result.profile.unique_query_count, result.base_mae_ms, result.calibrated_mae_ms, improvement, verdict),
        )
        self.statusBar().showMessage(tr('Пакетная калибровка завершена: {0}', verdict))

    def _batch_calibration_failed(self, message: str) -> None:
        self.calibrate_button.setEnabled(True)
        self.batch_calibrate_button.setEnabled(True)
        self._task_failed(message)

    def _start_analysis(self) -> None:
        self._workflow_open_tab(0)
        if not self._user_action_ready():
            return
        sql_text = self.sql_editor.toPlainText().strip()
        if not sql_text:
            QMessageBox.warning(self, tr("Нет SQL"), tr("Введите SQL-запрос."))
            return
        xgb_path = Path(self.xgb_model_edit.text())
        dqn_path = Path(self.dqn_model_edit.text())
        strategy_path = Path(self.strategy_model_edit.text())
        if (
            not xgb_path.is_file()
            or not dqn_path.is_file()
            or not strategy_path.is_file()
        ):
            QMessageBox.warning(
                self, tr("Модель не найдена"), tr("Проверьте пути к моделям в настройках.")
            )
            return

        self.last_sequential_plan = None
        self.apply_indexes_button.setEnabled(False)
        self._set_query_actions_enabled(False)
        self._reset_structural_feedback()
        self.statusBar().showMessage(tr("Строю план и рассчитываю ML-прогноз…"))
        worker = Worker(
            analyze_query,
            sql_text,
            xgb_path,
            dqn_path,
            self._database_settings(),
            recommendation_threshold_ms=self.threshold_spin.value(),
            persist=self.persist_check.isChecked(),
            history_settings=self._service_database_settings() if self.persist_check.isChecked() else None,
            calibration_profile_path=self._calibration_path(),
            strategy_model_path=strategy_path,
        )
        worker.kwargs["prediction_ready"] = worker.signals.prediction_ready.emit
        worker.signals.prediction_ready.connect(self._show_early_prediction)
        worker.signals.succeeded.connect(self._show_analysis)
        worker.signals.failed.connect(self._query_action_failed)
        self._start_worker(worker)

    @pyqtSlot(object, float)
    def _show_early_prediction(self, prediction, latency_ms: float) -> None:
        self.predicted_value.setText(_format_prediction(prediction))
        self.predicted_value.setToolTip(_prediction_tooltip(prediction))
        self.cost_value.setText(f"{prediction.estimated_total_cost:,.2f}")
        self.rows_value.setText(f"{prediction.estimated_plan_rows:,.0f}")
        self.node_value.setText(tr('{0}\n{1} узл.', prediction.root_node_type, prediction.plan_node_count))
        self.recommendation_text.setPlainText(tr("Прогноз готов. Рассчитываю предварительные рекомендации…"))
        self.statusBar().showMessage(tr('Прогноз получен за {0:.0f} мс; рассчитываются рекомендации…', latency_ms))

    def _start_rewrite_control_measurement(self) -> None:
        """Measure only after an explicit apply/rollback action."""
        if not self._user_action_ready():
            return
        sql_text = self.sql_editor.toPlainText().strip()
        xgb_path = Path(self.xgb_model_edit.text())
        dqn_path = Path(self.dqn_model_edit.text())
        strategy_path = Path(self.strategy_model_edit.text())
        if not sql_text or not all(
            path.is_file() for path in (xgb_path, dqn_path, strategy_path)
        ):
            self.rewrite_measurement_operation = None
            QMessageBox.warning(
                self,
                tr("Контрольный замер не запущен"),
                tr("Проверьте SQL и пути к моделям в настройках."),
            )
            return
        self._set_query_actions_enabled(False)
        self._reset_structural_feedback()
        self.statusBar().showMessage(
            tr("Контрольный замер после изменения SQL…")
        )
        worker = Worker(
            analyze_query_adaptive,
            sql_text,
            xgb_path,
            dqn_path,
            self._calibration_path(),
            self._database_settings(),
            recommendation_threshold_ms=self.threshold_spin.value(),
            persist=self.persist_check.isChecked(),
            history_settings=self._service_database_settings() if self.persist_check.isChecked() else None,
            strategy_model_path=strategy_path,
        )
        worker.signals.succeeded.connect(self._show_analysis)
        worker.signals.failed.connect(self._query_action_failed)
        self._start_worker(worker)

    @pyqtSlot(object)
    def _show_analysis(self, analysis: QueryAnalysis) -> None:
        self._set_query_actions_enabled(True)
        rewrite_operation = self.rewrite_measurement_operation
        prediction = analysis.prediction
        self.last_prediction_ms = prediction.predicted_time_ms
        self.last_prediction_source = prediction.estimate_source
        self.last_uncalibrated_prediction_ms = prediction.uncalibrated_time_ms
        self.last_query_run_id = analysis.query_run_id
        self.last_analyzed_sql = prediction.sql_text
        prediction_text = _format_prediction(prediction)
        observation = analysis.calibration_observation
        if observation is not None:
            prediction_text += (
                tr('\nконтрольный замер: {0:.2f} мс\n{1} замеров: {2:.2f}–{3:.2f} мс', observation.actual_time_ms, observation.measurement_count, observation.actual_min_time_ms, observation.actual_max_time_ms)
            )
        self.predicted_value.setText(prediction_text)
        self.predicted_value.setToolTip(_prediction_tooltip(prediction))
        self.cost_value.setText(f"{prediction.estimated_total_cost:,.2f}")
        self.rows_value.setText(f"{prediction.estimated_plan_rows:,.0f}")
        self.node_value.setText(
            tr('{0}\n{1} узл.', prediction.root_node_type, prediction.plan_node_count)
        )
        strategy = analysis.strategy_prediction
        strategy_prefers_noop = (
            strategy is not None and strategy["strategy"] == "NOOP"
        )
        high_priority_structural = next(
            (
                item
                for item in analysis.structural_recommendations
                if item.priority is RecommendationPriority.HIGH
            ),
            None,
        )
        lines = [
            tr("ПРЕДВАРИТЕЛЬНЫЙ АНАЛИЗ — кандидаты ещё не проверены фактически."),
            tr("Окончательное решение формируется глубоким анализом или проверкой SQL."),
        ]
        if strategy_prefers_noop:
            noop_probability = strategy["probabilities"]["NOOP"] * 100
            lines.extend(
                (
                    "",
                    tr("ОБЫЧНЫЙ ИНДЕКС ПРЕДВАРИТЕЛЬНО НЕ РЕКОМЕНДУЕТСЯ."),
                    tr('Модель выбора стратегии предпочла не менять индексы ({0:.1f}%).', noop_probability),
                )
            )
            if high_priority_structural is not None:
                lines.extend(
                    (
                        tr("ПРИОРИТЕТНОЕ НАПРАВЛЕНИЕ: структурная проверка запроса."),
                        tr('Причина: {0}.', high_priority_structural.title),
                    )
                )
            lines.extend(("", tr("СЛАБЫЙ ИНДЕКСНЫЙ КАНДИДАТ — только справочно:")))
        else:
            lines.extend(("", tr("ИНДЕКСНЫЙ КАНДИДАТ:")))
        recommendation = analysis.recommendation
        if recommendation is None:
            lines.append(
                tr("Не оценивался: ML-прогноз ниже заданного порога.")
            )
        elif recommendation.action.kind is IndexActionKind.NOOP:
            lines.extend(
                (
                    tr("Быстрая индексная модель не выбрала убедительный кандидат."),
                    tr("Это не запрет на оптимизацию: глубокий анализ проверяет "
                    "кандидаты фактическими замерами."),
                    tr('Оценка действия: {0:.4f}', recommendation.predicted_reward),
                )
            )
        else:
            lines.extend(
                (
                    _format_index_action(recommendation.action),
                    tr('ML-оценка улучшения: {0:.4f}', recommendation.predicted_reward),
                    tr('Рассмотрено кандидатов: {0}', recommendation.candidate_count),
                    tr("Для решения нажмите «Глубокий анализ индексов»: только он "
                    "создаёт пробный индекс, измеряет эффект и выполняет ROLLBACK."),
                )
            )
        if strategy is not None:
            selected = strategy["strategy"]
            titles = {
                "NOOP": tr("модель не выбрала приоритетное направление"),
                "CREATE_INDEX": tr("сначала проверить индекс"),
                "REWRITE_QUERY": tr("сначала проверить переписывание SQL"),
            }
            probabilities = strategy["probabilities"]
            probability_text = ", ".join(
                f"{name}={probabilities[name] * 100:.1f}%"
                for name in ("NOOP", "CREATE_INDEX", "REWRITE_QUERY")
            )
            lines.extend(
                (
                    "",
                    tr("ML-НАВИГАЦИЯ (справочно, не итоговая рекомендация):"),
                    f"{titles[selected]} ({probabilities[selected] * 100:.1f}%).",
                    tr('Вероятности: {0}.', probability_text),
                )
            )
        if rewrite_operation is None:
            lines.extend(
                (
                    "",
                    _format_structural_recommendations(
                        analysis.structural_recommendations
                    ),
                )
            )
            self.recommendation_text.setPlainText("\n".join(lines))
            self._configure_structural_feedback(analysis.structural_recommendations)
        else:
            actual_time = (
                observation.actual_time_ms
                if observation is not None
                else prediction.predicted_time_ms
            )
            if rewrite_operation == "apply":
                heading = tr("ПЕРЕПИСЫВАНИЕ ПРИМЕНЕНО К ТЕКСТУ SQL")
                state = tr("В редакторе находится проверенный переписанный вариант.")
                action = tr("Для возврата нажмите «Вернуть исходный SQL и измерить».")
                self.rewrite_management_status.setText(
                    tr('Переписанный SQL применён. Контрольная медиана: {0:.2f} мс. Исходный текст сохранён для возврата.', actual_time)
                )
            else:
                heading = tr("ИСХОДНЫЙ SQL ВОССТАНОВЛЕН")
                state = tr("В редактор возвращён первоначальный текст запроса.")
                action = tr("Проверенный вариант можно применить повторно.")
                self.rewrite_management_status.setText(
                    tr('Исходный SQL восстановлен. Контрольная медиана: {0:.2f} мс.', actual_time)
                )
            verified_pair = ""
            if (
                self.verified_rewrite_baseline_ms is not None
                and self.verified_rewrite_candidate_ms is not None
            ):
                verified_pair = (
                    tr('\nРанее подтверждённое сравнение: {0:.2f} → {1:.2f} мс.', self.verified_rewrite_baseline_ms, self.verified_rewrite_candidate_ms)
                )
            self.recommendation_text.setPlainText(
                tr('{0}\n{1}\nКонтрольный фактический замер: {2:.2f} мс.{3}\n{4}\n\nСтруктурные гипотезы здесь не выводятся: это отдельный результат управления переписыванием.', heading, state, actual_time, verified_pair, action)
            )
            self.rewrite_measurement_operation = None
            self._reset_structural_feedback()
            self.structural_management_group.setVisible(False)
        self.analyze_button.setEnabled(not self._active_workers)
        self._refresh_calibration_status()
        status_prefix = (
            tr("Контрольный замер SQL завершён")
            if rewrite_operation is not None
            else tr("Быстрый ML-прогноз завершён")
        )
        self.statusBar().showMessage(
            tr('{0} · запись #{1}', status_prefix, analysis.query_run_id or tr('не сохранена'))
            + (tr(' · расчёт прогноза {0:.0f} мс; весь анализ {1:.0f} мс', analysis.prediction_latency_ms, analysis.analysis_latency_ms)
               if analysis.prediction_latency_ms is not None else "")
        )
        self._show_persistence_error(analysis.persistence_error)

    def _reset_structural_feedback(self) -> None:
        self.last_structural_recommendations = ()
        self.structural_feedback_state.clear()
        self.structural_recommendation_combo.clear()
        self.structural_recommendation_combo.setEnabled(False)
        self.accept_structural_button.setEnabled(False)
        self.reject_structural_button.setEnabled(False)
        self.save_structural_measurement_button.setEnabled(False)
        self.validate_structural_button.setEnabled(False)
        self.structural_before_spin.setEnabled(False)
        self.structural_after_spin.setEnabled(False)
        self.structural_feedback_note.clear()
        self.structural_feedback_status.setText(
            tr("Сохраните анализ в историю, чтобы оставить обратную связь.")
        )

    def _configure_structural_feedback(self, recommendations) -> None:
        self._reset_structural_feedback()
        self.structural_management_group.setVisible(True)
        self.last_structural_recommendations = tuple(recommendations)
        persisted = [
            item for item in recommendations if item.recommendation_id is not None
        ]
        for position, item in enumerate(persisted, start=1):
            self.structural_recommendation_combo.addItem(
                f"{position}. [{item.category.value}] {item.title}",
                item.recommendation_id,
            )
            self.structural_feedback_state[item.recommendation_id] = "proposed"
        if persisted:
            self.structural_recommendation_combo.setEnabled(True)
            self.structural_feedback_status.setText(
                tr("Выберите рекомендацию и зафиксируйте решение.")
            )
            self._sync_structural_feedback_controls()
        elif recommendations:
            self.structural_feedback_status.setText(
                tr("Рекомендации не сохранены: включите «Сохранять в историю pqo».")
            )
        else:
            self.structural_feedback_status.setText(
                tr("Для этого запроса структурных рекомендаций нет.")
            )

    def _selected_structural_recommendation_id(self) -> int | None:
        value = self.structural_recommendation_combo.currentData()
        return int(value) if value is not None else None

    def _selected_structural_recommendation(self):
        recommendation_id = self._selected_structural_recommendation_id()
        return next(
            (
                item
                for item in self.last_structural_recommendations
                if item.recommendation_id == recommendation_id
            ),
            None,
        )

    def _sync_structural_feedback_controls(self) -> None:
        recommendation_id = self._selected_structural_recommendation_id()
        available = recommendation_id is not None
        status = self.structural_feedback_state.get(recommendation_id, "proposed")
        self.accept_structural_button.setEnabled(available)
        self.reject_structural_button.setEnabled(available)
        self.save_structural_measurement_button.setEnabled(
            available and status == RecommendationDecision.ACCEPTED.value
        )
        measurement_available = (
            available and status == RecommendationDecision.ACCEPTED.value
        )
        self.structural_before_spin.setEnabled(measurement_available)
        self.structural_after_spin.setEnabled(measurement_available)
        recommendation = self._selected_structural_recommendation()
        self.validate_structural_button.setEnabled(
            available
            and status == RecommendationDecision.ACCEPTED.value
            and recommendation is not None
            and automatic_validation_supported(recommendation.rule_id)
        )
        if available:
            labels = {
                "proposed": tr("Решение ещё не принято."),
                "accepted": tr("Рекомендация принята; можно сохранить независимый замер."),
                "rejected": tr("Рекомендация отклонена."),
            }
            self.structural_feedback_status.setText(labels[status])

    def _submit_structural_decision(self, decision: RecommendationDecision) -> None:
        recommendation_id = self._selected_structural_recommendation_id()
        if recommendation_id is None:
            return
        self.accept_structural_button.setEnabled(False)
        self.reject_structural_button.setEnabled(False)
        self.save_structural_measurement_button.setEnabled(False)
        self.validate_structural_button.setEnabled(False)
        self.structural_feedback_status.setText(tr("Сохраняю решение…"))
        worker = Worker(
            record_recommendation_decision,
            recommendation_id,
            decision,
            self.structural_feedback_note.text(),
            self._service_database_settings(),
        )
        worker.signals.succeeded.connect(self._structural_decision_saved)
        worker.signals.failed.connect(self._structural_feedback_failed)
        self._start_worker(worker)

    def _structural_decision_saved(self, update) -> None:
        self.structural_feedback_state[update.recommendation_id] = update.status
        self._sync_structural_feedback_controls()
        self.statusBar().showMessage(
            tr('Обратная связь по рекомендации #{0} сохранена', update.recommendation_id)
        )

    def _submit_structural_measurement(self) -> None:
        recommendation_id = self._selected_structural_recommendation_id()
        before = self.structural_before_spin.value()
        after = self.structural_after_spin.value()
        if recommendation_id is None:
            return
        if before <= 0:
            QMessageBox.warning(
                self,
                tr("Некорректный замер"),
                tr("Фактическое время до оптимизации должно быть больше нуля."),
            )
            return
        self.save_structural_measurement_button.setEnabled(False)
        self.structural_feedback_status.setText(tr("Сохраняю фактический результат…"))
        worker = Worker(
            record_recommendation_measurement,
            recommendation_id,
            before,
            after,
            self.structural_feedback_note.text(),
            self._service_database_settings(),
        )
        worker.signals.succeeded.connect(self._structural_measurement_saved)
        worker.signals.failed.connect(self._structural_feedback_failed)
        self._start_worker(worker)

    def _structural_measurement_saved(self, update) -> None:
        outcome_labels = {
            "improved": tr("улучшение"),
            "unchanged": tr("без существенного изменения"),
            "regressed": tr("ухудшение"),
        }
        ratio = update.measured_improvement_ratio or 0.0
        outcome = outcome_labels[update.measurement_outcome.value]
        self.structural_feedback_status.setText(
            tr('Замер сохранён: {0}, эффект {1:+.1%}.', outcome, ratio)
        )
        self.save_structural_measurement_button.setEnabled(True)
        self.statusBar().showMessage(
            tr('Фактический эффект рекомендации #{0} сохранён', update.recommendation_id)
        )

    def _start_structural_validation(self) -> None:
        recommendation = self._selected_structural_recommendation()
        if recommendation is None:
            return
        answer = QMessageBox.question(
            self,
            tr("Запустить автоматическую проверку?"),
            tr("PostgreSQL реально выполнит исходный и пробный варианты через "
            "EXPLAIN ANALYZE. Для materialized view временно создаст отдельную "
            "схему. Транзакция будет полностью откачена, но тяжёлый запрос может "
            "работать до установленного statement_timeout."),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.validate_structural_button.setEnabled(False)
        self.accept_structural_button.setEnabled(False)
        self.reject_structural_button.setEnabled(False)
        self.save_structural_measurement_button.setEnabled(False)
        self.structural_feedback_status.setText(
            tr("Выполняю изолированную фактическую проверку…")
        )
        worker = Worker(
            validate_and_save_structural_recommendation,
            self.last_analyzed_sql,
            recommendation,
            self._database_settings(),
            history_settings=self._service_database_settings(),
            repetitions=3,
            work_mem_mb=64,
            minimum_baseline_time_ms=self.threshold_spin.value(),
            minimum_absolute_improvement_ms=self.minimum_gain_spin.value(),
            minimum_improvement_ratio=(
                self.minimum_gain_percent_spin.value() / 100.0
            ),
        )
        worker.signals.succeeded.connect(self._structural_validation_finished)
        worker.signals.failed.connect(self._structural_feedback_failed)
        self._start_worker(worker)

    def _structural_validation_finished(self, result) -> None:
        if not result.supported:
            self._sync_structural_feedback_controls()
            self.structural_feedback_status.setText(
                tr("Автопроверка недоступна: ") + result.details["reason"]
            )
            return
        creation = (
            ""
            if result.artifact_creation_time_ms is None
            else tr('; построение {0:.2f} мс', result.artifact_creation_time_ms)
        )
        rejection_reasons = {
            "below_runtime_threshold": tr("исходный запрос уже быстрее порога"),
            "absolute_gain_too_small": tr("слишком мала абсолютная экономия"),
            "relative_gain_too_small": tr("слишком мал относительный выигрыш"),
            "result_mismatch": tr("результаты неэквивалентны"),
        }
        decision_reason = result.details.get("decision_reason")
        verdict = (
            tr("подтверждено")
            if result.accepted
            else tr("отклонено: ")
            + rejection_reasons.get(decision_reason, tr("эффект недостаточен"))
        )
        self.structural_before_spin.setValue(result.baseline_time_ms)
        self.structural_after_spin.setValue(result.candidate_time_ms)
        self._sync_structural_feedback_controls()
        self.structural_feedback_status.setText(
            tr('{0}: {1:.2f} → {2:.2f} мс ({3:+.1%}){4}; rollback выполнен.', verdict, result.baseline_time_ms, result.candidate_time_ms, result.improvement_ratio, creation)
        )
        rewritten_sql = result.details.get("rewritten_sql")
        if result.accepted and rewritten_sql:
            selected_recommendation = self._selected_structural_recommendation()
            self._set_verified_rewrite(
                self.last_analyzed_sql,
                rewritten_sql,
                tr("Структурное переписывание проверено автоматически."),
                title=(
                    selected_recommendation.title
                    if selected_recommendation is not None
                    else None
                ),
                baseline_time_ms=result.baseline_time_ms,
                candidate_time_ms=result.candidate_time_ms,
            )
        self.statusBar().showMessage(
            tr('Автопроверка #{0} завершена; изменения откачены', result.validation_id)
        )

    def _structural_feedback_failed(self, message: str) -> None:
        self._sync_structural_feedback_controls()
        self._task_failed(message)

    def _start_sequential_analysis(self) -> None:
        self._workflow_open_tab(0)
        if not self._user_action_ready():
            return
        sql_text = self.sql_editor.toPlainText().strip()
        if not sql_text:
            QMessageBox.warning(self, tr("Нет SQL"), tr("Введите SQL-запрос."))
            return
        model_path = Path(self.sequential_dqn_model_edit.text())
        if not model_path.is_file():
            QMessageBox.warning(
                self,
                tr("Модель не найдена"),
                tr("Проверьте путь к последовательной DQN в настройках."),
            )
            return
        answer = QMessageBox.question(
            self,
            tr("Запустить глубокий анализ?"),
            tr("PostgreSQL реально выполнит SELECT через EXPLAIN ANALYZE и временно "
            "создаст до двух пробных индексов. Все изменения будут полностью "
            "откачены. Для тяжёлого запроса операция может занять время."),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.last_sequential_plan = None
        self.apply_indexes_button.setEnabled(False)
        self._reset_structural_feedback()
        self.structural_management_group.setVisible(False)
        self._set_query_actions_enabled(False)
        self.recommendation_text.setPlainText(
            tr("Проверяю кандидаты в изолированной транзакции…")
        )
        self.statusBar().showMessage(tr("Глубокий анализ индексов…"))
        from .analysis_control import AnalysisControl

        self._deep_control = AnalysisControl()
        self.cancel_deep_button.setVisible(True)
        self.cancel_deep_button.setEnabled(True)
        self.cancel_deep_button.setText(tr("Отменить анализ"))
        worker = Worker(
            recommend_sequential_indexes,
            sql_text,
            model_path,
            self._database_settings(),
            max_steps=2,
            storage_budget_bytes=64 * 1024 * 1024,
            repetitions=5,
            control=self._deep_control,
            minimum_baseline_time_ms=self.threshold_spin.value(),
            minimum_absolute_improvement_ms=self.minimum_gain_spin.value(),
            minimum_improvement_ratio=(
                self.minimum_gain_percent_spin.value() / 100.0
            ),
            persist=self.persist_check.isChecked(),
            history_settings=self._service_database_settings() if self.persist_check.isChecked() else None,
            query_run_id=(
                self.last_query_run_id
                if self.last_query_run_id is not None
                and self.last_analyzed_sql == sql_text
                else None
            ),
        )
        self._deep_control.progress = worker.signals.progress.emit
        worker.signals.progress.connect(self._show_deep_progress)
        worker.signals.succeeded.connect(self._show_sequential_analysis)
        worker.signals.failed.connect(self._deep_analysis_failed)
        self._start_worker(worker)

    def _show_deep_progress(self, message: str) -> None:
        self.statusBar().showMessage(message)
        self.recommendation_text.setPlainText(message)

    def _cancel_deep_analysis(self) -> None:
        control = getattr(self, "_deep_control", None)
        if control is not None:
            control.cancel()
            self.cancel_deep_button.setEnabled(False)
            self.cancel_deep_button.setText(tr("Отмена…"))
            self.statusBar().showMessage(tr("Останавливаю запрос и откатываю пробные изменения…"))

    def _finish_deep_operation(self) -> None:
        self._deep_control = None
        self.cancel_deep_button.setVisible(False)

    def _deep_analysis_failed(self, message: str) -> None:
        self._finish_deep_operation()
        self._set_query_actions_enabled(True)
        if message.startswith("AnalysisCancelled:"):
            message = tr("Анализ отменён пользователем; пробные изменения откачены.")
        elif "55P03" in message or "lock timeout" in message:
            message = tr("База занята другой операцией. Ожидание блокировки прекращено; пробные изменения откачены. Повторите анализ позже.")
        self.recommendation_text.setPlainText(message)
        self.statusBar().showMessage(message)

    def _show_sequential_analysis(
        self, plan: SequentialRecommendationPlan
    ) -> None:
        self._finish_deep_operation()
        self._set_query_actions_enabled(True)
        self.structural_management_group.setVisible(False)
        self.last_sequential_plan = plan
        measured_sql = self.sql_editor.toPlainText().strip()
        prediction_matches_sql = (
            self.last_analyzed_sql is not None
            and _sql_editor_identity(self.last_analyzed_sql)
            == _sql_editor_identity(measured_sql)
        )
        self.last_analyzed_sql = measured_sql
        if plan.query_run_id is not None:
            self.last_query_run_id = plan.query_run_id
        calibration_note = ""
        if (
            prediction_matches_sql
            and self.last_uncalibrated_prediction_ms is not None
            and plan.baseline_time_ms > 0
            and plan.baseline_samples_ms
        ):
            try:
                record_measured_observation(
                    self.last_analyzed_sql,
                    Path(self.xgb_model_edit.text()),
                    self._calibration_path(),
                    self.last_uncalibrated_prediction_ms,
                    plan.baseline_time_ms,
                    self._database_settings(),
                    actual_min_time_ms=plan.baseline_min_time_ms,
                    actual_max_time_ms=plan.baseline_max_time_ms,
                    measurement_count=len(plan.baseline_samples_ms),
                    warmup_count=1,
                )
                self._refresh_calibration_status()
                calibration_note = (
                    tr('\nФактические замеры ({0}) автоматически добавлены в профиль точного SQL. Следующий быстрый прогноз будет скорректирован без повторного выполнения запроса.', len(plan.baseline_samples_ms))
                )
            except Exception as exc:
                self.statusBar().showMessage(
                    tr('Глубокий анализ завершён, но профиль прогноза не обновлён: {0}', exc)
                )
        prediction_text = (
            "—"
            if self.last_prediction_ms is None
            else (tr('Оценка по прошлым замерам {0:.2f} мс', self.last_prediction_ms)
                  if self.last_prediction_source == "exact_history"
                  else tr('ML-прогноз {0:.2f} мс', self.last_prediction_ms))
        )
        if plan.baseline_timed_out:
            baseline_display = (
                tr('факт: более {0:.0f} мс\nисходный запрос остановлен по тайм-ауту', plan.baseline_time_ms)
            )
        else:
            baseline_display = (
                tr('факт, медиана {0:.2f} мс\n{1} замеров: {2:.2f}–{3:.2f} мс', plan.baseline_time_ms, len(plan.baseline_samples_ms), plan.baseline_min_time_ms, plan.baseline_max_time_ms)
            )
        self.predicted_value.setText(f"{prediction_text}\n{baseline_display}")
        if not plan.steps:
            reasons = {
                "model_stop": tr("модель не нашла достаточно надёжного улучшения"),
                "no_candidates": tr("для запроса не сформированы индексные кандидаты"),
                "below_runtime_threshold": (
                    tr('фактическое время ниже порога рекомендации {0:.1f} мс', plan.minimum_baseline_time_ms)
                ),
                "index_not_used": tr("PostgreSQL не использовал пробный индекс"),
                "non_positive_reward": tr("пробный индекс не дал положительной награды"),
                "absolute_gain_too_small": (
                    tr('абсолютная экономия меньше {0:.1f} мс', plan.minimum_absolute_improvement_ms)
                ),
                "relative_gain_too_small": (
                    tr('относительный выигрыш меньше {0:.1%}', plan.minimum_improvement_ratio)
                ),
                "budget_exceeded": tr("кандидат превысил лимит 64 МиБ"),
                "statement_timeout": (
                    tr('пробная проверка превысила допустимое время одного этапа ({0:.0f} с)', self._database_settings().statement_timeout_ms / 1000)
                ),
            }
            reason = reasons.get(plan.terminal_reason, plan.terminal_reason)
            if plan.baseline_timed_out:
                actual_time = (
                    tr('Исходный запрос превысил тайм-аут: фактическое время более {0:.0f} мс. Транзакция восстановлена, пробные изменения откачены.', plan.baseline_time_ms)
                )
            else:
                actual_time = (
                    tr('Фактическое исходное время: медиана {0:.2f} мс; диапазон {1:.2f}–{2:.2f} мс.', plan.baseline_time_ms, plan.baseline_min_time_ms, plan.baseline_max_time_ms)
                )
            index_result = (
                tr('ГЛУБОКАЯ ПРОВЕРКА ИНДЕКСОВ: новые индексы не рекомендуются.\nПричина: {0}.\n{1}\nЭтот экран содержит только результат проверки индексов.{2}', reason, actual_time, calibration_note)
            )
            self.recommendation_text.setPlainText(index_result)
            if self.managed_index_deployment is None:
                self.index_management_status.setText(
                    tr("Глубокий анализ не сформировал план для применения.")
                )
        else:
            if plan.baseline_timed_out:
                measured_result = (
                    tr('Фактическое время: более {0:.0f} → {1:.2f} мс (ускорение не менее {2:+.1%})', plan.baseline_time_ms, plan.final_time_ms, plan.measured_improvement_ratio)
                )
                baseline_note = (
                    tr("Исходный замер достиг statement_timeout; после отката "
                    "неуспешной транзакции кандидат проверен повторно.")
                )
            else:
                measured_result = (
                    tr('Фактическое время: {0:.2f} → {1:.2f} мс ({2:+.1%})', plan.baseline_time_ms, plan.final_time_ms, plan.measured_improvement_ratio)
                )
                baseline_note = None
            lines = [
                tr("ГЛУБОКАЯ ПРОВЕРКА ИНДЕКСОВ — фактический результат:"),
                tr('Проверенный план: {0} индекс(а/ов)', len(plan.steps)),
                measured_result,
                (
                    tr("Этот измеренный результат имеет приоритет над "
                    "предварительным классом ML/NOOP.")
                ),
            ]
            if baseline_note:
                lines.append(baseline_note)
            for number, step in enumerate(plan.steps, start=1):
                lines.extend(
                    (
                        "",
                        f"{number}. {_format_index_action(step.action)}",
                        (
                            tr('   Q={0:.4f}; reward={1:+.4f}; размер={2:.2f} МиБ', step.predicted_q, step.measured_reward, step.index_size_bytes / 1024 / 1024)
                        ),
                        _format_index_impact(step),
                    )
                )
            lines.extend(
                (
                    "",
                    tr("Индексы были только проверены и откачены; команда выше "
                    "сама базу не изменяет."),
                )
            )
            if calibration_note:
                lines.append(calibration_note.lstrip())
            self.recommendation_text.setPlainText("\n".join(lines))
            if self.managed_index_deployment is None:
                self.apply_indexes_button.setEnabled(True)
                self.index_management_status.setText(
                    tr("План проверен во временной транзакции. Его можно применить вручную.")
                )
        checks_text = _format_index_candidate_checks(plan)
        if checks_text:
            self.recommendation_text.setPlainText(self.recommendation_text.toPlainText() + "\n\n" + checks_text)
        saved = (
            tr('; запись #{0}, глубокий результат #{1} сохранён', plan.query_run_id, plan.sequential_analysis_id)
            if plan.sequential_analysis_id is not None
            else ""
        )
        self.statusBar().showMessage(
            tr('Глубокий анализ завершён; изменения откачены{0}', saved)
        )
        self._show_persistence_error(plan.persistence_error)

    def _show_persistence_error(self, message):
        if not message:
            return
        self.recommendation_text.appendPlainText(
            tr("\nРезультат получен, но НЕ СОХРАНЁН: служебная БД недоступна или не подготовлена. "
            "Проверьте отдельное служебное подключение в настройках.\n") + message
        )
        self.statusBar().showMessage(tr("Анализ завершён; служебная история не сохранена. См. результат."))

    def _start_apply_indexes(self) -> None:
        if not self._user_action_ready():
            return
        plan = self.last_sequential_plan
        sql_text = self.sql_editor.toPlainText().strip()
        if plan is None or not plan.steps:
            QMessageBox.warning(
                self,
                tr("Нет проверенного плана"),
                tr("Сначала выполните глубокий анализ и получите принятые индексы."),
            )
            return
        if self.last_analyzed_sql is not None and self.last_analyzed_sql != sql_text:
            QMessageBox.warning(
                self,
                tr("SQL изменён"),
                tr("После глубокого анализа текст SQL изменился. Повторите глубокий анализ."),
            )
            return
        statements = "\n".join(
            _format_index_action(step.action) for step in plan.steps
        )
        total_size_mib = sum(
            step.index_size_bytes for step in plan.steps
        ) / 1024 / 1024
        settings = self._database_settings()
        answer = QMessageBox.question(
            self,
            tr("Применить индексы к базе данных?"),
            tr('Целевая БД: {0}:{1}/{2}\n\nСледующие индексы будут созданы постоянно, а запрос будет повторно измерен три раза:\n\n{3}\n\nДополнительный объём: примерно {4:.2f} МиБ.\nИндексы ускорили текущий SELECT, но увеличивают стоимость INSERT, DELETE и UPDATE индексируемых столбцов. Влияние на общую рабочую нагрузку автоматически не измерено. Обычный CREATE INDEX может блокировать запись во время построения.\n\nПриложение запишет точные имена созданных индексов, чтобы их можно было удалить кнопкой «Откатить применённые индексы». Продолжить?', settings.host, settings.port, settings.dbname, statements, total_size_mib),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.apply_indexes_button.setEnabled(False)
        self._set_query_actions_enabled(False)
        self.index_management_status.setText(
            tr("Создаю индексы и выполняю контрольные замеры…")
        )
        worker = Worker(
            apply_verified_indexes,
            sql_text,
            tuple(step.action for step in plan.steps),
            self._managed_index_path(),
            settings,
            repetitions=3,
        )
        worker.signals.succeeded.connect(self._indexes_applied)
        worker.signals.failed.connect(self._managed_index_operation_failed)
        self._start_worker(worker)

    def _indexes_applied(self, deployment: ManagedIndexDeployment) -> None:
        self.managed_index_deployment = deployment
        self._set_query_actions_enabled(True)
        self.rollback_indexes_button.setEnabled(True)
        names = ", ".join(item.index_name for item in deployment.indexes)
        self.index_management_status.setText(
            tr('Индексы применены: {0:.2f} → {1:.2f} мс ({2:+.1%}).', deployment.baseline_time_ms, deployment.indexed_time_ms, deployment.improvement_ratio)
        )
        self.recommendation_text.appendPlainText(
            tr('\n\nИндексы применены к БД и остаются активными.\nФактическая медиана: {0:.2f} → {1:.2f} мс ({2:+.1%}).\nСозданные имена: {3}\nДля удаления используйте кнопку «Откатить применённые индексы».', deployment.baseline_time_ms, deployment.indexed_time_ms, deployment.improvement_ratio, names)
        )
        self.statusBar().showMessage(tr("Проверенные индексы применены к PostgreSQL"))

    def _start_rollback_indexes(self) -> None:
        if not self._user_action_ready():
            return
        deployment = self.managed_index_deployment
        if deployment is None:
            self._refresh_managed_index_state()
            deployment = self.managed_index_deployment
        if deployment is None:
            QMessageBox.warning(
                self, tr("Нет применённого плана"), tr("Журнал применённых индексов не найден.")
            )
            return
        names = "\n".join(
            f'• "{item.schema_name}"."{item.index_name}"'
            for item in deployment.indexes
        )
        answer = QMessageBox.question(
            self,
            tr("Откатить применённые индексы?"),
            tr('Будут удалены только следующие созданные приложением индексы:\n\n{0}\n\nПосле удаления исходный запрос будет снова измерен.', names),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.rollback_indexes_button.setEnabled(False)
        self._set_query_actions_enabled(False)
        self.index_management_status.setText(tr("Удаляю индексы и повторяю замер…"))
        worker = Worker(
            rollback_verified_indexes,
            self._managed_index_path(),
            self._database_settings(),
            repetitions=3,
        )
        worker.signals.succeeded.connect(self._indexes_rolled_back)
        worker.signals.failed.connect(self._managed_index_operation_failed)
        self._start_worker(worker)

    def _indexes_rolled_back(self, result) -> None:
        self._set_query_actions_enabled(True)
        self.managed_index_deployment = None
        self.apply_indexes_button.setEnabled(
            self.last_sequential_plan is not None
            and bool(self.last_sequential_plan.steps)
        )
        self.rollback_indexes_button.setEnabled(False)
        self.index_management_status.setText(
            tr('Откат завершён: удалено индексов {0}; время без них {1:.2f} мс.', len(result.dropped_indexes), result.restored_time_ms)
        )
        self.recommendation_text.appendPlainText(
            tr('\n\nПрименённые индексы удалены. Медиана после отката: {0:.2f} мс.', result.restored_time_ms)
        )
        self.statusBar().showMessage(tr("Применённые индексы успешно удалены"))

    def _managed_index_operation_failed(self, message: str) -> None:
        self._set_query_actions_enabled(True)
        self._refresh_managed_index_state()
        self._task_failed(message)

    def _start_rewrite_analysis(self) -> None:
        self._workflow_open_tab(0)
        if not self._user_action_ready():
            return
        sql_text = self.sql_editor.toPlainText().strip()
        if not sql_text:
            QMessageBox.warning(self, tr("Нет SQL"), tr("Введите SQL-запрос."))
            return
        try:
            candidates = generate_sql_rewrites(sql_text)
        except ValueError:
            self._set_query_actions_enabled(False)
            self._rewrite_check_active = True
            worker = Worker(evaluate_sql_rewrites, sql_text, self._database_settings(),
                            journal_directory=self._rewrite_journal_directory(),
                            journal_source=self._rewrite_journal_source)
            worker.signals.succeeded.connect(self._show_rewrite_analysis)
            worker.signals.failed.connect(self._query_action_failed)
            self._start_worker(worker)
            return
        if not candidates:
            self._clear_verified_rewrite()
            self._set_query_actions_enabled(False)
            self._rewrite_check_active = True
            self.rewrite_notice.setText(tr("Проверка переписывания: проверяю применимость правил…"))
            self.rewrite_notice.show()
            worker = Worker(evaluate_sql_rewrites, sql_text, self._database_settings(),
                            journal_directory=self._rewrite_journal_directory(),
                            journal_source=self._rewrite_journal_source)
            worker.signals.succeeded.connect(self._show_rewrite_analysis)
            worker.signals.failed.connect(self._query_action_failed)
            self._start_worker(worker)
            return
        answer = QMessageBox.question(
            self,
            tr("Проверить безопасное переписывание SQL?"),
            tr("PostgreSQL реально выполнит исходный и переписанные SELECT через "
            "EXPLAIN ANALYZE. Результаты будут сравнены в транзакции только для "
            "чтения. Для тяжёлого запроса операция может занять время."),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._clear_verified_rewrite()
        self.rewrite_editor.setPlainText(candidates[0].sql_text)
        self.variant_status.setText(tr('Кандидатов: {0}. Показан: {1}. Проверка выполняется…', len(candidates), candidates[0].title))
        self._reset_structural_feedback()
        self.structural_management_group.setVisible(False)
        self._set_query_actions_enabled(False)
        self.recommendation_text.setPlainText(
            tr("Формирую варианты, проверяю эквивалентность и измеряю время…")
        )
        self.statusBar().showMessage(tr("Проверка переписывания SQL…"))
        self.rewrite_notice.setText(tr('Проверка переписывания: сформировано вариантов {0}. Проверяю результаты и время…', len(candidates)))
        self.rewrite_notice.show()
        self._rewrite_check_active = True
        worker = Worker(
            evaluate_sql_rewrites,
            sql_text,
            self._database_settings(),
            repetitions=3,
            minimum_baseline_time_ms=self.threshold_spin.value(),
            minimum_absolute_improvement_ms=self.minimum_gain_spin.value(),
            minimum_improvement_ratio=(
                self.minimum_gain_percent_spin.value() / 100.0
            ),
            journal_directory=self._rewrite_journal_directory(),
            journal_source=self._rewrite_journal_source,
        )
        worker.signals.succeeded.connect(self._show_rewrite_analysis)
        worker.signals.failed.connect(self._query_action_failed)
        self._start_worker(worker)

    def _invalidate_rewrite_candidates(self):
        self._rewrite_choice_plan = None
        if hasattr(self, "rewrite_notice"):
            self.rewrite_notice.clear()
            self.rewrite_notice.hide()
        if not hasattr(self, "rewrite_candidate_combo"):
            return
        self.rewrite_candidate_combo.blockSignals(True)
        self.rewrite_candidate_combo.clear()
        self.rewrite_candidate_combo.blockSignals(False)
        self.rewrite_candidate_combo.setEnabled(False)
        self.rewrite_candidate_details.clear()
        self.rewrite_candidate_combo.setVisible(False)
        self.rewrite_candidate_details.setVisible(False)

    def _populate_rewrite_candidates(self, plan: SQLRewritePlan):
        self._invalidate_rewrite_candidates()
        if not plan.evaluations:
            return
        self._rewrite_choice_plan = plan
        self.rewrite_candidate_combo.setVisible(True)
        self.rewrite_candidate_combo.blockSignals(True)
        for number, evaluation in enumerate(plan.evaluations, 1):
            state = tr("принят") if evaluation.accepted else tr("отклонён")
            self.rewrite_candidate_combo.addItem(f"{number}. [{state}] {evaluation.candidate.title}")
        selected = (next((i for i, item in enumerate(plan.evaluations)
                          if item == plan.recommended), 0)
                    if plan.recommended is not None else
                    min(range(len(plan.evaluations)), key=lambda i:
                        plan.evaluations[i].rewritten_time_ms
                        if plan.evaluations[i].rewritten_time_ms is not None else float("inf")))
        self.rewrite_candidate_combo.setCurrentIndex(selected)
        self.rewrite_candidate_combo.blockSignals(False)
        self.rewrite_candidate_combo.setEnabled(not self._query_operation_active)
        self._select_rewrite_candidate(selected)

    def _select_rewrite_candidate(self, index: int):
        plan = self._rewrite_choice_plan
        if self._query_operation_active or plan is None or not 0 <= index < len(plan.evaluations):
            return
        evaluation = plan.evaluations[index]
        self.rewrite_candidate_combo.setToolTip(evaluation.candidate.title)
        self._clear_verified_rewrite()
        self.rewrite_editor.setPlainText(evaluation.candidate.sql_text)
        lines = []
        if evaluation.accepted:
            self._set_verified_rewrite(plan.original_sql, evaluation.candidate.sql_text,
                tr("Результаты совпали на снимке; достаточное ускорение подтверждено."),
                title=evaluation.candidate.title, baseline_time_ms=evaluation.baseline_time_ms,
                candidate_time_ms=evaluation.rewritten_time_ms)
            lines.append(tr("Принят по результатам проверки; применение только отдельной кнопкой."))
        else:
            reasons = {
                "result_mismatch": tr("Вариант не прошёл проверку. Результаты различаются. Применять нельзя."),
                "improvement_too_small": tr("Результаты совпали на текущих данных. Недостаточное ускорение. Применение недоступно."),
            }
            lines.append(reasons.get(evaluation.rejection_reason,
                tr('Проверка не завершена: {0}', evaluation.rejection_reason or tr('нет подтверждения'))))
            self.variant_status.setText(lines[-1])
        if evaluation.baseline_time_ms is not None and evaluation.rewritten_time_ms is not None:
            lines.append(tr('Медианы: {0:.2f} → {1:.2f} мс.', evaluation.baseline_time_ms, evaluation.rewritten_time_ms))
        else:
            lines.append(tr("Полные замеры отсутствуют, это не нулевое время."))
        lines.append(tr('Пороги: {0:g} мс и {1:.1%}.', plan.minimum_absolute_improvement_ms, plan.minimum_improvement_ratio))
        self.rewrite_candidate_details.setPlainText("\n".join(lines))
        self.rewrite_candidate_details.setVisible(True)

    def _variant_edited(self):
        if hasattr(self, "rewrite_candidate_details"):
            self.rewrite_candidate_details.clear()
            self.rewrite_candidate_details.setVisible(False)
        self._sync_variant_button()
        self._sync_rewrite_apply_button()
        if self.rewrite_editor.toPlainText().strip():
            self.variant_status.setText(tr("Текст варианта изменён. Перед применением сравните результаты и время."))

    def _sync_variant_button(self):
        if not hasattr(self, "compare_variant_button"):
            return
        left = self.sql_editor.toPlainText().strip()
        right = self.rewrite_editor.toPlainText().strip()
        self.compare_variant_button.setEnabled(
            not self._query_operation_active and bool(left and right)
            and _sql_editor_identity(left) != _sql_editor_identity(right)
        )

    def _start_variant_comparison(self):
        if not self._user_action_ready():
            return
        original = self.sql_editor.toPlainText().strip()
        variant = self.rewrite_editor.toPlainText().strip()
        if not original or not variant:
            return
        answer = QMessageBox.question(
            self, tr("Сравнить два SQL?"),
            tr("Оба SELECT будут выполнены в транзакции только для чтения. "
            "Сравнение EXCEPT ALL проверяет мультимножество строк на текущем "
            "снимке БД, но не доказывает порядок строк или эквивалентность "
            "на всех возможных данных. Исходный текст слева не изменится."),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._clear_verified_rewrite()
        self._set_query_actions_enabled(False)
        self.variant_status.setText(tr("Проверяю эквивалентность и измеряю оба SQL…"))
        self._rewrite_check_active = True
        self.recommendation_text.setPlainText(tr("Сравнение исходного SQL и варианта из правого редактора…"))
        worker = Worker(
            evaluate_sql_variant, original, variant, self._database_settings(),
            repetitions=3, minimum_baseline_time_ms=0,
            minimum_absolute_improvement_ms=self.minimum_gain_spin.value(),
            minimum_improvement_ratio=self.minimum_gain_percent_spin.value() / 100,
            journal_directory=self._rewrite_journal_directory(),
            journal_source=self._rewrite_journal_source,
        )
        worker.signals.succeeded.connect(self._show_rewrite_analysis)
        worker.signals.failed.connect(self._query_action_failed)
        self._start_worker(worker)

    @pyqtSlot(object)
    def _show_rewrite_analysis(self, plan: SQLRewritePlan) -> None:
        self._rewrite_check_active = False
        self._set_query_actions_enabled(True)
        self.structural_management_group.setVisible(False)
        self._invalidate_rewrite_candidates()
        if plan.journal_run_id:
            self.rewrite_journal_status.setText(tr('ID проверки: {0}', plan.journal_run_id))
            self._refresh_rewrite_journal()
        if plan.journal_warning:
            self.variant_status.setText(plan.journal_warning)
            QMessageBox.warning(self, tr("Ошибка сохранения журнала"), plan.journal_warning)
        verified_indexes = _format_verified_index_summary(
            self.last_sequential_plan
        )
        preserved_index_text = (
            f"\n\n{verified_indexes}" if verified_indexes else ""
        )
        if plan.recommended is not None:
            result = plan.recommended
            self._set_verified_rewrite(
                plan.original_sql,
                result.candidate.sql_text,
                tr("Переписывание проверено: эквивалентность и ускорение подтверждены."),
                title=result.candidate.title,
                baseline_time_ms=result.baseline_time_ms,
                candidate_time_ms=result.rewritten_time_ms,
            )
            self.recommendation_text.setPlainText(
                tr('ПРОВЕРЕННОЕ ПЕРЕПИСЫВАНИЕ SQL:\nФактическое время: {0:.2f} → {1:.2f} мс ({2:+.1%})\n\nМультимножества строк совпали на текущем снимке БД (EXCEPT ALL); это не доказательство для всех возможных данных или порядка строк.\nДля установки этого текста в редактор используйте отдельную кнопку «Заменить SQL в редакторе и измерить».{3}', result.baseline_time_ms, result.rewritten_time_ms, result.improvement_ratio, preserved_index_text)
            )
            self.statusBar().showMessage(
                tr("Найдено и измерено безопасное переписывание SQL")
            )
            self._populate_rewrite_candidates(plan)
            self.rewrite_notice.setText(tr("Проверка переписывания завершена: найден вариант с подтверждённым ускорением. SQL показан справа; исходный текст не изменён."))
            self.rewrite_notice.show()
            return

        if plan.terminal_reason == "no_candidates":
            coverage = "\n".join(f"{number}. {title}" for number, (_, title, _) in
                                  enumerate(sql_rewrite_rules(), 1))
            self.rewrite_editor.clear()
            self.variant_status.setText(tr("Автоматических вариантов нет. Можно ввести свой вариант справа и проверить его."))
            self.recommendation_text.setPlainText(
                tr('АВТОМАТИЧЕСКАЯ ФАКТИЧЕСКАЯ ПРОВЕРКА НЕ ЗАПУСКАЛАСЬ.\nДля этого SQL генератор не сформировал ни одного семантически безопасного варианта. Поэтому PostgreSQL не выполнялся, и результат появился сразу.\n\nЭто не означает, что запрос нельзя улучшить. Автоматический режим применяет ограниченный набор правил и сравнивает мультимножества строк через EXCEPT ALL на текущем снимке БД.\n\nПроверены {0} правил:\n{1}\nНейросетевой генератор SQL сейчас не используется. Произвольные перестановки JOIN, окон и агрегаций эти правила не выполняют.\n\nСвой вариант можно ввести справа и нажать «Проверить вариант и измерить оба SQL».{2}', len(sql_rewrite_rules()), coverage, preserved_index_text)
            )
            self.statusBar().showMessage(
                tr("Фактическая проверка не запускалась: безопасных вариантов нет")
            )
            self.rewrite_notice.setText(tr('Проверка переписывания завершена: проверены {0} правил, вариантов нет. SQL не выполнялся. Это ограничение набора правил, а не доказательство невозможности оптимизации.', len(sql_rewrite_rules())))
            self.rewrite_notice.show()
            return

        reasons = {
            "below_runtime_threshold": (
                tr("фактическое время запроса ниже установленного порога")
            ),
            "no_measured_improvement": (
                tr("варианты эквивалентны, но не дали достаточного ускорения")
            ),
            "result_mismatch": tr("результаты различаются; применять вариант нельзя"),
            "verification_failed": tr("эквивалентность не подтверждена из-за ошибки или тайм-аута"),
        }
        lines = [
            tr("ПРОВЕРКА ПЕРЕПИСЫВАНИЯ: ускоряющий вариант не найден."),
            tr('Причина: {0}.', reasons.get(plan.terminal_reason, plan.terminal_reason)),
            tr("Вывод относится только к поддерживаемым правилам переписывания."),
        ]
        for evaluation in plan.evaluations:
            if evaluation.equivalent and evaluation.baseline_time_ms is not None:
                lines.append(
                    tr('{0}: {1:.2f} → {2:.2f} мс ({3:+.1%}).', evaluation.candidate.title, evaluation.baseline_time_ms, evaluation.rewritten_time_ms, evaluation.improvement_ratio)
                )
            else:
                lines.append(
                    f"{evaluation.candidate.title}: "
                    f"{evaluation.rejection_reason or tr('отклонено')}."
                )
        lines.extend(
            (
                "",
                verified_indexes,
            )
        )
        self.recommendation_text.setPlainText("\n".join(lines))
        if plan.evaluations:
            preview = min(plan.evaluations, key=lambda item: item.rewritten_time_ms if item.rewritten_time_ms is not None else float("inf"))
            self.rewrite_editor.setPlainText(preview.candidate.sql_text)
            if preview.equivalent and preview.rewritten_time_ms is not None:
                self.variant_status.setText(
                    tr('Результаты совпали на текущих данных. Медианы: {0:.2f} → {1:.2f} мс. Достаточное ускорение не подтверждено; исходный SQL не изменён.', preview.baseline_time_ms, preview.rewritten_time_ms)
                )
            else:
                self.variant_status.setText(tr('Вариант не прошёл проверку: {0}.', preview.rejection_reason))
        self.statusBar().showMessage(tr("Безопасное ускоряющее переписывание не найдено"))
        self._populate_rewrite_candidates(plan)
        self.rewrite_notice.setText(tr("Проверка переписывания завершена: ") + reasons.get(plan.terminal_reason, plan.terminal_reason) + tr(". Подробности — в результатах проверки."))
        self.rewrite_notice.show()

    def _clear_verified_rewrite(self) -> None:
        self.verified_rewrite_original_sql = None
        self.verified_rewrite_sql = None
        self.verified_rewrite_title = None
        self.verified_rewrite_baseline_ms = None
        self.verified_rewrite_candidate_ms = None
        self.apply_rewrite_button.setEnabled(False)
        if self.applied_rewrite_sql is None:
            self.rewrite_management_status.setText(
                tr("Проверенное ускоряющее переписывание пока не найдено.")
            )

    def _set_verified_rewrite(
        self,
        original_sql: str | None,
        rewritten_sql: str,
        status: str,
        *,
        title: str | None = None,
        baseline_time_ms: float | None = None,
        candidate_time_ms: float | None = None,
    ) -> None:
        if not original_sql or _sql_editor_identity(
            original_sql
        ) == _sql_editor_identity(rewritten_sql):
            return
        self.verified_rewrite_original_sql = original_sql.strip()
        self.verified_rewrite_sql = rewritten_sql.strip()
        self.verified_rewrite_title = title
        self.verified_rewrite_baseline_ms = baseline_time_ms
        self.verified_rewrite_candidate_ms = candidate_time_ms
        self.rewrite_editor.setPlainText(rewritten_sql.strip())
        self.variant_status.setText(
            status + (tr(' Медианы: {0:.2f} → {1:.2f} мс.', baseline_time_ms, candidate_time_ms)
                      if baseline_time_ms is not None and candidate_time_ms is not None else "")
        )
        self._sync_rewrite_apply_button()
        self.rewrite_management_status.setText(
            status
            + tr(" SQL можно применить и затем вернуть.")
        )

    def _apply_verified_rewrite(self) -> None:
        if self._query_operation_active:
            return
        original_sql = self.verified_rewrite_original_sql
        rewritten_sql = self.verified_rewrite_sql
        if original_sql is None or rewritten_sql is None:
            return
        current_sql = self.sql_editor.toPlainText()
        if _sql_editor_identity(current_sql) != _sql_editor_identity(original_sql):
            QMessageBox.warning(
                self,
                tr("SQL изменён"),
                tr("Текст в редакторе отличается от проверенного исходного запроса. "
                "Запустите проверку переписывания заново."),
            )
            self.apply_rewrite_button.setEnabled(False)
            return
        self.applied_rewrite_original_sql = current_sql
        self.applied_rewrite_sql = rewritten_sql
        self.sql_editor.setPlainText(rewritten_sql)
        self.apply_rewrite_button.setEnabled(False)
        self.rollback_rewrite_button.setEnabled(True)
        self.rewrite_measurement_operation = "apply"
        self.rewrite_management_status.setText(
            tr("Проверенный вариант установлен в редакторе; выполняется повторный замер. "
            "Исходный SQL сохранён для возврата.")
        )
        self._start_rewrite_control_measurement()

    def _sync_rewrite_apply_button(self) -> None:
        original_sql = self.verified_rewrite_original_sql
        self.apply_rewrite_button.setEnabled(
            not self._query_operation_active
            and original_sql is not None
            and self.verified_rewrite_sql is not None
            and self.applied_rewrite_sql is None
            and _sql_editor_identity(self.rewrite_editor.toPlainText()) == _sql_editor_identity(self.verified_rewrite_sql or "")
            and _sql_editor_identity(self.sql_editor.toPlainText())
            == _sql_editor_identity(original_sql)
        )

    def _rollback_applied_rewrite(self) -> None:
        if self._query_operation_active:
            return
        original_sql = self.applied_rewrite_original_sql
        applied_sql = self.applied_rewrite_sql
        if original_sql is None or applied_sql is None:
            return
        if _sql_editor_identity(
            self.sql_editor.toPlainText()
        ) != _sql_editor_identity(applied_sql):
            answer = QMessageBox.question(
                self,
                tr("Вернуть исходный SQL?"),
                tr("После применения текст запроса был изменён вручную. Вернуть сохранённый "
                "исходный вариант и потерять текущие правки редактора?"),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.sql_editor.setPlainText(original_sql)
        self.applied_rewrite_original_sql = None
        self.applied_rewrite_sql = None
        self.rollback_rewrite_button.setEnabled(False)
        self._sync_rewrite_apply_button()
        self.rewrite_measurement_operation = "rollback"
        self.rewrite_management_status.setText(
            tr("Исходный SQL возвращён; выполняется контрольный замер.")
        )
        self._start_rewrite_control_measurement()

    def _refresh_history(self) -> None:
        if self._active_workers or getattr(self, "_query_operation_active", False):
            return
        self.statusBar().showMessage(tr("Загрузка истории…"))
        try:
            settings = self._service_database_settings()
        except ValueError as exc:
            self._history_connection_settings = None
            self._sync_history_decision_controls()
            self.history_index_decision_status.setText(tr('Проверьте настройки подключения: {0}', exc))
            return
        worker = Worker(load_analysis_history, settings, limit=200)
        worker.signals.succeeded.connect(lambda records: self._show_history_for_connection(records, settings))
        worker.signals.failed.connect(self._task_failed)
        self._start_worker(worker)

    def _show_history_for_connection(self, records, settings) -> None:
        if not self._history_settings_match(settings):
            self.history_index_decision_status.setText(tr("Подключение изменилось. Обновите историю."))
            return
        self._history_connection_settings = settings
        self._show_history(records)

    def _history_settings_match(self, settings) -> bool:
        try:
            return settings is not None and settings == self._service_database_settings()
        except (AttributeError, ValueError):
            return False

    def _sync_history_decision_controls(self) -> None:
        if not hasattr(self, "history_accept_index_button"):
            return
        busy = bool(self._active_workers) or getattr(self, "_query_operation_active", False)
        row = self.history_table.currentRow()
        record = self.history_records[row] if 0 <= row < len(self.history_records) else None
        same_connection = self._history_settings_match(getattr(self, "_history_connection_settings", None))
        pending = record is not None and (
            record.index_recommendation_id is not None and record.index_recommendation_status == "proposed"
            or record.index_recommendation_id is None and record.verified_index_step is not None
        )
        available = not busy and same_connection and pending
        self.history_accept_index_button.setEnabled(bool(available))
        self.history_reject_index_button.setEnabled(bool(available))
        self.history_refresh_button.setEnabled(not busy)

    def _record_history_index_decision(self, decision: str) -> None:
        if decision not in {"accepted", "rejected"}:
            return
        self._sync_history_decision_controls()
        if not self.history_accept_index_button.isEnabled():
            return
        record = self.history_records[self.history_table.currentRow()]
        settings = self._service_database_settings()
        self.history_index_decision_status.setText(tr("Сохраняю решение через хранимую процедуру…"))
        if record.index_recommendation_id is None:
            worker = Worker(decide_verified_index, record.sequential_analysis_id, decision, settings)
        else:
            worker = Worker(set_index_recommendation_status, record.index_recommendation_id,
                            record.index_recommendation_status, decision, settings)
        worker.signals.succeeded.connect(lambda update: self._history_index_decision_saved(update, settings, record))
        worker.signals.failed.connect(self._history_index_decision_failed)
        self._start_worker(worker)

    def _history_index_decision_saved(self, update, settings, selected=None) -> None:
        if not self._history_settings_match(settings):
            self.history_index_decision_status.setText(tr("Решение сохранено в прежнем подключении. Обновите историю текущей БД."))
            return
        records = [replace(record, index_recommendation_id=update.recommendation_id,
                           index_recommendation_status=update.status)
                   if record.index_recommendation_id == update.recommendation_id
                   or (selected is not None and record.query_run_id == selected.query_run_id
                       and record.verified_index_step is not None and selected.verified_index_step is not None
                       and record.verified_index_step.proposed_ddl == selected.verified_index_step.proposed_ddl)
                   else record for record in self.history_records]
        self._show_history(records)
        self.history_index_decision_status.setText(
            tr('Решение по кандидату #{0}: {1}. Индекс не создавался.', update.recommendation_id, update.status)
        )

    def _history_index_decision_failed(self, message: str) -> None:
        # The shown row may now be stale. Require an explicit refresh before retry.
        self._history_connection_settings = None
        self.history_index_decision_status.setText(tr('Решение не сохранено: {0}', message))
        self.statusBar().showMessage(tr("Обновите историю перед повторным решением"))

    def _show_history_candidate_details(self) -> None:
        row = self.history_table.currentRow()
        if 0 <= row < len(self.history_records):
            self.history_candidate_details.setPlainText(
                tr("БД источника: ") + self._history_source_label(self.history_records[row]) + "\n\n"
                + format_candidate_trial_history(self.history_records[row])
            )
        else:
            self.history_candidate_details.clear()
        self._sync_history_decision_controls()

    def _show_history(self, records) -> None:
        self.history_records = list(records)
        self.history_candidate_details.clear()
        self.history_export_button.setEnabled(bool(records))
        self.history_table.setRowCount(len(records))
        for row_index, record in enumerate(records):
            sql_preview = " ".join(record.sql_text.split())
            recommendation = record.recommended_table or "—"
            if record.recommended_columns:
                recommendation += f" ({', '.join(record.recommended_columns)})"
            if record.sequential_steps:
                recommendation = "\n".join(
                    step.proposed_ddl for step in record.sequential_steps
                )
            if record.index_recommendation_id is not None:
                recommendation += (tr('\nКандидат #{0}: {1} (решение, не проверка ускорения)', record.index_recommendation_id, record.index_recommendation_status))
            measured_time = "—"
            if record.measured_baseline_time_ms is not None:
                measured_time = (
                    tr('{0}{1:.2f} → {2:.2f} мс', tr('более ') if record.baseline_timed_out else '', record.measured_baseline_time_ms, record.measured_final_time_ms)
                )
                if record.baseline_timed_out and not record.sequential_steps:
                    measured_time = tr('более {0:.2f} мс; тайм-аут', record.measured_baseline_time_ms)
            measured_gain = (
                "—"
                if record.measured_improvement_ratio is None
                else f"{record.measured_improvement_ratio:+.1%}"
            )
            if record.baseline_timed_out:
                measured_gain = (
                    tr('не менее {0}', measured_gain) if record.sequential_steps else "—"
                )
            score = (
                "—"
                if record.predicted_reward is None
                else f"{record.predicted_reward:.4f}"
            )
            if record.sequential_steps:
                score = "; ".join(
                    f"Q={step.predicted_q:.4f}, reward={step.measured_reward:+.4f}"
                    for step in record.sequential_steps
                )
            structural_feedback = "—"
            if record.structural_feedback:
                feedback_lines = []
                outcome_labels = {
                    "improved": tr("улучшение"),
                    "unchanged": tr("без изменения"),
                    "regressed": tr("ухудшение"),
                }
                status_labels = {
                    "proposed": tr("предложено"),
                    "accepted": tr("принято"),
                    "rejected": tr("отклонено"),
                }
                for feedback in record.structural_feedback:
                    line = (
                        f"{feedback.rule_id}: "
                        f"{status_labels.get(feedback.status, feedback.status)}"
                    )
                    if feedback.measurement_outcome:
                        line += (
                            f", {outcome_labels.get(feedback.measurement_outcome, feedback.measurement_outcome)} "
                            f"{feedback.measured_improvement_ratio:+.1%}"
                        )
                    feedback_lines.append(line)
                structural_feedback = "\n".join(feedback_lines)
            values = (
                (
                    str(record.query_run_id)
                    if record.sequential_analysis_id is None
                    else f"{record.query_run_id}/{record.sequential_analysis_id}"
                ),
                record.started_at.astimezone().strftime("%d.%m.%Y %H:%M:%S"),
                sql_preview,
                "—" if record.predicted_time_ms is None else tr('{0:.2f} мс', record.predicted_time_ms),
                record.root_node_type or "—",
                recommendation,
                score,
                measured_time,
                measured_gain,
                record.sequential_terminal_reason or "—",
                structural_feedback,
                self._history_source_label(record),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(record.sql_text if column == 2 else value)
                self.history_table.setItem(row_index, column, item)
        self._show_history_candidate_details()
        self.statusBar().showMessage(tr('Загружено записей: {0}', len(records)))

    def _export_history(self) -> None:
        selected, _ = QFileDialog.getSaveFileName(
            self,
            tr("Экспорт истории"),
            str(ARTIFACT_ROOT / "analysis_history.csv"),
            "CSV (*.csv);;JSON (*.json)",
        )
        if not selected:
            return
        try:
            export_history_records(self.history_records, selected)
        except Exception as exc:
            self._task_failed(f"{type(exc).__name__}: {exc}")
        else:
            self.statusBar().showMessage(tr('История экспортирована: {0}', selected))

    def _load_experiments(self) -> None:
        if not self._user_action_ready(database=False):
            return
        xgb_model = Path(self.xgb_model_edit.text())
        dqn_model = Path(self.dqn_model_edit.text())
        dqn_stress = dqn_model.parent / "stress_metrics.json"
        if not dqn_stress.is_file():
            dqn_stress = DEFAULT_DQN_STRESS_METRICS
        self.load_experiments_button.setEnabled(False)
        self.statusBar().showMessage(tr("Расчёт эксперимента на уникальных SQL…"))
        worker = Worker(
            build_experiment_report,
            xgb_model.parent / "metrics.json",
            dqn_model.parent / "metrics.json",
            dqn_stress,
            xgb_model,
            Path(self.xgb_dataset_edit.text()),
        )
        worker.signals.succeeded.connect(self._show_experiment_report)
        worker.signals.failed.connect(
            lambda message: self._task_failed(message, self.load_experiments_button)
        )
        self._start_worker(worker)

    def _show_experiment_report(self, report: ExperimentReport) -> None:
        self.experiment_report = report
        self.load_experiments_button.setEnabled(True)
        self.experiment_export_button.setEnabled(True)
        parameter = report.xgboost_metrics["parameter_holdout"]
        stress = report.xgboost_metrics["unseen_template_stress"]
        dqn = report.dqn_metrics
        dqn_stress = report.dqn_stress_metrics
        self.xgb_parameter_value.setText(
            tr('R² {0:.4f}\nMAE {1:.2f} мс', parameter['r2'], parameter['mae_ms'])
        )
        self.xgb_stress_value.setText(
            tr('R² {0:.4f}\nMAE {1:.2f} мс', stress['r2'], stress['mae_ms'])
        )
        self.dqn_parameter_value.setText(
            f"Accuracy {dqn['recommendation_accuracy'] * 100:.1f}%\n"
            f"Regret {dqn['mean_regret']:.4f}"
        )
        self.dqn_stress_value.setText(
            f"Accuracy {dqn_stress['recommendation_accuracy'] * 100:.1f}%\n"
            f"Regret {dqn_stress['mean_regret']:.4f}"
        )
        self.prediction_chart.set_points(report.prediction_points)
        self.accuracy_chart.set_bars(
            (
                ("DQN", dqn["recommendation_accuracy"], "#2563eb"),
                (tr("Случ."), dqn["random_accuracy"], "#64748b"),
                ("NOOP", dqn["noop_accuracy"], "#0f766e"),
                ("DQN stress", dqn_stress["recommendation_accuracy"], "#8b5cf6"),
                (tr("Случ. stress"), dqn_stress["random_accuracy"], "#475569"),
                ("NOOP stress", dqn_stress["noop_accuracy"], "#115e59"),
            )
        )
        rows = [
            (tr("Точек «факт → прогноз»"), len(report.prediction_points)),
            (tr("MAE на полном датасете, мс"), f"{report.dataset_mae_ms:.4f}"),
            (tr("RMSE на полном датасете, мс"), f"{report.dataset_rmse_ms:.4f}"),
            (tr("R² на полном датасете"), f"{report.dataset_r2:.6f}"),
            ("XGBoost within 20%, parameter", f"{parameter['within_20_percent']:.2f}%"),
            ("DQN accuracy / random", f"{dqn['recommendation_accuracy']:.4f} / {dqn['random_accuracy']:.4f}"),
        ]
        control_directory = PROJECT_ROOT / "models" / "control"
        try:
            xgb_control = json.loads(
                (control_directory / "xgboost_control_metrics.json").read_text(encoding="utf-8")
            )
            dqn_control = json.loads(
                (control_directory / "dqn_control_metrics.json").read_text(encoding="utf-8")
            )
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        else:
            rows.extend(
                [
                    ("Production control XGBoost R²", f"{xgb_control['r2']:.6f}"),
                    (tr("Production control XGBoost MAE, мс"), f"{xgb_control['mae_ms']:.4f}"),
                    ("Production control DQN accuracy", f"{dqn_control['recommendation_accuracy']:.4f}"),
                    ("Production control DQN regret", f"{dqn_control['mean_regret']:.4f}"),
                ]
            )
        self.experiment_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column, value in enumerate(row):
                self.experiment_table.setItem(row_index, column, QTableWidgetItem(str(value)))
        self.statusBar().showMessage(
            tr('Эксперимент загружен: {0} уникальных SQL', len(report.prediction_points))
        )

    def _export_experiments(self) -> None:
        if self.experiment_report is None:
            return
        selected, _ = QFileDialog.getSaveFileName(
            self,
            tr("Экспорт эксперимента"),
            str(ARTIFACT_ROOT / "experiment_report.json"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if not selected:
            return
        try:
            export_experiment_report(self.experiment_report, selected)
        except Exception as exc:
            self._task_failed(f"{type(exc).__name__}: {exc}")
        else:
            self.statusBar().showMessage(tr('Эксперимент экспортирован: {0}', selected))

    def _save_settings(self) -> None:
        if not self._user_action_ready():
            return
        try:
            if not self._save_connection_profiles():
                return
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, tr("Проверьте подключения"), str(exc))
            return
        self.preferences.setValue("db_host", self.host_edit.text().strip())
        self.preferences.setValue("db_port", self.port_spin.value())
        self.preferences.setValue("db_name", self.database_edit.text().strip())
        self.preferences.setValue("db_user", self.user_edit.text().strip())
        self.preferences.setValue(
            "allowed_schemas", self.allowed_schemas_edit.text().strip()
        )
        self.preferences.setValue("xgb_model", self.xgb_model_edit.text().strip())
        self.preferences.setValue("dqn_model", self.dqn_model_edit.text().strip())
        self.preferences.setValue(
            "sequential_dqn_model", self.sequential_dqn_model_edit.text().strip()
        )
        self.preferences.setValue(
            "strategy_model", self.strategy_model_edit.text().strip()
        )
        self.preferences.setValue("threshold_ms", self.threshold_spin.value())
        self.preferences.setValue("minimum_gain_ms", self.minimum_gain_spin.value())
        self.preferences.setValue(
            "minimum_gain_percent", self.minimum_gain_percent_spin.value()
        )
        self.preferences.setValue("persist_analysis", self.persist_check.isChecked())
        self.preferences.setValue("use_calibration", True)
        self.preferences.sync()
        self._refresh_calibration_status()
        self._refresh_managed_index_state()
        self.statusBar().showMessage(tr("Настройки сохранены (пароль не сохранялся)"))

    def _start_xgb_training(self) -> None:
        if not self._user_action_ready(database=False):
            return
        output_directory = Path(self.xgb_output_edit.text())
        self.xgb_train_button.setEnabled(False)
        self.promote_xgb_button.setEnabled(False)
        self.xgb_progress.setRange(0, 0)
        self.training_log.setPlainText(tr("Обучение XGBoost…"))
        worker = Worker(
            train_xgboost,
            Path(self.xgb_dataset_edit.text()),
            output_directory,
            tune=self.xgb_tune_check.isChecked(),
        )
        worker.signals.succeeded.connect(
            lambda metrics: self._training_finished(
                "xgboost",
                metrics,
                output_directory,
                self.xgb_train_button,
                self.xgb_progress,
                self.promote_xgb_button,
            )
        )
        worker.signals.failed.connect(
            lambda message: self._training_failed(
                message, self.xgb_train_button, self.xgb_progress
            )
        )
        self._start_worker(worker)

    def _start_dqn_training(self) -> None:
        if not self._user_action_ready(database=False):
            return
        output_directory = Path(self.dqn_output_edit.text())
        self.dqn_train_button.setEnabled(False)
        self.promote_dqn_button.setEnabled(False)
        self.dqn_progress.setRange(0, 0)
        self.training_log.setPlainText(tr("Обучение DQN…"))
        worker = Worker(
            train_dqn,
            Path(self.dqn_dataset_edit.text()),
            output_directory,
            epochs=self.dqn_epochs_spin.value(),
            batch_size=128,
            learning_rate=0.001,
            split_mode=self.dqn_split_combo.currentData(),
            ranking_weight=0.10,
        )
        worker.signals.succeeded.connect(
            lambda metrics: self._training_finished(
                "dqn",
                metrics,
                output_directory,
                self.dqn_train_button,
                self.dqn_progress,
                self.promote_dqn_button,
            )
        )
        worker.signals.failed.connect(
            lambda message: self._training_failed(
                message, self.dqn_train_button, self.dqn_progress
            )
        )
        self._start_worker(worker)

    def _training_finished(
        self,
        model_kind: str,
        metrics,
        output_directory: Path,
        button: QPushButton,
        progress: QProgressBar,
        promote_button: QPushButton,
    ) -> None:
        button.setEnabled(True)
        progress.setRange(0, 100)
        progress.setValue(100)
        metrics_dict = asdict(metrics)
        self.training_log.setPlainText(
            json.dumps(metrics_dict, ensure_ascii=False, indent=2)
        )
        primary_directory = (
            DEFAULT_XGB_MODEL.parent if model_kind == "xgboost" else DEFAULT_DQN_MODEL.parent
        )
        try:
            baseline = json.loads(
                (primary_directory / "metrics.json").read_text(encoding="utf-8")
            )
            decision = assess_candidate(model_kind, metrics_dict, baseline)
        except Exception as exc:
            decision_text = tr('Не удалось сравнить модели: {0}', exc)
            promote_button.setEnabled(False)
        else:
            decision_text = decision.explanation
            promote_button.setEnabled(decision.allowed)
            promote_button.setToolTip(decision.explanation)
            self.candidate_directories[model_kind] = output_directory
        self.training_log.appendPlainText(tr('\nВердикт: {0}', decision_text))
        self.statusBar().showMessage(tr("Обучение завершено; кандидат сравнён с основной моделью"))

    def _training_failed(
        self, message: str, button: QPushButton, progress: QProgressBar
    ) -> None:
        progress.setRange(0, 100)
        progress.setValue(0)
        self._task_failed(message, button)

    def _promote_candidate(self, model_kind: str) -> None:
        candidate = self.candidate_directories.get(model_kind)
        if candidate is None:
            return
        primary = (
            DEFAULT_XGB_MODEL.parent if model_kind == "xgboost" else DEFAULT_DQN_MODEL.parent
        )
        try:
            decision = promote_candidate_model(model_kind, candidate, primary)
        except Exception as exc:
            self._task_failed(f"{type(exc).__name__}: {exc}")
            return
        if not decision.allowed:
            QMessageBox.warning(self, tr("Замена запрещена"), decision.explanation)
            return
        if model_kind == "xgboost":
            self.xgb_model_edit.setText(str(DEFAULT_XGB_MODEL))
            self.promote_xgb_button.setEnabled(False)
        else:
            self.dqn_model_edit.setText(str(DEFAULT_DQN_MODEL))
            self.promote_dqn_button.setEnabled(False)
        self._save_settings()
        QMessageBox.information(
            self,
            tr("Модель обновлена"),
            tr('{0}\nПредыдущая версия сохранена в {1}.', decision.explanation, primary / 'previous'),
        )

    def _task_failed(self, message: str, button: QPushButton | None = None) -> None:
        if button is not None:
            button.setEnabled(True)
        self.statusBar().showMessage(tr("Операция завершилась ошибкой"))
        QMessageBox.critical(self, tr("Ошибка"), message)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #111827; color: #e5e7eb; }
            QTabWidget::pane { border: 1px solid #334155; }
            QTabBar::tab { background: #1f2937; padding: 10px 22px; }
            QTabBar::tab:selected { background: #2563eb; color: white; }
            QGroupBox { border: 1px solid #334155; border-radius: 7px;
                        margin-top: 12px; padding-top: 10px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
            QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QTableWidget {
                background: #0f172a; border: 1px solid #475569; border-radius: 5px;
                padding: 7px; selection-background-color: #2563eb;
            }
            QPushButton { background: #334155; border: 0; border-radius: 5px;
                          padding: 8px 15px; }
            QPushButton:hover { background: #475569; }
            QPushButton:disabled { color: #64748b; }
            QPushButton#primaryButton { background: #2563eb; color: white; font-weight: 600; }
            QPushButton#primaryButton:hover { background: #1d4ed8; }
            QPushButton#primaryButton:disabled { background: #334155; color: #64748b; }
            QLabel#pageTitle { font-size: 22px; font-weight: 700; color: white; }
            QLabel#metricValue { font-size: 18px; font-weight: 700; color: #60a5fa; }
            QLabel#mutedLabel { color: #94a3b8; }
            QHeaderView::section { background: #1f2937; padding: 7px; border: 0; }
            """
        )


def main() -> int:
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--language", choices=tuple(LANGUAGES))
    resources_smoke_test = '--resources-smoke-test' in sys.argv
    if resources_smoke_test:
        sys.argv.remove('--resources-smoke-test')
    concurrency_smoke_test = '--concurrency-smoke-test' in sys.argv
    if concurrency_smoke_test:
        sys.argv.remove('--concurrency-smoke-test')
    workflow_smoke_test='--workflow-smoke-test' in sys.argv
    if workflow_smoke_test:sys.argv.remove('--workflow-smoke-test')
    clean_profile_smoke_test = "--clean-profile-smoke-test" in sys.argv
    if clean_profile_smoke_test:
        sys.argv.remove("--clean-profile-smoke-test")
    transaction_replay_smoke_test = "--transaction-replay-smoke-test" in sys.argv
    if transaction_replay_smoke_test:
        sys.argv.remove("--transaction-replay-smoke-test")
    transaction_select_rewrite_smoke_test = "--transaction-select-rewrite-smoke-test" in sys.argv
    if transaction_select_rewrite_smoke_test:
        sys.argv.remove("--transaction-select-rewrite-smoke-test")
    startup_smoke_test = "--startup-smoke-test" in sys.argv
    if startup_smoke_test:
        sys.argv.remove("--startup-smoke-test")
    smoke_test = "--smoke-test" in sys.argv
    deep_smoke_test = "--deep-smoke-test" in sys.argv
    quick_smoke_test = "--quick-smoke-test" in sys.argv
    rewrite_smoke_test = "--rewrite-smoke-test" in sys.argv
    transaction_smoke_test = "--transaction-smoke-test" in sys.argv
    transaction_trial_smoke_test = "--transaction-trial-smoke-test" in sys.argv
    transaction_comparison_smoke_test = "--transaction-comparison-smoke-test" in sys.argv
    transaction_parameters_smoke_test = "--transaction-parameters-smoke-test" in sys.argv
    transaction_holdout_smoke_test = "--transaction-holdout-smoke-test" in sys.argv
    transaction_write_smoke_test = "--transaction-write-smoke-test" in sys.argv
    if transaction_write_smoke_test:
        sys.argv.remove("--transaction-write-smoke-test")
    if transaction_holdout_smoke_test:
        sys.argv.remove("--transaction-holdout-smoke-test")
    if transaction_parameters_smoke_test:
        sys.argv.remove("--transaction-parameters-smoke-test")
    if transaction_comparison_smoke_test:
        sys.argv.remove("--transaction-comparison-smoke-test")
    if transaction_trial_smoke_test:
        sys.argv.remove("--transaction-trial-smoke-test")
    if transaction_smoke_test:
        sys.argv.remove("--transaction-smoke-test")
    if rewrite_smoke_test:
        sys.argv.remove("--rewrite-smoke-test")
    if quick_smoke_test:
        sys.argv.remove("--quick-smoke-test")
    if smoke_test:
        sys.argv.remove("--smoke-test")
    if deep_smoke_test:
        sys.argv.remove("--deep-smoke-test")
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
    crash_stream = (ARTIFACT_ROOT / "desktop-crash.log").open(
        "a", encoding="utf-8"
    )
    _enable_desktop_fault_handler(crash_stream)
    sys.excepthook = _gui_exception_handler
    qInstallMessageHandler(_qt_message_handler)
    requested, qt_args = options.parse_known_args()
    application = QApplication([sys.argv[0], *qt_args])
    application.setApplicationName("Predictive Query Optimization")
    application.setOrganizationName("PQO")
    if resources_smoke_test:
        from .resources_smoke import run_resources_smoke
        return run_resources_smoke(application, MainWindow, PROJECT_ROOT, ARTIFACT_ROOT)
    if concurrency_smoke_test:
        from .concurrency_smoke import run_concurrency_smoke
        return run_concurrency_smoke(application, MainWindow, PROJECT_ROOT, ARTIFACT_ROOT)
    if workflow_smoke_test:
        from .workflow_smoke import run_workflow_smoke
        return run_workflow_smoke(application,MainWindow,PROJECT_ROOT,ARTIFACT_ROOT)
    if clean_profile_smoke_test:
        from .clean_profile_smoke import run_clean_profile_smoke
        return run_clean_profile_smoke(application, MainWindow, PROJECT_ROOT, ARTIFACT_ROOT)
    if transaction_replay_smoke_test:
        from .transaction_replay_smoke import run_replay_smoke
        return run_replay_smoke(application, MainWindow, PROJECT_ROOT, ARTIFACT_ROOT)
    if transaction_select_rewrite_smoke_test:
        from .transaction_select_rewrite_smoke import run_select_rewrite_smoke
        return run_select_rewrite_smoke(application, MainWindow, PROJECT_ROOT, ARTIFACT_ROOT)
    if transaction_write_smoke_test:
        write_log = ARTIFACT_ROOT / "transaction-write-smoke-test.log"
        try:
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            from .transaction_write_pressure import assess_write_pressure
            if os.getenv("PQO_SMOKE_PREVIEW") == "1":
                from PyQt6.QtGui import QFontDatabase
                for font in ("arial.ttf", "consola.ttf"):
                    QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / font))
                application.setFont(QFont("Arial", 10))
            write_window = MainWindow()
            settings = write_window._database_settings()
            if settings.dbname not in {"pqo_university_unseen", "pqo_university_index_lab"}:
                raise ValueError("Write scenario smoke is limited to the known synthetic university databases")
            source = (PROJECT_ROOT / "examples/transactions/university-shared-index.sql").read_text(encoding="utf-8-sig")
            plans = collect_transaction_plans(source, settings)
            indices = collect_transaction_index_candidates(source, settings, plans=plans)
            write_window.transaction_editor.setPlainText(source)
            write_window._transaction_inspected((source, plans.inspection))
            write_window._transaction_planned((source, settings, plans))
            write_window._transaction_indexes_ready((source, settings, indices))
            write_window.transaction_write_source.setCurrentIndex(1)
            row = next(i for i, item in enumerate(indices.candidates) if item.status != "covered"
                and item.action.key_columns == ("student_id",) and "status" in item.action.include_columns)
            write_window.transaction_index_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
            actions, trial = write_window._write_actions_and_trial()
            unknown = assess_write_pressure(source, plans, indices, actions, budget=1000)
            if unknown.unknown_commands != (3, 4, 5) or unknown.budget_state != "unknown":
                raise RuntimeError("Unknown affected rows silently became zero")
            for row, repetitions, rows in ((0, 10, "100"), (1, 50, "1"), (2, 2, "100")):
                write_window.transaction_write_table.cellWidget(row, 3).setValue(repetitions)
                write_window.transaction_write_table.cellWidget(row, 4).setText(rows)
            write_window.transaction_write_budget.setText("1000")
            assumptions = write_window._write_assumptions_input()
            result = assess_write_pressure(source, plans, indices, actions, assumptions=assumptions, budget=1000)
            write_window._transaction_write_ready((source, source, settings, plans, indices, actions, assumptions, 1000, "checked", None, result))
            if (result.known_exposure != 1250 or result.budget_state != "exceeded" or result.net_benefit_ms is not None
                    or result.rows[0].include_columns_in_set != ("status",)
                    or write_window.transaction_write_report is not result
                    or write_window.transaction_editor.toPlainText() != source or write_window.transaction_index_report is not indices):
                raise RuntimeError("Write scenario arithmetic/HOT/UI isolation contract failed")
            if os.getenv("PQO_SMOKE_PREVIEW") == "1":
                write_window.tabs.setCurrentIndex(1)
                write_window.resize(1740, 1030)
                write_window.show()
                application.processEvents()
                write_window.grab().save(str(ARTIFACT_ROOT / "transaction-write-preview.png"))
                write_window.resize(1280, 800)
                application.processEvents()
                write_window.grab().save(str(ARTIFACT_ROOT / "transaction-write-preview-small.png"))
            write_log.write_text("OK: plans/catalogs only, no DML replay/index creation; explicit scenario rows, unknown-vs-zero, "
                "INCLUDE/HOT risk and budget checked; no net-time claim; original SQL/candidates preserved.\n"
                + json.dumps({"known_exposure": result.known_exposure, "budget_state": result.budget_state,
                    "scope_complete": result.scope_complete, "net_benefit_ms": result.net_benefit_ms,
                    "rows": [{"number": item.number, "kind": item.kind, "exposure": item.exposure,
                        "plan_input_rows": item.plan_input_rows, "hot_status": item.hot_status,
                        "incremental_hot_columns": item.incremental_hot_columns, "limitations": item.limitations} for item in result.rows]},
                    ensure_ascii=False, indent=2), encoding="utf-8")
            write_window.close()
        except Exception:
            write_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if transaction_holdout_smoke_test:
        holdout_log = ARTIFACT_ROOT / "transaction-holdout-smoke-test.log"
        try:
            from .transaction_comparison import compare_transaction_indexes
            from .transaction_holdout import validate_index_holdout
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            if os.getenv("PQO_TRIAL_COPY_CONFIRMED") != "1" or not os.getenv("PQO_TRIAL_COPY_DATABASE"):
                raise ValueError("Explicit opt-in copy confirmation/name required")
            if os.getenv("PQO_SMOKE_PREVIEW") == "1":
                from PyQt6.QtGui import QFontDatabase
                for font in ("arial.ttf", "consola.ttf"):
                    QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / font))
                application.setFont(QFont("Arial", 10))
            holdout_window = MainWindow()
            source = (PROJECT_ROOT / "examples/transactions/university-index-comparison.sql").read_text(encoding="utf-8-sig")
            settings = holdout_window._database_settings()
            target = os.environ["PQO_TRIAL_COPY_DATABASE"]
            plans = collect_transaction_plans(source, settings)
            indices = collect_transaction_index_candidates(source, settings, plans=plans)
            holdout_window.transaction_editor.setPlainText(source)
            holdout_window._transaction_inspected((source, plans.inspection))
            holdout_window._transaction_planned((source, settings, plans))
            holdout_window._transaction_indexes_ready((source, settings, indices))
            holdout_window.transaction_copy_edit.setText(target)
            holdout_window.transaction_copy_check.setChecked(True)
            for key in ("student_id", "offering_id"):
                row = next(i for i, item in enumerate(indices.candidates) if item.status != "covered"
                    and item.action.key_columns == (key, "registered_at") and not item.action.include_columns)
                holdout_window.transaction_index_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
            actions = holdout_window._checked_transaction_indexes()
            weights = holdout_window._transaction_frequencies()
            comparison = compare_transaction_indexes(source, settings, target, actions,
                frequencies=weights, test_copy_confirmed=True, series_count=2)
            eligible = [i for i, trial in enumerate(comparison.trials) if trial.status == "measured"
                and trial.accepted_for_reads and trial.rollback_verified]
            if not comparison.completed or not eligible:
                raise RuntimeError("Development fixture has no eligible accepted reading trial; no evidence fabricated")
            chosen = comparison.preferred_variant if comparison.preferred_variant is not None else max(eligible,
                key=lambda i: len(comparison.trials[i].actions))
            holdout_window._transaction_comparison_ready((source, settings, target, actions, weights, source, 2, comparison))
            holdout_window.transaction_compare_table.selectRow(chosen)
            holdout_window.transaction_views.setCurrentIndex(6)
            if not holdout_window.transaction_holdout_editor.isReadOnly():
                raise RuntimeError("Control editor opened before selection freeze")
            holdout_window._freeze_transaction_holdout()
            selection = holdout_window._transaction_holdout_selection
            if selection is None:
                raise RuntimeError(holdout_window.transaction_holdout_status.text())
            # Reveal/load control only AFTER freezing the actual development variant.
            control_sql = (PROJECT_ROOT / "examples/transactions/university-index-holdout.sql").read_text(encoding="utf-8-sig")
            holdout_window.transaction_holdout_editor.setPlainText(control_sql)
            holdout_window._transaction_holdout_attempted = True
            holdout_window._set_query_actions_enabled(False)
            result = validate_index_holdout(selection, control_sql, settings, target, test_copy_confirmed=True)
            holdout_window._transaction_holdout_ready((source, source, settings, target, comparison, selection, control_sql, result))
            if (not result.completed or len(result.trials) != 2
                    or any(trial.status != "measured" or not trial.rollback_verified for trial in result.trials)
                    or holdout_window.transaction_holdout_report is not result
                    or holdout_window.transaction_holdout_table.rowCount() != 2
                    or holdout_window.transaction_holdout_run_button.isEnabled()
                    or not holdout_window.transaction_holdout_editor.isReadOnly()
                    or holdout_window.transaction_editor.toPlainText() != source
                    or holdout_window.transaction_compare_report is not comparison):
                raise RuntimeError("Control measurements/rollback/UI isolation contract failed")
            if os.getenv("PQO_SMOKE_PREVIEW") == "1":
                holdout_window.tabs.setCurrentIndex(1)
                holdout_window.resize(1740, 1030)
                holdout_window.show()
                application.processEvents()
                holdout_window.grab().save(str(ARTIFACT_ROOT / "transaction-holdout-preview.png"))
                holdout_window.resize(1280, 800)
                application.processEvents()
                holdout_window.grab().save(str(ARTIFACT_ROOT / "transaction-holdout-preview-small.png"))
            holdout_log.write_text("OK: actual development comparison, frozen eligible variant before control reveal; "
                "three new SELECTs in two control series; no adaptive selection, DML, persistent indexes or training; "
                "rollback verified; one-attempt UI, original SQL/comparison preserved. No SQL/values logged here.\n"
                + json.dumps({"development_stable": selection.development_stable, "variant": selection.variant_number,
                    "index_count": len(selection.actions), "control_passed": result.passed_for_reads,
                    "validated_on_both": result.validated_on_both, "reasons": result.reasons,
                    "trials": [{"baseline": trial.weighted_baseline_ms, "indexed": trial.weighted_indexed_ms,
                        "accepted": trial.accepted_for_reads, "rollback_verified": trial.rollback_verified,
                        "used_index_count": len(trial.used_index_names), "reasons": trial.reasons} for trial in result.trials]},
                    ensure_ascii=False, indent=2), encoding="utf-8")
            holdout_window.close()
        except Exception:
            holdout_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if transaction_parameters_smoke_test:
        parameter_log = ARTIFACT_ROOT / "transaction-parameters-smoke-test.log"
        try:
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            from .transaction_index_trial import run_transaction_index_set_trial
            from .transaction_inspection import inspect_transaction
            if os.getenv("PQO_TRIAL_COPY_CONFIRMED") != "1" or not os.getenv("PQO_TRIAL_COPY_DATABASE"):
                raise ValueError("Explicit opt-in copy confirmation/name required")
            parameter_window = MainWindow()
            path = PROJECT_ROOT / "examples/transactions/university-parameters.sql"
            text = path.read_text(encoding="utf-8-sig")
            settings = parameter_window._database_settings()
            target = os.environ["PQO_TRIAL_COPY_DATABASE"]
            parameter_window.transaction_editor.setPlainText(text)
            parameter_window._transaction_inspected((text, inspect_transaction(text)))
            fixture_values = (("integer", "17001"), ("integer", "50"), ("integer", "350"), ("integer", "200"),
                ("text", "completed"), ("integer", "17001"), ("integer", "350"))
            if parameter_window.transaction_plan_button.isEnabled():
                raise RuntimeError("Parameters were accepted without explicit types/values")
            for row, (kind, value) in enumerate(fixture_values):
                combo = parameter_window.transaction_parameter_table.cellWidget(row, 2)
                combo.setCurrentIndex(combo.findData(kind))
                parameter_window.transaction_parameter_table.cellWidget(row, 4).setText(value)
            parameter_window._apply_transaction_parameters()
            effective = parameter_window._transaction_effective_sql()
            if parameter_window._transaction_binding is None or effective == text:
                raise RuntimeError("Explicit bindings did not create an isolated value scenario")
            plans = collect_transaction_plans(effective, settings)
            if any(plan.status != "planned" for plan in plans.statements):
                raise RuntimeError("Parameterized fixture plans failed")
            parameter_window._transaction_planned((text, settings, effective, plans))
            indices = collect_transaction_index_candidates(effective, settings, plans=plans)
            parameter_window._transaction_indexes_ready((text, settings, effective, indices))
            actions = tuple(next(item.action for item in indices.candidates
                if item.action.key_columns == (key, "registered_at") and not item.action.include_columns)
                for key in ("student_id", "offering_id"))
            trial = run_transaction_index_set_trial(effective, settings, target, actions, test_copy_confirmed=True)
            if trial.status != "measured" or not trial.rollback_verified or len(trial.used_index_names) != 2 or trial.skipped_writes != (3,):
                raise RuntimeError("Parameterized SELECT-only pair trial failed")
            parameter_window.transaction_parameter_table.cellWidget(0, 4).setText("17002")
            parameter_window._transaction_planned((text, settings, effective, plans))
            if (parameter_window.transaction_plan_report is not None or parameter_window.transaction_index_report is not None
                    or parameter_window.transaction_editor.toPlainText() != text):
                raise RuntimeError("Parameter invalidation/source preservation failed")
            parameter_log.write_text("OK: seven explicit per-statement typed bindings; three estimated plans; "
                "two temporary indexes used on copy; DML skipped; rollback verified; stale bindings rejected. "
                "No parameter values/source SQL recorded here.\n"
                + json.dumps(asdict(trial), ensure_ascii=False, indent=2), encoding="utf-8")
            parameter_window.close()
        except Exception:
            parameter_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if transaction_comparison_smoke_test:
        comparison_log = ARTIFACT_ROOT / "transaction-comparison-smoke-test.log"
        try:
            from .transaction_comparison import compare_transaction_indexes
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            if os.getenv("PQO_TRIAL_COPY_CONFIRMED") != "1" or not os.getenv("PQO_TRIAL_COPY_DATABASE"):
                raise ValueError("Explicit opt-in copy confirmation/name required")
            comparison_window = MainWindow()
            path = PROJECT_ROOT / "examples/transactions/university-index-comparison.sql"
            text = path.read_text(encoding="utf-8-sig")
            settings = comparison_window._database_settings()
            target = os.environ["PQO_TRIAL_COPY_DATABASE"]
            plans = collect_transaction_plans(text, settings)
            indices = collect_transaction_index_candidates(text, settings, plans=plans)
            comparison_window.transaction_editor.setPlainText(text)
            comparison_window._transaction_inspected((text, plans.inspection))
            comparison_window._transaction_planned((text, settings, plans))
            comparison_window._transaction_indexes_ready((text, settings, indices))
            comparison_window.transaction_copy_edit.setText(target)
            for key in ("student_id", "offering_id"):
                row = next(i for i, item in enumerate(indices.candidates) if item.status != "covered"
                    and item.action.key_columns == (key, "registered_at") and not item.action.include_columns)
                comparison_window.transaction_index_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
            comparison_window.transaction_frequency_table.cellWidget(0, 1).setValue(10)
            comparison_window.transaction_copy_check.setChecked(True)
            if not comparison_window.transaction_compare_button.isEnabled():
                raise RuntimeError("Confirmed comparison did not become available")
            actions = comparison_window._checked_transaction_indexes()
            weights = comparison_window._transaction_frequencies()
            result = compare_transaction_indexes(text, settings, target, actions, frequencies=weights,
                test_copy_confirmed=True, minimum_gain_ms=1, series_count=2)
            comparison_window._transaction_comparison_ready((text, settings, target, actions, weights, text, 2, result))
            if (not result.completed or result.completed_series != 2 or len(result.trials) != 6
                    or comparison_window.transaction_compare_table.rowCount() != 6
                    or any(trial.status != "measured" or not trial.rollback_verified for trial in result.trials)
                    or result.coordinates != ((1, 1), (1, 2), (1, 3), (2, 3), (2, 2), (2, 1))
                    or any(len(trial.used_index_names) != 2 for trial in result.trials if len(trial.actions) == 2)):
                raise RuntimeError(str(result))
            comparison_window.transaction_compare_table.selectRow(2)
            if comparison_window.transaction_details.toPlainText().count("CREATE INDEX") != 2:
                raise RuntimeError("Pair details do not show both actions")
            if comparison_window.transaction_trial_report is not None:
                raise RuntimeError("Pair evidence leaked into the single-index tab")
            comparison_window.transaction_frequency_table.cellWidget(0, 1).setValue(11)
            if comparison_window.transaction_compare_report is not None or comparison_window.transaction_editor.toPlainText() != text:
                raise RuntimeError("Frequency invalidation/source preservation failed")
            comparison_log.write_text("OK: two repeated series, reversed order, stable variant numbers; "
                "two singles and a pair measured on copy in each; both indexes used in pairs; "
                "rollback verified; DML skipped; explicit frequencies, GUI rendering and invalidation checked.\n"
                + json.dumps(asdict(result), ensure_ascii=False, indent=2), encoding="utf-8")
            comparison_window.close()
        except Exception:
            comparison_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if transaction_trial_smoke_test:
        trial_log = ARTIFACT_ROOT / "transaction-trial-smoke-test.log"
        try:
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            from .transaction_index_trial import run_transaction_index_trial
            if os.getenv("PQO_TRIAL_COPY_CONFIRMED") != "1" or not os.getenv("PQO_TRIAL_COPY_DATABASE"):
                raise ValueError("Set PQO_TRIAL_COPY_CONFIRMED=1 and PQO_TRIAL_COPY_DATABASE for an isolated copy")
            trial_window = MainWindow()
            filename = os.getenv("PQO_SMOKE_SQL_FILE")
            path = Path(filename) if filename else PROJECT_ROOT / "examples/transactions/university-shared-index.sql"
            text = path.read_text(encoding="utf-8-sig")
            settings = trial_window._database_settings()
            target = os.environ["PQO_TRIAL_COPY_DATABASE"]
            plans = collect_transaction_plans(text, settings)
            indices = collect_transaction_index_candidates(text, settings, plans=plans)
            wanted = next((item for item in indices.candidates if item.status != "covered"
                and item.action.key_columns == ("student_id", "registered_at") and not item.action.include_columns), None)
            if wanted is None:
                raise ValueError("Smoke fixture has no expected test index candidate")
            trial_window.transaction_editor.setPlainText(text)
            trial_window._transaction_inspected((text, plans.inspection))
            trial_window._transaction_planned((text, settings, plans))
            trial_window._transaction_indexes_ready((text, settings, indices))
            trial_window.transaction_copy_edit.setText(target)
            result = run_transaction_index_trial(text, settings, target, wanted.action,
                test_copy_confirmed=True, minimum_gain_ms=1, repetitions=3)
            trial_window._transaction_index_trial_ready((text, settings, target, result))
            if result.status != "measured" or not result.rollback_verified or trial_window.transaction_trial_table.rowCount() != len(result.readings):
                raise RuntimeError(str(result))
            trial_window.transaction_views.setCurrentIndex(1)
            if tr("НЕ ПРОВЕРЕН УСКОРЕНИЕМ") in trial_window.transaction_details.toPlainText():
                raise RuntimeError("Measured trial was not attached to its index card")
            dml_only = next((i for i, item in enumerate(indices.candidates)
                if item.action.key_columns == ("offering_id",) and not item.action.include_columns), None)
            if dml_only is not None:
                trial_window.transaction_index_table.selectRow(dml_only)
                trial_window.transaction_copy_check.setChecked(True)
                if trial_window.transaction_trial_button.isEnabled() or trial_window.transaction_trial_report is not None:
                    raise RuntimeError("DML-only candidate inherited another index's SELECT trial")
            row = next(i for i, item in enumerate(indices.candidates) if item.action == wanted.action)
            trial_window.transaction_index_table.selectRow(row)
            trial_window.transaction_views.setCurrentIndex(2)
            if trial_window.transaction_trial_report != result:
                raise RuntimeError("Selecting an index lost its own trial evidence")
            trial_log.write_text("OK: SELECT-only A/B/A experiment on a separate copy; index rolled back and absence verified; "
                "DML skipped; no transaction-time claim; per-candidate evidence and DML-only UI guard checked.\n"
                + json.dumps(asdict(result), ensure_ascii=False, indent=2), encoding="utf-8")
            trial_window.close()
        except Exception:
            trial_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if APP_ICON.is_file():
        application.setWindowIcon(QIcon(str(APP_ICON)))
    if smoke_test:
        ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
        smoke_log = ARTIFACT_ROOT / "smoke-test.log"
        smoke_log.write_text("Starting resource check...", encoding="utf-8")
        required = (
            DEFAULT_XGB_MODEL,
            DEFAULT_DQN_MODEL,
            DEFAULT_DQN_MODEL.with_suffix(".npz"),
            DEFAULT_SEQUENTIAL_DQN_MODEL,
            DEFAULT_SEQUENTIAL_DQN_MODEL.with_suffix(".npz"),
            DEFAULT_STRATEGY_MODEL,
            DEFAULT_DATASET,
        )
        if not all(path.is_file() for path in required):
            missing = [str(path) for path in required if not path.is_file()]
            smoke_log.write_text(
                "Missing packaged resources:\n" + "\n".join(missing),
                encoding="utf-8",
            )
            return 2
        try:
            smoke_log.write_text("Loading Python dependencies...", encoding="utf-8")
            import joblib

            from .dqn import dqn_action_encoding_version
            from .sequential_dqn import sequential_inference_metadata
            from .sql_features import extract_sql_features

            smoke_log.write_text("Checking PostgreSQL SQL parser...", encoding="utf-8")
            sql_features = extract_sql_features(
                "SELECT f.flight_id FROM aviation.flights AS f "
                "WHERE f.departure_airport = 'MSQ'"
            )
            if sql_features.where_condition_count != 1:
                smoke_log.write_text(
                    "PostgreSQL SQLGlot smoke query produced invalid features.",
                    encoding="utf-8",
                )
                return 3
            smoke_log.write_text("Loading XGBoost artifact...", encoding="utf-8")
            xgboost_artifact = joblib.load(DEFAULT_XGB_MODEL)
            if "pipeline" not in xgboost_artifact:
                smoke_log.write_text(
                    "XGBoost artifact has no pipeline.", encoding="utf-8"
                )
                return 3
            smoke_log.write_text("Loading DQN artifact...", encoding="utf-8")
            dqn_action_encoding_version(DEFAULT_DQN_MODEL)
            strategy_artifact = joblib.load(DEFAULT_STRATEGY_MODEL)
            if "classifier" not in strategy_artifact:
                smoke_log.write_text(
                    "Strategy artifact has no classifier.", encoding="utf-8"
                )
                return 3
            sequential_artifact = sequential_inference_metadata(
                DEFAULT_SEQUENTIAL_DQN_MODEL
            )
            if sequential_artifact["training_kind"] != (
                "offline-sequential-bellman-dqn"
            ):
                smoke_log.write_text(
                    "Sequential DQN artifact has an invalid type.", encoding="utf-8"
                )
                return 3
            smoke_log.write_text("Constructing the main window...", encoding="utf-8")
            smoke_window = MainWindow(language=requested.language)
            if requested.language:
                expected = {"ru": "Анализ", "en": "Analysis"}[requested.language]
                if smoke_window.tabs.tabText(0) != expected:
                    raise RuntimeError(f"Incorrect interface language for {requested.language}")
            smoke_sql = (PROJECT_ROOT / "examples/transactions/university-inspection.sql").read_text(encoding="utf-8-sig")
            from .transaction_inspection import inspect_transaction
            smoke_window.transaction_editor.setPlainText(smoke_sql)
            smoke_window._transaction_inspected((smoke_sql, inspect_transaction(smoke_sql)))
            if smoke_window.transaction_table.rowCount() != 3:
                raise RuntimeError("Transaction inventory GUI smoke check failed")
            smoke_window.close()
        except Exception:
            smoke_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        smoke_log.write_text(
            "OK: GUI, SQL parser, XGBoost, DQN, sequential DQN and strategy selector loaded.",
            encoding="utf-8",
        )
        return 0
    if transaction_smoke_test:
        # Explicit opt-in integration check: only EXPLAIN, no user DML replay.
        transaction_log = ARTIFACT_ROOT / "transaction-smoke-test.log"
        try:
            from .transaction_inspection import inspect_transaction
            from .transaction_planning import collect_transaction_plans
            from .transaction_indexes import collect_transaction_index_candidates
            transaction_window = MainWindow()
            filename = os.getenv("PQO_SMOKE_SQL_FILE")
            sql_path = Path(filename) if filename else PROJECT_ROOT / "examples/transactions/university-inspection.sql"
            sql_text = sql_path.read_text(encoding="utf-8-sig")
            settings = transaction_window._database_settings()
            inspection = inspect_transaction(sql_text)
            transaction_window.transaction_editor.setPlainText(sql_text)
            transaction_window._transaction_inspected((sql_text, inspection))
            report = collect_transaction_plans(sql_text, settings)
            transaction_window._transaction_planned((sql_text, settings, report))
            if transaction_window.transaction_plan_report is None:
                raise RuntimeError("Estimated plans were not displayed")
            if any(item.status != "planned" for item in report.statements):
                raise RuntimeError(str([(item.number, item.status, item.explanation) for item in report.statements]))
            index_report = collect_transaction_index_candidates(sql_text, settings, plans=report)
            transaction_window._transaction_indexes_ready((sql_text, settings, index_report))
            if transaction_window.transaction_index_report is None or transaction_window.transaction_index_table.rowCount() != len(index_report.candidates):
                raise RuntimeError("Workload index hypotheses were not displayed")
            transaction_log.write_text(
                f"OK: database={report.database_name}; statements={len(report.statements)}; "
                f"index_candidates={len(index_report.candidates)}; inventory, estimated plans and index hypotheses displayed; no transaction commands executed; "
                "no ANALYZE, index creation or calibration.\n", encoding="utf-8")
            transaction_window.close()
        except Exception:
            transaction_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        return 0
    if deep_smoke_test:
        deep_smoke_log = ARTIFACT_ROOT / "deep-smoke-test.log"
        try:
            plan = recommend_sequential_indexes(
                "SELECT flight_id, scheduled_departure FROM aviation.flights "
                "WHERE departure_airport = 'MSQ' ORDER BY scheduled_departure",
                DEFAULT_SEQUENTIAL_DQN_MODEL,
                DatabaseSettings.from_env(),
                max_steps=2,
                repetitions=1,
                minimum_baseline_time_ms=0,
                minimum_absolute_improvement_ms=0,
                minimum_improvement_ratio=0,
                persist=False,
            )
        except Exception:
            deep_smoke_log.write_text(traceback.format_exc(), encoding="utf-8")
            return 3
        deep_smoke_log.write_text(
            "OK: isolated sequential inference and PostgreSQL index experiment; "
            f"baseline={plan.baseline_time_ms:.3f} ms; steps={len(plan.steps)}; "
            f"reason={plan.terminal_reason}",
            encoding="utf-8",
        )
        return 0
    window = MainWindow(language=requested.language)

    def reopen_workspace():
        nonlocal window
        previous = window
        window = MainWindow()
        window.restoreGeometry(previous.saveGeometry())
        window.reopen_requested.connect(reopen_workspace)
        window.show()
        previous.close()
        previous.deleteLater()

    window.reopen_requested.connect(reopen_workspace)
    window.show()
    warm_worker = Worker(
        _warm_inference_models,
        Path(window.xgb_model_edit.text()),
        Path(window.dqn_model_edit.text()),
        Path(window.strategy_model_edit.text()),
    )
    if startup_smoke_test:
        startup_state = {"warmed": False}
        warm_worker.signals.succeeded.connect(
            lambda _result: startup_state.__setitem__("warmed", True),
            Qt.ConnectionType.QueuedConnection,
        )

        def finish_startup_check():
            result = {
                "models_warmed": startup_state["warmed"],
                "active_workers": len(window._active_workers),
                "window_visible": window.isVisible(),
                "qt_platform": application.platformName(),
                "observation_seconds": 20,
            }
            (ARTIFACT_ROOT / "startup-smoke-test.log").write_text(
                json.dumps(result, indent=2), encoding="utf-8"
            )
            application.exit(0 if result["models_warmed"] and not result["active_workers"] and result["window_visible"] else 3)

        QTimer.singleShot(20000, finish_startup_check)
    window._start_worker(warm_worker)
    if rewrite_smoke_test:
        window._rewrite_journal_source = "smoke_test"
        window.rewrite_journal_check.blockSignals(True)
        window.rewrite_journal_check.setChecked(True)
        window.rewrite_journal_check.blockSignals(False)
        rewrite_log = ARTIFACT_ROOT / "rewrite-smoke-test.log"
        original = "SELECT x FROM (VALUES (1),(1),(2)) v(x)"
        variants = ["SELECT 1 AS x UNION ALL SELECT 1 UNION ALL SELECT 2",
                    "SELECT DISTINCT x FROM (VALUES (1),(1),(2)) v(x)"]
        rewrite_state = {"case": 0, "started": False}
        QMessageBox.question = lambda *args, **kwargs: QMessageBox.StandardButton.Yes

        def begin_rewrite_check():
            if window._active_workers or window._query_operation_active:
                QTimer.singleShot(100, begin_rewrite_check)
                return
            window.sql_editor.setPlainText(original)
            window.rewrite_editor.setPlainText(variants[rewrite_state["case"]])
            rewrite_state["started"] = True
            window._start_variant_comparison()

        def check_rewrite_result():
            if not rewrite_state["started"] or window._query_operation_active or window._active_workers:
                return
            expected = tr("Результаты совпали") if rewrite_state["case"] == 0 else tr("не прошёл проверку")
            status = window.variant_status.text()
            if expected not in status or window.sql_editor.toPlainText() != original:
                rewrite_log.write_text("FAILED: " + status, encoding="utf-8")
                application.exit(3)
                return
            # The frozen executable must show both colors and the old SQL on
            # a real Qt tooltip event, not merely import the annotation module.
            from PyQt6.QtGui import QHelpEvent, QTextCursor
            from PyQt6.QtCore import QEvent
            from PyQt6.QtWidgets import QToolTip
            window.sql_diff_view.refresh()
            if not window.rewrite_editor.extraSelections():
                rewrite_log.write_text("FAILED: rewrite line highlights missing", encoding="utf-8")
                application.exit(3)
                return
            position = window.rewrite_editor.cursorRect(QTextCursor(window.rewrite_editor.document().firstBlock())).center()
            QApplication.sendEvent(window.rewrite_editor.viewport(), QHelpEvent(
                QEvent.Type.ToolTip, position, window.rewrite_editor.viewport().mapToGlobal(position)))
            if original not in QToolTip.text():
                rewrite_log.write_text("FAILED: original SQL tooltip missing", encoding="utf-8")
                application.exit(3)
                return
            rewrite_state["case"] += 1
            if rewrite_state["case"] < len(variants):
                begin_rewrite_check()
                return
            rewrite_log.write_text("OK: side-by-side comparison; equivalence, duplicate mismatch, source unchanged, colored lines and old SQL tooltip", encoding="utf-8")
            application.exit(0)

        rewrite_timer = QTimer(window)
        rewrite_timer.timeout.connect(check_rewrite_result)
        rewrite_timer.start(200)
        QTimer.singleShot(20, begin_rewrite_check)
        QTimer.singleShot(60000, lambda: application.exit(4))
    if quick_smoke_test:
        # Exercise real queued GUI signals, not just imports/model loading.
        quick_log = ARTIFACT_ROOT / "quick-smoke-test.log"
        persist_smoke = os.environ.get("PQO_SMOKE_PERSIST") == "1"
        window.persist_check.setChecked(persist_smoke)
        sql_file = os.environ.get("PQO_SMOKE_SQL_FILE")
        if sql_file:
            window.sql_editor.setPlainText(Path(sql_file).read_text(encoding="utf-8"))
        quick_log.write_text("Starting asynchronous quick analysis...", encoding="utf-8")
        state = {"started": False, "runs": 0}

        def begin_quick_check():
            if window._active_workers or window._query_operation_active:
                QTimer.singleShot(100, begin_quick_check)
                return
            state["started"] = True
            window._start_analysis()

        def check_quick_result():
            if not state["started"] or window._query_operation_active or window._active_workers:
                return
            status = window.statusBar().currentMessage()
            if not status.startswith(tr("Быстрый ML-прогноз завершён")):
                quick_log.write_text(status, encoding="utf-8")
                application.exit(3)
                return
            state["runs"] += 1
            if persist_smoke:
                records = load_analysis_history(window._service_database_settings())
                matched = next((row for row in records if row.query_run_id == window.last_query_run_id), None)
                if matched is None or (matched.target_context or {}).get("database") != window._database_settings().dbname:
                    quick_log.write_text("FAILED: separate service history or target attribution", encoding="utf-8")
                    application.exit(3)
                    return
            if state["runs"] < int(os.environ.get("PQO_SMOKE_RUNS", "3")):
                begin_quick_check()
                return
            quick_log.write_text(
                f"OK: {state['runs']} asynchronous quick analyses; "
                + f"torch_imported={'torch' in sys.modules}; "
                + status + "\n" + window.recommendation_text.toPlainText(),
                encoding="utf-8",
            )
            application.exit(3 if "torch" in sys.modules else 0)

        quick_timer = QTimer(window)
        quick_timer.timeout.connect(check_quick_result)
        quick_timer.start(200)
        QTimer.singleShot(20, begin_quick_check)
        QTimer.singleShot(90000, lambda: application.exit(4))
    exit_code = application.exec()
    crash_stream.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
