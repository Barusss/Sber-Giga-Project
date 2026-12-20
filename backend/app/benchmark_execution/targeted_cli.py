"""Run reference or explicitly authorized live synthetic benchmark, with safe resume."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

from app.benchmarks.targeted import DATASET, run_targeted


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)


class Checkpoint:
    def __init__(self, path, git_sha):
        self.path = path
        self.git_sha = git_sha

    def initialize(self, metadata):
        identity = {**metadata, "git_sha": self.git_sha}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state["identity"] != identity:
                raise ValueError("checkpoint dataset/configuration mismatch")
            if self.state["pending"] is not None:
                raise ValueError("uncertain previous request; do not retry automatically")
        else:
            self.state = {"identity": identity, "run_id": str(uuid4()), "pending": None, "results": {}}
            atomic_json(self.path, self.state)

    def before(self, key):
        if key in self.state["results"]:
            return self.state["results"][key]
        self.state["pending"] = key
        atomic_json(self.path, self.state)
        return None

    def after(self, key, result):
        self.state["results"][key] = result
        self.state["pending"] = None
        atomic_json(self.path, self.state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--split", choices=["all", "development", "evaluation"], default="evaluation")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--git-sha", required=True)
    parser.add_argument("--live", action="store_true", help="Explicitly enable billable DeepSeek requests")
    parser.add_argument("--without-tools", action="store_true", help="Live baseline with identical initial evidence")
    parser.add_argument("--persist", action="store_true", help="Save finished report in configured database")
    args = parser.parse_args(argv)
    if args.without_tools and not args.live:
        parser.error("--without-tools requires --live")
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if len(args.git_sha) != 40 or any(c not in "0123456789abcdef" for c in args.git_sha):
        parser.error("--git-sha must be a full Git commit SHA")
    client = None
    if args.live:
        from app.ai.deepseek import DeepSeekClient
        client = DeepSeekClient()
    checkpoint = Checkpoint(args.out.with_suffix(args.out.suffix + ".checkpoint.json"), args.git_sha)
    try:
        report = run_targeted(split=args.split, client=client, dataset_path=args.dataset,
                              repeats=args.repeats, checkpoint=checkpoint, tools_enabled=not args.without_tools)
        report.update(run_id=checkpoint.state["run_id"], git_sha=args.git_sha)
        atomic_json(args.out, report)
        if args.persist:
            from app.core.db import SessionLocal
            from .storage import save_run
            with SessionLocal() as db:
                save_run(db, report)
    finally:
        if client:
            client.close()
    print(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
