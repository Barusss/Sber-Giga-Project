"""CLI tests for offline benchmark runner."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from app.benchmarks.cli import build_parser, positive_int
from app.benchmarks.loader import load_dataset
from app.benchmarks.runner import run_dataset
from benchmark_fixtures import make_case, make_dataset, write_json


def test_positive_int_accepts_positive_values():
    assert positive_int("1") == 1
    assert positive_int("20") == 20


@pytest.mark.parametrize("value", ["0", "-1", "abc", ""])
def test_positive_int_rejects_invalid_values(value):
    with pytest.raises(argparse.ArgumentTypeError):
        positive_int(value)


def test_parser_requires_dataset_and_out():
    parser = build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args([])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--dataset", "dataset.json"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--out", "result.json"])
    assert exc.value.code == 2


def test_parser_defaults_latency_repeats_to_five():
    args = build_parser().parse_args(["--dataset", "dataset.json", "--out", "result.json"])
    assert args.latency_repeats == 5
    assert str(args.dataset) == "dataset.json"
    assert str(args.out) == "result.json"


@pytest.mark.parametrize("value", [1, 20])
def test_parser_accepts_positive_latency_repeats(value):
    args = build_parser().parse_args([
        "--dataset", "dataset.json",
        "--out", "result.json",
        "--latency-repeats", str(value),
    ])
    assert args.latency_repeats == value


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_parser_rejects_invalid_latency_repeats(value):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args([
            "--dataset", "dataset.json",
            "--out", "result.json",
            "--latency-repeats", value,
        ])
    assert exc.value.code == 2


def valid_dataset_path(tmp_path):
    return write_json(tmp_path / "dataset.json", make_dataset(make_case()))


def test_main_writes_report_and_returns_zero(tmp_path, monkeypatch, capsys):
    from app.benchmarks.cli import main

    monkeypatch.setattr(time, "perf_counter", lambda: 0.0)
    dataset_path = valid_dataset_path(tmp_path)
    out_path = tmp_path / "result.json"
    code = main([
        "--dataset", str(dataset_path),
        "--out", str(out_path),
        "--latency-repeats", "1",
    ])
    assert code == 0
    assert out_path.exists()
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    expected = run_dataset(load_dataset(dataset_path), latency_repeats=1)
    assert loaded == expected
    assert loaded["latency_repeats"] == 1
    captured = capsys.readouterr()
    assert "Результат сохранён" in captured.out
    assert str(out_path) in captured.out


def test_main_dataset_error_returns_two_without_creating_out_file(tmp_path, capsys):
    from app.benchmarks.cli import main

    broken = tmp_path / "broken.json"
    broken.write_text("{bad", encoding="utf-8")
    out_path = tmp_path / "result.json"
    code = main(["--dataset", str(broken), "--out", str(out_path)])
    assert code == 2
    assert not out_path.exists()
    captured = capsys.readouterr()
    assert "Ошибка датасета:" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_main_creates_nested_output_directories(tmp_path):
    from app.benchmarks.cli import main

    dataset_path = valid_dataset_path(tmp_path)
    out_path = tmp_path / "nested" / "deeper" / "result.json"
    code = main([
        "--dataset", str(dataset_path),
        "--out", str(out_path),
        "--latency-repeats", "1",
    ])
    assert code == 0
    assert out_path.exists()
    assert json.loads(out_path.read_text(encoding="utf-8"))["case_count"] == 1


def test_main_write_error_returns_one(tmp_path, monkeypatch, capsys):
    from app.benchmarks.cli import main

    dataset_path = valid_dataset_path(tmp_path)
    out_path = tmp_path / "result.json"

    def fail_write(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", fail_write)
    code = main([
        "--dataset", str(dataset_path),
        "--out", str(out_path),
        "--latency-repeats", "1",
    ])
    assert code == 1
    captured = capsys.readouterr()
    assert "Не удалось записать результат:" in captured.err


BACKEND_DIR = Path(__file__).resolve().parents[1]


def run_module(*args):
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "DEEPSEEK_API_KEY"}
    }
    return subprocess.run(
        [sys.executable, "-m", "app.benchmarks", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def test_module_help_exits_zero_and_lists_options():
    result = run_module("--help")
    assert result.returncode == 0
    assert "--dataset" in result.stdout
    assert "--out" in result.stdout
    assert "--latency-repeats" in result.stdout


def test_module_runs_dataset_subprocess(tmp_path):
    dataset_path = valid_dataset_path(tmp_path)
    out_path = tmp_path / "result.json"
    result = run_module(
        "--dataset", str(dataset_path),
        "--out", str(out_path),
        "--latency-repeats", "1",
    )
    assert result.returncode == 0, result.stderr
    assert out_path.exists()
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["case_count"] == 1
    assert report["latency_repeats"] == 1
    assert report["task_success"]["total"] == 1