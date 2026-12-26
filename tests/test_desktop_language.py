"""The interface language must not change user input or the SQL we test."""

import ast
from collections import Counter
import os
from pathlib import Path
import re
from string import Formatter
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

from pqo._english import ENGLISH
from pqo.desktop import MainWindow
from pqo.desktop_demo import DesktopDemo, STOCK_TRANSACTION
from pqo.i18n import set_language, tr
from pqo.transaction_inspection import inspect_transaction


@pytest.fixture
def settings(tmp_path, monkeypatch):
    path = tmp_path / "profile.ini"
    monkeypatch.setenv("PQO_SETTINGS_FILE", str(path))
    app = QApplication.instance() or QApplication([])
    try:
        yield QSettings(str(path), QSettings.Format.IniFormat)
    finally:
        set_language("ru")
        app.processEvents()


def test_catalog_preserves_fields_and_covers_literal_messages():
    def fields(text):
        return Counter(
            (key, spec, conversion)
            for _, key, spec, conversion in Formatter().parse(text)
            if key is not None
        )

    for source, target in ENGLISH.items():
        assert target.strip() and not re.search("[А-Яа-яЁё]", target), source
        assert fields(target) == fields(source), source
    for module in Path(__file__).parents[1].joinpath("src/pqo").glob("*.py"):
        text = module.read_text(encoding="utf-8-sig")
        if "import tr" not in text and "import LANGUAGES" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "tr" and isinstance(node.args[0], ast.Constant)):
                assert node.args[0].value in ENGLISH, (module.name, node.lineno)


def test_catalog_covers_transaction_labels_selected_at_runtime():
    from pqo.desktop_demo_results import TABLES
    from pqo.transaction_desktop import _INDEX_STATUSES, _STATUSES, _WARNINGS
    from pqo.transaction_resources_desktop import TITLES
    from pqo.transaction_write_desktop import _BUDGET_STATES, _HOT_STATES

    labels = {title for group in TABLES.values() for title, _ in group}
    for messages in (_STATUSES, _INDEX_STATUSES, _WARNINGS, TITLES, _BUDGET_STATES, _HOT_STATES):
        labels.update(messages.values())
    assert not labels.difference(ENGLISH)


def test_select_language_persists_only_after_confirmation(settings):
    settings.setValue("ui_language", "unknown")
    settings.setValue("db_name", "пример")
    settings.sync()
    first = MainWindow()
    try:
        assert first.ui_language == "ru"
        assert len(first.language_selectors) == 2
        selector = first.language_selectors[-1]
        requested = []
        first.reopen_requested.connect(lambda: requested.append(True))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            selector.setCurrentIndex(selector.findData("en"))
            selector.activated.emit(selector.currentIndex())
        assert not requested and selector.currentData() == "ru"
        assert settings.value("ui_language") == "unknown"
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            first._choose_language("en")
        assert requested == [True]
        assert settings.value("ui_language") == "en"
    finally:
        first.close()
    second = MainWindow()
    try:
        assert second.ui_language == "en"
        assert second.database_edit.text() == "пример"
        assert all(box.currentData() == "en" for box in second.language_selectors)
        assert second.tabs.tabText(0) == "Analysis"
        assert second.tabs.tabText(1) == "Transactions"
        second.advanced_mode_check.setChecked(True)
        captions = [b.text() for b in second.findChildren(QPushButton)]
        assert "Train XGBoost" in captions
        assert not any(re.search("[а-яА-Я]", title) for title in captions)
        second._query_operation_active = True
        with patch.object(QMessageBox, "question") as confirm:
            second._choose_language("ru")
            confirm.assert_not_called()
        second._query_operation_active = False
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            second._choose_language("ru")
        assert settings.value("ui_language") == "ru"
    finally:
        second.close()


def test_english_messages_keep_literals_and_parameters_intact(settings):
    window = MainWindow(language="en")
    try:
        assert not settings.contains("ui_language")
        sql = "BEGIN;\nSELECT 'Анализ {0}' AS message;\nROLLBACK;"
        window.transaction_editor.setPlainText(sql)
        window._transaction_inspected((sql, inspect_transaction(sql)))
        assert window.transaction_editor.toPlainText() == sql
        assert "Parsed 1" in window.transaction_status.text()
        assert "Анализ {0}" in window.transaction_details.toPlainText()
        assert tr("Схема {0} не входит в разрешённые схемы подключения.", "Анализ") == (
            "Schema Анализ is outside the allowed schemas for this connection."
        )
    finally:
        window.close()


def test_demo_translates_only_the_bundled_comments(settings):
    from types import SimpleNamespace
    from pqo.app_paths import resource_root

    window = MainWindow(language="en", demo=True)
    try:
        assert not window.language_selectors
        DesktopDemo._transaction_text(SimpleNamespace(window=window), STOCK_TRANSACTION)
        sql = window.transaction_editor.toPlainText()
        original = (resource_root() / "examples/transactions" / STOCK_TRANSACTION).read_text(
            encoding="utf-8-sig"
        )
        assert not re.search("[а-яА-Я]", sql)
        assert re.sub(r"(?m)^-- .*", "", original) == re.sub(r"(?m)^-- .*", "", sql)
    finally:
        window.close()
