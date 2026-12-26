"""Resizable transaction workspace. View changes never alter analysis state or SQL."""

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .i18n import tr


def collapsible_notice(title, text):
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    button = QToolButton()
    button.setText(title)
    button.setCheckable(True)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    button.setArrowType(Qt.ArrowType.RightArrow)
    description = QLabel(text)
    description.setWordWrap(True)
    description.setVisible(False)
    button.toggled.connect(description.setVisible)
    button.toggled.connect(
        lambda opened: button.setArrowType(
            Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
        )
    )
    layout.addWidget(button)
    layout.addWidget(description)
    return panel


class TransactionWorkspaceMixin:
    def _build_transaction_workspace(
        self, layout, index_actions, trial_actions, comparison_actions
    ):
        controls = QHBoxLayout()
        controls.addWidget(QLabel(tr("Вид:")))
        self.transaction_workspace_mode = QComboBox()
        for label, mode in (
            (tr("SQL транзакции"), "sql"),
            (tr("Анализ и проверки"), "analysis"),
            (tr("SQL + анализ"), "split"),
            (tr("Подробный протокол"), "report"),
        ):
            self.transaction_workspace_mode.addItem(label, mode)
        self.transaction_workspace_mode.setToolTip(
            tr("В режиме «SQL + анализ» высоту панелей можно менять перетягиванием разделителя.")
        )
        controls.addWidget(self.transaction_workspace_mode)
        self.transaction_protocol_check = QCheckBox(tr("Протокол рядом"))
        self.transaction_protocol_check.setChecked(
            str(self.preferences.value("transaction_protocol_beside", "false")).lower()
            in {"true", "1"}
        )
        controls.addWidget(self.transaction_protocol_check)
        self.transaction_protocol_button = QPushButton(tr("Открыть протокол"))
        controls.addWidget(self.transaction_protocol_button)
        controls.addStretch()
        layout.addLayout(controls)

        self.transaction_workspace_splitter = QSplitter(Qt.Orientation.Vertical)
        self.transaction_workspace_splitter.setHandleWidth(8)
        self.transaction_workspace_splitter.setChildrenCollapsible(False)
        source = self.transaction_source_panel = QGroupBox(tr("Исходная транзакция"))
        source_layout = QVBoxLayout(source)
        self.transaction_editor.setMinimumHeight(100)
        source_layout.addWidget(self.transaction_editor)
        self.transaction_workspace_splitter.addWidget(source)

        analysis = self.transaction_analysis_panel = QWidget()
        body = QVBoxLayout(analysis)
        body.setContentsMargins(0, 0, 0, 0)
        self.transaction_index_tools = QWidget()
        self.transaction_index_tools.setLayout(index_actions)
        body.addWidget(self.transaction_index_tools)
        self.transaction_trial_tools = QWidget()
        trial_layout = QVBoxLayout(self.transaction_trial_tools)
        trial_layout.setContentsMargins(0, 0, 0, 0)
        trial_layout.addLayout(trial_actions)
        trial_layout.addLayout(comparison_actions)
        body.addWidget(self.transaction_trial_tools)

        work = QHBoxLayout()
        self.transaction_sections = QListWidget()
        metrics = self.transaction_sections.fontMetrics()
        labels = [
            self.transaction_views.tabText(i)
            for i in range(self.transaction_views.count())
        ]
        self.transaction_sections.setFixedWidth(
            max(205, max(metrics.horizontalAdvance(label) for label in labels) + 30)
        )
        self.transaction_sections.setStyleSheet(
            "QListWidget::item { padding: 7px 4px; }"
            "QListWidget::item:selected { background: #2563eb; color: white; }"
        )
        for i in range(self.transaction_views.count()):
            self.transaction_sections.addItem(self.transaction_views.tabText(i))
            self.transaction_sections.item(i).setSizeHint(
                QSize(190, max(33, metrics.height() + 16))
            )
        self.transaction_views.tabBar().hide()
        work.addWidget(self.transaction_sections)
        self.transaction_result_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.transaction_result_splitter.setHandleWidth(8)
        self.transaction_result_splitter.setChildrenCollapsible(False)
        self.transaction_result_splitter.addWidget(self.transaction_views)
        protocol = self.transaction_protocol_panel = QGroupBox(tr("Подробный протокол"))
        protocol_layout = QVBoxLayout(protocol)
        self.transaction_details.setPlaceholderText(
            tr("Выберите команду или результат проверки.")
        )
        protocol_layout.addWidget(self.transaction_details)
        self.transaction_result_splitter.addWidget(protocol)
        work.addWidget(self.transaction_result_splitter, 1)
        body.addLayout(work, 1)
        self.transaction_workspace_splitter.addWidget(analysis)
        for splitter in (
            self.transaction_workspace_splitter,
            self.transaction_result_splitter,
        ):
            splitter.setStyleSheet(
                "QSplitter::handle { background: #334155; }"
                "QSplitter::handle:hover { background: #60a5fa; }"
            )
            splitter.handle(1).setToolTip(
                tr("Перетащите разделитель, чтобы изменить размеры панелей.")
            )
        self.transaction_workspace_splitter.setStretchFactor(0, 1)
        self.transaction_workspace_splitter.setStretchFactor(1, 3)
        layout.addWidget(self.transaction_workspace_splitter, 1)
        self._restore_transaction_panel_sizes()

        self.transaction_sections.currentRowChanged.connect(
            self._select_transaction_section
        )
        self.transaction_views.currentChanged.connect(
            self._transaction_workspace_section_changed
        )
        self.transaction_workspace_mode.currentIndexChanged.connect(
            self._apply_transaction_workspace_mode
        )
        self.transaction_workspace_mode.activated.connect(
            self._save_transaction_workspace_mode
        )
        self.transaction_protocol_check.toggled.connect(
            self._transaction_protocol_toggled
        )
        self.transaction_protocol_button.clicked.connect(
            self._transaction_open_protocol
        )
        self.transaction_workspace_splitter.splitterMoved.connect(
            self._save_transaction_panel_sizes
        )
        self.transaction_result_splitter.splitterMoved.connect(
            self._save_transaction_panel_sizes
        )
        mode = self.preferences.value("transaction_workspace_mode", "sql")
        self._last_transaction_mode = None
        self._last_transaction_beside = False
        self.transaction_workspace_mode.setCurrentIndex(
            max(0, self.transaction_workspace_mode.findData(mode))
        )
        self._transaction_workspace_section_changed(
            self.transaction_views.currentIndex()
        )

    def _restore_transaction_panel_sizes(self):
        for splitter, key, defaults in (
            (
                self.transaction_workspace_splitter,
                "transaction_vertical_sizes",
                [220, 540],
            ),
            (
                self.transaction_result_splitter,
                "transaction_horizontal_sizes",
                [750, 350],
            ),
        ):
            splitter.setSizes(self._transaction_saved_sizes(key, defaults))

    def _transaction_saved_sizes(self, key, defaults):
        values = self.preferences.value(key, defaults)
        try:
            if not isinstance(values, (list, tuple)) or len(values) != 2:
                raise ValueError("Invalid splitter sizes")
            sizes = [int(value) for value in values]
            if any(value < 60 or value > 20000 for value in sizes):
                raise ValueError("Invalid splitter size")
            return sizes
        except (TypeError, ValueError, OverflowError):
            return defaults

    def _save_transaction_panel_sizes(self, *_):
        # A hidden child has size zero: do not overwrite useful split positions.
        if self.transaction_workspace_mode.currentData() == "split":
            self.preferences.setValue(
                "transaction_vertical_sizes",
                self.transaction_workspace_splitter.sizes(),
            )
        if (
            self.transaction_views.isVisible()
            and self.transaction_protocol_panel.isVisible()
        ):
            self.preferences.setValue(
                "transaction_horizontal_sizes", self.transaction_result_splitter.sizes()
            )

    def _save_transaction_workspace_mode(self, *_):
        self.preferences.setValue(
            "transaction_workspace_mode", self.transaction_workspace_mode.currentData()
        )

    def _apply_transaction_workspace_mode(self, *_):
        mode = self.transaction_workspace_mode.currentData()
        self.transaction_source_panel.setVisible(mode in {"sql", "split"})
        self.transaction_analysis_panel.setVisible(mode != "sql")
        report_only = mode == "report"
        self.transaction_sections.setVisible(not report_only)
        self.transaction_views.setVisible(not report_only)
        self.transaction_protocol_panel.setVisible(
            report_only or self.transaction_protocol_check.isChecked()
        )
        self.transaction_protocol_check.setEnabled(mode in {"split", "analysis"})
        self.transaction_protocol_button.setText(
            tr("Вернуться к работе") if report_only else tr("Открыть протокол")
        )
        if mode == "split" and self._last_transaction_mode != "split":
            self.transaction_workspace_splitter.setSizes(
                self._transaction_saved_sizes("transaction_vertical_sizes", [220, 540])
            )
        beside = (
            mode in {"split", "analysis"}
            and self.transaction_protocol_check.isChecked()
        )
        if beside and (
            not self._last_transaction_beside or self._last_transaction_mode == "sql"
        ):
            self.transaction_result_splitter.setSizes(
                self._transaction_saved_sizes(
                    "transaction_horizontal_sizes", [750, 350]
                )
            )
        self._last_transaction_mode = mode
        self._last_transaction_beside = beside
        self._transaction_workspace_tools()
        if hasattr(self, "workflow_status"):
            self._refresh_workflow()

    def _transaction_workspace_tools(self):
        index = self.transaction_views.currentIndex()
        report_only = self.transaction_workspace_mode.currentData() == "report"
        advanced = getattr(self, "_advanced_mode", False)
        self.transaction_index_tools.setVisible(
            not report_only and (index == 1 or (index == 0 and advanced))
        )
        self.transaction_trial_tools.setVisible(
            not report_only and index in {1, 2, 3, 4} and advanced
        )

    def _transaction_workspace_section_changed(self, index):
        self.transaction_sections.blockSignals(True)
        self.transaction_sections.setCurrentRow(index)
        self.transaction_sections.blockSignals(False)
        self._transaction_workspace_tools()
        self._apply_transaction_workspace_mode()

    def _select_transaction_section(self, index):
        if 0 <= index < self.transaction_views.count():
            self.transaction_views.setCurrentIndex(index)
            self._transaction_reveal_analysis()

    def _transaction_reveal_analysis(self):
        if not hasattr(self, "transaction_workspace_mode"):
            return
        if self.transaction_workspace_mode.currentData() in {"sql", "report"}:
            self.transaction_workspace_mode.setCurrentIndex(
                self.transaction_workspace_mode.findData("analysis")
            )

    def _transaction_protocol_toggled(self, checked):
        self.preferences.setValue("transaction_protocol_beside", checked)
        self._apply_transaction_workspace_mode()

    def _transaction_open_protocol(self):
        if self.transaction_workspace_mode.currentData() == "report":
            self._transaction_reveal_analysis()
        else:
            self.transaction_workspace_mode.setCurrentIndex(
                self.transaction_workspace_mode.findData("report")
            )

    def _run_transaction_guide_action(self):
        action = self._transaction_guide_action
        if action is not None and self._user_action_ready(database=False):
            action()

    def _refresh_transaction_guide(self, settings, lab, busy):
        mode = self.transaction_workspace_mode.currentData()
        selected = self.transaction_views.currentWidget()
        self.transaction_edit_button.setVisible(mode in {"analysis", "report"})
        self.transaction_edit_button.setEnabled(not busy)
        self.transaction_load_button.setVisible(mode in {"sql", "split"} or self._advanced_mode)
        self.transaction_inspect_button.setVisible(self._advanced_mode)
        self.transaction_plan_button.setVisible(self._advanced_mode)
        self.transaction_index_button.setVisible(self._advanced_mode)
        self._transaction_workspace_tools()

        if settings is None:
            target = tr("Подключение не настроено")
        elif lab:
            target = tr('Рабочая копия · {0}  |  Эталон · {1}', settings.dbname, lab['stand']['reference_database'])
        else:
            target = tr('Выбранная БД · {0} @ {1}:{2}', settings.dbname, settings.host, settings.port)
        self.transaction_guide_context.setText(target)
        caption, action, hint = self._transaction_guide_step(settings, lab, selected)
        if busy:
            hint = tr("Выполняется проверка. Ход операции показан под рабочей областью.")
        self._transaction_guide_action = action
        self.transaction_next_button.setText(caption or "")
        self.transaction_next_button.setVisible(bool(caption) and not self._advanced_mode)
        self.transaction_next_button.setEnabled(not busy and action is not None)
        self.transaction_guide_hint.setText(hint)

    def _transaction_guide_step(self, settings, lab, selected):
        def open_section(widget):
            self.transaction_views.setCurrentWidget(widget)
            self._transaction_reveal_analysis()

        if self.transaction_inspection is None:
            action = self.transaction_inspect_button.click if self.transaction_editor.toPlainText().strip() else None
            return tr("Разобрать транзакцию"), action, tr("Вставьте SQL или откройте файл. Разбор выполняется локально.")
        if self._transaction_parameter_problem:
            return None, None, self._transaction_parameter_problem
        if self._transaction_parameter_slots and self._transaction_binding is None:
            page = self.transaction_parameter_page
            hint = tr("Укажите типы и значения параметров, затем примените их локально.")
            return (None, None, hint) if selected is page else (
                tr("Заполнить параметры"), lambda: open_section(page), hint
            )
        if settings is None:
            return tr("Настроить подключение"), self._workflow_open_settings, tr("Подключитесь к PostgreSQL, чтобы получить планы.")
        if self._transaction_auth_current():
            return None, None, tr("Для получения планов введите пароль текущего подключения.")
        result_pages = tuple(page for report, page in (
            (self.transaction_optimization_report, self.transaction_optimization_page),
            (self.transaction_select_rewrite_report, self.transaction_select_rewrite_page),
            (self.transaction_replay_report, self.transaction_replay_page),
        ) if report is not None)
        if selected in result_pages:
            return None, None, tr("Сравните время до и после и проверьте результат сверки данных.")
        if selected is self.transaction_replay_page:
            return None, None, tr("Проверьте эталон и запустите сравнение на одноразовых копиях.")
        if selected is self.transaction_select_rewrite_page or selected is self.transaction_optimization_page:
            return None, None, tr("Подготовьте изменения и проверьте их влияние на всю транзакцию.")
        if result_pages:
            return tr("Открыть результат"), lambda: open_section(result_pages[0]), tr("Просмотрите замеры и итог сверки данных.")
        if self.transaction_plan_report is None:
            return tr("Получить планы"), self.transaction_plan_button.click, tr("PostgreSQL построит планы без выполнения команд.")
        if not any(plan.status == "planned" for plan in self.transaction_plan_report.statements):
            return tr("Повторить получение планов"), self.transaction_plan_button.click, tr("Откройте «Команды и планы», чтобы увидеть причины отказа.")
        if self.transaction_index_report is None:
            return tr("Подобрать индексы"), self.transaction_index_button.click, tr("По планам будут подобраны кандидаты для проверки на копиях.")
        if not any(item.status != "covered" for item in self.transaction_index_report.candidates):
            return tr("Перейти к переписыванию"), lambda: open_section(self.transaction_select_rewrite_page), (
                tr("Новых индексных кандидатов нет. Можно проверить замену SQL.")
            )
        count = len(self._replay_actions())
        if not 1 <= count <= 2:
            hint = tr('Выберите 1–2 индекса флажками в первой колонке. Сейчас выбрано {0}.', count)
            return (None, None, hint) if selected is self.transaction_index_table else (
                tr("Выбрать индексы"), lambda: open_section(self.transaction_index_table), hint
            )
        if not lab and not self.transaction_replay_reference.text().strip():
            return tr("Подготовить тестовый стенд"), self._workflow_show_home, tr("Для замеров нужен отдельный эталон на тестовом сервере.")
        return tr("Сравнить на копиях"), lambda: open_section(self.transaction_replay_page), (
            tr("Будет сравниваться время всей транзакции с выбранными индексами и без них.")
        )
