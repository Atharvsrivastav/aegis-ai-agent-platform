"""Service layer for datasets, reproducible evaluation runs, and failure analytics."""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case as sa_case
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings
from app.evaluations.deterministic import DeterministicAssertions, evaluate_deterministic
from app.evaluations.judge import JudgeOutcome, run_llm_judge
from app.evaluations.taxonomy import classify_failure
from app.models.evaluation import (
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
)
from app.models.observability import ExecutionTrace
from app.schemas.agent import AgentRunCreateRequest, AgentRunInput
from app.schemas.evaluation import (
    AgentEvaluationMetricsResponse,
    EvaluationCaseCreateRequest,
    EvaluationCaseUpdateRequest,
    EvaluationDatasetCreateRequest,
    EvaluationDatasetVersionRequest,
    EvaluationRunCreateRequest,
    EvaluatorConfig,
    FailureCategoryCount,
)
from app.services.agent_service import get_agent
from app.services.run_service import execute_agent_run

MAX_CASES_PER_EVAL_RUN = 50
_QUANTIZE_4 = Decimal("0.0001")
_QUANTIZE_6 = Decimal("0.000001")


class DatasetNotFoundError(Exception):
    """Raised when an EvaluationDataset does not exist."""


class DatasetConflictError(Exception):
    """Raised when a dataset name/version or case_key conflicts."""


class DatasetImmutableError(Exception):
    """Raised when attempting to mutate a dataset locked by an EvaluationRun."""


class EvaluationCaseNotFoundError(Exception):
    """Raised when an EvaluationCase does not exist."""


class EvaluationRunNotFoundError(Exception):
    """Raised when an EvaluationRun does not exist."""


class EvaluationRunActiveError(Exception):
    """Raised when attempting to recover an EvaluationRun that is not yet stale."""


def _lock_dataset_for_mutation(
    db: Session,
    dataset_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> EvaluationDataset:
    """Lock dataset row and reject mutations if locked or referenced by a run."""
    dataset = db.scalar(
        select(EvaluationDataset)
        .where(
            EvaluationDataset.id == dataset_id,
            EvaluationDataset.organization_id == organization_id,
        )
        .with_for_update()
    )
    if dataset is None:
        raise DatasetNotFoundError(f"EvaluationDataset '{dataset_id}' not found.")

    has_runs = (
        db.scalar(
            select(EvaluationRun.id)
            .where(
                EvaluationRun.dataset_id == dataset_id,
                EvaluationRun.organization_id == organization_id,
            )
            .limit(1)
        )
        is not None
    )
    if dataset.is_immutable or has_runs:
        raise DatasetImmutableError(
            f"EvaluationDataset '{dataset.name}' v{dataset.version} is immutable "
            "because it has been used in an evaluation run."
        )
    return dataset


def create_dataset(
    db: Session,
    payload: EvaluationDatasetCreateRequest,
    *,
    organization_id: uuid.UUID,
) -> EvaluationDataset:
    """Create version 1 of a new EvaluationDataset scoped to an organization."""
    dataset = EvaluationDataset(
        organization_id=organization_id,
        name=payload.name,
        version=1,
        description=payload.description,
        is_immutable=False,
    )
    db.add(dataset)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DatasetConflictError(
            f"EvaluationDataset '{payload.name}' v1 already exists."
        ) from exc
    db.refresh(dataset)
    return dataset


def create_dataset_version(
    db: Session,
    name: str,
    payload: EvaluationDatasetVersionRequest,
    *,
    organization_id: uuid.UUID,
) -> EvaluationDataset:
    """Create the next sequential version of an org-scoped EvaluationDataset."""
    latest = db.scalar(
        select(EvaluationDataset)
        .where(
            EvaluationDataset.organization_id == organization_id,
            EvaluationDataset.name == name,
        )
        .order_by(EvaluationDataset.version.desc())
        .limit(1)
    )
    if latest is None:
        raise DatasetNotFoundError(f"EvaluationDataset '{name}' not found.")

    new_version = latest.version + 1
    new_ds = EvaluationDataset(
        organization_id=organization_id,
        name=name,
        version=new_version,
        description=payload.description
        if payload.description is not None
        else latest.description,
        is_immutable=False,
    )
    db.add(new_ds)
    db.flush()

    if payload.copy_from_version is not None:
        source_ds = db.scalar(
            select(EvaluationDataset)
            .options(selectinload(EvaluationDataset.cases))
            .where(
                EvaluationDataset.organization_id == organization_id,
                EvaluationDataset.name == name,
                EvaluationDataset.version == payload.copy_from_version,
            )
        )
        if source_ds is None:
            db.rollback()
            raise DatasetNotFoundError(
                f"Source dataset '{name}' v{payload.copy_from_version} not found."
            )
        for src_case in source_ds.cases:
            db.add(
                EvaluationCase(
                    dataset_id=new_ds.id,
                    case_key=src_case.case_key,
                    input_prompt=src_case.input_prompt,
                    input_context=dict(src_case.input_context),
                    expected_output=(
                        dict(src_case.expected_output)
                        if src_case.expected_output is not None
                        else None
                    ),
                    assertions=dict(src_case.assertions),
                )
            )

    db.commit()
    db.refresh(new_ds)
    return new_ds


def get_dataset(
    db: Session,
    dataset_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> EvaluationDataset:
    """Fetch an organization-scoped EvaluationDataset with its cases."""
    dataset = db.scalar(
        select(EvaluationDataset)
        .options(selectinload(EvaluationDataset.cases))
        .where(
            EvaluationDataset.id == dataset_id,
            EvaluationDataset.organization_id == organization_id,
        )
    )
    if dataset is None:
        raise DatasetNotFoundError(f"EvaluationDataset '{dataset_id}' not found.")
    return dataset


def list_datasets(
    db: Session,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
    name: str | None = None,
) -> tuple[list[EvaluationDataset], int]:
    """List organization-scoped EvaluationDatasets with pagination."""
    count_stmt = (
        select(func.count())
        .select_from(EvaluationDataset)
        .where(EvaluationDataset.organization_id == organization_id)
    )
    items_stmt = (
        select(EvaluationDataset)
        .options(selectinload(EvaluationDataset.cases))
        .where(EvaluationDataset.organization_id == organization_id)
    )
    if name is not None:
        count_stmt = count_stmt.where(EvaluationDataset.name == name)
        items_stmt = items_stmt.where(EvaluationDataset.name == name)

    total: int = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(
            items_stmt.order_by(
                EvaluationDataset.name.asc(),
                EvaluationDataset.version.desc(),
            )
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def add_case(
    db: Session,
    dataset_id: uuid.UUID,
    payload: EvaluationCaseCreateRequest,
    *,
    organization_id: uuid.UUID,
) -> EvaluationCase:
    """Add a test case to a mutable org-owned EvaluationDataset."""
    _lock_dataset_for_mutation(db, dataset_id, organization_id=organization_id)
    case = EvaluationCase(
        dataset_id=dataset_id,
        case_key=payload.case_key,
        input_prompt=payload.input_prompt,
        input_context=payload.input_context,
        expected_output=payload.expected_output,
        assertions=payload.assertions.model_dump(mode="json"),
    )
    db.add(case)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DatasetConflictError(
            f"Case key '{payload.case_key}' already exists in dataset."
        ) from exc
    db.refresh(case)
    return case


def update_case(
    db: Session,
    dataset_id: uuid.UUID,
    case_id: uuid.UUID,
    payload: EvaluationCaseUpdateRequest,
    *,
    organization_id: uuid.UUID,
) -> EvaluationCase:
    """Update a test case in a mutable org-owned EvaluationDataset."""
    _lock_dataset_for_mutation(db, dataset_id, organization_id=organization_id)
    case = db.scalar(
        select(EvaluationCase).where(
            EvaluationCase.id == case_id,
            EvaluationCase.dataset_id == dataset_id,
        )
    )
    if case is None:
        raise EvaluationCaseNotFoundError(
            f"EvaluationCase '{case_id}' not found in dataset '{dataset_id}'."
        )

    if payload.input_prompt is not None:
        case.input_prompt = payload.input_prompt
    if payload.input_context is not None:
        case.input_context = payload.input_context
    if payload.expected_output is not None:
        case.expected_output = payload.expected_output
    if payload.assertions is not None:
        case.assertions = payload.assertions.model_dump(mode="json")

    db.commit()
    db.refresh(case)
    return case


def delete_case(
    db: Session,
    dataset_id: uuid.UUID,
    case_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> None:
    """Delete a test case from a mutable org-owned EvaluationDataset."""
    _lock_dataset_for_mutation(db, dataset_id, organization_id=organization_id)
    case = db.scalar(
        select(EvaluationCase).where(
            EvaluationCase.id == case_id,
            EvaluationCase.dataset_id == dataset_id,
        )
    )
    if case is None:
        raise EvaluationCaseNotFoundError(
            f"EvaluationCase '{case_id}' not found in dataset '{dataset_id}'."
        )
    db.delete(case)
    db.commit()


def list_cases(
    db: Session,
    dataset_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[EvaluationCase], int]:
    """List cases for an org-owned dataset with pagination."""
    get_dataset(db, dataset_id, organization_id=organization_id)
    total: int = (
        db.scalar(
            select(func.count())
            .select_from(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
        )
        or 0
    )
    items = list(
        db.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


async def run_evaluation_suite(
    db: Session,
    settings: Settings,
    payload: EvaluationRunCreateRequest,
    *,
    organization_id: uuid.UUID,
    existing_run_id: uuid.UUID | None = None,
    on_run_created: Callable[[uuid.UUID], None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> EvaluationRun:
    """Execute or resume a reproducible EvaluationRun with strict case isolation and budgets."""
    now_fn = clock or (lambda: datetime.now(UTC))
    agent = get_agent(db, payload.agent_id, organization_id=organization_id)

    dataset = db.scalar(
        select(EvaluationDataset)
        .options(selectinload(EvaluationDataset.cases))
        .where(
            EvaluationDataset.id == payload.dataset_id,
            EvaluationDataset.organization_id == organization_id,
        )
        .with_for_update()
    )
    if dataset is None:
        raise DatasetNotFoundError(
            f"EvaluationDataset '{payload.dataset_id}' not found."
        )

    cases = list(dataset.cases)
    if len(cases) == 0:
        raise ValueError("EvaluationDataset contains no cases.")
    if len(cases) > MAX_CASES_PER_EVAL_RUN:
        raise ValueError(
            f"EvaluationDataset exceeds maximum of {MAX_CASES_PER_EVAL_RUN} cases per run."
        )

    dataset.is_immutable = True
    cumulative_tokens = 0
    passed_count = 0
    failed_count = 0
    completed_count = 0
    currency_totals: dict[str, Decimal] = {}
    cases_to_run = cases

    if existing_run_id is not None:
        eval_run_opt = db.scalar(
            select(EvaluationRun)
            .where(
                EvaluationRun.id == existing_run_id,
                EvaluationRun.organization_id == organization_id,
            )
            .with_for_update()
        )
        if eval_run_opt is None:
            raise EvaluationRunNotFoundError(
                f"EvaluationRun '{existing_run_id}' not found."
            )
        eval_run = eval_run_opt
        if eval_run.status == "completed":
            return get_evaluation_run(db, eval_run.id, organization_id=organization_id)

        existing_results = list(
            db.scalars(
                select(EvaluationResult).where(
                    EvaluationResult.evaluation_run_id == eval_run.id
                )
            ).all()
        )
        executed_case_ids: set[uuid.UUID] = set()
        for res in existing_results:
            is_exec = res.agent_run_id is not None or bool(
                isinstance(res.details, dict) and res.details.get("executed") is True
            )
            if is_exec:
                executed_case_ids.add(res.case_id)
                completed_count += 1
                if res.passed:
                    passed_count += 1
                else:
                    failed_count += 1
            else:
                db.delete(res)

        cumulative_tokens = int(eval_run.total_tokens or 0)
        for item in eval_run.costs_by_currency or []:
            if isinstance(item, dict) and "currency" in item and "total_estimated_cost" in item:
                currency_totals[str(item["currency"])] = Decimal(
                    str(item["total_estimated_cost"])
                ).quantize(_QUANTIZE_6)

        eval_run.status = "running"
        eval_run.recovery_count = int(eval_run.recovery_count or 0) + 1
        eval_run.completed_at = None
        eval_run.error_message = None
        if eval_run.started_at is None:
            eval_run.started_at = _ensure_utc(now_fn())
        effective_config = (
            EvaluatorConfig.model_validate(eval_run.evaluator_config)
            if eval_run.evaluator_config
            else payload.evaluator_config
        )
        if eval_run.deadline_at is None:
            eval_run.deadline_at = _ensure_utc(eval_run.started_at) + timedelta(
                seconds=effective_config.suite_deadline_seconds
            )
        db.commit()
        db.refresh(eval_run)
        cases_to_run = [c for c in cases if c.id not in executed_case_ids]
    else:
        effective_config = payload.evaluator_config
        agent_snapshot = {
            "id": str(agent.id),
            "name": agent.name,
            "model_provider": agent.model_provider,
            "model_name": agent.model_name,
            "system_prompt": agent.system_prompt,
            "configuration": dict(agent.configuration),
        }
        eval_run = EvaluationRun(
            organization_id=organization_id,
            dataset_id=dataset.id,
            agent_id=agent.id,
            status="pending",
            dataset_version=dataset.version,
            agent_snapshot=agent_snapshot,
            evaluator_config=effective_config.model_dump(mode="json"),
            total_cases=len(cases),
        )
        db.add(eval_run)
        db.commit()
        db.refresh(eval_run)

        started_now = _ensure_utc(now_fn())
        eval_run.status = "running"
        eval_run.started_at = started_now
        eval_run.deadline_at = started_now + timedelta(
            seconds=effective_config.suite_deadline_seconds
        )
        db.commit()
        db.refresh(eval_run)
        if on_run_created is not None:
            on_run_created(eval_run.id)

    assert eval_run.deadline_at is not None
    suite_deadline_at = _ensure_utc(eval_run.deadline_at)
    token_budget = effective_config.suite_token_budget
    judge_cfg = effective_config.judge

    interrupted_reason: str | None = None
    interrupted_category: str | None = None
    suite_budget_exhausted = False

    def _sync_run_counters() -> None:
        eval_run.completed_cases = completed_count
        eval_run.passed_cases = passed_count
        eval_run.failed_cases = failed_count
        eval_run.pass_rate = round(passed_count / len(cases), 4)
        eval_run.total_tokens = cumulative_tokens
        eval_run.costs_by_currency = [
            {"currency": ccy, "total_estimated_cost": str(val)}
            for ccy, val in sorted(currency_totals.items())
        ]

    try:
        for case in cases_to_run:
            remaining_time = (suite_deadline_at - _ensure_utc(now_fn())).total_seconds()
            remaining_tokens = (
                token_budget - cumulative_tokens
                if token_budget is not None
                else None
            )

            if remaining_time <= 0:
                deadline_s = effective_config.suite_deadline_seconds
                interrupted_reason = f"Suite deadline of {deadline_s}s exceeded."
                interrupted_category = "timeout"
            elif suite_budget_exhausted or (
                remaining_tokens is not None and remaining_tokens <= 0
            ):
                interrupted_reason = (
                    f"Suite token budget of {token_budget} tokens exceeded."
                )
                interrupted_category = "budget_exceeded"

            if interrupted_reason is not None:
                failed_count += 1
                db.add(
                    EvaluationResult(
                        evaluation_run_id=eval_run.id,
                        case_id=case.id,
                        agent_run_id=None,
                        trace_id=None,
                        passed=False,
                        score=None,
                        failure_category=interrupted_category,
                        details={"reason": interrupted_reason, "executed": False},
                    )
                )
                _sync_run_counters()
                db.commit()
                continue

            # CRITICAL ISOLATION: Target agent receives ONLY input_prompt & input_context
            agent_run = await execute_agent_run(
                db,
                settings,
                AgentRunCreateRequest(
                    agent_id=agent.id,
                    input=AgentRunInput(
                        prompt=case.input_prompt,
                        context=dict(case.input_context),
                    ),
                ),
                organization_id=organization_id,
                timeout_override_seconds=remaining_time,
                max_total_tokens_override=remaining_tokens,
            )
            completed_count += 1

            trace = db.scalar(
                select(ExecutionTrace).where(ExecutionTrace.run_id == agent_run.id)
            )
            trace_id = trace.trace_id if trace is not None else None
            latency_ms = trace.duration_ms if trace is not None else 0.0
            run_tokens = trace.total_tokens if trace is not None else 0
            cumulative_tokens += run_tokens

            if trace is not None and trace.total_estimated_cost is not None:
                ccy = trace.currency
                currency_totals[ccy] = (
                    currency_totals.get(ccy, Decimal("0.000000"))
                    + trace.total_estimated_cost
                ).quantize(_QUANTIZE_6)

            assertions = DeterministicAssertions.model_validate(case.assertions or {})
            det_result = evaluate_deterministic(
                output=agent_run.output,
                expected_output=case.expected_output,
                assertions=assertions,
                latency_ms=latency_ms,
                total_tokens=run_tokens,
            )

            judge_outcome: JudgeOutcome | None = None
            judge_failed = False
            if judge_cfg.enabled and agent_run.status == "completed":
                judge_remaining_time = (
                    suite_deadline_at - _ensure_utc(now_fn())
                ).total_seconds()
                judge_remaining_tokens = (
                    token_budget - cumulative_tokens
                    if token_budget is not None
                    else None
                )
                if judge_remaining_time <= 0:
                    judge_failed = True
                    judge_outcome = JudgeOutcome(
                        succeeded=False,
                        error_message="Suite deadline exceeded before judge invocation.",
                    )
                    interrupted_reason = (
                        f"Suite deadline of {effective_config.suite_deadline_seconds}s exceeded."
                    )
                    interrupted_category = "timeout"
                elif judge_remaining_tokens is not None and judge_remaining_tokens <= 0:
                    judge_failed = True
                    judge_outcome = JudgeOutcome(
                        succeeded=False,
                        error_message="Suite token budget exhausted before judge invocation.",
                    )
                    suite_budget_exhausted = True
                else:
                    judge_outcome = await run_llm_judge(
                        settings=settings,
                        judge_config=judge_cfg,
                        input_prompt=case.input_prompt,
                        agent_output=agent_run.output,
                        expected_output=case.expected_output,
                        timeout_override_seconds=judge_remaining_time,
                        max_total_tokens_override=judge_remaining_tokens,
                    )
                    if judge_outcome.token_usage is not None:
                        cumulative_tokens += judge_outcome.token_usage.total_tokens
                    if not judge_outcome.succeeded:
                        judge_failed = True
                        err_lower = (judge_outcome.error_message or "").lower()
                        if (
                            token_budget is not None
                            and judge_remaining_tokens is not None
                            and judge_remaining_tokens <= judge_cfg.max_total_tokens
                            and ("budget" in err_lower or "limit" in err_lower)
                        ):
                            suite_budget_exhausted = True

            run_err_cat = (
                agent_run.error.get("category")
                if isinstance(agent_run.error, dict)
                else None
            )
            failure_cat = classify_failure(
                run_status=agent_run.status,
                run_error_category=run_err_cat,
                judge_failed=judge_failed,
                deterministic_passed=det_result.passed,
            )
            if (
                token_budget is not None
                and run_err_cat == "budget_exceeded"
                and remaining_tokens is not None
                and remaining_tokens
                <= int(
                    agent.configuration.get(
                        "max_total_tokens", settings.max_allowed_total_tokens
                    )
                )
            ):
                suite_budget_exhausted = True

            if agent_run.status != "completed" or judge_failed:
                case_passed = False
                case_score: Decimal | None = None
            elif judge_outcome is not None and judge_outcome.verdict is not None:
                case_passed = det_result.passed and judge_outcome.verdict.passed
                case_score = Decimal(str(judge_outcome.verdict.score)).quantize(
                    _QUANTIZE_4
                )
                if not case_passed and failure_cat is None:
                    failure_cat = "evaluator_assertion_failed"
            else:
                case_passed = det_result.passed
                case_score = det_result.score

            if case_passed:
                passed_count += 1
            else:
                failed_count += 1

            details: dict[str, Any] = {
                "executed": True,
                "agent_run_status": agent_run.status,
                "deterministic": det_result.model_dump(mode="json"),
            }
            if judge_outcome is not None:
                details["judge"] = judge_outcome.model_dump(mode="json")

            db.add(
                EvaluationResult(
                    evaluation_run_id=eval_run.id,
                    case_id=case.id,
                    agent_run_id=agent_run.id,
                    trace_id=trace_id,
                    passed=case_passed,
                    score=case_score,
                    failure_category=failure_cat,
                    details=details,
                )
            )
            _sync_run_counters()
            db.commit()
    except asyncio.CancelledError:
        db.rollback()
        _sync_run_counters()
        eval_run.status = "partial_failure" if completed_count > 0 else "failed"
        eval_run.error_message = "Evaluation run was cancelled."
        eval_run.completed_at = datetime.now(UTC)
        db.commit()
        raise
    except Exception as exc:
        db.rollback()
        _sync_run_counters()
        eval_run.status = "partial_failure" if completed_count > 0 else "failed"
        eval_run.error_message = f"Evaluation run interrupted ({type(exc).__name__})."
        eval_run.completed_at = datetime.now(UTC)
        db.commit()
        raise

    _sync_run_counters()
    eval_run.completed_at = datetime.now(UTC)

    if interrupted_reason is not None:
        eval_run.error_message = interrupted_reason
        if completed_count == 0:
            eval_run.status = (
                "timed_out" if interrupted_category == "timeout" else "failed"
            )
        else:
            eval_run.status = "partial_failure"
    else:
        eval_run.status = "completed"

    db.commit()
    db.refresh(eval_run)
    return eval_run


def recover_stale_evaluation_run(
    db: Session,
    run_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    stale_after_seconds: int = 300,
) -> EvaluationRun:
    """Idempotently finalize a stale pending/running EvaluationRun without duplicates."""
    eval_run = db.scalar(
        select(EvaluationRun)
        .where(
            EvaluationRun.id == run_id,
            EvaluationRun.organization_id == organization_id,
        )
        .with_for_update()
    )
    if eval_run is None:
        raise EvaluationRunNotFoundError(f"EvaluationRun '{run_id}' not found.")

    if eval_run.status not in {"pending", "running"}:
        return get_evaluation_run(db, run_id, organization_id=organization_id)

    now = datetime.now(UTC)
    ref_time = eval_run.started_at or eval_run.created_at
    if ref_time.tzinfo is None:
        ref_time = ref_time.replace(tzinfo=UTC)
    if (now - ref_time) < timedelta(seconds=stale_after_seconds):
        raise EvaluationRunActiveError(
            f"EvaluationRun '{run_id}' is still within the active window "
            f"({stale_after_seconds}s)."
        )

    dataset = db.scalar(
        select(EvaluationDataset)
        .options(selectinload(EvaluationDataset.cases))
        .where(EvaluationDataset.id == eval_run.dataset_id)
    )
    existing_results = list(
        db.scalars(
            select(EvaluationResult).where(
                EvaluationResult.evaluation_run_id == eval_run.id
            )
        ).all()
    )
    existing_case_ids = {res.case_id for res in existing_results}

    if dataset is not None:
        for case in dataset.cases:
            if case.id not in existing_case_ids:
                db.add(
                    EvaluationResult(
                        evaluation_run_id=eval_run.id,
                        case_id=case.id,
                        agent_run_id=None,
                        trace_id=None,
                        passed=False,
                        score=None,
                        failure_category="internal_error",
                        details={
                            "reason": (
                                "Evaluation interrupted before case completed "
                                "(stale run finalized)."
                            ),
                            "executed": False,
                        },
                    )
                )
        db.flush()

    all_results = list(
        db.scalars(
            select(EvaluationResult).where(
                EvaluationResult.evaluation_run_id == eval_run.id
            )
        ).all()
    )
    executed_count = sum(1 for r in all_results if r.agent_run_id is not None)
    passed_count = sum(1 for r in all_results if r.passed)
    failed_count = len(all_results) - passed_count
    denom = eval_run.total_cases if eval_run.total_cases > 0 else len(all_results)

    eval_run.completed_cases = executed_count
    eval_run.passed_cases = passed_count
    eval_run.failed_cases = failed_count
    eval_run.pass_rate = round(passed_count / denom, 4) if denom > 0 else 0.0
    eval_run.status = "partial_failure" if executed_count > 0 else "failed"
    eval_run.error_message = "Finalized stale interrupted evaluation run."
    eval_run.completed_at = now

    db.commit()
    return get_evaluation_run(db, run_id, organization_id=organization_id)


def get_evaluation_run(
    db: Session,
    run_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> EvaluationRun:
    """Fetch an organization-scoped EvaluationRun with its results."""
    run = db.scalar(
        select(EvaluationRun)
        .options(selectinload(EvaluationRun.results))
        .where(
            EvaluationRun.id == run_id,
            EvaluationRun.organization_id == organization_id,
        )
    )
    if run is None:
        raise EvaluationRunNotFoundError(f"EvaluationRun '{run_id}' not found.")
    return run


def list_evaluation_runs(
    db: Session,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
    agent_id: uuid.UUID | None = None,
    dataset_id: uuid.UUID | None = None,
) -> tuple[list[EvaluationRun], int]:
    """List organization-scoped EvaluationRuns with pagination and optional filters."""
    count_stmt = (
        select(func.count())
        .select_from(EvaluationRun)
        .where(EvaluationRun.organization_id == organization_id)
    )
    items_stmt = select(EvaluationRun).where(
        EvaluationRun.organization_id == organization_id
    )
    if agent_id is not None:
        count_stmt = count_stmt.where(EvaluationRun.agent_id == agent_id)
        items_stmt = items_stmt.where(EvaluationRun.agent_id == agent_id)
    if dataset_id is not None:
        count_stmt = count_stmt.where(EvaluationRun.dataset_id == dataset_id)
        items_stmt = items_stmt.where(EvaluationRun.dataset_id == dataset_id)

    total: int = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(
            items_stmt.order_by(EvaluationRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def get_agent_evaluation_metrics(
    db: Session,
    agent_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> AgentEvaluationMetricsResponse:
    """Aggregate evaluation pass rates, scores, and failure taxonomy for an org agent."""
    get_agent(db, agent_id, organization_id=organization_id)

    run_count: int = (
        db.scalar(
            select(func.count())
            .select_from(EvaluationRun)
            .where(
                EvaluationRun.agent_id == agent_id,
                EvaluationRun.organization_id == organization_id,
            )
        )
        or 0
    )

    agg_row = db.execute(
        select(
            func.count(EvaluationResult.id),
            func.coalesce(
                func.sum(sa_case((EvaluationResult.passed.is_(True), 1), else_=0)),
                0,
            ),
            func.avg(EvaluationResult.score),
        )
        .select_from(EvaluationResult)
        .join(
            EvaluationRun,
            EvaluationResult.evaluation_run_id == EvaluationRun.id,
        )
        .where(
            EvaluationRun.agent_id == agent_id,
            EvaluationRun.organization_id == organization_id,
        )
    ).one()

    total_cases = int(agg_row[0] or 0)
    passed_cases = int(agg_row[1] or 0)
    avg_score_raw = agg_row[2]

    failure_rows = db.execute(
        select(
            EvaluationResult.failure_category,
            func.count(EvaluationResult.id),
        )
        .select_from(EvaluationResult)
        .join(
            EvaluationRun,
            EvaluationResult.evaluation_run_id == EvaluationRun.id,
        )
        .where(
            EvaluationRun.agent_id == agent_id,
            EvaluationRun.organization_id == organization_id,
            EvaluationResult.failure_category.is_not(None),
        )
        .group_by(EvaluationResult.failure_category)
        .order_by(func.count(EvaluationResult.id).desc())
    ).all()

    return AgentEvaluationMetricsResponse(
        agent_id=agent_id,
        total_evaluation_runs=run_count,
        total_cases_evaluated=total_cases,
        passed_cases=passed_cases,
        failed_cases=total_cases - passed_cases,
        pass_rate=round(passed_cases / total_cases, 4) if total_cases > 0 else 0.0,
        avg_score=(
            Decimal(str(avg_score_raw)).quantize(_QUANTIZE_4)
            if avg_score_raw is not None
            else None
        ),
        failure_breakdown=[
            FailureCategoryCount(failure_category=str(r[0]), count=int(r[1] or 0))
            for r in failure_rows
        ],
    )
