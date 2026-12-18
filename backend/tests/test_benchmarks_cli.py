"""CLI tests for offline benchmark runner."""
import argparse
import pytest

from app.benchmarks.cli import build_parser, positive_int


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