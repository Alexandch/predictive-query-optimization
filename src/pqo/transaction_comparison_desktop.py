"""Explicit bounded SELECT-workload comparison controls, never DML replay."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
)

from .i18n import tr
from .analysis_control import AnalysisControl
from .transaction_comparison import compare_transaction_indexes, index_variants
from .transaction_holdout_desktop import TransactionHoldoutTabMixin


class TransactionComparisonTabMixin(TransactionHoldoutTabMixin):
    def _build_transaction_comparison_controls(self):
        self.transaction_compare_report = None
        self._transaction_comparison_active = False
        self._transaction_comparison_actions = ()
        self.transaction_compare_button = QPushButton(tr("Сравнить отмеченные индексы и пары на копии"))
        self.transaction_compare_summary = QLabel(tr("Отметьте 1–3 кандидата флажками в списке индексов; числа повторений SELECT по умолчанию равны 1."))
        self.transaction_compare_summary.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.transaction_compare_button)
        row.addWidget(QLabel(tr("Серий:")))
        self.transaction_series_spin = QSpinBox()
        self.transaction_series_spin.setRange(1, 3)
        self.transaction_series_spin.setValue(2)
        self.transaction_series_spin.setKeyboardTracking(False)
        self.transaction_series_spin.setToolTip(tr("Повторные серии A/B/A: 1 — предварительно; 2–3 — проверка устойчивости. Общий бюджет всех серий 180 с."))
        self.transaction_series_spin.valueChanged.connect(self._transaction_comparison_series_changed)
        row.addWidget(self.transaction_series_spin)
        row.addWidget(self.transaction_compare_summary, 1)
        self.transaction_frequency_table = QTableWidget(0, 3)
        self.transaction_frequency_table.setHorizontalHeaderLabels(["SELECT №", tr("Повторов в наборе"), tr("SQL (без выполнения)")])
        self.transaction_compare_table = QTableWidget(0, 7)
        self.transaction_compare_table.setHorizontalHeaderLabels(
            [tr("Серия"), tr("Вариант"), tr("Индексов"), tr("Σ без, мс"), tr("Σ с индексами, мс"), tr("МиБ"), tr("Итог для чтений")])
        for column in (3, 4):
            self.transaction_compare_table.horizontalHeaderItem(column).setToolTip(tr("Сумма медиан SELECT × заданные числа повторений; не время транзакции."))
        for table in (self.transaction_frequency_table, self.transaction_compare_table):
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.verticalHeader().setVisible(False)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.transaction_frequency_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.transaction_compare_button.clicked.connect(self._start_transaction_comparison)
        self.transaction_compare_table.itemSelectionChanged.connect(self._show_transaction_comparison)
        self.transaction_index_table.itemChanged.connect(self._transaction_comparison_selection_changed)
        return row

    def _checked_transaction_indexes(self):
        report = self.transaction_index_report
        if report is None:
            return ()
        return tuple(candidate.action for row, candidate in enumerate(report.candidates)
            if candidate.read_uses and candidate.status != "covered"
            and (cell := self.transaction_index_table.item(row, 0)) is not None
            and cell.checkState() == Qt.CheckState.Checked)

    def _transaction_frequencies(self):
        return tuple((int(self.transaction_frequency_table.item(row, 0).text()),
            self.transaction_frequency_table.cellWidget(row, 1).value())
            for row in range(self.transaction_frequency_table.rowCount()))

    def _render_transaction_frequencies(self):
        old = dict(self._transaction_frequencies())
        self.transaction_frequency_table.setRowCount(0)
        if self.transaction_inspection is None:
            return
        reads = [item for item in self.transaction_inspection.statements
            if item.kind in {"select", "union", "intersect", "except"} and not item.changes_data]
        self.transaction_frequency_table.setRowCount(len(reads))
        for row, item in enumerate(reads):
            self.transaction_frequency_table.setItem(row, 0, QTableWidgetItem(str(item.number)))
            spin = QSpinBox()
            spin.setRange(1, 10000)
            spin.setKeyboardTracking(False)
            spin.setValue(old.get(item.number, 1))
            spin.setToolTip(tr("Число повторений в условном наборе, не измеренная частота production. SQL столько раз не запускается."))
            spin.valueChanged.connect(self._transaction_comparison_frequency_changed)
            self.transaction_frequency_table.setCellWidget(row, 1, spin)
            cell = QTableWidgetItem(" ".join(item.sql.split()))
            cell.setToolTip(item.sql)
            self.transaction_frequency_table.setItem(row, 2, cell)

    def _sync_transaction_comparison_controls(self):
        if not hasattr(self, "transaction_compare_button"):
            return
        idle = not self._query_operation_active and not self._active_workers
        actions = self._checked_transaction_indexes()
        different = bool(self.transaction_copy_edit.text().strip()) and (
            self.transaction_copy_edit.text().strip().casefold() != self.database_edit.text().strip().casefold())
        self.transaction_frequency_table.setEnabled(idle)
        self.transaction_index_table.setEnabled(idle)
        self.transaction_series_spin.setEnabled(idle)
        self.transaction_compare_button.setEnabled(idle and 1 <= len(actions) <= 3
            and self.transaction_copy_check.isChecked() and different and bool(self._transaction_frequencies()))
        variants = len(actions) * (len(actions) + 1) // 2
        self.transaction_compare_summary.setText(
            tr('Отмечено {0} (1–3); вариантов в серии: {1}. Серий: {2}, общий бюджет 180 с. Веса — во вкладке «Повторы SELECT».', len(actions), variants if len(actions) <= 3 else tr('слишком много'), self.transaction_series_spin.value()))
        self._sync_transaction_holdout_controls()
        self._sync_transaction_write_controls()

    def _clear_transaction_comparison(self):
        if not hasattr(self, "transaction_compare_table"):
            return
        self.transaction_compare_report = None
        self._clear_transaction_holdout()
        self._clear_transaction_write()
        self._transaction_comparison_actions = ()
        self.transaction_compare_table.setRowCount(0)
        if hasattr(self, "transaction_views") and self.transaction_views.currentIndex() == 4:
            self._show_transaction_comparison()

    def _transaction_comparison_selection_changed(self, *_):
        if (self.transaction_compare_report is not None
                and self._checked_transaction_indexes() != self._transaction_comparison_actions):
            self._clear_transaction_comparison()
        self._sync_transaction_comparison_controls()

    def _transaction_comparison_frequency_changed(self, *_):
        had_result = self.transaction_compare_report is not None
        self._clear_transaction_comparison()
        if had_result:
            self.transaction_status.setText(tr("Числа повторений изменены; прежнее сравнение сброшено. Одиночные пробы не пересчитывались."))
        self._sync_transaction_comparison_controls()

    def _transaction_comparison_series_changed(self, *_):
        had_result = self.transaction_compare_report is not None
        self._clear_transaction_comparison()
        if had_result:
            self.transaction_status.setText(tr("Число серий изменено; прежнее сравнение сброшено. Новые пробы ещё не выполнялись."))
        self._sync_transaction_comparison_controls()

    def _show_transaction_frequencies(self):
        self.transaction_details.setPlainText(
            tr("ПОВТОРЫ SELECT В УСЛОВНОМ НАБОРЕ\n"
            "Для каждого самостоятельного SELECT задайте целое число 1–10000; по умолчанию 1.\n"
            "Целевая сумма = Σ (медиана SELECT × заданное число повторений). Это не время всей транзакции, "
            "не автоматически измеренные частоты и не время конкурентной нагрузки.\n"
            "Число повторений влияет только на оценку суммы, не на число фактических прогонов SQL. "
            "В каждой фазе остаются один прогрев и три замера.\n"
            "Существенная регрессия любого SELECT блокирует подтверждение независимо от его веса. "
            "DML/изменяющие CTE не измеряются, состояние предыдущих записей не воспроизводится."))

    def _start_transaction_comparison(self):
        if self._query_operation_active or self._active_workers:
            return
        try:
            actions = self._checked_transaction_indexes()
            variants = index_variants(actions)
            settings = self._database_settings()
            effective = self._transaction_effective_sql()
            target = self.transaction_copy_edit.text().strip()
            if (not self.transaction_copy_check.isChecked() or not target
                    or target.casefold() == settings.dbname.casefold()):
                raise ValueError(tr("Подтвердите отдельную тестовую копию с другим именем БД."))
            for row in range(self.transaction_frequency_table.rowCount()):
                self.transaction_frequency_table.cellWidget(row, 1).interpretText()
            weights = self._transaction_frequencies()
            self.transaction_series_spin.interpretText()
            series_count = self.transaction_series_spin.value()
            if not weights:
                raise ValueError(tr("Нет самостоятельных SELECT для сравнения."))
        except ValueError as exc:
            self.transaction_status.setText(str(exc))
            return
        answer = QMessageBox.question(self, tr("Сравнение индексов только на копии"),
            tr('Источник (не меняется): {0}:{1}/{2}\nКопия: {3}. Вариантов в серии: {4}; серий: {5}; проб всего: {6}.\nДля каждого варианта будут реально выполнены SELECT: A/B/A, один прогрев и три замера на фазу. Индексы временно создаются и откатываются перед следующим вариантом. Это блокировки, нагрузка и место.\nПовторы в условном наборе: {7} (только веса, не число прогонов SQL).\nПороги: {8:.1f} мс и {9:.1f}%. Общий бюджет всех серий 180 с плюс завершение/проверка отката. Порядок вариантов меняется между сериями. Каждая проба имеет отдельный снимок БД; дрейф исходного времени и несовпадение предпочтений серий блокируют общий выбор. Одна серия — только предварительная проверка. Повторные серии не заменяют независимый контрольный набор.\nDML, цена записи и вся транзакция не измеряются. Постоянного применения индексов нет. Не использовать production и недоверенные функции/расширения. Продолжить?', settings.host, settings.port, settings.dbname, target, len(variants), series_count, len(variants) * series_count, dict(weights), self.minimum_gain_spin.value(), self.minimum_gain_percent_spin.value()),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        from .desktop import Worker
        text = self.transaction_editor.toPlainText()
        gain_ms, gain_ratio = self.minimum_gain_spin.value(), self.minimum_gain_percent_spin.value() / 100
        self._clear_transaction_comparison()
        self._transaction_comparison_actions = actions
        self._transaction_comparison_active = True
        control = AnalysisControl()
        worker = Worker(lambda: (text, settings, target, actions, weights, effective, series_count,
            compare_transaction_indexes(effective, settings, target, actions, frequencies=weights,
                test_copy_confirmed=True, minimum_gain_ms=gain_ms, minimum_gain_ratio=gain_ratio,
                series_count=series_count, control=control)))
        control.progress = worker.signals.progress.emit
        self._transaction_control = control
        worker.signals.progress.connect(self.transaction_status.setText)
        worker.signals.succeeded.connect(self._transaction_comparison_ready)
        worker.signals.failed.connect(self._transaction_comparison_failed)
        self._set_query_actions_enabled(False)
        self.transaction_status.setText(tr('Сравнение на {0}: {1} серий × {2} вариантов, только SELECT; DML пропускается…', target, series_count, len(variants)))
        self._start_worker(worker)

    def _transaction_comparison_ready(self, payload):
        series_count = None  # compatibility with old in-memory callbacks/tests
        if len(payload) == 6:
            text, settings, target, actions, weights, report = payload
            effective = text
        elif len(payload) == 7:
            text, settings, target, actions, weights, effective, report = payload
        else:
            text, settings, target, actions, weights, effective, series_count, report = payload
        self._transaction_comparison_active = False
        self._transaction_control = None
        try:
            current = self._database_settings()
        except ValueError:
            current = None
        cleanup = all(trial.rollback_verified for trial in report.trials)
        if (not self._transaction_snapshot_current(text, effective) or settings != current
                or target != self.transaction_copy_edit.text().strip() or report.copy_database != target
                or weights != self._transaction_frequencies() or weights != report.frequencies
                or (series_count is not None and (series_count != self.transaction_series_spin.value()
                    or series_count != report.requested_series))
                or actions != self._checked_transaction_indexes()):
            self.transaction_status.setText(tr("Устаревшее сравнение не показано. Копия ") + target + ": "
                + (tr("откаты подтверждены/DDL не начинался.") if cleanup else tr("ОТКАТ НЕ ПОДТВЕРЖДЁН; проверьте копию.")))
        else:
            self.transaction_compare_report = report
            self._transaction_comparison_actions = actions
            self._render_transaction_comparison()
            self.transaction_status.setText(
                tr('Сравнение на {0}: {1}/{2} проб. ', target, len(report.trials), report.expected_variants)
                + (tr('{0}: вариант {1}. ', tr('Устойчиво в сериях') if report.stable_for_reads else tr('Предварительно'), report.coordinate(report.preferred_variant)[1]) if report.preferred_variant is not None else tr("Однозначного предпочтения нет. "))
                + (tr("Откаты подтверждены/DDL не начинался.") if cleanup else tr("ОТКАТ НЕ ПОДТВЕРЖДЁН; проверьте копию.")))
        self._set_query_actions_enabled(True)

    def _transaction_comparison_failed(self, message):
        self._transaction_comparison_active = False
        self._transaction_control = None
        self.transaction_status.setText(tr("Сравнение не завершено. SELECT/временные индексы на копии могли выполняться; "
            "предпочтения нет. Проверьте состояние копии, если откат не подтверждён. ") + message)
        self._set_query_actions_enabled(True)

    def _render_transaction_comparison(self):
        report = self.transaction_compare_report
        self.transaction_compare_table.setRowCount(len(report.trials))
        exclusions = dict(report.pair_exclusions)
        for row, trial in enumerate(report.trials):
            series, variant = report.coordinate(row)
            verdict = self._transaction_trial_status(trial)
            if row in exclusions:
                verdict = tr("нет добавочной пользы пары")
            if report.preferred_variant is not None and variant == report.coordinate(report.preferred_variant)[1]:
                verdict += tr("; устойчиво в сериях") if report.stable_for_reads else tr("; предварительно")
            values = (str(series), str(variant), str(len(trial.actions)),
                f"{trial.weighted_baseline_ms:.3f}" if trial.readings else "—",
                f"{trial.weighted_indexed_ms:.3f}" if trial.readings else "—",
                f"{trial.index_size_bytes / 1024 / 1024:.2f}", verdict)
            for column, value in enumerate(values):
                self.transaction_compare_table.setItem(row, column, QTableWidgetItem(value))
        self.transaction_views.setCurrentIndex(4)
        if report.trials:
            self.transaction_compare_table.selectRow(report.preferred_variant if report.preferred_variant is not None else 0)
        self._show_transaction_comparison()

    def _show_transaction_comparison(self):
        if not hasattr(self, "transaction_views") or self.transaction_views.currentIndex() != 4:
            return
        report = self.transaction_compare_report
        if report is None:
            self.transaction_details.setPlainText(tr("Сравнение отмеченных индексов и пар ещё не выполнено для текущих параметров."))
            return
        from .desktop import _format_index_action
        lines = [tr("СРАВНЕНИЕ SELECT НА КОПИИ — НЕ ВРЕМЯ ТРАНЗАКЦИИ"), tr('Копия: {0}', report.copy_database),
            tr('Числа повторений (заданы пользователем): {0}.', dict(report.frequencies)),
            tr('Проб: {0}/{1}; сравнение {2}. Серий завершено: {3}/{4}.', len(report.trials), report.expected_variants, tr('завершено') if report.completed else tr('неполное'), report.completed_series, report.requested_series),
            tr("Взвешенные суммы относятся к условному набору, не конкурентной нагрузке. DML и цена записи не измерены."),
            tr("Пробы имеют отдельные снимки/базовые замеры. Порядок меняется: прямой, обратный, сдвинутый. "
            "Предпочтение требует совпадения выбора каждой серии и отсутствия существенного дрейфа. Это эвристика, не статистическое доказательство."),
            tr("Повторные серии используют те же SELECT/параметры: это не независимый контрольный набор и не глобальный оптимум."),
            tr("Устойчивость: ") + (tr("совпадение предпочтений подтверждено.") if report.stable_for_reads else
                tr("одна серия — только предварительно.") if report.requested_series == 1 else tr("не подтверждена.")),
            tr("Выбор по сериям: ") + (", ".join(str(value) if value is not None else tr("нет") for value in report.series_preferences) or tr("нет полных серий")),
            tr("Для рассмотрения: ") + (tr('вариант {0}.', report.coordinate(report.preferred_variant)[1]) if report.preferred_variant is not None else tr("нет однозначного предпочтения.")),
            *report.reasons]
        row = self.transaction_compare_table.currentRow()
        if 0 <= row < len(report.trials):
            trial = report.trials[row]
            series, variant = report.coordinate(row)
            lines.extend(("", tr('СЕРИЯ {0}, ВАРИАНТ {1}: {2}', series, variant, self._transaction_trial_status(trial)), *map(_format_index_action, trial.actions),
                tr('Пороги: {0:.2f} мс и {1:.1f}%; замеров в фазе {2} + прогрев.', trial.minimum_gain_ms, 100*trial.minimum_gain_ratio, trial.repetitions),
                (tr('Сумма медиан × повторы: {0:.3f} → {1:.3f} мс.', trial.weighted_baseline_ms, trial.weighted_indexed_ms)
                    if trial.readings else tr("Полных замеров SELECT для этой пробы нет; нулевое время не утверждается.")),
                tr('Построение: {0:.1f} мс; общий размер {1:.2f} МиБ.', trial.build_time_ms, trial.index_size_bytes / 1024 / 1024),
                tr("Откат подтверждён/DDL не начинался.") if trial.rollback_verified else tr("ОТКАТ НЕ ПОДТВЕРЖДЁН."),
                tr("Имена пробных индексов: ") + ", ".join(trial.index_names),
                tr("Использованы в измеренных планах: ") + (", ".join(trial.used_index_names) or tr("нет")), *trial.reasons))
            if row in dict(report.pair_exclusions):
                lines.append(dict(report.pair_exclusions)[row])
            for reading in trial.readings:
                lines.extend(("", tr('SELECT {0}, повторов {1}: {2:.3f} → {3:.3f} мс (один запуск).', reading.number, dict(trial.frequencies).get(reading.number, 1), reading.baseline_ms, reading.candidate_ms),
                    f"A1: {reading.before_ms}\nB: {reading.indexed_ms}\nA2: {reading.restored_ms}"))
        self.transaction_details.setPlainText("\n".join(lines))
