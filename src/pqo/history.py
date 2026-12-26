"""Read-only access to analyses displayed by the desktop application."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .i18n import tr
from .config import DatabaseSettings


@dataclass(frozen=True, slots=True)
class HistorySequentialStep:
    step_number: int
    proposed_ddl: str
    predicted_q: float
    measured_reward: float
    before_time_ms: float
    after_time_ms: float
    index_size_bytes: int
    used_by_postgresql: bool


@dataclass(frozen=True, slots=True)
class HistoryStructuralFeedback:
    recommendation_id: int
    category: str
    rule_id: str
    title: str
    status: str
    measured_improvement_ratio: float | None
    measurement_outcome: str | None


@dataclass(frozen=True, slots=True)
class HistoryRecord:
    query_run_id: int
    started_at: datetime
    status: str
    sql_text: str
    predicted_time_ms: float | None
    root_node_type: str | None
    recommended_table: str | None
    recommended_columns: tuple[str, ...]
    predicted_reward: float | None
    sequential_analysis_id: int | None = None
    measured_baseline_time_ms: float | None = None
    measured_final_time_ms: float | None = None
    measured_improvement_ratio: float | None = None
    sequential_terminal_reason: str | None = None
    sequential_steps: tuple[HistorySequentialStep, ...] = ()
    structural_feedback: tuple[HistoryStructuralFeedback, ...] = ()
    baseline_timed_out: bool = False
    candidate_trial_evidence: dict | None = None
    index_recommendation_id: int | None = None
    index_recommendation_status: str | None = None
    target_context: dict | None = None

    @property
    def verified_index_step(self) -> HistorySequentialStep | None:
        if self.sequential_analysis_id is not None and len(self.sequential_steps) == 1:
            step = self.sequential_steps[0]
            if step.used_by_postgresql and step.after_time_ms < step.before_time_ms:
                return step
        return None


def load_analysis_history(
    settings: DatabaseSettings | None = None,
    *,
    limit: int = 200,
) -> list[HistoryRecord]:
    if limit <= 0 or limit > 10_000:
        raise ValueError("limit must be between 1 and 10000")

    import psycopg

    settings = settings or DatabaseSettings.from_env()
    with psycopg.connect(**settings.connection_kwargs()) as connection:
        sequential_history_ready, structural_feedback_ready = connection.execute(
            "SELECT "
            "to_regclass('pqo.sequential_analysis') IS NOT NULL "
            "AND to_regclass('pqo.sequential_analysis_step') IS NOT NULL, "
            "to_regclass('pqo.structural_recommendation') IS NOT NULL"
        ).fetchone()
        sequential_columns = (
            """
                sequential.id,
                sequential.baseline_time_ms,
                sequential.final_time_ms,
                sequential.measured_improvement_ratio,
                sequential.terminal_reason,
                sequential_steps.steps
            """
            if sequential_history_ready
            else "NULL, NULL, NULL, NULL, NULL, NULL"
        )
        sequential_join = (
            """
            LEFT JOIN pqo.sequential_analysis AS sequential
                ON sequential.query_run_id = qr.id
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'step_number', step.step_number,
                        'proposed_ddl', step.proposed_ddl,
                        'predicted_q', step.predicted_q,
                        'measured_reward', step.measured_reward,
                        'before_time_ms', step.before_time_ms,
                        'after_time_ms', step.after_time_ms,
                        'index_size_bytes', step.index_size_bytes,
                        'used_by_postgresql', step.used_by_postgresql
                    ) ORDER BY step.step_number
                ) AS steps
                FROM pqo.sequential_analysis_step AS step
                WHERE step.sequential_analysis_id = sequential.id
            ) AS sequential_steps ON true
            """
            if sequential_history_ready
            else ""
        )
        recommendation_filter = (
            """
                AND (
                    jsonb_array_length(sequential_steps.steps) IS DISTINCT FROM 1
                    OR NOT (sequential_steps.steps->0->>'used_by_postgresql')::boolean
                    OR ir.proposed_ddl = sequential_steps.steps->0->>'proposed_ddl'
                )
            """
            if sequential_history_ready else ""
        )
        structural_feedback_column = (
            "structural_feedback.items" if structural_feedback_ready else "NULL"
        )
        baseline_timeout_column = (
            "COALESCE((to_jsonb(sequential)->>'baseline_timed_out')::boolean, false)"
            if sequential_history_ready else "false"
        )
        candidate_evidence_column = (
            "to_jsonb(sequential)->'candidate_trial_evidence'"
            if sequential_history_ready else "NULL"
        )
        structural_feedback_join = (
            """
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'recommendation_id', feedback.id,
                        'category', feedback.category,
                        'rule_id', feedback.rule_id,
                        'title', feedback.title,
                        'status', feedback.status,
                        'measured_improvement_ratio',
                            feedback.measured_improvement_ratio,
                        'measurement_outcome', feedback.measurement_outcome
                    ) ORDER BY feedback.id
                ) AS items
                FROM pqo.structural_recommendation AS feedback
                WHERE feedback.query_run_id = qr.id
            ) AS structural_feedback ON true
            """
            if structural_feedback_ready
            else ""
        )
        event_time = (
            "COALESCE(sequential.created_at, qr.started_at)"
            if sequential_history_ready
            else "qr.started_at"
        )
        rows = connection.execute(
            f"""
            SELECT
                qr.id,
                {event_time},
                qr.status,
                qr.sql_text,
                prediction.predicted_time_ms,
                ep.root_node_type,
                recommendation.table_name,
                recommendation.index_columns,
                recommendation.estimated_improvement,
                {sequential_columns},
                {structural_feedback_column},
                {baseline_timeout_column},
                {candidate_evidence_column},
                recommendation.id,
                recommendation.status,
                to_jsonb(qr)->'target_context'
            FROM pqo.query_run AS qr
            LEFT JOIN pqo.execution_plan AS ep ON ep.query_run_id = qr.id
            LEFT JOIN LATERAL (
                SELECT mp.predicted_time_ms
                FROM pqo.model_prediction AS mp
                WHERE mp.query_run_id = qr.id
                ORDER BY mp.created_at DESC
                LIMIT 1
            ) AS prediction ON true
            {sequential_join}
            LEFT JOIN LATERAL (
                SELECT ir.table_name, ir.index_columns, ir.estimated_improvement,
                       ir.id, ir.status
                FROM pqo.index_recommendation AS ir
                WHERE ir.query_run_id = qr.id
                {recommendation_filter}
                ORDER BY ir.created_at DESC, ir.id DESC
                LIMIT 1
            ) AS recommendation ON true
            {structural_feedback_join}
            WHERE qr.source = 'application'
            ORDER BY {event_time} DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    return [
        HistoryRecord(
            query_run_id=row[0],
            started_at=row[1],
            status=row[2],
            sql_text=row[3],
            predicted_time_ms=row[4],
            root_node_type=row[5],
            recommended_table=row[6],
            recommended_columns=tuple(row[7] or ()),
            predicted_reward=row[8],
            sequential_analysis_id=row[9],
            measured_baseline_time_ms=row[10],
            measured_final_time_ms=row[11],
            measured_improvement_ratio=row[12],
            sequential_terminal_reason=row[13],
            baseline_timed_out=bool(row[16]),
            candidate_trial_evidence=row[17],
            index_recommendation_id=row[18],
            index_recommendation_status=row[19],
            target_context=row[20] if len(row)>20 else None,
            sequential_steps=tuple(
                HistorySequentialStep(
                    step_number=step["step_number"],
                    proposed_ddl=step["proposed_ddl"],
                    predicted_q=step["predicted_q"],
                    measured_reward=step["measured_reward"],
                    before_time_ms=step["before_time_ms"],
                    after_time_ms=step["after_time_ms"],
                    index_size_bytes=step["index_size_bytes"],
                    used_by_postgresql=step["used_by_postgresql"],
                )
                for step in (row[14] or ())
            ),
            structural_feedback=tuple(
                HistoryStructuralFeedback(
                    recommendation_id=item["recommendation_id"],
                    category=item["category"],
                    rule_id=item["rule_id"],
                    title=item["title"],
                    status=item["status"],
                    measured_improvement_ratio=item[
                        "measured_improvement_ratio"
                    ],
                    measurement_outcome=item["measurement_outcome"],
                )
                for item in (row[15] or ())
            ),
        )
        for row in rows
    ]


def format_candidate_trial_history(record: HistoryRecord) -> str:
    """Read-only description; historical DDL is never executed."""
    evidence = record.candidate_trial_evidence
    if evidence is None:
        return tr("Протокол индексных проб для этой записи не сохранён.")
    if evidence.get("version") != 1:
        return tr("Версия протокола индексных проб не поддерживается.")
    checks = evidence["checks"]
    reasons = {
        "index_not_used": tr("PostgreSQL не использовал индекс"),
        "non_positive_reward": tr("выигрыш не компенсировал издержки"),
        "absolute_gain_too_small": tr("недостаточная абсолютная экономия"),
        "relative_gain_too_small": tr("недостаточный относительный выигрыш"),
        "budget_exceeded": tr("превышен бюджет размера"),
        "statement_timeout": tr("проверка остановлена по тайм-ауту"),
    }
    lines = [
        tr('Проверено кандидатов: {0}; лимит на шаг: {1}.', len(checks), evidence['max_candidates_per_step']),
        tr("Ограниченная проверка по рейтингу модели, не полный перебор индексов."),
    ]
    for number, check in enumerate(checks, 1):
        status = tr("принят в проверенный план") if check["accepted"] else tr("отклонён")
        after = check["after_time_ms"]
        timing = (tr('{0:.2f} → {1:.2f} мс', check['before_time_ms'], after)
                  if after is not None else tr("замер с индексом не завершён"))
        lines.extend([
            tr('{0}. Шаг {1}: {2}', number, check['plan_step'], check['proposed_ddl']),
            f"{status}; {timing}; Q={check['predicted_q']:.4f}.",
        ])
        if check["rejection_reason"]:
            reason = check["rejection_reason"]
            lines.append(tr('Причина отказа: {0} ({1}).', reasons.get(reason, reason), reason))
        if check["index_size_bytes"] is not None:
            lines.append(tr('Размер: {0} байт.', check['index_size_bytes']))
        if check["creation_time_ms"] is not None:
            lines.append(tr('Построение: {0:.2f} мс.', check['creation_time_ms']))
    lines.append(tr("Это архив проверки с откатом, а не сведения о текущих индексах БД."))
    return "\n".join(lines)


def check_database_connection(settings: DatabaseSettings) -> str:
    import psycopg

    with psycopg.connect(**settings.connection_kwargs()) as connection:
        version, database, history_ready = connection.execute(
            "SELECT version(), current_database(), "
            "to_regclass('pqo.query_run') IS NOT NULL"
        ).fetchone()
    history_status = (
        tr("история pqo доступна")
        if history_ready
        else tr("анализ доступен, история pqo не установлена")
    )
    return f"{database} · {version.split(',')[0]} · {history_status}"
