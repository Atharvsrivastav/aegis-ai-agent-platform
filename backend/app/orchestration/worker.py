"""Standalone durable background worker for AEGIS ExecutionJobs."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import (
    configure_logging,
    job_id_var,
    organization_id_var,
    worker_id_var,
)
from app.db.session import (
    check_database_connection,
    create_db_engine,
    create_session_factory,
)
from app.orchestration.cancellation import finalize_cancelled_job
from app.orchestration.handlers import HandlerOutcome, get_registered_handler
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import (
    claim_next_jobs,
    complete_job,
    fail_or_retry_job,
    get_job_lease_token,
    mark_worker_stopped,
    renew_lease,
    upsert_worker_heartbeat,
)
from app.orchestration.recovery import recover_expired_leases
from app.orchestration.retry import RetryPolicy, classify_exception

logger = logging.getLogger(__name__)


def _default_worker_id() -> str:
    return f"worker-{socket.gethostname()}-{os.getpid()}"


@dataclass(frozen=True)
class WorkerConfig:
    """Configuration for a DurableWorker instance."""

    worker_id: str = field(default_factory=_default_worker_id)
    poll_interval_seconds: float = 1.0
    max_concurrent_jobs: int = 4
    max_concurrent_jobs_per_org: int = 2
    lease_duration_seconds: int = 60
    heartbeat_interval_seconds: float = 15.0
    lease_recovery_interval_seconds: float = 30.0
    shutdown_grace_seconds: float = 30.0
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)

    def __post_init__(self) -> None:
        if self.heartbeat_interval_seconds >= self.lease_duration_seconds:
            raise ValueError(
                "heartbeat_interval_seconds must be less than lease_duration_seconds."
            )
        if self.max_concurrent_jobs < 1:
            raise ValueError("max_concurrent_jobs must be >= 1.")
        if self.max_concurrent_jobs_per_org < 1:
            raise ValueError("max_concurrent_jobs_per_org must be >= 1.")


class DurableWorker:
    """Asynchronous PostgreSQL-backed worker with leases, heartbeats, and graceful shutdown."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        config: WorkerConfig | None = None,
        *,
        exec_session_factory: sessionmaker[Session] | None = None,
        reaper_session_factory: sessionmaker[Session] | None = None,
        use_db_principal: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._exec_session_factory = exec_session_factory or session_factory
        self._reaper_session_factory = reaper_session_factory
        self._use_db_principal = use_db_principal
        self._settings = settings
        self.config = config or WorkerConfig()
        self._semaphore = asyncio.Semaphore(self.config.max_concurrent_jobs)
        self._active_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._shutdown_event = asyncio.Event()
        self._last_recovery_mono: float = 0.0

    def request_shutdown(self) -> None:
        """Signal the worker to stop claiming new jobs and drain active work."""
        self._shutdown_event.set()

    async def run_once(self) -> int:
        """Run one recovery + claim cycle; returns number of jobs dispatched."""
        now_mono = time.monotonic()
        if (
            self._last_recovery_mono == 0.0
            or (now_mono - self._last_recovery_mono)
            >= self.config.lease_recovery_interval_seconds
        ):
            self._last_recovery_mono = now_mono
            if self._reaper_session_factory is not None:
                with self._reaper_session_factory() as rec_db:
                    recovered = recover_expired_leases(
                        rec_db,
                        retry_policy=self.config.retry_policy,
                        use_db_principal=self._use_db_principal,
                    )
                    if recovered:
                        logger.warning(
                            "Recovered %d expired job lease(s).",
                            len(recovered),
                        )
            elif not self._use_db_principal:
                with self._session_factory() as rec_db:
                    recovered = recover_expired_leases(
                        rec_db,
                        retry_policy=self.config.retry_policy,
                    )
                    if recovered:
                        logger.warning(
                            "Recovered %d expired job lease(s).",
                            len(recovered),
                        )

        if self._shutdown_event.is_set():
            return 0

        with self._session_factory() as hb_db:
            upsert_worker_heartbeat(
                hb_db,
                worker_id=self.config.worker_id,
                active_jobs=len(self._active_tasks),
                max_concurrent_jobs=self.config.max_concurrent_jobs,
                status="running",
                use_db_principal=self._use_db_principal,
            )

        available = self.config.max_concurrent_jobs - len(self._active_tasks)
        if available <= 0:
            return 0

        with self._session_factory() as claim_db:
            claimed = claim_next_jobs(
                claim_db,
                worker_id=self.config.worker_id,
                limit=available,
                lease_duration_seconds=self.config.lease_duration_seconds,
                max_concurrent_jobs_per_org=self.config.max_concurrent_jobs_per_org,
                use_db_principal=self._use_db_principal,
            )

        for job in claimed:
            job_id = job.id
            task = asyncio.create_task(self._execute_claimed_job(job))
            self._active_tasks[job_id] = task

            def _cleanup(_done_task: asyncio.Task[None], jid: uuid.UUID = job_id) -> None:
                self._active_tasks.pop(jid, None)

            task.add_done_callback(_cleanup)
        return len(claimed)

    async def _heartbeat_loop(
        self,
        job_id: uuid.UUID,
        lease_token: str | None,
        target_task: asyncio.Task[HandlerOutcome],
        cancel_flag: dict[str, bool],
    ) -> None:
        """Periodically renew job lease and poll cooperative cancellation."""
        while not target_task.done():
            await asyncio.sleep(self.config.heartbeat_interval_seconds)
            if target_task.done():
                break
            with self._session_factory() as hb_db:
                lease_valid, cancel_requested = renew_lease(
                    hb_db,
                    job_id=job_id,
                    worker_id=self.config.worker_id,
                    lease_duration_seconds=self.config.lease_duration_seconds,
                    lease_token=lease_token,
                    use_db_principal=self._use_db_principal,
                )
            if not lease_valid:
                logger.warning(
                    "Worker '%s' lost lease on job '%s'; cancelling local execution.",
                    self.config.worker_id,
                    job_id,
                )
                cancel_flag["lease_lost"] = True
                target_task.cancel()
                return
            if cancel_requested:
                logger.info(
                    "Cancellation requested for job '%s'; cancelling local task.",
                    job_id,
                )
                cancel_flag["cancelled"] = True
                target_task.cancel()
                return

    async def _execute_claimed_job(self, job: ExecutionJob) -> None:
        """Execute a single claimed job inside an isolated DB session with lease renewal."""
        w_tok = worker_id_var.set(self.config.worker_id)
        j_tok = job_id_var.set(str(job.id))
        o_tok = organization_id_var.set(str(job.organization_id))
        try:
            await self._execute_claimed_job_inner(job)
        finally:
            organization_id_var.reset(o_tok)
            job_id_var.reset(j_tok)
            worker_id_var.reset(w_tok)

    async def _execute_claimed_job_inner(self, job: ExecutionJob) -> None:
        lease_token = get_job_lease_token(job)
        if self._use_db_principal:
            job._queue_session_factory = self._session_factory  # type: ignore[attr-defined]
        async with self._semaphore:
            handler = get_registered_handler(job.job_type)
            if handler is None:
                with self._session_factory() as err_db:
                    fail_or_retry_job(
                        err_db,
                        job_id=job.id,
                        worker_id=self.config.worker_id,
                        error_category="permanent_failure",
                        error_message=f"Unsupported job_type '{job.job_type}'.",
                        retry_policy=self.config.retry_policy,
                        lease_token=lease_token,
                        use_db_principal=self._use_db_principal,
                        attempts=job.attempts,
                        max_attempts=job.max_attempts,
                    )
                return

            cancel_flag = {"cancelled": False, "lease_lost": False}
            with self._exec_session_factory() as exec_db:
                exec_db.info["organization_id"] = str(job.organization_id)
                if (
                    exec_db.in_transaction()
                    and exec_db.bind is not None
                    and exec_db.bind.dialect.name == "postgresql"
                ):
                    exec_db.execute(
                        text("SELECT set_config('app.current_organization_id', :org_id, true)"),
                        {"org_id": str(job.organization_id)},
                    )
                handler_task = asyncio.create_task(
                    handler(exec_db, self._settings, job)
                )
                hb_task = asyncio.create_task(
                    self._heartbeat_loop(job.id, lease_token, handler_task, cancel_flag)
                )
                try:
                    outcome = await handler_task
                except asyncio.CancelledError:
                    exec_db.info.pop("organization_id", None)
                    with self._session_factory() as cancel_db:
                        if cancel_flag["lease_lost"]:
                            return
                        if cancel_flag["cancelled"]:
                            finalize_cancelled_job(
                                cancel_db,
                                job_id=job.id,
                                worker_id=self.config.worker_id,
                                lease_token=lease_token,
                                use_db_principal=self._use_db_principal,
                            )
                            return
                        # Worker shutdown interrupted execution before completion
                        fail_or_retry_job(
                            cancel_db,
                            job_id=job.id,
                            worker_id=self.config.worker_id,
                            error_category="worker_interrupted",
                            error_message="Worker shutdown interrupted active job.",
                            retry_policy=self.config.retry_policy,
                            lease_token=lease_token,
                            use_db_principal=self._use_db_principal,
                            attempts=job.attempts,
                            max_attempts=job.max_attempts,
                        )
                        return
                except Exception as exc:
                    category = classify_exception(exc)
                    with self._session_factory() as err_db:
                        fail_or_retry_job(
                            err_db,
                            job_id=job.id,
                            worker_id=self.config.worker_id,
                            error_category=category,
                            error_message=(
                                f"Job execution failed unexpectedly ({type(exc).__name__})."
                            ),
                            retry_policy=self.config.retry_policy,
                            lease_token=lease_token,
                            use_db_principal=self._use_db_principal,
                            attempts=job.attempts,
                            max_attempts=job.max_attempts,
                        )
                    return
                finally:
                    exec_db.info.pop("organization_id", None)
                    hb_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await hb_task

            if cancel_flag["lease_lost"]:
                return

            with self._session_factory() as finish_db:
                if cancel_flag["cancelled"]:
                    finalize_cancelled_job(
                        finish_db,
                        job_id=job.id,
                        worker_id=self.config.worker_id,
                        lease_token=lease_token,
                        use_db_principal=self._use_db_principal,
                        result_reference=outcome.result_reference,
                    )
                    return

                if outcome.succeeded:
                    saved = complete_job(
                        finish_db,
                        job_id=job.id,
                        worker_id=self.config.worker_id,
                        lease_token=lease_token,
                        use_db_principal=self._use_db_principal,
                        result_reference=outcome.result_reference,
                    )
                    if saved:
                        logger.info(
                            "Job completed: job_id=%s job_type=%s worker_id=%s ref=%s",
                            job.id,
                            job.job_type,
                            self.config.worker_id,
                            outcome.result_reference,
                        )
                    else:
                        logger.warning(
                            "Worker '%s' skipped completion for job '%s' (ownership lost).",
                            self.config.worker_id,
                            job.id,
                        )
                else:
                    next_status = fail_or_retry_job(
                        finish_db,
                        job_id=job.id,
                        worker_id=self.config.worker_id,
                        error_category=outcome.error_category or "permanent_failure",
                        error_message=outcome.error_message or "Job execution failed.",
                        retry_policy=self.config.retry_policy,
                        lease_token=lease_token,
                        use_db_principal=self._use_db_principal,
                        attempts=job.attempts,
                        max_attempts=job.max_attempts,
                        result_reference=outcome.result_reference,
                    )
                    logger.warning(
                        "Job failed/retried: job_id=%s job_type=%s worker_id=%s "
                        "next_status=%s error_category=%s",
                        job.id,
                        job.job_type,
                        self.config.worker_id,
                        next_status,
                        outcome.error_category,
                    )

    async def run(self) -> None:
        """Run the worker polling loop until shutdown is requested."""
        logger.info(
            "Starting DurableWorker '%s' (max_concurrent=%d, lease=%ds).",
            self.config.worker_id,
            self.config.max_concurrent_jobs,
            self.config.lease_duration_seconds,
        )
        while not self._shutdown_event.is_set():
            try:
                dispatched = await self.run_once()
            except Exception as exc:
                logger.exception("Worker poll cycle failed (%s).", type(exc).__name__)
                dispatched = 0

            if self._shutdown_event.is_set():
                break

            if dispatched == 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._shutdown_event.wait(),
                        timeout=self.config.poll_interval_seconds,
                    )

        await self.shutdown()

    async def shutdown(self) -> None:
        """Drain active tasks up to shutdown_grace_seconds, then cancel remaining."""
        if self._active_tasks:
            pending = list(self._active_tasks.values())
            logger.info(
                "Worker '%s' draining %d active task(s) (grace=%ss).",
                self.config.worker_id,
                len(pending),
                self.config.shutdown_grace_seconds,
            )
            done, still_running = await asyncio.wait(
                pending,
                timeout=self.config.shutdown_grace_seconds,
            )
            _ = done
            if still_running:
                for task in still_running:
                    task.cancel()
                await asyncio.gather(*still_running, return_exceptions=True)

        with self._session_factory() as hb_db:
            mark_worker_stopped(
                hb_db,
                worker_id=self.config.worker_id,
                use_db_principal=self._use_db_principal,
            )


def _install_signal_handlers(worker: DurableWorker) -> None:
    def _handle_sig(_signum: int, _frame: object) -> None:
        worker.request_shutdown()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, _handle_sig)


def main() -> None:
    """CLI entrypoint: `uv run python -m app.orchestration.worker`."""
    settings = get_settings()
    configure_logging(settings)

    require_db_id = settings.worker_require_db_identity or settings.environment in {
        "staging",
        "production",
    }
    if require_db_id:
        if (
            not settings.worker_queue_database_url
            or not settings.worker_exec_database_url
            or not settings.reaper_database_url
        ):
            raise SystemExit(
                "DurableWorker startup failed: WORKER_QUEUE_DATABASE_URL, "
                "WORKER_EXEC_DATABASE_URL, and REAPER_DATABASE_URL must be explicitly configured."
            )
        worker_urls = {
            settings.worker_queue_database_url,
            settings.worker_exec_database_url,
            settings.reaper_database_url,
        }
        if len(worker_urls) < 3:
            raise SystemExit(
                "DurableWorker startup failed: worker queue, execution, and reaper "
                "database URLs must use distinct database identities."
            )
        if settings.database_url in worker_urls:
            raise SystemExit(
                "DurableWorker startup failed: worker queue, execution, and reaper "
                "database URLs must be distinct from DATABASE_URL."
            )

    use_db_principal = bool(settings.worker_queue_database_url)
    queue_settings = (
        settings.model_copy(update={"database_url": settings.worker_queue_database_url})
        if settings.worker_queue_database_url
        else settings
    )
    exec_settings = (
        settings.model_copy(update={"database_url": settings.worker_exec_database_url})
        if settings.worker_exec_database_url
        else settings
    )
    queue_engine = create_db_engine(queue_settings)
    exec_engine = (
        create_db_engine(exec_settings)
        if settings.worker_exec_database_url
        else queue_engine
    )
    reaper_engine = (
        create_db_engine(
            settings.model_copy(update={"database_url": settings.reaper_database_url})
        )
        if settings.reaper_database_url
        else None
    )

    unreachable: list[str] = []
    if not check_database_connection(queue_engine):
        unreachable.append("queue")
    if exec_engine is not queue_engine and not check_database_connection(exec_engine):
        unreachable.append("execution")
    if reaper_engine is not None and not check_database_connection(reaper_engine):
        unreachable.append("reaper")
    if unreachable:
        queue_engine.dispose()
        if exec_engine is not queue_engine:
            exec_engine.dispose()
        if reaper_engine is not None:
            reaper_engine.dispose()
        raise SystemExit(
            f"DurableWorker startup failed: PostgreSQL database unreachable "
            f"({', '.join(unreachable)})."
        )

    queue_factory = create_session_factory(queue_engine)
    exec_factory = (
        create_session_factory(exec_engine) if exec_engine is not queue_engine else queue_factory
    )
    reaper_factory = (
        create_session_factory(reaper_engine) if reaper_engine is not None else None
    )
    config = WorkerConfig(
        worker_id=settings.worker_id or _default_worker_id(),
        poll_interval_seconds=settings.worker_poll_interval_seconds,
        max_concurrent_jobs=settings.worker_max_concurrent_jobs,
        max_concurrent_jobs_per_org=settings.worker_max_concurrent_jobs_per_org,
        lease_duration_seconds=settings.worker_lease_duration_seconds,
        heartbeat_interval_seconds=settings.worker_heartbeat_interval_seconds,
        shutdown_grace_seconds=settings.worker_shutdown_grace_seconds,
        retry_policy=RetryPolicy(
            base_delay_seconds=settings.job_retry_base_delay_seconds,
            max_delay_seconds=settings.job_retry_max_delay_seconds,
        ),
    )
    worker = DurableWorker(
        queue_factory,
        settings,
        config=config,
        exec_session_factory=exec_factory,
        reaper_session_factory=reaper_factory,
        use_db_principal=use_db_principal,
    )
    _install_signal_handlers(worker)
    try:
        asyncio.run(worker.run())
    finally:
        queue_engine.dispose()
        if exec_engine is not queue_engine:
            exec_engine.dispose()
        if reaper_engine is not None:
            reaper_engine.dispose()


if __name__ == "__main__":
    main()
