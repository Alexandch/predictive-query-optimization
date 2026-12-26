"""Single-call application service combining XGBoost, DQN and persistence."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter
from typing import Callable

from .i18n import tr
from .calibration import CalibrationObservation, calibrate_query
from .config import DatabaseSettings
from .database_features import collect_database_features
from .dqn import dqn_action_encoding_version, predict_action_values
from .dqn_features import (
    collect_action_database_context,
    encode_action,
    encode_query_state,
    GENERIC_V3_ACTION_ENCODING,
)
from .explain import collect_explain
from .index_actions import IndexAction, IndexActionKind, generate_index_actions
from .prediction import QueryTimePrediction, model_error_mae_ms, unseen_template_evaluation
from .recommendation import IndexRecommendation
from .repository import save_analysis, save_optimization_result
from .sql_features import extract_sql_features
from .strategy import build_strategy_features, predict_strategy
from .structural_advisor import StructuralRecommendation, analyze_query_structure
from .structural_feedback import save_structural_recommendations
from .training import predict_query_time


@dataclass(frozen=True, slots=True)
class QueryAnalysis:
    prediction: QueryTimePrediction
    recommendation: IndexRecommendation | None
    recommendation_threshold_ms: float
    query_run_id: int | None
    strategy_prediction: dict | None = None
    structural_recommendations: tuple[StructuralRecommendation, ...] = ()
    calibration_observation: CalibrationObservation | None = None
    prediction_latency_ms: float | None = None
    analysis_latency_ms: float | None = None
    persistence_error: str | None = None


def analyze_query_adaptive(
    sql_text: str,
    xgboost_model_path: str | Path,
    dqn_model_path: str | Path,
    calibration_profile_path: str | Path,
    settings: DatabaseSettings | None = None,
    *,
    recommendation_threshold_ms: float = 50.0,
    persist: bool = True,
    strategy_model_path: str | Path | None = None,
    history_settings: DatabaseSettings | None = None,
) -> QueryAnalysis:
    """Measure, update the local profile, then return a calibrated analysis."""
    settings = settings or DatabaseSettings.from_env()
    calibration = calibrate_query(
        sql_text,
        xgboost_model_path,
        calibration_profile_path,
        settings,
    )
    analysis = analyze_query(
        sql_text,
        xgboost_model_path,
        dqn_model_path,
        settings,
        recommendation_threshold_ms=recommendation_threshold_ms,
        persist=persist,
        calibration_profile_path=calibration_profile_path,
        strategy_model_path=strategy_model_path,
        history_settings=history_settings,
    )
    return replace(
        analysis,
        calibration_observation=calibration.observation,
    )


def analyze_query(
    sql_text: str,
    xgboost_model_path: str | Path,
    dqn_model_path: str | Path,
    settings: DatabaseSettings | None = None,
    *,
    recommendation_threshold_ms: float = 50.0,
    persist: bool = True,
    calibration_profile_path: str | Path | None = None,
    strategy_model_path: str | Path | None = None,
    prediction_ready: Callable[[QueryTimePrediction, float], None] | None = None,
    history_settings: DatabaseSettings | None = None,
) -> QueryAnalysis:
    started = perf_counter()
    if recommendation_threshold_ms < 0:
        raise ValueError("recommendation_threshold_ms must be non-negative")
    settings = settings or DatabaseSettings.from_env()
    normalized_sql = sql_text.strip()
    sql_features = extract_sql_features(normalized_sql)
    estimated_plan = collect_explain(normalized_sql, settings=settings, analyze=False)
    database_features = collect_database_features(
        normalized_sql,
        estimated_plan.features.estimated_plan_rows,
        settings=settings,
    )
    feature_values = {
        **sql_features.as_dict(),
        **estimated_plan.features.as_dict(),
        **database_features.as_dict(),
    }
    predicted_time = predict_query_time(xgboost_model_path, feature_values)
    uncalibrated_time = predicted_time
    calibration_factor = 1.0
    calibration_sample_count = 0
    estimate_source = "ml"
    error_mae_ms = model_error_mae_ms(xgboost_model_path)
    error_source = tr("контрольная MAE модели") if error_mae_ms is not None else None
    if (
        calibration_profile_path is not None
        and Path(calibration_profile_path).is_file()
    ):
        from .calibration import (
            apply_calibration,
            factor_for_query,
            load_profile,
            query_specific_error_ms,
            validate_profile,
        )

        profile = load_profile(calibration_profile_path)
        validate_profile(profile, settings, xgboost_model_path)
        predicted_time = apply_calibration(predicted_time, profile, normalized_sql)
        calibration_factor = factor_for_query(
            profile, normalized_sql, uncalibrated_time
        )
        calibration_sample_count = profile.sample_count
        local_error = query_specific_error_ms(profile, normalized_sql)
        if local_error is not None:
            estimate_source = "exact_history"
            error_mae_ms = local_error
            error_source = tr("автокалибровка точного SQL")
        elif profile.improves_mae and profile.calibrated_mae_ms is not None:
            error_mae_ms = profile.calibrated_mae_ms
            error_source = (
                tr('локальная калибровка, {0} разных SQL', profile.unique_query_count)
            )
        if estimate_source == "ml" and calibration_factor != 1.0:
            estimate_source = "database_profile"
    prediction = QueryTimePrediction(
        sql_text=normalized_sql,
        predicted_time_ms=predicted_time,
        estimated_total_cost=estimated_plan.features.estimated_total_cost,
        estimated_plan_rows=estimated_plan.features.estimated_plan_rows,
        root_node_type=estimated_plan.features.root_node_type,
        plan_node_count=estimated_plan.features.node_count,
        uncalibrated_time_ms=uncalibrated_time,
        calibration_factor=calibration_factor,
        calibration_sample_count=calibration_sample_count,
        error_mae_ms=error_mae_ms,
        error_source=error_source,
        estimate_source=estimate_source,
        unseen_template_test=unseen_template_evaluation(xgboost_model_path),
    )
    prediction_latency_ms = (perf_counter() - started) * 1000
    if prediction_ready is not None:
        prediction_ready(prediction, prediction_latency_ms)
    structural_recommendations = analyze_query_structure(
        normalized_sql,
        plan_json=estimated_plan.plan_json,
        predicted_time_ms=predicted_time,
    )

    query_state = encode_query_state(feature_values)
    actions = None
    action_contexts = {}
    strategy_prediction = None
    if strategy_model_path is not None and Path(strategy_model_path).is_file():
        actions = generate_index_actions(
            normalized_sql,
            allowed_schemas=settings.allowed_schemas,
        )
        import psycopg

        with psycopg.connect(**settings.connection_kwargs()) as connection:
            action_contexts = {
                action: collect_action_database_context(
                    action, connection=connection
                )
                for action in actions[1:]
            }
        actions = (
            actions[0],
            *(
                action
                for action in actions[1:]
                if not action_contexts[action]["exact_index_exists"]
                and not action_contexts[action]["prefix_index_exists"]
            ),
        )
        eligible_index_count = sum(
            1 for action in actions if action.kind is IndexActionKind.CREATE
        )
        strategy_prediction = predict_strategy(
            strategy_model_path,
            build_strategy_features(
                normalized_sql,
                query_state,
                eligible_index_count,
            ),
        )

    recommendation = None
    if predicted_time >= recommendation_threshold_ms:
        actions = actions or generate_index_actions(
            normalized_sql, allowed_schemas=settings.allowed_schemas
        )
        encoding_version = dqn_action_encoding_version(dqn_model_path)
        encoded_actions = []
        for action in actions:
            database_context = None
            if encoding_version == GENERIC_V3_ACTION_ENCODING:
                database_context = action_contexts.get(action)
                if database_context is None:
                    database_context = collect_action_database_context(
                        action, settings=settings
                    )
            encoded_actions.append(
                encode_action(
                    action,
                    normalized_sql,
                    encoding_version=encoding_version,
                    database_context=database_context,
                )
            )
        values = predict_action_values(
            dqn_model_path,
            query_state,
            encoded_actions,
        )
        best_index = max(range(len(actions)), key=values.__getitem__)
        if best_index != 0 and values[best_index] <= 0:
            best_index = 0
        recommendation = IndexRecommendation(
            action=actions[best_index],
            predicted_reward=values[best_index],
            candidate_count=len(actions),
        )

    query_run_id = None
    persistence_error = None
    if persist and history_settings is not None:
        # Service writes are atomic and use a separate connection. A service
        # outage must not discard a completed source analysis or write to source.
        import psycopg
        try:
            with psycopg.connect(**history_settings.connection_kwargs()) as storage:
                storage.execute("SELECT set_config('statement_timeout','10000',true), set_config('lock_timeout','2000',true)")
                query_run_id=save_analysis(normalized_sql,estimated_plan.plan_json,sql_features,
                    estimated_plan.features,database_features,settings=history_settings,
                    source='application',connection=storage,target_settings=settings)
                save_optimization_result(query_run_id,predicted_time,recommendation,
                    settings=history_settings,connection=storage)
                if structural_recommendations:
                    structural_recommendations=save_structural_recommendations(query_run_id,
                        structural_recommendations,settings=history_settings,connection=storage)
        except Exception as exc:
            query_run_id=None
            structural_recommendations=tuple(replace(item,recommendation_id=None)
                                               for item in structural_recommendations)
            persistence_error=f'{type(exc).__name__}: {exc}'
    elif persist:
        query_run_id = save_analysis(
            normalized_sql,
            estimated_plan.plan_json,
            sql_features,
            estimated_plan.features,
            database_features,
            settings=settings,
            source="application",
        )
        save_optimization_result(
            query_run_id,
            predicted_time,
            recommendation,
            settings=settings,
        )
        if structural_recommendations:
            structural_recommendations = save_structural_recommendations(
                query_run_id,
                structural_recommendations,
                settings=settings,
            )

    return QueryAnalysis(
        prediction=prediction,
        recommendation=recommendation,
        recommendation_threshold_ms=recommendation_threshold_ms,
        query_run_id=query_run_id,
        strategy_prediction=strategy_prediction,
        structural_recommendations=structural_recommendations,
        prediction_latency_ms=prediction_latency_ms,
        analysis_latency_ms=(perf_counter() - started) * 1000,
        persistence_error=persistence_error,
    )
