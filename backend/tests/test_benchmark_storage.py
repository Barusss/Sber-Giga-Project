from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app.core.models import BenchmarkRun
from app.benchmark_execution.storage import save_run
from app.benchmark_execution.targeted_cli import Checkpoint, main


def test_resume_and_immutable_storage(tmp_path):
    out = tmp_path / "report.json"
    args = ["--out", str(out), "--git-sha", "a"*40, "--split", "development"]
    assert main(args) == 0
    import json
    report = json.loads(out.read_text())
    assert main(args) == 0
    assert json.loads(out.read_text()) == report
    engine = create_engine("sqlite://")
    BenchmarkRun.__table__.create(engine)
    with Session(engine) as db:
        assert save_run(db, report).id == report["run_id"]
        assert save_run(db, report).id == report["run_id"]
        with pytest.raises(ValueError):
            save_run(db, {**report, "case_count": 0})


def test_uncertain_checkpoint_refuses_retry(tmp_path):
    path = tmp_path / "checkpoint.json"
    checkpoint = Checkpoint(path, "a"*40)
    checkpoint.initialize({"mode": "live"})
    checkpoint.before("1:tc-01")
    with pytest.raises(ValueError, match="uncertain"):
        Checkpoint(path, "a"*40).initialize({"mode": "live"})
