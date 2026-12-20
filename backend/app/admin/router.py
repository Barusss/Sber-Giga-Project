"""Protected admin API endpoints."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.access import require_admin
from app.admin.health import build_admin_health
from app.core.db import get_db
from app.core.models import BenchmarkRun

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/health")
def health(db: Session = Depends(get_db)):
    return build_admin_health(db)


@router.get("/benchmarks")
def benchmarks(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
               db: Session = Depends(get_db)):
    rows = db.scalars(select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc(), BenchmarkRun.id)
                      .offset(offset).limit(limit + 1)).all()
    return {"items": [_summary(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


def _summary(row):
    return {"id": row.id, "created_at": row.created_at.isoformat(),
            **{key: row.report[key] for key in (
                "schema_version", "dataset_id", "dataset_sha256", "mode", "split", "repeats",
                "git_sha", "model_config", "case_count", "task_success", "tool_calling", "latency")}}


def _get_run(db, run_id):
    run = db.get(BenchmarkRun, run_id)
    if run is None:
        raise HTTPException(404, "Benchmark run not found")
    return run


@router.get("/benchmarks/compare")
def compare_benchmarks(baseline: str, candidate: str, db: Session = Depends(get_db)):
    base, head = (_summary(_get_run(db, run_id)) for run_id in (baseline, candidate))
    keys = ("schema_version", "dataset_sha256", "mode", "split", "repeats", "case_count")
    compatible = all(base[k] == head[k] for k in keys) and base["latency"]["scope"] == head["latency"]["scope"]
    delta = {}
    if compatible:
        for name, group, key in (
            ("task_success_pp", "task_success", "percent"),
            ("tool_calling_pp", "tool_calling", "correct_percent"),
            ("tool_accuracy_pp", "tool_calling", "tool_accuracy_percent"),
            ("p50_ms", "latency", "p50"), ("p95_ms", "latency", "p95"),
        ):
            a, b = base[group][key], head[group][key]
            delta[name] = round(b - a, 3) if a is not None and b is not None else None
    return {"baseline": base, "candidate": head, "compatible": compatible, "delta": delta}


@router.get("/benchmarks/{run_id}")
def benchmark_detail(run_id: str, db: Session = Depends(get_db)):
    row = _get_run(db, run_id)
    return {**_summary(row), "cases": row.report["cases"]}
