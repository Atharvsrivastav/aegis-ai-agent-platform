"""Reproducible synthetic load-test script for durable job orchestration.

Usage:
    cd backend
    uv run python scripts/load_test_orchestration.py --jobs 100 --workers 4

Note: Measures synthetic queue enqueueing and SKIP LOCKED / worker claiming
throughput against the configured DATABASE_URL (not production LLM throughput).
"""

import argparse
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.core.config import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import claim_next_jobs, complete_job, enqueue_job
from app.orchestration.schemas import JobSubmitRequest


def run_synthetic_benchmark(num_jobs: int, num_workers: int) -> None:
    """Measure synthetic enqueue and concurrent claim/complete throughput."""
    settings = get_settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    agent_id = uuid.uuid4()
    created_ids: list[uuid.UUID] = []

    try:
        t0 = time.perf_counter()
        with session_factory() as db:
            for i in range(num_jobs):
                job, _ = enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_id), "prompt": f"bench-{i}"},
                    ),
                )
                created_ids.append(job.id)
        enqueue_elapsed = time.perf_counter() - t0

        t1 = time.perf_counter()

        def _worker_loop(wid: str) -> int:
            processed = 0
            while True:
                with session_factory() as wdb:
                    claimed = claim_next_jobs(wdb, worker_id=wid, limit=5)
                    if not claimed:
                        return processed
                    for job in claimed:
                        complete_job(wdb, job_id=job.id, worker_id=wid)
                        processed += 1

        with ThreadPoolExecutor(max_workers=num_workers) as pool:
            counts = list(pool.map(_worker_loop, [f"bench-w{i}" for i in range(num_workers)]))
        claim_elapsed = time.perf_counter() - t1

        total_done = sum(counts)
        print(
            f"[SYNTHETIC BENCHMARK] jobs={num_jobs} workers={num_workers} "
            f"dialect={engine.dialect.name}"
        )
        print(
            f"  enqueue: {num_jobs / enqueue_elapsed:.1f} jobs/sec "
            f"({enqueue_elapsed:.3f}s)"
        )
        print(
            f"  claim+complete: {total_done / claim_elapsed:.1f} jobs/sec "
            f"({claim_elapsed:.3f}s, total_done={total_done})"
        )
    finally:
        with session_factory() as db:
            db.query(ExecutionJob).filter(ExecutionJob.id.in_(created_ids)).delete(
                synchronize_session=False
            )
            db.commit()
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AEGIS synthetic orchestration load test.")
    parser.add_argument("--jobs", type=int, default=50)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    run_synthetic_benchmark(args.jobs, args.workers)
