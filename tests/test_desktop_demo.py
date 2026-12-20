import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QTableWidget

from pqo.app_paths import resource_root
from pqo.config import DatabaseSettings
from pqo.desktop import MainWindow, Worker
from pqo.desktop_demo import STOCK_TRANSACTION, DesktopDemo, Stage
from pqo.transaction_inspection import inspect_transaction
from pqo.transaction_select_rewrite import generate_transaction_select_rewrites, prepare_select_replacement


def test_stock_demo_rewrite_preserves_update_and_commit():
    sql = (resource_root() / "examples/transactions" / STOCK_TRANSACTION).read_text(encoding="utf-8")
    settings = DatabaseSettings(allowed_schemas=frozenset({"retail"}))
    options = generate_transaction_select_rewrites(sql, settings, include_transaction=True)
    whole_transaction = next(option for option in options if option.rule_id == "whole-transaction")
    replacement = prepare_select_replacement(sql, settings, None, whole_transaction.variant_sql)

    assert replacement.changed_numbers == (7,)
    assert [command.kind for command in replacement.original.commands] == [
        "update", "savepoint", "update", "rollback_to", "release", "insert", "select"
    ]
    assert replacement.original.commands[:-1] == replacement.variant.commands[:-1]
    assert replacement.original.ending == replacement.variant.ending == "commit"
    assert "NOT MATERIALIZED" in replacement.variant.commands[-1].sql


def test_console_browses_transaction_results_after_live_sql_is_cleared(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PQO_SETTINGS_FILE", str(tmp_path / "preferences.ini"))
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    demo = DesktopDemo(
        app, window, Worker, DatabaseSettings(), tmp_path,
        SimpleNamespace(step=True, interval=0, train=False, exit_on_finish=False),
    )
    demo.timer.stop()
    window.show()
    app.processEvents()
    try:
        replace = Path.replace
        refused = False

        def replace_after_reader_closed(source, target):
            nonlocal refused
            if source.name == "report.tmp" and not refused:
                refused = True
                raise PermissionError("report.json is being read")
            return replace(source, target)

        monkeypatch.setattr(Path, "replace", replace_after_reader_closed)
        stage_a = Stage("Первый", lambda: None, lambda: "", transaction_view="transaction_table")
        stage_b = Stage("Второй", lambda: None, lambda: "", transaction_view="transaction_table")
        demo.stages = (stage_a, stage_b)
        for stage, value in ((stage_a, 1), (stage_b, 2)):
            text = f"BEGIN; SELECT {value}; SELECT {value + 10}; ROLLBACK;"
            window.transaction_editor.setPlainText(text)
            window.transaction_inspection = inspect_transaction(text)
            window._render_transaction_inventory()
            demo._record(stage, f"Замеры {value}")

        window.transaction_editor.setPlainText("BEGIN; SELECT 99; ROLLBACK;")
        assert refused and demo.report_error is None
        assert window.transaction_table.rowCount() == 0
        stored = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
        assert stored["stages"][0]["transaction"]["tables"][0]["rows"][1][1]["text"] == "SELECT"
        protocol = stored["stages"][0]["transaction"]["tables"][0]["row_protocol"][1]
        assert "SELECT 11" in " ".join(protocol.split())

        demo.finished = True
        with patch.object(window, "_start_worker") as start_worker:
            demo.listen_console(io.StringIO("show 2\nprev\n"))
            demo.console_timer.stop()
            for expected in ("show 2\n", "prev\n"):
                command = demo.console_commands.get(timeout=2)
                assert command == expected
                demo._console_command(command)
            assert demo.review_index == 0
            assert window.transaction_views.currentWidget() is demo.transaction_archive
            assert demo.transaction_archive.selector.currentData() == 1
            assert window.transaction_status.isHidden()
            page = demo.transaction_archive._page
            table = page.findChild(QTableWidget)
            assert table.rowCount() == 2
            table.selectRow(1)
            details = table.parentWidget().findChild(QPlainTextEdit)
            assert "SELECT 11" in " ".join(details.toPlainText().split())
            demo._console_command("next")
            assert demo.transaction_archive.selector.currentData() == 2
            assert window.transaction_editor.toPlainText() == "BEGIN; SELECT 99; ROLLBACK;"
            window.transaction_views.setCurrentWidget(window.transaction_table)
            assert not window.transaction_status.isHidden()
            start_worker.assert_not_called()
    finally:
        window.close()


def test_a_tall_training_tab_does_not_push_demo_buttons_off_screen(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PQO_SETTINGS_FILE", str(tmp_path / "preferences.ini"))
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    demo = DesktopDemo(
        app, window, Worker, DatabaseSettings(), tmp_path,
        SimpleNamespace(step=True, interval=0, train=False, exit_on_finish=False),
    )
    demo.timer.stop()
    try:
        window.xgb_train_button.parentWidget().setMinimumHeight(950)
        window.resize(1200, 690)
        window.show()
        for view in (window.transaction_replay_page, window.transaction_select_rewrite_page):
            demo._transaction(view)
            app.processEvents()
            assert window.height() <= 690
            for button in (demo.pause, demo.next_button, demo.results, demo.review):
                assert button.isVisible()
                assert window.rect().contains(button.mapTo(window, button.rect().bottomRight()))

        window.advanced_mode_check.setChecked(True)
        demo._show_training()
        app.processEvents()
        assert window.height() <= 690
        assert window.training_page.verticalScrollBar().maximum() > 0
        window.training_page.ensureWidgetVisible(window.training_log)
        assert window.training_page.verticalScrollBar().value() > 0
    finally:
        window.close()
