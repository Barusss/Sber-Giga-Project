"""Read-only local operation journal. Never accept arbitrary filesystem paths."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.models import Project

router = APIRouter(tags=["expertise-logs"])
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_CALL_ID = re.compile(r"[a-zA-Z0-9-]{1,64}")
_PROJECT_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_MAX_BODY_BYTES = 16 * 1024 * 1024


def _safe_child(parent: Path, name: str) -> Path:
    child = parent / name
    # The log directory is trusted local storage. Do not follow symlinks
    # or paths escaping it even if a forged request names an existing file.
    if child.is_symlink() or child.resolve().parent != parent.resolve():
        raise HTTPException(404, "Log not found")
    return child


def _project_dir(project_id: str, db: Session) -> Path | None:
    if not _PROJECT_ID.fullmatch(project_id):
        raise HTTPException(404, "Project not found")
    if project_id != "registry" and db.get(Project, project_id) is None:
        raise HTTPException(404, "Project not found")
    if settings.expertise_log_dir is None:
        return None
    return _safe_child(settings.expertise_log_dir.resolve(), project_id)


def _run_dir(project_id: str, run_id: str, db: Session) -> Path:
    base = _project_dir(project_id, db)
    if base is None or not _RUN_ID.fullmatch(run_id):
        raise HTTPException(404, "Log not found")
    path = _safe_child(base, run_id)
    if not path.is_dir():
        raise HTTPException(404, "Log not found")
    return path


def _events(path: Path) -> Iterator[dict]:
    file = _safe_child(path, "events.jsonl")
    if not file.is_file():
        return
    try:
        with file.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    # An in-progress append or damaged event is not a reason
                    # to hide all the already-written diagnostic information.
                    continue
                if isinstance(value, dict):
                    yield value
    except OSError:
        raise HTTPException(503, "Journal is temporarily unavailable") from None


def _page(items, offset: int, limit: int):
    result = []
    for index, value in enumerate(items):
        if index < offset:
            continue
        if len(result) == limit:
            return {"items": result, "next_offset": offset + limit}
        result.append(value)
    return {"items": result, "next_offset": None}


@router.get("/expertise-logs/{project_id}")
def list_logs(project_id: str, response: Response,
              offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
              db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    base = _project_dir(project_id, db)
    result = {"enabled": base is not None, "payloads_enabled": settings.expertise_log_capture_payloads,
              "items": [], "next_offset": None}
    if base is None or not base.is_dir():
        return result

    # Only the first event is needed for the history list.
    def runs():
        for path in sorted(
            (p for p in base.iterdir() if _RUN_ID.fullmatch(p.name)
             and not p.is_symlink() and p.is_dir()),
            key=lambda p: p.stat().st_mtime, reverse=True,
        ):
            first = next(_events(path), None)
            if first is None or first.get("event") != "run.start":
                continue
            yield {
                "run_id": path.name, "timestamp": first.get("timestamp"),
                "operation_kind": first.get("operation_kind"),
                "job_id": first.get("job_id"), "document_id": first.get("document_id"),
                "capture_payloads": first.get("capture_payloads", False),
            }

    return {**result, **_page(runs(), offset, limit)}


def summarize_calls(events):
    calls = {}
    for event in events:
        name = event.get("event")
        call_id = event.get("call_id")
        if not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id):
            continue
        call = calls.setdefault(call_id, {
            "call_id": call_id, "timestamp": event.get("timestamp"),
            "phase": event.get("phase"), "service": "Росстандарт" if str(name).startswith("registry.") else "DeepSeek",
            "status": "pending", "events": 0,
        })
        call["events"] += 1
        for key in ("model", "status_code", "elapsed_ms", "prompt_tokens",
                    "completion_tokens", "total_tokens", "prompt_cache_hit_tokens",
                    "prompt_cache_miss_tokens", "finish_reason", "error_type",
                    "request_bytes", "response_bytes", "thinking", "max_tokens",
                    "tool_calls", "substage"):
            if event.get(key) is not None:
                call[key] = event[key]
        details = event.get("completion_details")
        if isinstance(details, dict) and type(details.get("reasoning_tokens")) is int:
            call["reasoning_tokens"] = details["reasoning_tokens"]
        if name == "checkpoint.replay":
            call.update(status="replayed", total_tokens=0)
        elif name == "provider.response.accepted":
            call["status"] = "received"
        elif name == "provider.json.valid" or name == "provider.json.repaired":
            call["status"] = "success"
        elif name == "registry.http.response":
            call["status"] = "success" if event.get("status_code") == 200 else "error"
        elif name in {"provider.http.error", "provider.network.error",
                      "provider.response.rejected", "provider.response.malformed",
                      "provider.json.invalid", "provider.json.invalid_type", "registry.http.error"}:
            call["status"] = "error"
    return list(calls.values())


@router.get("/expertise-logs/{project_id}/{run_id}/calls")
def list_calls(project_id: str, run_id: str, response: Response,
               offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200),
               status: str | None = Query(None, max_length=32),
               service: str | None = Query(None, max_length=32),
               db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    path = _run_dir(project_id, run_id, db)
    calls = summarize_calls(_events(path))
    return _page((c for c in calls if (not status or c["status"] == status)
                  and (not service or c["service"] == service)), offset, limit)


@router.get("/expertise-logs/{project_id}/{run_id}/events")
def list_events(project_id: str, run_id: str, response: Response,
                offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=500),
                db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return _page(_events(_run_dir(project_id, run_id, db)), offset, limit)


def _journal_payload(value):
    # Private capture remains available on the local filesystem for explicit
    # diagnostics, but internal reasoning is not a user-facing evidence field.
    if isinstance(value, dict):
        return {k: _journal_payload(v) for k, v in value.items() if k != "reasoning_content"}
    if isinstance(value, list):
        return [_journal_payload(item) for item in value]
    return value


def _read_capture(run: Path, call_id: str, kind: str):
    private = _safe_child(run, "private")
    file = _safe_child(private, f"{call_id}-{kind}.json")
    if not file.is_file():
        return {"available": False, "reason": "not_recorded"}
    try:
        if file.stat().st_size > _MAX_BODY_BYTES:
            return {"available": False, "reason": "too_large"}
        with file.open(encoding="utf-8") as handle:
            return {"available": True, "data": _journal_payload(json.load(handle))}
    except (ValueError, UnicodeError, OSError):
        return {"available": False, "reason": "unavailable"}


@router.get("/expertise-logs/{project_id}/{run_id}/calls/{call_id}")
def get_call(project_id: str, run_id: str, call_id: str, response: Response,
             db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    path = _run_dir(project_id, run_id, db)
    if not _CALL_ID.fullmatch(call_id):
        raise HTTPException(404, "Call not found")
    if not settings.expertise_log_capture_payloads:
        disabled = {"available": False, "reason": "disabled"}
        return {"request": disabled, "response": disabled}
    return {kind: _read_capture(path, call_id, kind) for kind in ("request", "response")}
