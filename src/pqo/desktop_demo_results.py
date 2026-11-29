"""Read-only transaction results, independent of the live SQL editor."""

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QGroupBox, QHeaderView, QLabel,
    QPlainTextEdit, QSplitter, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from .sql_diff_view import SQLDiffView


TABLES = {
    "transaction_table": (("Команды", "transaction_table"),),
    "transaction_index_table": (("Кандидаты", "transaction_index_table"),),
    "transaction_replay_page": (
        ("Эффект", "transaction_replay_effect_table"),
        ("Замеры A1/B/A2", "transaction_replay_table"),
    ),
    "transaction_optimization_page": (("Четыре варианта", "transaction_optimization_table"),),
    "transaction_resource_page": (
        ("Сводка", "resource_summary"), ("По командам", "resource_commands"),
    ),
    "transaction_concurrency_page": (
        ("Блокировки", "concurrency_locks"), ("Команды", "concurrency_commands"),
    ),
    "transaction_load_page": (("Нагрузка по уровням изоляции", "load_table"),),
}


def _table_snapshot(title, table, row_protocol):
    columns = range(table.columnCount())
    rows = [
        [
            {"text": item.text(), "hint": item.toolTip()}
            if (item := table.item(row, column)) is not None else {"text": "", "hint": ""}
            for column in columns
        ]
        for row in range(table.rowCount())
    ]
    return {
        "title": title,
        "headers": [table.horizontalHeaderItem(column).text() for column in columns],
        "rows": rows,
        "row_protocol": row_protocol,
    }


def _row_protocol(window, table, render, details):
    selected = table.currentRow()
    scroll = table.verticalScrollBar()
    offset = scroll.value()
    protocols = []
    with QSignalBlocker(table):
        for row in range(table.rowCount()):
            table.selectRow(row)
            render()
            protocols.append(details.toPlainText())
        if selected >= 0:
            table.selectRow(selected)
        else:
            table.setCurrentCell(-1, -1)
        scroll.setValue(offset)
    return protocols


def capture_transaction_result(window, view):
    details = window.transaction_details
    protocol = details.toPlainText()
    row_views = {
        "transaction_table": window._show_transaction_statement,
        "transaction_index_table": window._show_transaction_index,
    }
    tables = []
    for title, attribute in TABLES.get(view, ()):
        table = getattr(window, attribute)
        row_text = _row_protocol(window, table, row_views[view], details) if view in row_views else []
        tables.append(_table_snapshot(title, table, row_text))
    details.setPlainText(protocol)

    sql = [("Исходная транзакция", window.transaction_editor.toPlainText())]
    if view in {"transaction_select_rewrite_page", "transaction_optimization_page"}:
        sql = [
            ("Исходный SQL", window.transaction_select_rewrite_original.toPlainText()),
            ("Вариант SQL", window.transaction_select_rewrite_variant.toPlainText()),
        ]
    elif view == "transaction_concurrency_page":
        sql = [("Сессия A", window.concurrency_a.toPlainText()),
               ("Сессия B", window.concurrency_b.toPlainText())]
        protocol = window.concurrency_schedule.toPlainText() + "\n\n" + protocol
    return {
        "tables": tables,
        "sql": sql,
        "compare_sql": view in {"transaction_select_rewrite_page", "transaction_optimization_page"},
        "protocol": protocol,
    }


def _plain_text(text):
    editor = QPlainTextEdit(text)
    editor.setReadOnly(True)
    editor.setFont(QFont("Consolas", 10))
    return editor


def _table_view(data):
    table = QTableWidget(len(data["rows"]), len(data["headers"]))
    table.setHorizontalHeaderLabels(data["headers"])
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setStretchLastSection(True)
    for row, values in enumerate(data["rows"]):
        for column, cell in enumerate(values):
            item = QTableWidgetItem(cell["text"])
            item.setToolTip(cell["hint"] or cell["text"])
            table.setItem(row, column, item)
    table.resizeColumnsToContents()
    for column in range(table.columnCount()):
        table.setColumnWidth(column, min(table.columnWidth(column), 340))
    table.resizeRowsToContents()
    protocols = data["row_protocol"]
    if not protocols:
        return table
    pane = QSplitter(Qt.Orientation.Horizontal)
    details = _plain_text(protocols[0])
    pane.addWidget(table)
    pane.addWidget(details)
    pane.setSizes([730, 450])

    def show_selection():
        selection = table.selectionModel().selectedRows()
        details.setPlainText(protocols[selection[0].row()] if selection else "")

    table.itemSelectionChanged.connect(show_selection)
    table.selectRow(0)
    return pane


class TransactionDemoResults(QWidget):
    def __init__(self):
        super().__init__()
        self._entries = {}
        self._layout = QVBoxLayout(self)
        self.selector = QComboBox()
        self.selector.setPlaceholderText("Результаты появятся после выполнения этапов")
        self.selector.currentIndexChanged.connect(self._display)
        self._layout.addWidget(self.selector)
        self._page = None

    def add_result(self, number, record):
        self._entries[number] = record
        self.selector.addItem(f"{number}. {record['title']}", number)

    def show_result(self, number):
        self.selector.setCurrentIndex(self.selector.findData(number))

    def _display(self, _index):
        if self._page is not None:
            self._layout.removeWidget(self._page)
            self._page.deleteLater()
            self._page = None
        record = self._entries.get(self.selector.currentData())
        if record is None:
            return
        data = record["transaction"]
        self._page = QWidget()
        layout = QVBoxLayout(self._page)
        summary = QLabel(record["result"])
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(summary)
        tabs = QTabWidget()
        for table in data["tables"]:
            tabs.addTab(_table_view(table), table["title"])
        sql = QSplitter(Qt.Orientation.Horizontal)
        editors = []
        for title, text in data["sql"]:
            panel = QGroupBox(title)
            editor = _plain_text(text)
            QVBoxLayout(panel).addWidget(editor)
            sql.addWidget(panel)
            editors.append(editor)
        if data["compare_sql"]:
            sql.sql_diff = SQLDiffView(*editors)
        tabs.addTab(sql, "SQL")
        if data["protocol"]:
            tabs.addTab(_plain_text(data["protocol"]), "Протокол")
        layout.addWidget(tabs, 1)
        self._layout.addWidget(self._page, 1)
