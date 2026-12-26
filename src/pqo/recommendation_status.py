"""Atomic, optimistic status updates for saved index recommendation metadata.

No proposed DDL is executed here. In particular, accepting a candidate is not
evidence of acceleration, and a status change cannot create or remove an index.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .i18n import tr
from .config import DatabaseSettings


class IndexRecommendationStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    APPLIED = "applied"
    REVERTED = "reverted"


class RecommendationStatusConflict(ValueError):
    """The caller's expected status is stale; refresh instead of overwriting."""


def decide_verified_index(analysis_id: int, decision: str, settings: DatabaseSettings):
    """Register a saved single-step plan as a candidate and record the decision."""
    import psycopg

    with psycopg.connect(**settings.connection_kwargs()) as connection:
        saved = connection.execute(
            """
            SELECT run.id, step.schema_name || '.' || step.table_name,
                   step.key_columns, step.include_columns, step.proposed_ddl
            FROM pqo.sequential_analysis AS analysis
            JOIN pqo.query_run AS run ON run.id = analysis.query_run_id
            JOIN pqo.sequential_analysis_step AS step ON step.sequential_analysis_id = analysis.id
            WHERE analysis.id = %s AND run.source = 'application'
              AND step.used_by_postgresql AND step.after_time_ms < step.before_time_ms
              AND (SELECT count(*) FROM pqo.sequential_analysis_step
                   WHERE sequential_analysis_id = analysis.id) = 1
            FOR UPDATE OF run
            """,
            (analysis_id,),
        ).fetchone()
        if saved is None:
            raise ValueError(tr("Проверенный план из одного индекса не найден в истории."))
        run_id, _, _, _, ddl = saved
        existing = connection.execute(
            """
            SELECT id FROM pqo.index_recommendation
            WHERE query_run_id = %s AND proposed_ddl = %s AND action = 'create'
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (run_id, ddl),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                """
                INSERT INTO pqo.index_recommendation (
                    query_run_id, table_name, index_columns, include_columns, proposed_ddl, action
                ) VALUES (%s, %s, %s, %s, %s, 'create')
                RETURNING id
                """,
                saved,
            ).fetchone()
        return set_index_recommendation_status(
            existing[0], IndexRecommendationStatus.PROPOSED, decision, settings, connection=connection
        )


@dataclass(frozen=True, slots=True)
class IndexRecommendationStatusUpdate:
    recommendation_id: int
    previous_status: str
    status: str


def set_index_recommendation_status(
    recommendation_id: int,
    expected_status: IndexRecommendationStatus | str,
    new_status: IndexRecommendationStatus | str,
    settings: DatabaseSettings | None = None,
    *,
    connection=None,
) -> IndexRecommendationStatusUpdate:
    """CALL the schema API inside a transaction/savepoint, never direct UPDATE.

    An owned connection commits on success. A supplied connection remains under
    the caller's transaction control; errors roll back only this savepoint.
    Schema installation is an explicit administrative operation, not a hidden
    side effect of recording a decision.
    """
    import psycopg

    if isinstance(recommendation_id, bool) or not isinstance(recommendation_id, int) or recommendation_id <= 0:
        raise ValueError("recommendation_id must be a positive integer")
    expected = IndexRecommendationStatus(expected_status)
    target = IndexRecommendationStatus(new_status)
    if expected == target:
        raise ValueError("Repeated status transitions are not allowed")
    settings = settings or DatabaseSettings.from_env()
    if connection is None:
        with psycopg.connect(**settings.connection_kwargs()) as owned:
            return set_index_recommendation_status(
                recommendation_id, expected, target, settings, connection=owned
            )

    try:
        with connection.transaction():
            ready = connection.execute(
                "SELECT to_regprocedure('pqo.set_recommendation_status(bigint,text,text)') IS NOT NULL"
            ).fetchone()[0]
            if not ready:
                raise RuntimeError(
                    tr("Процедура смены статуса отсутствует. Администратору нужно применить "
                    "database/init/013_recommendation_status.sql к служебной БД.")
                )
            timeout = str(max(1, settings.statement_timeout_ms))
            previous_timeouts = connection.execute(
                "SELECT current_setting('statement_timeout'), current_setting('lock_timeout')"
            ).fetchone()
            connection.execute(
                "SELECT set_config('statement_timeout', %s, true), "
                "set_config('lock_timeout', %s, true)",
                (timeout, str(min(max(1, int(timeout) // 2), 5000))),
            )
            connection.execute(
                "CALL pqo.set_recommendation_status(%s, %s, %s)",
                (recommendation_id, expected.value, target.value),
            )
            connection.execute(
                "SELECT set_config('statement_timeout', %s, true), "
                "set_config('lock_timeout', %s, true)",
                previous_timeouts,
            )
    except psycopg.errors.ObjectNotInPrerequisiteState as exc:
        raise RecommendationStatusConflict(
            tr("Статус рекомендации уже изменён. Обновите историю и повторно выберите решение.")
        ) from exc
    except psycopg.errors.NoDataFound as exc:
        raise ValueError(tr("Индексная рекомендация не найдена. Обновите историю.")) from exc
    return IndexRecommendationStatusUpdate(recommendation_id, expected.value, target.value)
