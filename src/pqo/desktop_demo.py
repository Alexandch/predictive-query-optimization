"""Run a guided desktop demonstration against owned local PostgreSQL databases."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import signal
import sys
from threading import Thread
import time
from typing import Callable
from uuid import uuid4

import psycopg
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QLabel, QMessageBox, QPushButton,
    QScrollArea, QToolBar, QVBoxLayout,
)

from .analysis_control import AnalysisControl
from .app_paths import resource_root
from .config import DatabaseSettings
from .connections import ConnectionProfile, prepare_service_schema
from .desktop_demo_console import WindowsConsoleInput
from .desktop_demo_results import TransactionDemoResults, capture_transaction_result
from .transaction_replay import ScratchDatabases


QUERY = """SELECT incoming_id, sku, warehouse_id, quantity
FROM retail.incoming
WHERE sku = 'item-40507'
ORDER BY incoming_id"""
REWRITE_QUERY = """SELECT q.warehouse_id, COUNT(*) AS row_count,
       SUM(q.quantity) AS total_quantity
FROM (
    SELECT warehouse_id, quantity
    FROM retail.incoming
    ORDER BY quantity DESC, incoming_id
) AS q
GROUP BY q.warehouse_id
ORDER BY q.warehouse_id"""


@dataclass(frozen=True)
class Stage:
    title: str
    start: Callable[[], None]
    summary: Callable[[], str]
    worker: bool = True
    transaction_view: str | None = None


class DesktopDemo:
    def __init__(self, app, window, worker_type, settings, output, args):
        self.app = app
        self.window = window
        self.worker_type = worker_type
        self.settings = settings
        self.output = output
        self.args = args
        self.scratch = ScratchDatabases(settings, output / "ownership", name_prefix="pqo_demo_")
        self.setup_control = AnalysisControl()
        self.source = None
        self.reference = None
        self.service = None
        self.prepared = None
        self.forecast_model = window.xgb_model_edit.text()
        self.records = []
        self.dialog_error = ""
        self.running = None
        self.next_at = 0.0
        self.started = 0.0
        self.error = None
        self.stopping = False
        self.cleaning = False
        self.finished = False
        self.cleanup = None
        self.report_error = None
        self.close_after_cleanup = False
        self.step_mode = args.step
        self.review_index = None
        self.review_dialog = None
        self.stages = tuple(self._stages())
        self.transaction_archive = TransactionDemoResults()
        window.transaction_views.addTab(self.transaction_archive, "Результаты демо")
        window.transaction_views.currentChanged.connect(self._sync_archive_view)
        self.transaction_archive.selector.currentIndexChanged.connect(self._archive_selection_changed)
        window.transaction_sections.addItem("Результаты демо")
        sections = window.transaction_sections
        sections.item(sections.count() - 1).setSizeHint(sections.item(0).sizeHint())

        self.toolbar = QToolBar("Демонстрация", window)
        self.toolbar.setMovable(False)
        window.addToolBar(Qt.ToolBarArea.BottomToolBarArea, self.toolbar)
        self.label = QLabel("Демонстрация")
        self.label.setFixedWidth(310)
        self.toolbar.addWidget(self.label)
        self.pause = QPushButton("Пауза")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(lambda paused: self.pause.setText("Продолжить" if paused else "Пауза"))
        self.toolbar.addWidget(self.pause)
        self.next_button = QPushButton("Следующий этап")
        self.next_button.clicked.connect(self._next_now)
        self.toolbar.addWidget(self.next_button)
        self.results = QComboBox()
        self.results.setMinimumContentsLength(20)
        self.results.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.toolbar.addWidget(self.results)
        self.review = QPushButton("Показать результат")
        self.review.setEnabled(False)
        self.review.clicked.connect(self._show_result)
        self.toolbar.addWidget(self.review)
        self.timer = QTimer(window)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.console_commands = SimpleQueue()
        self.windows_console = None
        self.console_timer = QTimer(window)
        self.console_timer.setInterval(100)
        self.console_timer.timeout.connect(self._poll_console)

    def _write_report(self):
        report = {
            "status": ("failed" if self.error else "completed") if self.finished else "running",
            "error": self.error,
            "stages": self.records,
            "cleanup": self.cleanup,
        }
        temporary = self.output / "report.tmp"
        try:
            temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            for attempt in range(6):
                try:
                    temporary.replace(self.output / "report.json")
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.05)
        except OSError as exc:
            # Windows readers can deny replacement while they have the file open.
            if self.report_error is None:
                print(f"Не удалось обновить report.json. Результаты доступны в окне. {exc}", flush=True)
            self.report_error = exc
        else:
            self.report_error = None

    def _next_now(self):
        self.review_index = None
        self._close_review_dialog()
        self.pause.setChecked(False)
        self.next_at = 0.0

    def listen_console(self, stream):
        if stream is None:
            return

        def read_commands():
            try:
                for line in stream:
                    self.console_commands.put(line)
            except (OSError, ValueError):
                pass  # Closing stdin leaves the graphical controls available.

        self._console_help()
        self.console_timer.start()
        if os.name == "nt":
            try:
                self.windows_console = WindowsConsoleInput(stream)
            except (AttributeError, OSError, ValueError):
                pass
            else:
                return
        Thread(target=read_commands, name="pqo-demo-console", daemon=True).start()

    def _poll_console(self):
        if self.windows_console is not None:
            try:
                for command in self.windows_console.poll():
                    self.console_commands.put(command)
            except OSError:
                self.console_timer.stop()
        for _ in range(20):
            try:
                command = self.console_commands.get_nowait()
            except Empty:
                return
            self._console_command(command)

    @staticmethod
    def _console_help():
        print(
            "Команды (подтверждайте Enter): Enter или next — дальше, prev — назад, "
            "list — список этапов, show N — открыть этап, pause — пауза, "
            "run — автопрогон, quit — выход, help — подсказка.",
            flush=True,
        )

    def _console_command(self, line):
        tokens = line.strip().lower().split(maxsplit=1)
        command = tokens[0] if tokens else "next"
        if command == "list":
            for index, stage in enumerate(self.stages):
                state = "готово" if index < len(self.records) else (
                    "выполняется" if stage is self.running and not self.finished else "ожидается"
                )
                print(f"{index + 1:2}. {stage.title} [{state}]", flush=True)
        elif command == "show":
            try:
                index = int(tokens[1]) - 1
            except (IndexError, ValueError):
                print("Введите show и номер этапа из list.", flush=True)
                return
            self._show_result_index(index)
        elif command == "prev":
            index = self.review_index if self.review_index is not None else len(self.records) - 1
            self._show_result_index(index - 1)
        elif command == "next":
            self._console_next()
        elif command == "pause":
            self.pause.setChecked(True)
            print("Пауза перед следующим этапом.", flush=True)
        elif command == "run":
            if not self.finished and not self.cleaning and not self.stopping:
                self.step_mode = False
                self._next_now()
        elif command == "quit":
            self.request_close()
        elif command == "help":
            self._console_help()
        else:
            print(f"Неизвестная команда «{command}». Введите help.", flush=True)

    def _console_next(self):
        if self._busy() or self.running is not None and not self.finished:
            print("Дождитесь завершения текущего этапа.", flush=True)
            return
        if self.review_index is not None and self.review_index + 1 < len(self.records):
            self._show_result_index(self.review_index + 1)
        elif self.finished:
            print("Демонстрация завершена. Выберите результат через show N или prev.", flush=True)
        elif not self.cleaning and not self.stopping:
            if self.pause.isChecked():
                self.step_mode = True
            self._next_now()

    def _archive_selection_changed(self, _index):
        archive = self.transaction_archive
        number = archive.selector.currentData()
        if number is not None and self.window.transaction_views.currentWidget() is archive:
            self.review_index = number - 1
            self.results.setCurrentIndex(self.review_index)
            if not self.finished:
                self.pause.setChecked(True)

    def _sync_archive_view(self, _index):
        w = self.window
        live = w.transaction_views.currentWidget() is not self.transaction_archive
        for widget in (w.transaction_status, w.transaction_protocol_check, w.transaction_protocol_button):
            widget.setVisible(live)

    def request_close(self):
        if self.finished:
            self.app.quit()
        else:
            self.close_after_cleanup = True
            if not self.cleaning:
                self.request_stop("Остановка из консоли.")

    def _set_label(self, message):
        self._set_toolbar_status(message)
        print(message, flush=True)

    def _set_toolbar_status(self, message):
        self.label.setText(self.label.fontMetrics().elidedText(
            message, Qt.TextElideMode.ElideRight, self.label.width(),
        ))
        self.label.setToolTip(message)

    def _busy(self):
        return self.window._active_workers or self.window._query_operation_active

    def _click(self, button, status=None):
        if not button.isEnabled():
            raise RuntimeError("Недоступна кнопка «" + button.text() + "».")
        self._check_connection()
        original = QMessageBox.question
        try:
            QMessageBox.question = lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes
            button.click()
        finally:
            QMessageBox.question = original
        if status is not None and not self._busy():
            raise RuntimeError(status.text())

    def _capture_dialog_error(self, parent, title, message, *args, **kwargs):
        self.dialog_error = f"{title}. {message}"
        return QMessageBox.StandardButton.Ok

    def _check_connection(self):
        active = self.window._database_settings()
        service = self.window._service_database_settings()
        if (
            active != self.source
            or service != self.service
        ):
            raise RuntimeError("Профиль демонстрации изменился. Автопрогон остановлен.")

    def _tick(self):
        if self.finished:
            return
        if self.stopping:
            if not self._busy():
                self._begin_cleanup()
            return
        try:
            if self.running is not None and time.monotonic() - self.started > 630:
                self.request_stop("Этап превысил лимит ожидания.")
                return
            if self._busy():
                return
            if self.dialog_error:
                raise RuntimeError(self.dialog_error)
            if self.running is not None:
                self._record(self.running, self.running.summary())
                self.running = None
                self.next_at = time.monotonic() + self.args.interval
                if len(self.records) == len(self.stages):
                    self._begin_cleanup()
                elif self.step_mode:
                    self.pause.setChecked(True)
                return
            if self.pause.isChecked() or time.monotonic() < self.next_at:
                return
            self.review_index = None
            self._close_review_dialog()
            self.running = self.stages[len(self.records)]
            self._set_label(f"{len(self.records) + 1}. {self.running.title}…")
            self.started = time.monotonic()
            if self.source is not None:
                self._check_connection()
            self.running.start()
            if self.running.worker and not self._busy():
                raise RuntimeError(self.dialog_error or self.window.statusBar().currentMessage()
                                   or "Фоновая операция не запустилась.")
        except Exception as exc:
            self.request_stop(str(exc))

    def _record(self, stage, summary):
        self.label.setText(f"{len(self.records) + 1}/{len(self.stages)}. {stage.title}")
        self.label.setToolTip(summary)
        print(summary, flush=True)
        name = f"{len(self.records) + 1:02d}.png"
        record = {"title": stage.title, "result": summary, "screen": name}
        if stage.transaction_view is not None:
            view = getattr(self.window, stage.transaction_view)
            self._transaction(view)
            self.window._show_transaction_view(self.window.transaction_views.indexOf(view))
            record["transaction"] = capture_transaction_result(self.window, stage.transaction_view)
        self.results.addItem(stage.title)
        self.results.setCurrentIndex(len(self.records))
        if not self.window.grab().save(str(self.output / name)):
            self.results.removeItem(len(self.records))
            raise OSError(f"Не удалось сохранить экран {name}.")
        self.records.append(record)
        if "transaction" in record:
            self.transaction_archive.add_result(len(self.records), record)
        self.review.setEnabled(True)
        self._write_report()

    def _show_result(self):
        self._show_result_index(self.results.currentIndex())

    def _show_result_index(self, index):
        if not 0 <= index < len(self.records):
            print("Выберите номер уже выполненного этапа из list.", flush=True)
            return
        if self._busy() or self.running is not None and not self.finished:
            print("Дождитесь завершения текущего этапа.", flush=True)
            return
        self._close_review_dialog()
        self.review_index = index
        self.results.setCurrentIndex(index)
        if not self.finished:
            self.pause.setChecked(True)
        item = self.records[index]
        print(f"{index + 1}. {item['title']}\n{item['result']}", flush=True)
        if "transaction" in item:
            self._transaction(self.transaction_archive)
            self.window.transaction_protocol_check.setChecked(False)
            self.transaction_archive.show_result(index + 1)
            self.window.raise_()
            return
        image = QPixmap(str(self.output / item["screen"]))
        dialog = QDialog(self.window)
        dialog.setWindowTitle(item["title"])
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(self._clear_review_dialog)
        self.review_dialog = dialog
        layout = QVBoxLayout(dialog)
        summary = QLabel(item["result"])
        summary.setWordWrap(True)
        layout.addWidget(summary)
        view = QScrollArea()
        picture = QLabel()
        screen = self.window.screen().availableGeometry()
        # Scale once for a normal projector or laptop. The saved PNG retains full resolution.
        picture.setPixmap(image.scaled(
            screen.width() - 100, screen.height() - 180,
            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
        ))
        picture.adjustSize()
        view.setWidget(picture)
        layout.addWidget(view)
        dialog.resize(min(screen.width() - 50, picture.width() + 30), min(screen.height() - 50, picture.height() + 100))
        dialog.show()

    def _clear_review_dialog(self, _result):
        self.review_dialog = None

    def _close_review_dialog(self):
        if self.review_dialog is not None:
            self.review_dialog.close()

    def request_stop(self, reason):
        if self.stopping or self.finished:
            return
        self.error = reason.replace(self.settings.password, "[скрыто]") if self.settings.password else reason
        self.stopping = True
        self._set_label("Демонстрация остановлена. " + self.error)
        for control in (
            self.setup_control,
            self.window._transaction_control,
            getattr(self.window, "_deep_control", None),
        ):
            if control is not None:
                control.cancel()

    def _begin_cleanup(self):
        self.timer.stop()
        self.cleaning = True
        self.pause.setEnabled(False)
        self.next_button.setEnabled(False)
        self.label.setText("Проверяю удаление баз демонстрации…")
        worker = self.worker_type(self.scratch.finish)
        worker.signals.succeeded.connect(self._finish)
        worker.signals.failed.connect(lambda message: self._finish((False, tuple(self.scratch.created))))
        self.window._start_worker(worker)

    def _finish(self, result):
        verified, remaining = result
        self.cleanup = {"verified": verified, "remaining": remaining}
        if not verified and self.error is None:
            self.error = "Удаление баз демонстрации не подтверждено."
        self.finished = True
        self._write_report()
        self._set_label(
            ("Завершено с ошибкой. " + self.error) if self.error
            else f"Готово. Результатов {len(self.records)}. Выберите этап для показа."
        )
        if self.args.exit_on_finish or self.close_after_cleanup:
            QTimer.singleShot(0, lambda: self.app.exit(1 if self.error else 0))
        else:
            QTimer.singleShot(0, self._open_transaction_result)

    def _open_transaction_result(self):
        if self._busy():
            QTimer.singleShot(50, self._open_transaction_result)
            return
        entries = [i for i, record in enumerate(self.records) if "transaction" in record]
        if entries:
            preferred = next(
                (i for i in entries if self.stages[i].transaction_view == "transaction_optimization_page"),
                entries[-1],
            )
            self._show_result_index(preferred)

    def _start_setup(self):
        worker = self.worker_type(self._prepare)
        worker.signals.progress.connect(self._set_toolbar_status)
        self.setup_control.progress = worker.signals.progress.emit
        worker.signals.succeeded.connect(self._setup_ready)
        worker.signals.failed.connect(self._capture_setup_error)
        self.window._start_worker(worker)

    def _setup_ready(self, prepared):
        self.prepared = prepared

    def _capture_setup_error(self, message):
        self.dialog_error = message

    def _prepare(self):
        control = self.setup_control
        deadline = time.monotonic() + 150
        source = replace(self.settings, dbname=self.scratch.create(
            "template0", enabled=True, deadline=deadline, control=control,
        ), allowed_schemas=frozenset({"retail"}))
        control.report("Загружаю синтетические таблицы retail…")
        with psycopg.connect(**source.connection_kwargs()) as conn, control.monitor(conn):
            conn.execute("SET LOCAL statement_timeout = '60s'")
            conn.execute((resource_root() / "database/unseen/insert_select.sql").read_text(
                encoding="utf-8-sig"), prepare=False)
        reference = self.scratch.create(source.dbname, enabled=True, deadline=deadline, control=control)
        service = replace(self.settings, dbname=self.scratch.create(
            "template0", enabled=True, deadline=deadline, control=control,
        ), allowed_schemas=frozenset({"pqo"}))
        prepare_service_schema(service, confirmed=True)
        return source, reference, service

    def _configure(self):
        self.source, self.reference, self.service = self._require(self.prepared, "Стенд не подготовлен.")
        w = self.window
        profile = ConnectionProfile.from_settings("Демонстрационная retail", self.source)
        w._connection_profiles = [profile]
        w._active_profile_id = profile.id
        w._load_profile_fields(profile)
        w._fill_profile_combos()
        w.password_edit.setText(self.source.password)
        w.service_host_edit.setText(self.service.host)
        w.service_port_spin.setValue(self.service.port)
        w.service_database_edit.setText(self.service.dbname)
        w.service_user_edit.setText(self.service.user)
        w.service_password_edit.setText(self.service.password)
        w.service_ssl_combo.setCurrentIndex(w.service_ssl_combo.findData(self.service.sslmode))
        w.service_cert_edit.setText(self.service.sslrootcert or "")
        w.threshold_spin.setValue(1)
        w.minimum_gain_spin.setValue(0.5)
        w.minimum_gain_percent_spin.setValue(5)
        w.persist_check.setChecked(True)
        w.rewrite_journal_check.setChecked(True)
        w._workflow_open_settings()
        return "Созданы синтетический источник retail, отдельный эталон и служебная БД."

    def _show(self, page):
        self.window._workflow_open_tab(self.window.tabs.indexOf(page))

    def _analysis(self, query, button):
        w = self.window
        self._show(w.analysis_scroll)
        if w.sql_editor.toPlainText() != query:
            w.sql_editor.setPlainText(query)
        self._click(button)

    def _transaction(self, view):
        w = self.window
        w._workflow_open_tab(1)
        w.transaction_workspace_mode.setCurrentIndex(w.transaction_workspace_mode.findData("analysis"))
        w.transaction_views.setCurrentWidget(view)

    def _transaction_text(self, filename):
        w = self.window
        w.transaction_editor.setPlainText(
            (resource_root() / "examples/transactions" / filename).read_text(encoding="utf-8-sig")
        )

    def _start_plans(self):
        w = self.window
        self._transaction(w.transaction_table)
        self._click(w.transaction_plan_button)

    def _index_candidate(self):
        w = self.window
        report = self._require(w.transaction_index_report, w.transaction_index_summary.text())
        row = next((
            i for i, entry in enumerate(report.candidates)
            if entry.status != "covered" and entry.action.table_name == "incoming"
            and entry.action.key_columns == ("warehouse_id",)
            and "quantity" in entry.action.include_columns
        ), None)
        if row is None:
            raise RuntimeError("Для примера транзакции не найден индекс по warehouse_id с INCLUDE quantity.")
        w.transaction_index_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        w.transaction_index_table.selectRow(row)
        self._transaction(w.transaction_index_table)
        return f"Кандидатов {len(report.candidates)}. Выбран индекс для retail.incoming по warehouse_id."

    def _start_replay(self):
        w = self.window
        self._transaction(w.transaction_replay_page)
        w.transaction_replay_reference.setText(self.reference)
        w.transaction_replay_confirm.setChecked(True)
        self._click(w.transaction_replay_button, w.transaction_replay_status)

    def _choose_transaction_rewrite(self):
        w = self.window
        row = next((i for i, option in enumerate(w._transaction_select_rewrite_options)
                    if option.number is None), None)
        if row is None:
            raise RuntimeError(w.transaction_select_rewrite_status.text())
        w.transaction_select_rewrite_choice.setCurrentIndex(row)
        return "Вариант всей транзакции подготовлен. В редакторах видны различия SQL."

    def _start_rewrite_replay(self):
        w = self.window
        self._transaction(w.transaction_select_rewrite_page)
        w.transaction_select_rewrite_reference.setText(self.reference)
        w.transaction_select_rewrite_confirm.setChecked(True)
        self._click(w.transaction_select_rewrite_button, w.transaction_select_rewrite_status)

    def _start_optimization(self):
        w = self.window
        self._transaction(w.transaction_optimization_page)
        w.transaction_optimization_reference.setText(self.reference)
        w.transaction_optimization_confirm.setChecked(True)
        self._click(w.transaction_optimization_button, w.transaction_optimization_status)

    def _start_resources(self):
        w = self.window
        self._transaction(w.transaction_resource_page)
        self._transaction_text("retail-resource-profile.sql")
        w.resource_mode.setCurrentIndex(w.resource_mode.findData("original"))
        w.resource_work_mem.setValue(64)
        w.resource_reference.setText(self.reference)
        w.resource_confirm.setChecked(True)
        self._click(w.resource_run_button, w.resource_status)

    def _start_concurrency(self):
        w = self.window
        self._transaction(w.transaction_concurrency_page)
        w.concurrency_view.setCurrentIndex(w.concurrency_view.findData("split"))
        w.concurrency_example.setCurrentIndex(w.concurrency_example.findData("lock"))
        self._click(w.concurrency_example_button)
        for editor in (w.concurrency_a, w.concurrency_b):
            editor.setPlainText(editor.toPlainText().replace(
                "university.students", "retail.incoming"
            ).replace("student_id", "incoming_id").replace("campus_id", "quantity"))
        w.concurrency_reference.setText(self.reference)
        w.concurrency_confirm.setChecked(True)
        self._click(w.concurrency_run_button, w.concurrency_status)

    def _start_load(self):
        w = self.window
        self._transaction(w.transaction_load_page)
        self._transaction_text("retail-concurrent-load.sql")
        w.load_reference.setText(self.reference)
        w.load_isolation.setCurrentIndex(w.load_isolation.findData("SERIALIZABLE"))
        w.load_confirm.setChecked(True)
        self._click(w.load_run_button, w.load_status)

    @staticmethod
    def _require(value, message):
        if value is None:
            raise RuntimeError(message)
        return value

    def _completed(self, report, status):
        report = self._require(report, status.text())
        if report.status != "completed" or not report.cleanup_verified:
            raise RuntimeError(status.text())
        return status.text()

    def _prediction(self):
        w = self.window
        self._require(w.last_query_run_id, w.statusBar().currentMessage())
        ms = self._require(w.last_prediction_ms, w.statusBar().currentMessage())
        w.analysis_scroll.ensureWidgetVisible(w.predicted_value)
        return f"ML-прогноз {ms:.2f} мс. Запись анализа №{w.last_query_run_id} появилась в истории."

    def _indexes(self):
        w = self.window
        result = self._require(w.last_sequential_plan, w.recommendation_text.toPlainText())
        area = w.analysis_scroll.verticalScrollBar()
        area.setValue(area.maximum())
        return (f"Исходное время {result.baseline_time_ms:.2f} мс. "
                f"Проверок {len(result.candidate_checks)}, принятых шагов {len(result.steps)}.")

    def _rewrite(self):
        w = self.window
        result = self._require(w._rewrite_choice_plan, w.recommendation_text.toPlainText())
        equivalent = sum(item.equivalent is True for item in result.evaluations)
        if not equivalent:
            raise RuntimeError(w.recommendation_text.toPlainText())
        w.analysis_scroll.ensureWidgetVisible(w.variant_status)
        return f"Вариантов с совпадающими результатами {equivalent}. " + w.variant_status.text()

    def _plans(self):
        w = self.window
        report = self._require(w.transaction_plan_report, w.transaction_status.text())
        commands = [item for item in report.statements if item.status != "control"]
        if not commands or any(item.status != "planned" for item in commands):
            raise RuntimeError(w.transaction_status.text())
        return w.transaction_status.text()

    def _rewrite_replay(self):
        w = self.window
        report = self._require(w.transaction_select_rewrite_report, w.transaction_select_rewrite_status.text())
        if not report.measurement.correctness_verified:
            raise RuntimeError(w.transaction_select_rewrite_status.text())
        return self._completed(report.measurement, w.transaction_select_rewrite_status)

    def _optimization(self):
        w = self.window
        report = self._require(w.transaction_optimization_report, w.transaction_optimization_status.text())
        if not report.comparable or len(report.variants) != 3:
            raise RuntimeError(w.transaction_optimization_status.text())
        return self._completed(report, w.transaction_optimization_status)

    def _concurrency(self):
        w = self.window
        text = self._completed(w.transaction_concurrency_report, w.concurrency_status)
        if not w.transaction_concurrency_report.locks:
            raise RuntimeError("Блокировка между сессиями не наблюдалась.")
        w.concurrency_view.setCurrentIndex(w.concurrency_view.findData("result"))
        w.concurrency_results.setCurrentWidget(w.concurrency_locks)
        return text

    def _history(self):
        w = self.window
        if not w.history_records:
            raise RuntimeError(w.statusBar().currentMessage())
        return f"В отдельной служебной БД сохранено записей: {len(w.history_records)}."

    def _start_training(self):
        w = self.window
        self._show_training()
        w.xgb_tune_check.setChecked(False)
        self._click(w.xgb_train_button)

    def _show_training(self):
        w = self.window
        w.xgb_model_edit.setText(self.forecast_model)
        self._show(w.training_page)
        w.training_page.verticalScrollBar().setValue(0)

    def _training(self):
        w = self.window
        directory = Path(w.xgb_output_edit.text())
        if w.xgb_progress.value() != 100 or not (directory / "metrics.json").is_file():
            raise RuntimeError(w.training_log.toPlainText())
        w.training_page.ensureWidgetVisible(w.training_log)
        return "Кандидат XGBoost обучен. Метрики сохранены отдельно от основной модели."

    def _stages(self):
        w = self.window
        yield Stage("Подключения и стенд", self._start_setup, self._configure)
        yield Stage("Быстрый ML-прогноз", lambda: self._analysis(QUERY, w.analyze_button), self._prediction)
        yield Stage("Глубокий анализ индексов", lambda: self._analysis(QUERY, w.deep_analyze_button), self._indexes)
        yield Stage("Переписывание SELECT", lambda: self._analysis(REWRITE_QUERY, w.rewrite_analyze_button), self._rewrite)

        def inspect():
            self._transaction(w.transaction_table)
            self._transaction_text("retail-cte-savepoints.sql")
            self._click(w.transaction_inspect_button)

        def inspection():
            self._require(w.transaction_inspection, w.transaction_status.text())
            return w.transaction_status.text()

        def prepare_transaction_rewrite():
            self._transaction(w.transaction_select_rewrite_page)
            self._click(w.transaction_select_rewrite_generate)

        def history():
            w._workflow_open_tab(2)
            self._click(w.history_refresh_button)

        yield Stage("Разбор транзакции", inspect, inspection, transaction_view="transaction_table")
        yield Stage("Оценочные планы", self._start_plans, self._plans, transaction_view="transaction_table")
        yield Stage("Общие индексные кандидаты", lambda: self._click(w.transaction_index_button), self._index_candidate,
                    transaction_view="transaction_index_table")
        yield Stage("Выполнение A1/B/A2 на копиях", self._start_replay,
                    lambda: self._completed(w.transaction_replay_report, w.transaction_replay_status),
                    transaction_view="transaction_replay_page")
        yield Stage("Подготовка варианта транзакции", prepare_transaction_rewrite, self._choose_transaction_rewrite,
                    transaction_view="transaction_select_rewrite_page")
        yield Stage("Сверка переписанной транзакции", self._start_rewrite_replay, self._rewrite_replay,
                    transaction_view="transaction_select_rewrite_page")
        yield Stage("Индексы и SQL вместе", self._start_optimization, self._optimization,
                    transaction_view="transaction_optimization_page")
        yield Stage("Профиль ресурсов", self._start_resources,
                    lambda: self._completed(w.transaction_resource_report, w.resource_status),
                    transaction_view="transaction_resource_page")
        yield Stage("Две сессии и блокировки", self._start_concurrency, self._concurrency,
                    transaction_view="transaction_concurrency_page")
        yield Stage("Нагрузка и уровни изоляции", self._start_load,
                    lambda: self._completed(w.transaction_load_report, w.load_status),
                    transaction_view="transaction_load_page")
        yield Stage("История", history, self._history)

        def experiments():
            w.advanced_mode_check.setChecked(True)
            # The bundled CSV has the features of the base model. The trial
            # model used for live plans also expects per-node plan features.
            w.xgb_model_edit.setText(str(resource_root() / "models/xgboost/xgboost_query_time.joblib"))
            self._show(w.experiments_page)
            self._click(w.load_experiments_button)

        def experiment_summary():
            report = self._require(w.experiment_report, w.statusBar().currentMessage())
            return f"Базовая XGBoost на комплектном датасете, точек факт/прогноз: {len(report.prediction_points)}."

        yield Stage("Эксперименты с базовой XGBoost", experiments, experiment_summary)
        if self.args.train:
            yield Stage("Обучение кандидата XGBoost", self._start_training, self._training)
        else:
            yield Stage("Обучение моделей", self._show_training,
                        lambda: "Показаны параметры обучения XGBoost и DQN.", worker=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Сквозная демонстрация приложения на локальном PostgreSQL.")
    parser.add_argument("--interval", type=float, default=2.5, help="Пауза между экранами в секундах.")
    parser.add_argument("--step", action="store_true", help="Останавливаться после каждого этапа.")
    parser.add_argument("--train", action="store_true", help="Обучить отдельного кандидата XGBoost в конце.")
    parser.add_argument("--output", type=Path, help="Новый каталог для экранов и отчёта.")
    parser.add_argument("--exit-on-finish", action="store_true", help="Закрыть окно после отчёта.")
    args = parser.parse_args(argv)
    settings = DatabaseSettings.from_env()
    if settings.host.lower() not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("Для демонстрации нужен локальный тестовый PostgreSQL.")
    if not 0 <= args.interval <= 60:
        parser.error("Интервал должен быть от 0 до 60 секунд.")
    if args.step and args.exit_on_finish:
        parser.error("--step и --exit-on-finish нельзя совмещать.")
    if not args.exit_on_finish and os.environ.get("QT_QPA_PLATFORM", "").lower() in {"offscreen", "minimal"}:
        os.environ.pop("QT_QPA_PLATFORM")
    defaults = DatabaseSettings()
    settings = replace(settings, connect_timeout=defaults.connect_timeout, statement_timeout_ms=defaults.statement_timeout_ms)
    name = datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_" + uuid4().hex[:6]
    output = (args.output or resource_root() / "artifacts" / "demo" / name).resolve()
    try:
        output.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        parser.error(str(exc))
    os.environ["PQO_SETTINGS_FILE"] = str(output / "profile.ini")
    os.environ["PQO_APP_DATA_ROOT"] = str(output)
    # The desktop resolves writable paths at import time.
    from .desktop import MainWindow, Worker

    app = QApplication([])
    app.setApplicationName("Predictive Query Optimization")
    app.setOrganizationName("PQO")
    window = MainWindow()
    window.setWindowTitle("Predictive Query Optimization — демонстрация")
    demo = DesktopDemo(app, window, Worker, settings, output, args)
    original_warning, original_critical = QMessageBox.warning, QMessageBox.critical
    original_sigint = signal.signal(signal.SIGINT, lambda *_: demo.request_close())
    try:
        def handle_dialog(parent, title, message, *dialog_args, **dialog_kwargs):
            if demo.running is not None and not demo.finished:
                return demo._capture_dialog_error(parent, title, message)
            return original_warning(parent, title, message, *dialog_args, **dialog_kwargs)

        QMessageBox.warning = QMessageBox.critical = handle_dialog
        if app.platformName() == "offscreen":
            window.resize(1480, 940)
            window.show()
        else:
            window.showMaximized()
        print(output, flush=True)
        if not args.exit_on_finish:
            demo.listen_console(sys.stdin)
        app.exec()
    finally:
        QMessageBox.warning, QMessageBox.critical = original_warning, original_critical
        signal.signal(signal.SIGINT, original_sigint)
        if not demo.finished:
            verified, remaining = demo.scratch.finish()
            demo.cleanup = {"verified": verified, "remaining": remaining}
            demo.error = "Окно закрыто до завершения демонстрации."
            demo.finished = True
            demo._write_report()
    return 1 if demo.error else 0


if __name__ == "__main__":
    raise SystemExit(main())
