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
from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QFont, QFontDatabase, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QLabel, QMessageBox, QPushButton,
    QScrollArea, QToolBar, QVBoxLayout,
)

from .i18n import LANGUAGES, set_language, tr
from .analysis_control import AnalysisControl
from .app_paths import resource_root
from .config import DatabaseSettings
from .connections import ConnectionProfile, prepare_service_schema
from .desktop_demo_console import WindowsConsoleInput
from .desktop_demo_results import TransactionDemoResults, capture_transaction_result, optimization_details
from .transaction_replay import ScratchDatabases


QUERY = """SELECT incoming_id, sku, warehouse_id, quantity
FROM retail.incoming
WHERE sku IN ('item-40507', 'item-40517', 'item-40527', 'item-40537', 'item-40547')
ORDER BY sku, warehouse_id, incoming_id"""
REWRITE_QUERY = """WITH regional_stock AS MATERIALIZED (
    SELECT sku, warehouse_id, COUNT(*) AS deliveries, SUM(quantity) AS units
    FROM retail.incoming
    WHERE warehouse_id IN (8, 9)
    GROUP BY sku, warehouse_id
)
SELECT primary_stock.sku,
       primary_stock.deliveries + partner_stock.deliveries AS deliveries,
       primary_stock.units AS primary_quantity,
       partner_stock.units AS partner_quantity,
       reserve.quantity AS reserve_quantity,
       primary_stock.units + partner_stock.units + reserve.quantity AS total_quantity
FROM regional_stock AS primary_stock
JOIN regional_stock AS partner_stock ON partner_stock.sku = primary_stock.sku
JOIN retail.incoming AS reserve ON reserve.sku = primary_stock.sku
WHERE primary_stock.sku = 'item-40507'
  AND primary_stock.warehouse_id = 8
  AND partner_stock.warehouse_id = 9
  AND reserve.warehouse_id = 10"""
WAREHOUSE_REPORT = """SELECT receipts.warehouse_id, receipts.group_id,
       COUNT(*) AS deliveries, SUM(receipts.quantity) AS units,
       MIN(receipts.quantity) AS smallest, MAX(receipts.quantity) AS largest
FROM (
    SELECT i.incoming_id, i.warehouse_id, i.group_id, i.sku, i.quantity
    FROM retail.incoming AS i
    JOIN retail.categories AS c ON c.group_id = i.group_id
    WHERE c.status = 'active'
    ORDER BY i.quantity DESC, i.sku, i.incoming_id
) AS receipts
GROUP BY receipts.warehouse_id, receipts.group_id
ORDER BY units DESC, receipts.warehouse_id, receipts.group_id"""
STOCK_TRANSACTION = "retail-demo-stock-adjustment.sql"
EXTEND_STOCK_DATA = """
INSERT INTO retail.incoming (incoming_id, sku, warehouse_id, quantity, group_id)
SELECT i, 'item-' || ((i - 1) % 50000 + 1),
       (i + (i - 1) / 50000 % 4) % 10 + 1, (i + (i - 1) / 50000 * 7) % 100, i % 5 + 1
FROM generate_series(50001, 300000) AS i;
CREATE TABLE retail.recounts (
    line_id integer PRIMARY KEY, sku text NOT NULL, warehouse_id integer NOT NULL,
    quantity integer NOT NULL, group_id integer NOT NULL
);
INSERT INTO retail.recounts
SELECT i.incoming_id, i.sku, i.warehouse_id, SUM(r.quantity), i.group_id
FROM retail.incoming i
JOIN retail.incoming r ON r.sku = i.sku AND r.warehouse_id = i.warehouse_id
WHERE i.incoming_id BETWEEN 40501 AND 40600
GROUP BY i.incoming_id;
INSERT INTO retail.inventory (sku, warehouse_id, quantity)
SELECT sku, warehouse_id, quantity FROM retail.recounts WHERE line_id <= 40550;
ANALYZE retail.incoming;
ANALYZE retail.recounts;
ANALYZE retail.inventory;
"""


@dataclass(frozen=True)
class Stage:
    title: str
    start: Callable[[], None]
    summary: Callable[[], str]
    worker: bool = True
    transaction_view: str | None = None
    query_comparison: bool = False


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
        self.query_outcomes = []
        self.overview = None
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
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
        window.transaction_views.addTab(self.transaction_archive, tr("Результаты демо"))
        window.transaction_views.currentChanged.connect(self._sync_archive_view)
        self.transaction_archive.selector.currentIndexChanged.connect(self._archive_selection_changed)
        window.transaction_sections.addItem(tr("Результаты демо"))
        sections = window.transaction_sections
        sections.item(sections.count() - 1).setSizeHint(sections.item(0).sizeHint())

        self.toolbar = QToolBar(tr("Демонстрация"), window)
        self.toolbar.setMovable(False)
        window.addToolBar(Qt.ToolBarArea.BottomToolBarArea, self.toolbar)
        self.label = QLabel(tr("Демонстрация"))
        self.label.setFixedWidth(310)
        self.toolbar.addWidget(self.label)
        self.pause = QPushButton(tr("Пауза"))
        self.pause.setCheckable(True)
        self.pause.toggled.connect(lambda paused: self.pause.setText(tr("Продолжить") if paused else tr("Пауза")))
        self.toolbar.addWidget(self.pause)
        self.next_button = QPushButton(tr("Следующий этап"))
        self.next_button.clicked.connect(self._next_now)
        self.toolbar.addWidget(self.next_button)
        self.results = QComboBox()
        self.results.setMinimumContentsLength(20)
        self.results.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.toolbar.addWidget(self.results)
        self.review = QPushButton(tr("Показать результат"))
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
            "started_at": self.started_at,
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
                print(tr('Не удалось обновить report.json. Результаты доступны в окне. {0}', exc), flush=True)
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
            tr("Команды (подтверждайте Enter): Enter или next — дальше, prev — назад, "
            "list — список этапов, show N — открыть этап, pause — пауза, "
            "run — автопрогон, quit — выход, help — подсказка."),
            flush=True,
        )

    def _console_command(self, line):
        tokens = line.strip().lower().split(maxsplit=1)
        command = tokens[0] if tokens else "next"
        if command == "list":
            for index, stage in enumerate(self.stages):
                state = tr("готово") if index < len(self.records) else (
                    tr("выполняется") if stage is self.running and not self.finished else tr("ожидается")
                )
                print(f"{index + 1:2}. {stage.title} [{state}]", flush=True)
        elif command == "show":
            try:
                index = int(tokens[1]) - 1
            except (IndexError, ValueError):
                print(tr("Введите show и номер этапа из list."), flush=True)
                return
            self._show_result_index(index)
        elif command == "prev":
            index = self.review_index if self.review_index is not None else len(self.records) - 1
            self._show_result_index(index - 1)
        elif command == "next":
            self._console_next()
        elif command == "pause":
            self.pause.setChecked(True)
            print(tr("Пауза перед следующим этапом."), flush=True)
        elif command == "run":
            if not self.finished and not self.cleaning and not self.stopping:
                self.step_mode = False
                self._next_now()
        elif command == "quit":
            self.request_close()
        elif command == "help":
            self._console_help()
        else:
            print(tr('Неизвестная команда «{0}». Введите help.', command), flush=True)

    def _console_next(self):
        if self._busy() or self.running is not None and not self.finished:
            print(tr("Дождитесь завершения текущего этапа."), flush=True)
            return
        if self.review_index is not None and self.review_index + 1 < len(self.records):
            self._show_result_index(self.review_index + 1)
        elif self.finished:
            print(tr("Демонстрация завершена. Выберите результат через show N или prev."), flush=True)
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
                self.request_stop(tr("Остановка из консоли."))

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
            raise RuntimeError(tr("Недоступна кнопка «") + button.text() + "».")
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
            raise RuntimeError(tr("Профиль демонстрации изменился. Автопрогон остановлен."))

    def _tick(self):
        if self.finished:
            return
        if self.stopping:
            if not self._busy():
                self._begin_cleanup()
            return
        try:
            if self.running is not None and time.monotonic() - self.started > 630:
                self.request_stop(tr("Этап превысил лимит ожидания."))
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
                                   or tr("Фоновая операция не запустилась."))
        except Exception as exc:
            self.request_stop(str(exc))

    def _record(self, stage, summary):
        self.label.setText(f"{len(self.records) + 1}/{len(self.stages)}. {stage.title}")
        self.label.setToolTip(summary)
        print(summary, flush=True)
        name = f"{len(self.records) + 1:02d}.png"
        record = {"title": stage.title, "result": summary, "screen": name}
        if stage.transaction_view == "transaction_archive":
            record["transaction"] = {"overview": self.overview}
            self._transaction(self.transaction_archive)
            self.transaction_archive.add_result(len(self.records) + 1, record)
            self.transaction_archive.show_result(len(self.records) + 1)
        elif stage.transaction_view is not None:
            view = getattr(self.window, stage.transaction_view)
            self._transaction(view)
            self.window._show_transaction_view(self.window.transaction_views.indexOf(view))
            record["transaction"] = capture_transaction_result(self.window, stage.transaction_view)
            if stage.transaction_view == "transaction_optimization_page":
                overview, series = optimization_details(self.window.transaction_optimization_report)
                self.overview = overview
                record["transaction"]["overview"] = overview
                record["transaction"]["tables"].append(series)
        elif stage.query_comparison:
            w = self.window
            comparison = w._rewrite_choice_plan
            record["transaction"] = {
                "tables": [],
                "sql": [
                    (tr("Исходный SELECT"), w.verified_rewrite_original_sql or comparison.original_sql),
                    (tr("Переписанный SELECT"), w.verified_rewrite_sql or w.rewrite_editor.toPlainText()),
                ],
                "compare_sql": True,
                "protocol": w.recommendation_text.toPlainText(),
            }
        self.results.addItem(stage.title)
        self.results.setCurrentIndex(len(self.records))
        # A newly inserted archive page needs its layout before the first capture.
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        if not self.window.grab().save(str(self.output / name)):
            self.results.removeItem(len(self.records))
            raise OSError(tr('Не удалось сохранить экран {0}.', name))
        self.records.append(record)
        if "transaction" in record and stage.transaction_view != "transaction_archive":
            self.transaction_archive.add_result(len(self.records), record)
        self.review.setEnabled(True)
        self._write_report()

    def _show_result(self):
        self._show_result_index(self.results.currentIndex())

    def _show_result_index(self, index):
        if not 0 <= index < len(self.records):
            print(tr("Выберите номер уже выполненного этапа из list."), flush=True)
            return
        if self._busy() or self.running is not None and not self.finished:
            print(tr("Дождитесь завершения текущего этапа."), flush=True)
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
        self.error = reason.replace(self.settings.password, tr("[скрыто]")) if self.settings.password else reason
        self.stopping = True
        self._set_label(tr("Демонстрация остановлена. ") + self.error)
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
        self.label.setText(tr("Проверяю удаление баз демонстрации…"))
        worker = self.worker_type(self.scratch.finish)
        worker.signals.succeeded.connect(self._finish)
        worker.signals.failed.connect(lambda message: self._finish((False, tuple(self.scratch.created))))
        self.window._start_worker(worker)

    def _finish(self, result):
        verified, remaining = result
        self.cleanup = {"verified": verified, "remaining": remaining}
        if not verified and self.error is None:
            self.error = tr("Удаление баз демонстрации не подтверждено.")
        self.finished = True
        if verified:
            self.window._history_connection_settings = None
            self.window._sync_history_decision_controls()
            self.window.history_index_decision_status.setText(
                tr("Служебная база демо удалена. Решение можно посмотреть среди результатов этапов.")
            )
        self._write_report()
        self._set_label(
            (tr("Завершено с ошибкой. ") + self.error) if self.error
            else tr('Готово. Результатов {0}. Выберите этап для показа.', len(self.records))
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
            preferred = next((i for i in reversed(entries)
                              if "overview" in self.records[i]["transaction"]), entries[-1])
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
        control.report(tr("Загружаю синтетические таблицы retail…"))
        with psycopg.connect(**source.connection_kwargs()) as conn, control.monitor(conn):
            conn.execute("SET LOCAL statement_timeout = '60s'")
            conn.execute((resource_root() / "database/unseen/insert_select.sql").read_text(
                encoding="utf-8-sig"), prepare=False)
            conn.execute(EXTEND_STOCK_DATA, prepare=False)
        reference = self.scratch.create(source.dbname, enabled=True, deadline=deadline, control=control)
        service = replace(self.settings, dbname=self.scratch.create(
            "template0", enabled=True, deadline=deadline, control=control,
        ), allowed_schemas=frozenset({"pqo"}))
        prepare_service_schema(service, confirmed=True)
        return source, reference, service

    def _configure(self):
        self.source, self.reference, self.service = self._require(self.prepared, tr("Стенд не подготовлен."))
        w = self.window
        profile = ConnectionProfile.from_settings(tr("Демонстрационная retail"), self.source)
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
        return (tr("Инвентаризация сети из 10 складов. 300 000 поступлений, 50 000 артикулов. "
                "Созданы источник retail, эталон и отдельная база истории."))

    def _show(self, page):
        self.window._workflow_open_tab(self.window.tabs.indexOf(page))

    def _analysis(self, query, button):
        w = self.window
        self._show(w.analysis_scroll)
        if w.sql_editor.toPlainText() != query:
            w.sql_editor.setPlainText(query)
            for value in (w.predicted_value, w.cost_value, w.rows_value, w.node_value):
                value.setText("—")
                value.setToolTip("")
        self._click(button)

    def _transaction(self, view):
        w = self.window
        w._workflow_open_tab(1)
        w.transaction_workspace_mode.setCurrentIndex(w.transaction_workspace_mode.findData("analysis"))
        w.transaction_views.setCurrentWidget(view)

    def _transaction_text(self, filename):
        w = self.window
        sql = (resource_root() / "examples/transactions" / filename).read_text(encoding="utf-8-sig")
        if filename == STOCK_TRANSACTION:
            # Only translate standalone comments in this bundled example.
            sql = "\n".join(tr(line) if line.startswith("-- ") else line for line in sql.split("\n"))
        w.transaction_editor.setPlainText(sql)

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
            and entry.action.key_columns == ("sku",) and not entry.action.include_columns
        ), None)
        if row is None:
            raise RuntimeError(tr("Для примера транзакции не найден индекс по артикулу sku."))
        w.transaction_index_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        w.transaction_index_table.selectRow(row)
        self._transaction(w.transaction_index_table)
        return tr('Кандидатов {0}. Выбран индекс retail.incoming(sku) для поиска остатков по артикулу.', len(report.candidates))

    def _start_replay(self):
        w = self.window
        self._transaction(w.transaction_replay_page)
        w.transaction_replay_reference.setText(self.reference)
        w.transaction_replay_confirm.setChecked(True)
        self._click(w.transaction_replay_button, w.transaction_replay_status)

    def _choose_transaction_rewrite(self):
        w = self.window
        row = next((i for i, option in enumerate(w._transaction_select_rewrite_options)
                    if option.rule_id == "whole-transaction"), None)
        if row is None:
            raise RuntimeError(w.transaction_select_rewrite_status.text())
        w.transaction_select_rewrite_choice.setCurrentIndex(row)
        return tr("Вариант всей транзакции подготовлен. В редакторах видны различия SQL.")

    def _start_rewrite_replay(self):
        w = self.window
        self._transaction(w.transaction_select_rewrite_page)
        w.transaction_select_rewrite_reference.setText(self.reference)
        w.transaction_select_rewrite_confirm.setChecked(True)
        self._click(w.transaction_select_rewrite_button, w.transaction_select_rewrite_status)

    def _start_optimization(self):
        w = self.window
        self._transaction(w.transaction_optimization_page)
        w.transaction_optimization_repeat.setChecked(True)
        w.transaction_optimization_reference.setText(self.reference)
        w.transaction_optimization_confirm.setChecked(True)
        self._click(w.transaction_optimization_button, w.transaction_optimization_status)

    def _start_resources(self):
        w = self.window
        self._transaction(w.transaction_resource_page)
        w.resource_mode.setCurrentIndex(w.resource_mode.findData("combined"))
        w.resource_work_mem.setValue(0)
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
        w.load_clients.setValue(8)
        w.load_repetitions.setValue(10)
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
            raise RuntimeError(" ".join(report.reasons) or status.text())
        return status.text()

    def _prediction(self):
        w = self.window
        self._require(w.last_query_run_id, w.statusBar().currentMessage())
        ms = self._require(w.last_prediction_ms, w.statusBar().currentMessage())
        w.analysis_scroll.ensureWidgetVisible(w.predicted_value)
        return tr('ML-прогноз {0:.2f} мс. Запись анализа №{1} появилась в истории.', ms, w.last_query_run_id)

    def _indexes(self):
        w = self.window
        result = self._require(w.last_sequential_plan, w.recommendation_text.toPlainText())
        area = w.analysis_scroll.verticalScrollBar()
        area.setValue(area.maximum())
        return (tr('Исходное время {0:.2f} мс. Проверок {1}, принятых шагов {2}.', result.baseline_time_ms, len(result.candidate_checks), len(result.steps)))

    def _rewrite(self):
        w = self.window
        plan = self._require(w._rewrite_choice_plan, w.recommendation_text.toPlainText())
        equivalent = sum(item.equivalent is True for item in plan.evaluations)
        if not equivalent:
            raise RuntimeError(w.recommendation_text.toPlainText())
        name = (tr("Сводка по складам без сортировки внутри подзапроса")
                if "regional_stock" not in plan.original_sql else tr("Сверка складов с NOT MATERIALIZED и индексом"))
        if plan.recommended:
            item = plan.recommended
            self.query_outcomes.append(
                tr('{0}   ·   {1:.2f} → {2:.2f} мс. Строки совпали.', name, item.baseline_time_ms, item.rewritten_time_ms))
        else:
            self.query_outcomes.append(tr('{0}   ·   Ускорение не подтверждено.', name))
        w.analysis_scroll.ensureWidgetVisible(w.variant_status)
        return tr('Вариантов с совпадающими результатами {0}. ', equivalent) + w.variant_status.text()

    def _select_verified_index_history(self):
        w = self.window
        plan = self._require(w.last_sequential_plan, w.recommendation_text.toPlainText())
        for row, record in enumerate(w.history_records):
            if record.sequential_analysis_id == plan.sequential_analysis_id and record.verified_index_step:
                w.history_table.selectRow(row)
                return record
        raise RuntimeError(tr("В истории демо не найден проверенный индекс."))

    def _accept_demo_index(self):
        record = self._select_verified_index_history()
        if record.index_recommendation_status != "accepted":
            self._click(self.window.history_accept_index_button)

    def _accepted_demo_index(self):
        record = self._select_verified_index_history()
        if record.index_recommendation_status != "accepted":
            raise RuntimeError(self.window.history_index_decision_status.text())
        return tr("Проверенный кандидат принят в истории. Следующий этап создаст индекс в демонстрационной БД.")

    def _apply_demo_index(self):
        w = self.window
        self._show(w.analysis_scroll)
        self._click(w.apply_indexes_button, w.index_management_status)

    def _applied_demo_index(self):
        w = self.window
        deployment = self._require(w.managed_index_deployment, w.index_management_status.text())
        self.query_outcomes.append(
            tr('Поиск пяти артикулов с индексом   ·   {0:.2f} → {1:.2f} мс. Контроль после создания индекса.', deployment.baseline_time_ms, deployment.indexed_time_ms))
        w.analysis_scroll.ensureWidgetVisible(w.index_management_status)
        return w.index_management_status.text()

    def _applied_demo_rewrite(self):
        w = self.window
        if w.sql_editor.toPlainText().strip() != w.applied_rewrite_sql or not w.managed_index_deployment:
            raise RuntimeError(w.rewrite_management_status.text())
        if not w.rollback_rewrite_button.isEnabled() or w.rewrite_measurement_operation is not None:
            raise RuntimeError(w.rewrite_management_status.text())
        w.analysis_scroll.ensureWidgetVisible(w.rewrite_management_status)
        return (tr('С активным индексом переписывание изменило медиану с {0:.2f} до {1:.2f} мс. {2}', w.verified_rewrite_baseline_ms, w.verified_rewrite_candidate_ms, w.rewrite_management_status.text()))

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
        summary = self._completed(report, w.transaction_optimization_status)
        if not report.comparable or len(report.variants) != 3:
            raise RuntimeError(w.transaction_optimization_status.text())
        sample = report.observations[0].sample
        counts = {c.number: c.row_count for c in sample.commands}
        before = {s.table: s.rows for s in sample.initial_state}
        after = {s.table: s.rows for s in sample.final_state}
        added = after["retail.inventory"] - before["retail.inventory"]
        self.stock_result = (
            tr('Из 100 позиций скорректировано {0}. Повторная правка {1} строк отменена через SAVEPOINT. В остатках добавлено {2} строк, обновлено {3}.', counts[1], counts[3], added, counts[6] - added))
        self.decision = summary
        if report.best_variant is None:
            return summary
        winner = next(variant for variant in report.variants if variant.kind == report.best_variant)
        metric = winner.measurement.recommendation.summary[0]
        self.decision = (tr('{0} По парным замерам {1:.2f} → {2:.2f} мс ({3:.1%} экономии времени).', summary, metric.baseline_ms, metric.indexed_ms, metric.gain_ratio))
        return self.decision

    def _resources(self):
        w = self.window
        report = w.transaction_resource_report
        summary = self._completed(report, w.resource_status)
        before, after = report.variants
        def traffic(sample):
            blocks = sample.profile.counters["temp_written_blocks"]
            return "—" if blocks is None else f"{blocks * sample.profile.block_size / 1024**2:.2f}"
        self.resource_result = (
            tr('Запись во временные файлы по планам   ·   {0} → {1} МиБ. Одинаковый work_mem {2} КиБ.', traffic(before), traffic(after), report.work_mem_kb))
        a, b = before.control.backend_resources, after.control.backend_resources
        if a and b:
            self.resource_result += tr(' CPU процесса PostgreSQL {0:.1f} → {1:.1f} мс.', a.cpu_ms, b.cpu_ms)
        return f"{summary} {self.resource_result}"

    def _load(self):
        w = self.window
        report = w.transaction_load_report
        summary = self._completed(report, w.load_status)
        self.load_result = (tr('{0} клиентов по {1} транзакций   ·   ', report.options.clients, report.options.repetitions)
                            + "   ·   ".join(f"{p.isolation}  {p.committed}/{len(p.attempts)} COMMIT"
                                             for p in report.phases))
        return f"{summary} {self.load_result}"

    def _summary(self):
        self.overview = dict(self.overview, sections=[
            (tr("Инвентаризация   ·   300 000 поступлений на 10 складах"), [self.stock_result]),
            (tr("Отдельные запросы"), self.query_outcomes),
            (tr("Ресурсы исходной транзакции и варианта с обоими изменениями"), [self.resource_result]),
            (tr("Конкурентное обновление одной позиции"), [self.lock_result, self.load_result]),
        ])
        return self.decision

    def _concurrency(self):
        w = self.window
        text = self._completed(w.transaction_concurrency_report, w.concurrency_status)
        if not w.transaction_concurrency_report.locks:
            raise RuntimeError(tr("Блокировка между сессиями не наблюдалась."))
        w.concurrency_view.setCurrentIndex(w.concurrency_view.findData("result"))
        w.concurrency_results.setCurrentWidget(w.concurrency_locks)
        lock = w.transaction_concurrency_report.locks[0]
        self.lock_result = (tr('Сессия {0} ожидала освобождения блокировки {1}. Блокирующая сессия — {2}.', lock.session, lock.event, ', '.join(lock.blockers)))
        return f"{text} {self.lock_result}"

    def _history(self):
        w = self.window
        if not w.history_records:
            raise RuntimeError(w.statusBar().currentMessage())
        return tr('В отдельной служебной БД сохранено записей: {0}.', len(w.history_records))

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
        return tr("Кандидат XGBoost обучен. Метрики сохранены отдельно от основной модели.")

    def _stages(self):
        w = self.window

        def history():
            w._workflow_open_tab(2)
            self._click(w.history_refresh_button)

        def verified_history():
            self._select_verified_index_history()
            return tr("Проверенный индекс открыт в истории. Здесь можно принять или отклонить кандидат.")

        def rolled_back_index():
            if w.managed_index_deployment is not None:
                raise RuntimeError(w.index_management_status.text())
            return w.index_management_status.text()

        yield Stage(tr("Подключения и стенд"), self._start_setup, self._configure)
        yield Stage(tr("Быстрый ML-прогноз"), lambda: self._analysis(QUERY, w.analyze_button), self._prediction)
        yield Stage(tr("Глубокий анализ индексов"), lambda: self._analysis(QUERY, w.deep_analyze_button), self._indexes)
        yield Stage(tr("Проверенный индекс в истории"), history, verified_history)
        yield Stage(tr("Принять индексный кандидат"), self._accept_demo_index, self._accepted_demo_index, worker=False)
        yield Stage(tr("Создать индекс в демо-БД"), self._apply_demo_index, self._applied_demo_index)
        yield Stage(tr("Проверить переписывание SELECT с индексом"), lambda: self._analysis(REWRITE_QUERY, w.rewrite_analyze_button), self._rewrite)
        yield Stage(tr("Применить новый SQL и измерить"), lambda: self._click(w.apply_rewrite_button),
                    self._applied_demo_rewrite, query_comparison=True)
        yield Stage(tr("Откатить демонстрационный индекс"), lambda: self._click(w.rollback_indexes_button), rolled_back_index)

        def inspect():
            self._transaction(w.transaction_table)
            self._transaction_text(STOCK_TRANSACTION)
            self._click(w.transaction_inspect_button)

        def inspection():
            self._require(w.transaction_inspection, w.transaction_status.text())
            return w.transaction_status.text()

        def prepare_transaction_rewrite():
            self._transaction(w.transaction_select_rewrite_page)
            self._click(w.transaction_select_rewrite_generate)

        yield Stage(tr("Инвентаризация партии из 100 позиций"), inspect, inspection, transaction_view="transaction_table")
        yield Stage(tr("Оценочные планы"), self._start_plans, self._plans, transaction_view="transaction_table")
        yield Stage(tr("Общие индексные кандидаты"), lambda: self._click(w.transaction_index_button), self._index_candidate,
                    transaction_view="transaction_index_table")
        yield Stage(tr("Проба индекса без изменения SQL"), self._start_replay,
                    lambda: self._completed(w.transaction_replay_report, w.transaction_replay_status),
                    transaction_view="transaction_replay_page")
        yield Stage(tr("Подготовка варианта транзакции"), prepare_transaction_rewrite, self._choose_transaction_rewrite,
                    transaction_view="transaction_select_rewrite_page")
        yield Stage(tr("Проба нового SQL без индекса"), self._start_rewrite_replay, self._rewrite_replay,
                    transaction_view="transaction_select_rewrite_page")
        yield Stage(tr("Индекс и SQL вместе · 2 серии по 5 повторов"), self._start_optimization, self._optimization,
                    transaction_view="transaction_optimization_page")
        yield Stage(tr("Ресурсы до и после двух изменений"), self._start_resources,
                    self._resources,
                    transaction_view="transaction_resource_page")
        yield Stage(tr("Две сессии и блокировки"), self._start_concurrency, self._concurrency,
                    transaction_view="transaction_concurrency_page")
        yield Stage(tr("Нагрузка и уровни изоляции"), self._start_load,
                    self._load,
                    transaction_view="transaction_load_page")
        yield Stage(tr("Сводка по складам без лишней сортировки"),
                    lambda: self._analysis(WAREHOUSE_REPORT, w.rewrite_analyze_button), self._rewrite,
                    query_comparison=True)
        yield Stage(tr("История"), history, self._history)

        def experiments():
            w.advanced_mode_check.setChecked(True)
            # The bundled CSV has the features of the base model. The trial
            # model used for live plans also expects per-node plan features.
            w.xgb_model_edit.setText(str(resource_root() / "models/xgboost/xgboost_query_time.joblib"))
            self._show(w.experiments_page)
            self._click(w.load_experiments_button)

        def experiment_summary():
            report = self._require(w.experiment_report, w.statusBar().currentMessage())
            return tr('Базовая XGBoost на комплектном датасете, точек факт/прогноз: {0}.', len(report.prediction_points))

        yield Stage(tr("Эксперименты с базовой XGBoost"), experiments, experiment_summary)
        if self.args.train:
            yield Stage(tr("Обучение кандидата XGBoost"), self._start_training, self._training)
        else:
            yield Stage(tr("Обучение моделей"), self._show_training,
                        lambda: tr("Показаны параметры обучения XGBoost и DQN."), worker=False)
        yield Stage(tr("Итоги демонстрации"), lambda: None, self._summary, worker=False,
                    transaction_view="transaction_archive")


def main(argv=None):
    language_parser = argparse.ArgumentParser(add_help=False)
    language_parser.add_argument("--language", choices=tuple(LANGUAGES), default="ru",
                                help="Interface language / Язык интерфейса")
    set_language(language_parser.parse_known_args(argv)[0].language)
    parser = argparse.ArgumentParser(
        parents=[language_parser],
        description=tr("Сквозная демонстрация приложения на локальном PostgreSQL."),
    )
    parser.add_argument("--interval", type=float, help=tr("Пауза в секундах. Прогон — 2,5, просмотр — 7."))
    parser.add_argument("--step", action="store_true", help=tr("Останавливаться после каждого этапа."))
    parser.add_argument("--train", action="store_true", help=tr("Обучить отдельного кандидата XGBoost в конце."))
    parser.add_argument("--output", type=Path, help=tr("Новый каталог для экранов и отчёта."))
    parser.add_argument("--exit-on-finish", action="store_true", help=tr("Закрыть окно после отчёта."))
    server = parser.add_mutually_exclusive_group()
    server.add_argument("--isolated", action="store_true", help=tr("Временный PostgreSQL (по умолчанию)."))
    server.add_argument("--existing-server", action="store_true",
                        help=tr("Использовать настроенный локальный тестовый сервер с правом CREATEDB."))
    parser.add_argument("--review", nargs="?", const="", metavar=tr("КАТАЛОГ"),
                        help=tr("Открыть указанный или последний завершённый прогон без подключения к БД."))
    parser.add_argument("--play", action="store_true", help=tr("Автоматически листать сохранённый прогон."))
    args = parser.parse_args(argv)
    if args.play and args.review is None:
        parser.error(tr("--play работает только с --review."))
    if args.interval is None:
        args.interval = 7 if args.review is not None else 2.5
    if not 0 <= args.interval <= 60:
        parser.error(tr("Интервал должен быть от 0 до 60 секунд."))
    if args.step and args.exit_on_finish:
        parser.error(tr("--step и --exit-on-finish нельзя совмещать."))
    if not args.exit_on_finish and os.environ.get("QT_QPA_PLATFORM", "").lower() in {"offscreen", "minimal"}:
        os.environ.pop("QT_QPA_PLATFORM")
    if args.review is not None:
        if args.step or args.train or args.output or args.exit_on_finish or args.existing_server or args.isolated:
            parser.error(tr("В режиме просмотра доступны только сохранённые результаты."))
        from .desktop_demo_results import open_report, review_window

        try:
            folder, report = open_report(resource_root() / "artifacts" / "demo", args.review)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        app = QApplication([])
        window = review_window(folder, report, play=args.play, interval=max(0.5, args.interval))
        window.showMaximized()
        return app.exec()
    if not args.existing_server:
        from .demo_postgres import local_postgres

        with local_postgres() as settings:
            return _run(args, parser, settings)
    settings = DatabaseSettings.from_env()
    if settings.host.lower() not in {"localhost", "127.0.0.1", "::1"}:
        parser.error(tr("Для демонстрации нужен локальный тестовый PostgreSQL."))
    return _run(args, parser, settings)


def _run(args, parser, settings):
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
    if os.name == "nt" and app.platformName() == "offscreen" and not QFontDatabase.families():
        # Qt's offscreen Windows plugin does not enumerate installed system fonts.
        fonts = Path(os.environ["SystemRoot"]) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf", "cascadiamono.ttf"):
            QFontDatabase.addApplicationFont(str(fonts / name))
        app.setFont(QFont("Segoe UI", 10))
    app.setApplicationName("Predictive Query Optimization")
    app.setOrganizationName("PQO")
    window = MainWindow(language=args.language, demo=True)
    window.setWindowTitle(tr("Predictive Query Optimization — демонстрация"))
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
            demo.error = tr("Окно закрыто до завершения демонстрации.")
            demo.finished = True
            demo._write_report()
    return 1 if demo.error else 0


if __name__ == "__main__":
    raise SystemExit(main())
