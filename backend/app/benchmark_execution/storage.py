"""Trusted CLI-only persistence. The admin API never accepts uploaded reports."""
from uuid import UUID

from app.core.models import BenchmarkRun


def save_run(db, report):
    run_id = str(UUID(report["run_id"]))
    existing = db.get(BenchmarkRun, run_id)
    if existing is not None:
        if existing.report != report:
            raise ValueError("benchmark run ID already exists with different content")
        return existing
    run = BenchmarkRun(id=run_id, dataset_id=report["dataset_id"],
                       dataset_sha256=report["dataset_sha256"], mode=report["mode"],
                       git_sha=report["git_sha"], report=report)
    db.add(run)
    db.commit()
    return run
