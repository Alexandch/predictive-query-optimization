"""Evidence-based recommendations beyond ordinary B-tree index actions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
from typing import Any, Sequence

from .i18n import tr
from .explain import _assert_read_only_query
from .plan_features import _unwrap_explain, _walk_nodes


class RecommendationCategory(StrEnum):
    AGGREGATION = "aggregation"
    JOIN = "join"
    SORT = "sort"
    MATERIALIZED_VIEW = "materialized_view"


class RecommendationPriority(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(frozen=True, slots=True)
class StructuralRecommendation:
    category: RecommendationCategory
    rule_id: str
    priority: RecommendationPriority
    title: str
    evidence: str
    action: str
    verification: str
    suggested_sql: str | None = None
    recommendation_id: int | None = None


def analyze_query_structure(
    sql_text: str,
    *,
    plan_json: Any | None = None,
    predicted_time_ms: float | None = None,
) -> tuple[StructuralRecommendation, ...]:
    """Inspect PostgreSQL SQL and its plan without changing or executing the query."""
    from sqlglot import exp, parse_one

    normalized = _assert_read_only_query(sql_text)
    tree = parse_one(normalized, read="postgres")
    recommendations: list[StructuralRecommendation] = []
    root = _unwrap_explain(plan_json) if plan_json is not None else None
    nodes = list(_walk_nodes(root)) if root is not None else []
    estimated_cost = float(root.get("Total Cost", 0.0)) if root else 0.0
    estimated_rows_all = sum(float(node.get("Plan Rows", 0) or 0) for node in nodes)

    joins = list(tree.find_all(exp.Join))
    physical_tables = _physical_tables(tree, exp)
    where = tree.find(exp.Where)

    _recommend_join_fixes(recommendations, joins, where, exp)
    _recommend_join_plan_fixes(recommendations, nodes)
    _recommend_aggregation_fixes(
        recommendations, tree, joins, nodes, estimated_rows_all, exp
    )
    _recommend_sort_fixes(recommendations, tree, nodes, exp)
    _recommend_materialized_view(
        recommendations,
        tree,
        normalized,
        physical_tables,
        joins,
        estimated_cost,
        predicted_time_ms,
        exp,
    )
    return tuple(_deduplicate(recommendations))


def _recommend_join_fixes(destination, joins, where, exp) -> None:
    for join in joins:
        side = str(join.args.get("side") or "").upper()
        kind = str(join.args.get("kind") or "").upper()
        on = join.args.get("on")
        using = join.args.get("using")
        table = join.this
        alias = table.alias_or_name if isinstance(table, exp.Table) else "joined_source"

        if on is None and not using:
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.JOIN,
                    "cartesian-join",
                    RecommendationPriority.HIGH,
                    tr("Проверить декартово соединение"),
                    tr('JOIN с источником «{0}» не содержит ON/USING ({1} JOIN).', alias, kind or 'implicit'),
                    tr("Добавьте условие связи либо подтвердите, что произведение строк действительно требуется."),
                    tr("Сравните количество строк и Total Cost в EXPLAIN до и после добавления условия."),
                )
            )

        if on is not None and _contains_wrapped_join_column(on, exp):
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.JOIN,
                    "expression-on-join-key",
                    RecommendationPriority.MEDIUM,
                    tr("Убрать функцию или CAST с ключа JOIN"),
                    tr('Условие соединения с «{0}» вычисляет выражение над ключом.', alias),
                    tr("Согласуйте типы столбцов в схеме или вынесите нормализованное значение в отдельный столбец."),
                    tr("Проверьте, исчезли ли вычисления из Join Filter/Hash Cond и уменьшилось ли фактическое время."),
                )
            )

        if side == "LEFT" and where is not None and alias:
            affected = _null_rejecting_columns(where.this, alias, exp)
            if affected:
                columns = ", ".join(sorted(affected))
                destination.append(
                    StructuralRecommendation(
                        RecommendationCategory.JOIN,
                        "left-join-null-rejected",
                        RecommendationPriority.MEDIUM,
                        tr("Проверить LEFT JOIN, превращённый фильтром в INNER JOIN"),
                        tr('WHERE отбрасывает NULL правой стороны «{0}» по столбцам: {1}.', alias, columns),
                        tr("Если строки без соответствия не нужны, явно используйте INNER JOIN; иначе перенесите допустимый фильтр в ON."),
                        tr("Сначала проверьте равенство результатов через EXCEPT ALL в обе стороны."),
                    )
                )


def _recommend_aggregation_fixes(
    destination, tree, joins, nodes, estimated_rows_all, exp
):
    having = tree.find(exp.Having)
    if having is not None:
        movable = [
            term
            for term in _flatten_and(having.this, exp)
            if not any(isinstance(node, exp.AggFunc) for node in term.walk())
        ]
        if movable:
            predicates = " AND ".join(
                term.sql(dialect="postgres") for term in movable
            )
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.AGGREGATION,
                    "non-aggregate-having-filter",
                    RecommendationPriority.MEDIUM,
                    tr("Перенести неагрегатный фильтр из HAVING в WHERE"),
                    tr('До агрегации можно применить условие: {0}.', predicates),
                    tr("Отфильтруйте исходные строки до GROUP BY, сохранив агрегатные условия в HAVING."),
                    tr("Докажите равенство результатов и сравните число строк на входе Aggregate."),
                )
            )

    fanout_detected = _recommend_aggregate_join_fanout(
        destination, tree, joins, estimated_rows_all, exp
    )

    distinct_aggregates = []
    for aggregate in tree.find_all(exp.AggFunc):
        if aggregate.find(exp.Distinct) is not None:
            distinct_aggregates.append(aggregate)
    if (
        distinct_aggregates
        and joins
        and estimated_rows_all >= 10_000
        and not fanout_detected
    ):
        source_aliases = sorted(
            {
                column.table
                for aggregate in distinct_aggregates
                for column in aggregate.find_all(exp.Column)
                if column.table
            }
        )
        alias_labels = {
            table.alias_or_name: (
                f"{table.db + '.' if table.db else ''}{table.name}"
                + (
                    f" ({table.alias_or_name})"
                    if table.alias_or_name != table.name
                    else ""
                )
            )
            for table in tree.find_all(exp.Table)
        }
        sources = ", ".join(
            alias_labels.get(alias, alias) for alias in source_aliases
        )
        expressions = ", ".join(
            aggregate.sql(dialect="postgres")
            for aggregate in distinct_aggregates[:4]
        )
        destination.append(
            StructuralRecommendation(
                RecommendationCategory.AGGREGATION,
                "distinct-after-large-join",
                RecommendationPriority.MEDIUM,
                tr("Предварительно агрегировать источники DISTINCT"),
                tr('После соединений вычисляются {0}; источники: {1}. Оценочный поток всех узлов плана содержит {2:,.0f} строк.', expressions, sources or tr('не определены'), estimated_rows_all),
                tr("Сначала сгруппируйте перечисленные дочерние таблицы по ключам "
                "соединения в отдельных CTE, затем присоедините компактные итоги. "
                "Не удаляйте DISTINCT без проверки эквивалентности."),
                tr("Сравните HashAggregate/Sort memory, временные блоки и Execution Time через EXPLAIN ANALYZE."),
            )
        )

    if tree.args.get("distinct") and joins:
        destination.append(
            StructuralRecommendation(
                RecommendationCategory.AGGREGATION,
                "distinct-masks-join-multiplication",
                RecommendationPriority.LOW,
                tr("Проверить DISTINCT после JOIN"),
                tr("SELECT DISTINCT может маскировать размножение строк соединением."),
                tr("Если нужны только факты существования связанных строк, рассмотрите EXISTS; иначе проверьте кардинальность JOIN."),
                tr("Сравните результаты через EXCEPT ALL и число строк до Unique/HashAggregate."),
            )
        )

    for node in nodes:
        if node.get("Node Type") not in {"Aggregate", "GroupAggregate"}:
            continue
        batches = int(node.get("HashAgg Batches", 1) or 1)
        disk_usage = int(node.get("Disk Usage", 0) or 0)
        if batches > 1 or disk_usage > 0:
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.AGGREGATION,
                    "aggregate-spill-to-disk",
                    RecommendationPriority.HIGH,
                    tr("Устранить сброс агрегации на диск"),
                    tr('Aggregate использовал {0} партий и {1:,} КиБ диска.', batches, disk_usage),
                    tr("Сократите вход до GROUP BY, проверьте лишние DISTINCT и только затем рассмотрите локальный work_mem."),
                    tr("Повторите EXPLAIN (ANALYZE, BUFFERS) и проверьте Disk Usage=0 и отсутствие временных блоков."),
                )
            )
            break


def _recommend_aggregate_join_fanout(
    destination, tree, joins, estimated_rows_all, exp
) -> bool:
    """Warn about several child streams being multiplied before aggregation.

    This is intentionally more specific than the general DISTINCT advice.  A
    query joining, for example, items, payments and shipments by order may
    multiply those rows with each other.  DISTINCT can hide that for counts,
    while SUM/AVG over the same joined stream can still be both slow and
    semantically inflated.
    """
    if len(joins) < 2 or estimated_rows_all < 10_000:
        return False

    joined_sources: dict[str, tuple[str, tuple[str, ...]]] = {}
    for join in joins:
        source = join.this
        if not isinstance(source, exp.Table):
            continue
        alias = source.alias_or_name
        label = (
            f"{source.db + '.' if source.db else ''}{source.name}"
            + (f" ({alias})" if alias != source.name else "")
        )
        keys = tuple(
            sorted(
                {
                    column.sql(dialect="postgres")
                    for column in (join.args.get("on") or exp.Null()).find_all(
                        exp.Column
                    )
                    if column.table == alias
                }
            )
        )
        joined_sources[alias] = (label, keys)

    aggregate_sources: set[str] = set()
    sensitive_aggregates: list[str] = []
    for aggregate in tree.find_all(exp.AggFunc):
        aliases = {
            column.table
            for column in aggregate.find_all(exp.Column)
            if column.table in joined_sources
        }
        aggregate_sources.update(aliases)
        if isinstance(aggregate, (exp.Sum, exp.Avg)):
            sensitive_aggregates.append(aggregate.sql(dialect="postgres"))

    affected = sorted(aggregate_sources)
    if len(affected) < 2 or not sensitive_aggregates:
        return False

    source_descriptions = []
    aggregation_steps = []
    for alias in affected:
        label, keys = joined_sources[alias]
        key_text = ", ".join(keys) if keys else tr("ключу соединения")
        source_descriptions.append(tr('{0} по {1}', label, key_text))
        aggregation_steps.append(tr('{0} по {1}', label, key_text))

    destination.append(
        StructuralRecommendation(
            RecommendationCategory.AGGREGATION,
            "aggregate-after-multiple-one-to-many-joins",
            RecommendationPriority.HIGH,
            tr("Устранить размножение строк до итоговой агрегации"),
            tr('Несколько дочерних потоков участвуют в агрегатах после общего JOIN: {0}. Поток плана содержит примерно {1:,.0f} строк. Выражения {2} могут суммировать повторённые строки; DISTINCT защищает только те агрегаты, где он указан явно.', '; '.join(source_descriptions), estimated_rows_all, ', '.join(sensitive_aggregates[:3])),
            tr('Сначала сформируйте отдельные CTE для дочерних источников ({0}), сократите каждый до требуемых ключей/итогов и только затем присоедините результаты к основной таблице. Для COUNT(DISTINCT ...) сохраните сами уникальные ключи, если итоговая группировка шире одного заказа.', '; '.join(aggregation_steps)),
            tr("Сначала зафиксируйте ожидаемую бизнес-семантику сумм: исходный запрос "
            "уже может завышать их из-за JOIN. Затем сравните итоги по нескольким "
            "заказам и группам и измерьте оба варианта через EXPLAIN ANALYZE."),
        )
    )
    return True


def _recommend_join_plan_fixes(destination, nodes) -> None:
    for node in nodes:
        node_type = str(node.get("Node Type") or "")
        rows = float(node.get("Actual Rows", node.get("Plan Rows", 0)) or 0)
        loops = float(node.get("Actual Loops", 1) or 1)
        if node_type == "Nested Loop" and rows * loops >= 100_000:
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.JOIN,
                    "large-nested-loop",
                    RecommendationPriority.MEDIUM,
                    tr("Проверить большой Nested Loop"),
                    tr('Узел Nested Loop обрабатывает примерно {0:,.0f} строк с учётом циклов.', rows * loops),
                    tr("Проверьте оценки кардинальности, статистику ANALYZE и доступность индекса на внутреннем ключе; не отключайте алгоритм планировщика глобально."),
                    tr("Сравните Actual Rows с Plan Rows и Execution Time после обновления статистики или изменения запроса."),
                )
            )
            break
        if node_type == "Hash" and int(node.get("Hash Batches", 1) or 1) > 1:
            batches = int(node.get("Hash Batches", 1))
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.JOIN,
                    "hash-join-multiple-batches",
                    RecommendationPriority.HIGH,
                    tr("Сократить разбиение Hash Join на партии"),
                    tr('Хеш-таблица соединения использовала {0} партий, что указывает на нехватку памяти или большой вход.', batches),
                    tr("Сократите вход фильтрами/предагрегацией; затем оцените локальное увеличение work_mem для этого отчёта."),
                    tr("Повторите EXPLAIN (ANALYZE, BUFFERS) и добейтесь Hash Batches=1 без ухудшения других запросов."),
                )
            )
            break


def _recommend_sort_fixes(destination, tree, nodes, exp) -> None:
    offset = tree.find(exp.Offset)
    if offset is not None:
        value = _integer_literal(offset.expression, exp)
        if value is not None and value >= 1_000:
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.SORT,
                    "large-offset-pagination",
                    RecommendationPriority.HIGH,
                    tr("Заменить большой OFFSET на keyset-пагинацию"),
                    tr('Запрос пропускает {0:,} уже найденных и отсортированных строк.', value),
                    tr("Передавайте последнее значение стабильного ORDER BY и фильтруйте следующую страницу сравнением по ключу."),
                    tr("Сравните Execution Time для первой и глубокой страницы; добавьте уникальный tie-breaker в ORDER BY."),
                )
            )

    for select in tree.find_all(exp.Select):
        if select is tree:
            continue
        if select.args.get("order") is not None and select.args.get("limit") is None:
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.SORT,
                    "subquery-order-without-limit",
                    RecommendationPriority.MEDIUM,
                    tr("Убрать ORDER BY из подзапроса без LIMIT"),
                    tr("Внутренняя сортировка не гарантирует порядок внешнего результата и может быть лишней."),
                    tr("Оставьте окончательный ORDER BY на внешнем уровне, если порядок действительно нужен."),
                    tr("Проверьте отсутствие внутреннего Sort в EXPLAIN и равенство мультимножества строк."),
                )
            )
            break

    for node in nodes:
        if node.get("Node Type") != "Sort":
            continue
        method = str(node.get("Sort Method") or "")
        space_type = str(node.get("Sort Space Type") or "")
        if "external" in method.lower() or space_type.lower() == "disk":
            destination.append(
                StructuralRecommendation(
                    RecommendationCategory.SORT,
                    "sort-spill-to-disk",
                    RecommendationPriority.HIGH,
                    tr("Устранить сброс сортировки на диск"),
                    tr('PostgreSQL сообщил Sort Method={0}, Sort Space Type={1}.', method or 'unknown', space_type or 'unknown'),
                    tr("Сначала сократите строки до сортировки; затем рассмотрите покрывающий порядок индекса или локальную настройку work_mem."),
                    tr("Повторите EXPLAIN (ANALYZE, BUFFERS) и убедитесь, что Sort Space Type стал Memory."),
                )
            )
            break


def _recommend_materialized_view(
    destination,
    tree,
    normalized_sql,
    physical_tables,
    joins,
    estimated_cost,
    predicted_time_ms,
    exp,
) -> None:
    has_aggregation = any(True for _ in tree.find_all(exp.AggFunc)) or any(
        select.args.get("group") is not None for select in tree.find_all(exp.Select)
    )
    expensive = estimated_cost >= 10_000 or (predicted_time_ms or 0) >= 100
    if not (has_aggregation and joins and len(physical_tables) >= 2 and expensive):
        return
    if _contains_volatile_function(tree, exp):
        return

    # A filtered report usually needs a parameterized summary rather than a
    # materialized copy of one concrete query. Do not emit the same generic
    # suggestion when the advisor cannot produce a directly usable definition.
    where = tree.find(exp.Where)
    if where is not None:
        return

    digest = hashlib.sha256(normalized_sql.encode()).hexdigest()[:10]
    view_name = f"pqo_summary_{digest}"
    suggested_sql = (
        f'CREATE MATERIALIZED VIEW "{view_name}" AS\n'
        f"{normalized_sql}\nWITH NO DATA;"
    )
    destination.append(
        StructuralRecommendation(
            RecommendationCategory.MATERIALIZED_VIEW,
            "expensive-summary-materialization",
            RecommendationPriority.MEDIUM,
            tr("Рассмотреть материализованное представление для сводного запроса"),
            tr('Агрегация соединяет {0} таблицы; Total Cost={1:,.2f}, прогноз={2:,.2f} мс.', len(physical_tables), estimated_cost, float(predicted_time_ms or 0)),
            tr("Используйте materialized view только для часто повторяемого и допустимо устаревающего отчёта; задайте расписание REFRESH."),
            tr("Измерьте чтение из представления, стоимость REFRESH, размер и допустимую задержку данных на отдельной копии БД."),
            suggested_sql,
        )
    )


def _physical_tables(tree, exp) -> set[tuple[str, str]]:
    cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    return {
        (table.db or "public", table.name)
        for table in tree.find_all(exp.Table)
        if table.name not in cte_names
    }


def _contains_wrapped_join_column(condition, exp) -> bool:
    wrappers = (exp.Cast, exp.Func)
    for column in condition.find_all(exp.Column):
        parent = column.parent
        while parent is not None and parent is not condition:
            if isinstance(parent, wrappers) and not isinstance(parent, exp.AggFunc):
                return True
            if isinstance(parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
                break
            parent = parent.parent
    return False


def _null_rejecting_columns(condition, alias: str, exp) -> set[str]:
    if any(isinstance(node, exp.Or) for node in condition.walk()):
        return set()
    result = set()
    comparisons = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike)
    for column in condition.find_all(exp.Column):
        if column.table != alias:
            continue
        parent = column.parent
        while parent is not None:
            if isinstance(parent, exp.Is):
                break
            if isinstance(parent, comparisons):
                result.add(column.name)
                break
            if parent is condition:
                break
            parent = parent.parent
    return result


def _flatten_and(node, exp):
    if isinstance(node, exp.And):
        return [*_flatten_and(node.this, exp), *_flatten_and(node.expression, exp)]
    return [node]


def _integer_literal(node, exp) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return int(node.this)
        except ValueError:
            return None
    return None


def _contains_volatile_function(tree, exp) -> bool:
    volatile = {"RANDOM", "NOW", "CLOCK_TIMESTAMP", "STATEMENT_TIMESTAMP"}
    for function in tree.find_all(exp.Func):
        name = str(getattr(function, "name", "") or function.key).upper()
        if name in volatile:
            return True
    return False


def _deduplicate(items: Sequence[StructuralRecommendation]):
    seen = set()
    for item in items:
        if item.rule_id not in seen:
            seen.add(item.rule_id)
            yield item
