"""Explicitly confirmed real DML experiment on fresh, tracked disposable DBs."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QHeaderView, QToolButton, QVBoxLayout, QWidget)

from .i18n import tr
from .analysis_control import AnalysisControl
from .transaction_select_rewrite_desktop import TransactionSelectRewriteTabMixin
from .transaction_workspace import collapsible_notice
from .transaction_replay import run_transaction_replay, validate_reference
from .transaction_replay_guard import prepare_replay
from .transaction_mixed_recommendation import MixedReplayPolicy, replay_request_digest


class TransactionReplayTabMixin(TransactionSelectRewriteTabMixin):
    def _build_transaction_replay_controls(self):
        self.transaction_replay_report = None
        self._transaction_replay_active = False
        self.transaction_replay_page = QScrollArea()
        self.transaction_replay_page.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.transaction_replay_page.setWidget(content)
        full_note = (tr('РЕАЛЬНОЕ выполнение SELECT и записи только в одноразовых БД. '
            'Каждый A1/B/A2 начинается с новой копии одного закрытого снимка эталона. '
            'Эталон должен быть отдельной лабораторной БД на доверенном тестовом сервере, без активных подключений в момент снимка. '
            'Нужны права CREATEDB и владение эталоном. Исходная БД не запускается.'))
        self.transaction_replay_status = QLabel()
        self.transaction_replay_status.setTextFormat(Qt.TextFormat.PlainText)
        self.transaction_replay_status.setWordWrap(True)
        layout.addWidget(self.transaction_replay_status)
        self.transaction_replay_summary = QLabel()
        self.transaction_replay_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.transaction_replay_summary.setWordWrap(True)
        self.transaction_replay_summary.hide()
        layout.addWidget(self.transaction_replay_summary)

        self.transaction_replay_setup_toggle = QToolButton()
        self.transaction_replay_setup_toggle.setText(tr("Настройки и повторный запуск"))
        self.transaction_replay_setup_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.transaction_replay_setup_toggle.setCheckable(True)
        self.transaction_replay_setup_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.transaction_replay_setup_toggle.hide()
        layout.addWidget(self.transaction_replay_setup_toggle)
        self.transaction_replay_setup = QWidget()
        setup = QVBoxLayout(self.transaction_replay_setup)
        setup.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.transaction_replay_setup)
        self.transaction_replay_setup_toggle.toggled.connect(self.transaction_replay_setup.setVisible)
        self.transaction_replay_setup_toggle.toggled.connect(
            lambda opened: self.transaction_replay_setup_toggle.setArrowType(
                Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
            )
        )
        row = QHBoxLayout()
        row.addWidget(QLabel(tr('Эталон для сравнения')))
        self.transaction_replay_reference = QLineEdit()
        self.transaction_replay_reference.setPlaceholderText(tr('Например, pqo_university_index_lab; не исходная БД'))
        row.addWidget(self.transaction_replay_reference, 1)
        setup.addLayout(row)
        options = QHBoxLayout()
        options.addWidget(QLabel(tr('Серий сравнения')))
        self.transaction_replay_series = QSpinBox()
        self.transaction_replay_series.setRange(1,3)
        self.transaction_replay_series.setValue(2)
        options.addWidget(self.transaction_replay_series)
        self.transaction_replay_series.setToolTip(tr('1 — диагностика; 2–3 — итоговый вывод'))
        thresholds = QHBoxLayout()
        thresholds.addWidget(QLabel(tr('Общий выигрыш ≥')))
        self.transaction_replay_gain_ms = QDoubleSpinBox()
        self.transaction_replay_gain_ms.setRange(0,1_000_000)
        self.transaction_replay_gain_ms.setDecimals(1)
        self.transaction_replay_gain_ms.setValue(5.)
        self.transaction_replay_gain_ms.setSuffix(tr(' мс'))
        thresholds.addWidget(self.transaction_replay_gain_ms)
        thresholds.addWidget(QLabel(tr('и')))
        self.transaction_replay_gain_percent = QDoubleSpinBox()
        self.transaction_replay_gain_percent.setRange(0,100)
        self.transaction_replay_gain_percent.setValue(5.)
        self.transaction_replay_gain_percent.setSuffix(' %')
        thresholds.addWidget(self.transaction_replay_gain_percent)
        thresholds.addStretch()
        options.addLayout(thresholds)
        budget = QHBoxLayout()
        budget.addWidget(QLabel(tr('Бюджет новых индексов:')))
        self.transaction_replay_size_mib = QSpinBox()
        self.transaction_replay_size_mib.setRange(1,64)
        self.transaction_replay_size_mib.setValue(64)
        self.transaction_replay_size_mib.setSuffix(tr(' МиБ'))
        budget.addWidget(self.transaction_replay_size_mib)
        policy_note = (tr('Пороги фиксируются до пробы. В каждой серии нужны оба порога общего выигрыша. '
            'Регрессия SELECT/DML или отдельной команды > 2 мс И > 10% блокирует рекомендацию; '
            'дрейф A1/A2 либо между сериями > 2 мс И > 20% означает недостаточно данных. '
            'Смена порогов сбрасывает вывод и требует нового прогона.'))
        self.transaction_replay_confirm = QCheckBox(tr('Разрешаю создать и удалить одноразовые копии эталона'))
        self.transaction_replay_confirm.setToolTip(tr('Подтверждаю лабораторный сервер/эталон; разрешаю создание и удаление только одноразовых pqo_replay_* текущей пробы, не исходной БД.'))
        setup.addWidget(self.transaction_replay_confirm)
        self.transaction_replay_button = QPushButton(tr('Сравнить транзакцию на копиях'))
        self.transaction_replay_button.setObjectName("primaryButton")
        setup.addWidget(self.transaction_replay_button)
        advanced_toggle = QToolButton()
        advanced_toggle.setText(tr("Пороги, число серий и размер индексов"))
        advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        advanced_toggle.setCheckable(True)
        advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.addLayout(options)
        advanced_layout.addLayout(budget)
        limits = (tr('BEGIN/START TRANSACTION … COMMIT/ROLLBACK, до 20 команд; четыре уровня изоляции, '
            'READ ONLY/READ WRITE, DEFERRABLE, начальный SET TRANSACTION, SAVEPOINT/ROLLBACK TO/RELEASE. '
            'SELECT поддерживает INNER/LEFT JOIN до 8 источников '
            'по равенству столбцов в ON (составные ключи через AND). Цель записи — одна таблица. '
            'WITH: до 8 нерекурсивных SELECT CTE, цепочки и повторные ссылки, MATERIALIZED/NOT MATERIALIZED. '
            'Без LATERAL/произвольных подзапросов/функций/неявных текущих дат; '
            'INSERT VALUES/DEFAULT VALUES/SELECT; источники — прямые таблицы/CTE и INNER/LEFT JOIN, без UNION. '
            'ON CONFLICT DO NOTHING/DO UPDATE с простым SET и WHERE; '
            'UPDATE FROM/DELETE USING с WHERE, до 7 прямых источников и INNER/LEFT JOIN. '
            'Для UPDATE и RETURNING источников требуется единственное совпадение по немедленному полному UNIQUE/PK. '
            'DELETE с повторными совпадениями допускает RETURNING target.*; обычная * включает источники. '
            'Цель конфликта — немедленный полный UNIQUE/PK. '
            'До 8 обычных таблиц с PK; константные DEFAULT и собственные serial/identity (CACHE 1, NO CYCLE). '
            'Состояние последовательностей сверяется отдельно: ROLLBACK не возвращает выданные номера. '
            'RLS — с явным SET LOCAL ROLE и проверенными политиками. CALL — SQL-процедура без аргументов с одной проверенной записью. '
            'Поддерживаются ограниченные триггеры аудита. Генерируемые столбцы, каскады и расширения не допускаются. '
            'БД до 256 МиБ; до 10000 строк результата/изменения на команду. Отметьте 1–2 индексных кандидата. '
            'Вывод относится только к отмеченному набору и этой нагрузке, без автоматического применения.'))
        settings_notice = collapsible_notice(tr('Ограничения и методика'), full_note+'\n\n'+policy_note+'\n\n'+limits)
        advanced_layout.addWidget(settings_notice)
        advanced.hide()
        advanced_toggle.toggled.connect(advanced.setVisible)
        advanced_toggle.toggled.connect(
            lambda opened: advanced_toggle.setArrowType(
                Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
            )
        )
        setup.addWidget(advanced_toggle)
        setup.addWidget(advanced)
        self.transaction_replay_table = QTableWidget(0,6)
        self.transaction_replay_table.setHorizontalHeaderLabels([tr('Серия / фаза'),tr('Клиент транзакции, мс'),tr('SELECT, мс'),tr('DML, мс'),tr('Новые индексы, МиБ'),tr('Построение, мс')])
        self.transaction_replay_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.transaction_replay_table.setMinimumHeight(120)
        self.transaction_replay_effect_table = QTableWidget(0,4)
        self.transaction_replay_effect_table.setHorizontalHeaderLabels(
            [tr('Метрика / команда'), tr('Исходно, мс'), tr('С индексами, мс'), tr('Выигрыш, мс / %')]
        )
        self.transaction_replay_effect_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.transaction_replay_effect_table.setMinimumHeight(120)
        self.transaction_replay_results = QTabWidget()
        self.transaction_replay_results.addTab(self.transaction_replay_effect_table, tr('Сравнение команд'))
        self.transaction_replay_results.addTab(self.transaction_replay_table, tr('Отдельные прогоны'))
        layout.addWidget(self.transaction_replay_results,1)
        self.transaction_replay_results.hide()
        self.transaction_replay_button.clicked.connect(self._start_transaction_replay)
        self.transaction_index_table.itemChanged.connect(self._clear_transaction_replay)
        for signal in (self.transaction_replay_reference.textChanged, self.transaction_replay_series.valueChanged,
                       self.transaction_replay_confirm.toggled,self.transaction_replay_gain_ms.valueChanged,
                       self.transaction_replay_gain_percent.valueChanged,self.transaction_replay_size_mib.valueChanged):
            signal.connect(self._clear_transaction_replay)

    def _replay_policy(self):
        return MixedReplayPolicy(minimum_gain_ms=self.transaction_replay_gain_ms.value(),
            minimum_gain_ratio=self.transaction_replay_gain_percent.value()/100,
            maximum_index_bytes=self.transaction_replay_size_mib.value()*1024**2)

    def _replay_actions(self):
        report = self.transaction_index_report
        return tuple(item.action for row, item in enumerate(report.candidates)
            if item.status != 'covered' and (cell := self.transaction_index_table.item(row,0)) is not None
            and cell.checkState() == Qt.CheckState.Checked) if report else ()

    def _clear_transaction_replay(self, *_args):
        if not hasattr(self,'transaction_replay_page'):
            return
        had_result = self.transaction_replay_report is not None
        self.transaction_replay_report = None
        self.transaction_replay_table.setRowCount(0)
        self.transaction_replay_effect_table.setRowCount(0)
        self.transaction_replay_status.setProperty("state", None)
        self.transaction_replay_summary.hide()
        self.transaction_replay_results.hide()
        self.transaction_replay_setup_toggle.hide()
        self.transaction_replay_setup.setVisible(True)
        if self.transaction_views.currentIndex() == 8:
            self._show_transaction_replay()
            if had_result:
                self.transaction_status.setText(tr('Результат выполнения сброшен; требуется новая проверка.'))
        self._sync_transaction_replay_controls()

    def _sync_transaction_replay_controls(self):
        if not hasattr(self,'transaction_replay_page'):
            return
        idle = not self._query_operation_active and not self._active_workers
        for widget in (self.transaction_replay_reference,self.transaction_replay_series,self.transaction_replay_confirm,
                self.transaction_replay_gain_ms,self.transaction_replay_gain_percent,self.transaction_replay_size_mib):
            widget.setEnabled(idle)
        status = ""
        if self.transaction_plan_report is None:
            status = tr("Получите планы команд перед сравнением.")
        elif not 1 <= len(self._replay_actions()) <= 2:
            status = tr("Отметьте 1–2 индекса в разделе «Индексные кандидаты».")
        elif not self.transaction_replay_reference.text().strip():
            status = tr("Создайте тестовый стенд или укажите имя отдельного эталона.")
        elif not self.transaction_replay_confirm.isChecked():
            status = tr("Подтвердите создание одноразовых копий. Запись выполняется в этих копиях.")
        self.transaction_replay_button.setEnabled(idle and not status)
        if self.transaction_replay_report is None and not self._transaction_replay_active:
            self.transaction_replay_status.setToolTip(status)
            if self.transaction_replay_status.property("state") != "error":
                self.transaction_replay_status.setText(status or tr("Готово к сравнению на одноразовых копиях."))

    def _start_transaction_replay(self):
        if self._query_operation_active or self._active_workers:
            return
        try:
            source, effective = self.transaction_editor.toPlainText(), self._transaction_effective_sql()
            settings, actions = self._database_settings(), self._replay_actions()
            reference, series = self.transaction_replay_reference.text().strip(), self.transaction_replay_series.value()
            policy = self._replay_policy()
            if not self.transaction_replay_confirm.isChecked() or not 1 <= len(actions) <= 2:
                raise ValueError(tr('Нужно отдельное подтверждение и 1–2 отмеченных кандидата.'))
            validate_reference(settings,reference,True,True)
            prepare_replay(effective,settings)
        except ValueError as exc:
            self.transaction_replay_status.setProperty("state", "error")
            self.transaction_replay_status.setText(str(exc))
            return
        answer = QMessageBox.question(self,tr('Реальное выполнение на одноразовых копиях'),
            tr('Сервер: {0}:{1}\nИсходная БД (не запускается): {2}\nЛабораторный эталон: {3}\nБудет создано до {4} одноразовых БД. Общий выигрыш ≥ {5:g} мс И {6:g}%; бюджет индексов {7:g} МиБ. SQL будет реально выполнен только в новых копиях с выбранными в тексте режимами и COMMIT/ROLLBACK. Их удаление проверяется по имени и OID; FORCE и завершение чужих подключений не используются. Бюджет 300 с, CREATE может задержать отмену до 30 с. На production-сервере не запускать. Продолжить?', settings.host, settings.port, settings.dbname, reference, 1+3*series, policy.minimum_gain_ms, policy.minimum_gain_ratio*100, policy.maximum_index_bytes/1024**2),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        from .desktop import ARTIFACT_ROOT, Worker
        self._clear_transaction_replay()
        self.transaction_replay_status.setText(tr("Выполняется сравнение на одноразовых копиях…"))
        indices = self.transaction_index_report
        self._transaction_replay_active = True
        control = AnalysisControl()
        worker = Worker(lambda: (source,effective,settings,reference,series,actions,indices,
            run_transaction_replay(effective,settings,reference,actions,test_copy_confirmed=True,
                disposable_databases_confirmed=True,series=series,control=control,
                recovery_directory=ARTIFACT_ROOT / 'disposable-recovery',policy=policy)))
        self._transaction_control = control
        control.progress = worker.signals.progress.emit
        worker.signals.progress.connect(self.transaction_status.setText)
        worker.signals.succeeded.connect(self._transaction_replay_ready)
        worker.signals.failed.connect(self._transaction_replay_failed)
        self._set_query_actions_enabled(False)
        self.transaction_status.setText(tr('Подготовка одноразовых БД; исходная БД не исполняется…'))
        self._start_worker(worker)

    def _transaction_replay_ready(self,payload):
        source,effective,settings,reference,series,actions,indices,report = payload
        self._transaction_replay_active = False
        self._transaction_control = None
        try:
            current = self._database_settings()
        except ValueError:
            current = None
        if (not self._transaction_snapshot_current(source,effective) or settings != current
                or reference != self.transaction_replay_reference.text().strip() or series != self.transaction_replay_series.value()
                or actions != self._replay_actions() or indices is not self.transaction_index_report
                or report.request_digest != replay_request_digest(effective,settings,reference,actions,series,self._replay_policy())
                or report.policy != self._replay_policy()
                or report.recommendation is not None and (report.recommendation.request_digest != report.request_digest
                    or report.recommendation.policy != report.policy)):
            self.transaction_status.setText(tr('Устаревший результат выполнения не присоединён. ')
                + (tr('Удаление копий подтверждено.') if report.cleanup_verified else tr('ВНИМАНИЕ: удаление копий НЕ подтверждено: ')+', '.join(report.leftover_databases)))
            self.transaction_replay_status.setProperty("state", "error")
            self.transaction_replay_status.setText(self.transaction_status.text())
        else:
            self.transaction_replay_report = report
            self.transaction_replay_table.setRowCount(len(report.samples))
            for row,sample in enumerate(report.samples):
                values = (f'{sample.series} / {sample.phase}', f'{sample.transaction_client_ms:.3f}',
                    f'{sum(item.client_ms for item in sample.commands if item.kind=="select"):.3f}',
                    f'{sum(item.client_ms for item in sample.commands if item.kind!="select"):.3f}',
                    f'{max(sample.index_size_bytes,sample.index_final_size_bytes)/1024**2:.3f}',f'{sample.index_build_ms:.1f}')
                for column,value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.transaction_replay_table.setItem(row,column,cell)
            recommendation = report.recommendation
            if recommendation:
                self.transaction_replay_effect_table.setRowCount(len(recommendation.summary))
                for row,metric in enumerate(recommendation.summary):
                    for column,value in enumerate((metric.label,f'{metric.baseline_ms:.3f}',f'{metric.indexed_ms:.3f}',
                            f'{metric.gain_ms:+.3f} / {metric.gain_ratio*100:+.1f}%')):
                        cell = QTableWidgetItem(value)
                        cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        self.transaction_replay_effect_table.setItem(row,column,cell)
            verdict = {'recommended':tr('Набор рекомендован для измеренной смешанной нагрузки'),
                'not_recommended':tr('Набор не рекомендован для измеренной смешанной нагрузки'),
                'inconclusive':tr('Недостаточно надёжных данных для рекомендации')}
            status = (verdict[recommendation.status] if recommendation else tr('Итоговая оценка отсутствует')) + (
                tr('. Корректность {0}; удаление копий {1}.', tr("подтверждена") if report.correctness_verified else tr("НЕ подтверждена"), tr("подтверждено") if report.cleanup_verified else tr("НЕ подтверждено")))
            if recommendation:
                if recommendation.reasons:
                    status += ' ' + recommendation.reasons[0]
                summary = [
                    tr('{0}  {1:.2f} → {2:.2f} мс', label, metric.baseline_ms, metric.indexed_ms)
                    for label, metric in zip((tr("Транзакция"), tr("Чтение"), tr("Запись")), recommendation.summary)
                ]
                if recommendation.maximum_index_bytes is not None:
                    summary.append(tr('Индексы  {0:.2f} МиБ', recommendation.maximum_index_bytes / 1024**2))
                self.transaction_replay_summary.setText("   ·   ".join(summary))
                self.transaction_replay_summary.setVisible(bool(summary))
            self.transaction_replay_status.setText(status)
            self.transaction_status.setText(status)
            self.transaction_replay_setup_toggle.setChecked(False)
            self.transaction_replay_setup_toggle.show()
            self.transaction_replay_setup.hide()
            has_summary = bool(recommendation and recommendation.summary)
            self.transaction_replay_results.setTabVisible(0, has_summary)
            self.transaction_replay_results.setCurrentIndex(0 if has_summary else 1)
            self.transaction_replay_results.setVisible(bool(report.samples) or has_summary)
            self.transaction_views.setCurrentIndex(8)
            self.transaction_replay_page.verticalScrollBar().setValue(0)
            self._show_transaction_replay()
        self.statusBar().showMessage(self.transaction_status.text())
        self._set_query_actions_enabled(True)

    def _transaction_replay_failed(self,message):
        self._transaction_replay_active = False
        self._transaction_control = None
        self.transaction_replay_status.setProperty("state", "error")
        self.transaction_replay_status.setText(tr('Неожиданная ошибка: удаление копий НЕ считается подтверждённым. ')+message)
        self.transaction_status.setText(self.transaction_replay_status.text())
        self._set_query_actions_enabled(True)

    def _show_transaction_replay(self):
        report = self.transaction_replay_report
        if report is None:
            self.transaction_details.setPlainText(tr('Выполнение на новых копиях: результат пока не получен. Режимы изоляции и завершение сохраняются из текста SQL.'))
            return
        from .desktop import _format_index_action
        evidence = [tr('ИТОГ ДЛЯ ИЗМЕРЕННОЙ СМЕШАННОЙ НАГРУЗКИ — НЕ РАЗРЕШЕНИЕ НА PRODUCTION'),
            tr('Эталон: ')+report.reference_database,
            tr('Журнал владения копиями (без SQL/данных): ')+str(report.recovery_manifest),
            tr('Исходные состояния равны: {0}; результаты команд равны: {1}; итоговые данные равны: {2}.', report.initial_states_equal, report.results_equal, report.final_states_equal),
            tr('Сверка включает строки и собственные последовательности. После отката строки восстанавливаются; выданные номера не сбрасываются.'),
            tr('Удаление копий подтверждено: {0}. Остались/не проверены: {1}.', report.cleanup_verified, report.leftover_databases),
            tr('Клиентское время включает BEGIN и COMMIT/ROLLBACK, передачу/получение результата, его контрольный хеш, проверку режимов и настройку тайм-аутов. '
            'Клонирование, построение индексов и полные снимки таблиц исключены. SELECT/DML — отдельные execute+fetch, поэтому их сумма не равна общему времени.'),
            tr('UTC, ISO, jit=off, parallel=0; полное чтение состояния прогревает страницы. Это не оценка холодного кэша или production-конкуренции.'),
            tr('Никакой SQL/данные автоматически не сохранялись.')]
        lines = [*evidence[:2],tr('Выбранный набор (не применять автоматически):'),*map(_format_index_action,report.actions)]
        if report.samples and report.samples[0].transaction_options is not None:
            lines.extend([report.samples[0].transaction_options.description,
                tr('Завершение: ')+report.samples[0].ending.upper()+tr('. Конкурентные пользовательские сессии в этой пробе не воспроизводятся.')])
        recommendation = report.recommendation
        if recommendation:
            policy = recommendation.policy
            size = tr('{0:.3f} МиБ', recommendation.maximum_index_bytes/1024**2) if recommendation.maximum_index_bytes is not None else tr('нет полных данных')
            build = tr('{0:.1f} мс', recommendation.median_build_ms) if recommendation.median_build_ms is not None else tr('нет полных данных')
            lines.extend(['',tr('Решение: {0}.', recommendation.status),
                tr('Выигрыш ≥ {0:g} мс И {1:g}% в КАЖДОЙ серии.', policy.minimum_gain_ms, policy.minimum_gain_ratio*100),
                tr('Регрессия > {0:g} мс И > {1:g}%; дрейф > {2:g} мс И > {3:g}%.', policy.regression_ms, policy.regression_ratio*100, policy.drift_ms, policy.drift_ratio*100),
                tr('Максимум новых индексов до/после DML: {0}; бюджет: {1:g} МиБ. Медиана построения: {2}.', size, policy.maximum_index_bytes/1024**2, build),
                tr('Построение — отдельная разовая стоимость, из времени транзакции не вычитается. '
                'Таблица эффекта — медианы серий; решение проверяет каждую серию отдельно. Плюс = ускорение, минус = замедление.'),
                *recommendation.reasons,
                tr('Нет сравнения всех наборов, независимого mixed-контроля или доказательства использования каждого индекса. '
                'Результат не обобщается на другие транзакции/конкурентную нагрузку.')])
            for series in recommendation.series:
                lines.append(tr('Серия {0}: общий выигрыш прошёл пороги: {1}.', series.number, series.gain_passed))
                lines.extend(tr('{0}: {1:.3f} → {2:.3f} мс; {3:+.3f} мс / {4:+.1f}%.', metric.label, metric.baseline_ms, metric.indexed_ms, metric.gain_ms, metric.gain_ratio*100) for metric in series.metrics)
        lines.extend(['',tr('ПРОВЕРКИ И УСЛОВИЯ:'),*evidence[2:]])
        for sample in report.samples:
            lines.extend(['',tr('Серия {0} / {1}: {2}', sample.series, sample.phase, sample.database),tr('Общий клиентский прогон: {0:.3f} мс.', sample.transaction_client_ms)])
            lines.extend(tr('{0} {1}: {2:.3f} мс; строк {3}; результат SHA256 {4}.', item.number, item.kind.upper(), item.client_ms, item.row_count, item.result_sha256 or tr("нет RETURNING")) for item in sample.commands)
            lines.extend(tr('Итог {0}: {1} строк, SHA256 {2}.', state.table, state.rows, state.sha256) for state in sample.final_state)
        lines.extend(['',*report.reasons])
        self.transaction_details.setPlainText('\n'.join(lines))
