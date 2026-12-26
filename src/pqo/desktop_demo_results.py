"""Read-only demonstration results, independent of the live SQL editor."""

import json
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QGridLayout, QGroupBox, QHeaderView, QLabel,
    QHBoxLayout, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from .i18n import tr
from .sql_diff_view import SQLDiffView
from .transaction_mixed_recommendation import phase_medians
from .transaction_optimization import TITLES


def optimization_details(report):
    """Keep the original verdict and its paired controls, even for an inconclusive trial."""
    overview = {
        "decision": report.decision, "winner": report.best_variant,
        "eligible": list(report.eligible_variants), "series": report.requested_series,
        "repetitions": report.variants[0].measurement.phase_repetitions,
        "original_ms": report.original_time_ms, "runs": len(report.observations),
        "variants": [], "minimum_ms": report.policy.minimum_gain_ms,
        "minimum_ratio": report.policy.minimum_gain_ratio,
    }
    rows = []
    for variant in report.variants:
        measurement = variant.measurement
        rec = measurement.recommendation
        metric = rec.summary[0] if rec.summary else None
        overview["variants"].append({
            "kind": variant.kind, "status": rec.status, "reasons": list(rec.reasons),
            "baseline_ms": metric.baseline_ms if metric else None,
            "time_ms": metric.indexed_ms if metric else None,
            "verified": measurement.correctness_verified,
            "size_bytes": rec.maximum_index_bytes, "build_ms": rec.median_build_ms,
        })
        for series in rec.series:
            phases = phase_medians(measurement, series.number)
            row = [tr(TITLES[variant.kind]), str(series.number),
                   *(f"{phase[0]:.2f}" for phase in phases),
                   f"{series.metrics[0].gain_ratio:+.1%}",
                   tr("да") if series.gain_passed else tr("нет"),
                   tr("да") if series.drift_reasons else tr("нет"),
                   tr("да") if series.regression_reasons else tr("нет")]
            rows.append([{"text": text, "hint": ""} for text in row])
    return overview, {
        "title": tr("Серии"), "headers": [tr("Вариант"), "№", tr("A1, мс"), tr("B, мс"), tr("A2, мс"),
                                      tr("Выигрыш"), tr("Пороги"), tr("Дрейф"), tr("Регрессия")],
        "rows": rows, "row_protocol": [],
    }


def _label(text, *, color=None, size=0):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    style = f"color: {color};" if color else ""
    if size:
        style += f"font-size: {size}px; font-weight: 600;"
    if style:
        label.setStyleSheet(style)
    return label


def _overview(data):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    scroll.setWidget(content)
    layout = QVBoxLayout(content)
    layout.setSpacing(8)
    grid = QGridLayout()
    grid.setHorizontalSpacing(18)
    grid.setVerticalSpacing(7)
    grid.setColumnStretch(1, 1)
    layout.addLayout(grid)
    good, normal, muted = "#4adeb3", "#60a5fa", "#a4b4c8"
    winner = next((v for v in data["variants"] if v["kind"] == data["winner"]), None)
    if winner and winner["baseline_ms"] and winner["time_ms"]:
        speedup = winner["baseline_ms"] / winner["time_ms"]
        headline = _label(tr('Ускорение транзакции   ×{0:.1f}   ·   {1}', speedup, tr(TITLES[winner['kind']])), color=good, size=21)
        headline.setWordWrap(True)
        layout.insertWidget(0, headline)
    baseline = winner["baseline_ms"] if winner else data["original_ms"]
    maximum = max(baseline, *(v["time_ms"] or 0 for v in data["variants"]))
    timings = [("original", baseline, tr("Контроль для лучшего варианта") if winner else tr("Медиана контроля"), muted)]
    for variant in data["variants"]:
        kind = variant["kind"]
        if not variant["verified"]:
            state = tr("Не прошёл сверку")
        elif kind == data["winner"]:
            state = tr("Лучший подтверждённый")
        elif kind in data["eligible"]:
            state = tr("Подтверждён")
        elif variant["status"] == "inconclusive":
            state = tr("Недостаточно данных")
        else:
            state = tr("Не рекомендован")
        timings.append((kind, variant["time_ms"], state, good if kind in data["eligible"] else normal))
    for i, (kind, ms, status, color) in enumerate(timings):
        bar = QProgressBar()
        bar.setTextVisible(False)
        bar.setFixedHeight(15)
        bar.setRange(0, 1000)
        bar.setValue(round(1000 * (ms or 0) / maximum))
        bar.setStyleSheet("QProgressBar {background:#25344a;border:0;border-radius:4px;}"
                          f"QProgressBar::chunk {{background:{color};border-radius:4px;}}")
        grid.addWidget(_label(tr(TITLES[kind])), i, 0)
        grid.addWidget(bar, i, 1)
        grid.addWidget(_label(tr('{0:.2f} мс', ms) if ms is not None else "—", size=16), i, 2)
        verdict = _label(status, color=color)
        if i:
            verdict.setToolTip("\n".join(data["variants"][i-1]["reasons"]))
        grid.addWidget(verdict, i, 3)
    if winner and winner["size_bytes"]:
        cost = _label(tr('Индекс по артикулу sku   ·   {0:.2f} МиБ   ·   Создание заняло {1:.1f} мс отдельно от замера транзакции.', winner['size_bytes'] / 1024**2, winner['build_ms']))
        cost.setWordWrap(True)
        layout.addWidget(cost)
    policy = _label(
        tr('BEGIN → COMMIT   ·   {0} прогонов на свежих копиях   ·   Замеров на фазу в каждой серии — {1}. Выигрыш от {2:g} мс и {3:.0%} в каждой серии. Медиану B сравниваем со средним медиан A1 и A2.', data['runs'], data.get('repetitions', 1), data['minimum_ms'], data['minimum_ratio']), color=muted)
    policy.setWordWrap(True)
    layout.addWidget(policy)
    sections = data.get("sections", [])
    if not sections and data.get("repetitions", 1) > 1:
        sections = [
            (tr("Что меняется в запросе сверки"), [
                tr("Исходный CTE с MATERIALIZED сначала суммирует поступления по всем артикулам и складам. "
                "Для сверки нужен один артикул."),
                tr("NOT MATERIALIZED позволяет применить фильтр по артикулу до группировки. "
                "Индекс retail.incoming(sku) ускоряет поиск нужных строк. "
                "Команды записи и порядок их выполнения сохранены."),
            ]),
            (tr("Как проверить вывод"), [
                tr("«Четыре варианта» показывает время чтения, записи и построения индекса. "
                "В «Сериях» приведены контрольные замеры A1 и A2 и результат B между ними."),
                tr("На вкладке «Все прогоны» доступны отдельные замеры. На вкладке SQL рядом открываются обе транзакции. "
                "Протокол содержит контрольные суммы результатов и состояния таблиц."),
            ]),
        ]
    for title, lines in sections:
        group = QGroupBox(title)
        body = QVBoxLayout(group)
        body.setSpacing(4)
        for line in lines:
            label = _label(_resource_note(line))
            label.setWordWrap(True)
            body.addWidget(label)
        layout.addWidget(group)
    layout.addStretch()
    return scroll


def _resource_note(text):
    if tr("CPU процесса PostgreSQL") in text and tr("→ 0.0 мс") in text:
        return text + tr(" За короткий замер счётчик CPU не успел измениться.")
    return text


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
        tables.append(_table_snapshot(tr(title), table, row_text))
    details.setPlainText(protocol)

    sql = [(tr("Исходная транзакция"), window.transaction_editor.toPlainText())]
    if view in {"transaction_select_rewrite_page", "transaction_optimization_page"}:
        sql = [
            (tr("Исходный SQL"), window.transaction_select_rewrite_original.toPlainText()),
            (tr("Вариант SQL"), window.transaction_select_rewrite_variant.toPlainText()),
        ]
    elif view == "transaction_concurrency_page":
        sql = [(tr("Сессия A"), window.concurrency_a.toPlainText()),
               (tr("Сессия B"), window.concurrency_b.toPlainText())]
        protocol = window.concurrency_schedule.toPlainText() + "\n\n" + protocol
    elif view == "transaction_load_page":
        protocol = window.load_details.toPlainText()
    elif view == "transaction_resource_page":
        protocol = window.resource_details.toPlainText()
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


def _observations(protocol):
    """Display every measured transaction, including slower individual runs."""
    try:
        raw = json.loads(protocol)
        rows = []
        for i, observation in enumerate(raw["observations"], 1):
            sample = observation["sample"]
            commands = sample["commands"]
            read = sum(c["client_ms"] for c in commands if c["kind"] == "select")
            write = sum(c["client_ms"] for c in commands
                        if c["kind"] in {"update", "insert", "delete", "call"})
            values = [str(i), str(sample["series"]), tr(TITLES[observation["variant"]]),
                      f"{sample['transaction_client_ms']:.2f}", f"{read:.2f}", f"{write:.2f}",
                      f"{sample['index_build_ms']:.2f}", sample["database"]]
            rows.append([{"text": text, "hint": ""} for text in values])
    except (ValueError, KeyError, TypeError):
        return None
    return {
        "headers": ["№", tr("Серия"), tr("Вариант"), tr("Всего, мс"), tr("SELECT, мс"),
                    tr("Запись, мс"), tr("Построение, мс"), tr("Одноразовая копия")],
        "rows": rows, "row_protocol": [],
    }


class _ResultTable(QTableWidget):
    def showEvent(self, event):
        super().showEvent(event)
        if self.property("fitted"):
            return
        # Account for the actual window font and stylesheet on the presentation display.
        self.setProperty("fitted", True)
        self.resizeColumnsToContents()
        metrics = self.horizontalHeader().fontMetrics()
        for column in range(self.columnCount()):
            title = self.horizontalHeaderItem(column).text()
            width = max(metrics.horizontalAdvance(line) for line in title.split("\n")) + 28
            self.setColumnWidth(column, max(width, min(self.columnWidth(column) + 10, 340)))
        self.verticalHeader().setMinimumSectionSize(metrics.height() + 10)
        self.resizeRowsToContents()


def _table_view(data):
    table = _ResultTable(len(data["rows"]), len(data["headers"]))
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


class _Screen(QLabel):
    def __init__(self, path):
        super().__init__()
        self.source = QPixmap(str(path))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        if self.source.isNull():
            self.setText(tr("Снимок экрана отсутствует в каталоге отчёта."))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.source.isNull():
            self.setPixmap(self.source.scaled(
                event.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))


class TransactionDemoResults(QWidget):
    def __init__(self, directory=None):
        super().__init__()
        self.directory = directory
        self._entries = {}
        self._layout = QVBoxLayout(self)
        self.selector = QComboBox()
        self.selector.setPlaceholderText(tr("Результаты появятся после выполнения этапов"))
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
        data = record.get("transaction")
        self._page = QWidget()
        layout = QVBoxLayout(self._page)
        summary = _label(_resource_note(record["result"]))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        if record["title"] in {tr("Проба индекса без изменения SQL"), tr("Проба нового SQL без индекса")}:
            note = _label(tr("Предварительная проверка с одним замером на фазу. "
                          "На этапе 16 каждый вариант сравнивается по пяти замерам на фазу."),
                          color="#93c5fd")
            note.setWordWrap(True)
            layout.addWidget(note)
        if data and "40001:" in data.get("protocol", "") and "SERIALIZABLE" in record["result"]:
            note = _label(tr("Клиенты изменяют одну строку. Код 40001 означает конфликт сериализации. "
                          "В этой проверке конфликтующие транзакции не повторяются."), color="#93c5fd")
            note.setWordWrap(True)
            layout.addWidget(note)
        if data is None:
            path = self.directory / f"{self.selector.currentData():02d}.png"
            layout.addWidget(_Screen(path), 1)
            self._layout.addWidget(self._page, 1)
            return
        if "overview" in data and not data.get("tables"):
            layout.addWidget(_overview(data["overview"]), 1)
            self._layout.addWidget(self._page, 1)
            self._page.show()
            return
        tabs = QTabWidget()
        if "overview" in data:
            tabs.addTab(_overview(data["overview"]), tr("Время"))
        for table in data["tables"]:
            tabs.addTab(_table_view(table), table["title"])
        if "overview" in data and (observations := _observations(data["protocol"])):
            tabs.addTab(_table_view(observations), tr("Все прогоны"))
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
            tabs.addTab(_plain_text(data["protocol"]), tr("Протокол"))
        layout.addWidget(tabs, 1)
        self._layout.addWidget(self._page, 1)


def open_report(root, requested):
    """Choose by completion time only, never by speed or recommendation."""
    if requested:
        path = Path(requested).resolve()
        paths = [path / "report.json" if path.is_dir() else path]
    else:
        paths = sorted(root.glob("*/report.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if requested:
                raise
            continue
        if not isinstance(data, dict) or data.get("status") != "completed":
            continue
        entries = data.get("stages")
        if (isinstance(data.get("cleanup"), dict) and data["cleanup"].get("verified") is True
                and isinstance(entries, list) and entries
                and all(isinstance(item, dict) and isinstance(item.get("title"), str)
                        and isinstance(item.get("result"), str) for item in entries)):
            return path.parent, data
    raise ValueError(tr("Нет завершённого отчёта с подтверждённым удалением демобаз. "
                     "Сначала запустите демонстрацию без --review."))


def review_window(directory, report, *, play=False, interval=7):
    window = QWidget()
    window.setWindowTitle(tr("Predictive Query Optimization — сохранённая демонстрация"))
    window.setStyleSheet("""
        QWidget {background:#111827; color:#e5e7eb; font-size:15px;}
        QPushButton, QComboBox, QTabBar::tab {background:#25344a; padding:8px 14px; border-radius:4px;}
        QPushButton:hover, QTabBar::tab:selected, QComboBox QAbstractItemView::item:selected
            {background:#2563eb; color:white;}
        QPushButton:disabled {color:#8293ac;}
        QPlainTextEdit, QTableWidget {background:#0f172a; selection-background-color:#2563eb;}
        QHeaderView::section {background:#1e293b; padding:7px; border:0;}
        QGroupBox {border:1px solid #334155; border-radius:6px; margin-top:10px; padding-top:10px;}
        QGroupBox::title {subcontrol-origin:margin; left:12px; padding:0 6px; color:#93c5fd;}
        QScrollArea, QTabWidget::pane {border:0;}
    """)
    layout = QVBoxLayout(window)
    controls = QHBoxLayout()
    layout.addLayout(controls)
    timestamp = report.get("started_at", directory.name).replace("T", " ")
    title = _label(tr('Сохранённый прогон   ·   {0}   ·   Без подключения к БД', timestamp), color="#a4b4c8")
    title.setWordWrap(True)
    controls.addWidget(title, 1)
    archive = TransactionDemoResults(directory)
    layout.addWidget(archive, 1)
    selector = archive.selector
    selector.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    entries = report["stages"]
    with QSignalBlocker(selector):
        for number, item in enumerate(entries, 1):
            archive.add_result(number, item)
        selector.setCurrentIndex(-1)
    last = len(entries) - 1

    def button(text, shortcut, action):
        widget = QPushButton(text)
        widget.setShortcut(shortcut)
        widget.setToolTip(shortcut)
        widget.clicked.connect(action)
        controls.addWidget(widget)
        return widget

    timer = QTimer(window)
    timer.setInterval(round(interval * 1000))

    def toggle_play():
        if timer.isActive():
            timer.stop()
            play_button.setText(tr("Автопоказ"))
        else:
            if selector.currentIndex() == last:
                selector.setCurrentIndex(0)
            timer.start()
            play_button.setText(tr("Пауза"))

    def advance():
        selector.setCurrentIndex(min(last, selector.currentIndex() + 1))
        if selector.currentIndex() == last:
            toggle_play()

    timer.timeout.connect(advance)
    play_button = button(tr("Автопоказ"), "Alt+P", toggle_play)
    button(tr("Начало"), "Alt+Home", lambda: selector.setCurrentIndex(0))
    back = button(tr("← Назад"), "Alt+Left", lambda: selector.setCurrentIndex(selector.currentIndex() - 1))
    forward = button(tr("Далее →"), "Alt+Right", lambda: selector.setCurrentIndex(selector.currentIndex() + 1))
    comparison = next((i for i, item in enumerate(entries)
                       if "overview" in item.get("transaction", {}) and item["transaction"].get("tables")), None)
    if comparison is not None:
        button(tr("Сравнение"), "Alt+C", lambda: selector.setCurrentIndex(comparison))
    button(tr("Итоги") if "overview" in entries[-1].get("transaction", {}) else tr("Последний этап"),
           "Alt+End", lambda: selector.setCurrentIndex(last))
    selector.currentIndexChanged.connect(lambda index: back.setEnabled(index > 0))
    selector.currentIndexChanged.connect(lambda index: forward.setEnabled(index < last))
    selector.activated.connect(lambda _: toggle_play() if timer.isActive() else None)
    selector.setCurrentIndex(last if "overview" in entries[-1].get("transaction", {}) else 0)
    if play:
        toggle_play()
    return window
