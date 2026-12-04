"""Durable per-request LLM checkpoints, safe replay and cooperative pause.

The database records a request as SENT *before* it is handed to DeepSeek,
and commits a validated JSON object *before* returning it to the pipeline.
If the process dies in between, the billing outcome is unknowable. Resuming
that request requires explicit acknowledgement; we never silently repay it.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from threading import RLock

from sqlalchemy import case, func, select

from app.ai import diagnostics
from app.ai.deepseek import DeepSeekResponseError
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.models import ComparisonLLMCheckpoint, OperationJob

CHECKPOINT_SCHEMA = "comparison-llm-v1"


def validate_phase_reply(phase: str, reply: dict) -> None:
    """Do not persist malformed model output as a reusable checkpoint."""
    required_lists = {
        "atomization": ("atoms",),
        "matching": ("links",),
        "targeted": ("links",),
        "contradictions": ("conflicts", "uncertain_ids"),
        "coverage": ("evidence_ids",),
    }
    for key in required_lists.get(phase, ()):
        if not isinstance(reply.get(key), list):
            raise ValueError(f"DeepSeek returned invalid {phase} payload: missing {key}")
    if phase == "source_recovery" and (
        not isinstance(reply.get("fragment_id"), str)
        or reply.get("role") not in ("technical", "metadata", "uncertain")
    ):
        raise ValueError("DeepSeek returned invalid source recovery decision")
    if phase == "coverage" and (
        not isinstance(reply.get("covered"), bool)
        or not isinstance(reply.get("object_consistent"), bool)
    ):
        raise ValueError("DeepSeek returned invalid coverage decision")


class ComparisonPause(BaseException):
    """Stop without allowing blanket except Exception to swallow this signal."""


class ComparisonCancelled(ComparisonPause):
    """User cancelled an operation, not a resumable pause."""


class ComparisonUncertain(ComparisonPause):
    """Sent request has no durable answer; re-sending can incur another charge."""


class ComparisonInterrupted(ComparisonPause):
    """Model failed, but earlier successful calls remain safely checkpointed."""


def request_fingerprint(system_prompt: str, user_prompt: str) -> str:
    payload = json.dumps({
        "schema": CHECKPOINT_SCHEMA,
        "model": settings.deepseek_model,
        "thinking": settings.deepseek_thinking,
        "max_tokens": settings.deepseek_max_tokens,
        "system": system_prompt,
        "user": user_prompt,
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def checkpoint_counts(job_id: str, session_factory=None) -> dict:
    """SQL aggregation only: never load hundreds of private responses to poll UI."""
    factory = session_factory or SessionLocal
    with factory() as db:
        totals = db.execute(select(
            func.coalesce(func.sum(case(
                (ComparisonLLMCheckpoint.status == "succeeded", 1), else_=0,
            )), 0),
            func.coalesce(func.sum(case(
                (ComparisonLLMCheckpoint.status.in_(("sent", "failed")), 1), else_=0,
            )), 0),
            func.coalesce(func.sum(ComparisonLLMCheckpoint.attempts), 0),
        ).where(ComparisonLLMCheckpoint.job_id == job_id)).one()
        phases = db.execute(select(
            ComparisonLLMCheckpoint.phase, func.count(),
        ).where(
            ComparisonLLMCheckpoint.job_id == job_id,
            ComparisonLLMCheckpoint.status == "succeeded",
        ).group_by(ComparisonLLMCheckpoint.phase)).all()
        return {
            "saved": int(totals[0]),
            "uncertain": int(totals[1]),
            "requests_attempted": int(totals[2]),
            "by_phase": {name: count for name, count in phases},
        }


def _control(db, job_id: str) -> OperationJob:
    job = db.get(OperationJob, job_id)
    if job is None:
        raise ComparisonPause("Operation no longer exists")
    db.refresh(job)
    if job.cancel_requested or job.status == "cancelled":
        raise ComparisonCancelled("Операция остановлена")
    if job.pause_requested or job.status == "paused":
        raise ComparisonPause("Операция поставлена на паузу")
    if job.status not in ("running", "queued"):
        raise ComparisonPause("Operation is not active")
    return job


class CheckpointedDeepSeek:
    """Wrap an existing model and persist its successful complete_json calls.

    Only the same job can reuse responses. Across reruns no cached answer is
    silently reused. The exact prompts and model configuration form the key.
    """

    def __init__(self, job_id: str, model, session_factory=None):
        self.job_id = job_id
        self.model = model
        self.session_factory = session_factory or SessionLocal
        self.ledger = None
        self._lock = RLock()
        self._active: set[str] = set()

    def bind_ledger(self, ledger) -> None:
        self.ledger = ledger

    def check_control(self) -> None:
        with self._lock, self.session_factory() as db:
            _control(db, self.job_id)

    def _identity(self, system_prompt: str, user_prompt: str):
        fingerprint = request_fingerprint(system_prompt, user_prompt)
        from app.requirements.llm_tracking import TrackedRequirementsLLM
        phase = TrackedRequirementsLLM.phase(user_prompt)
        return fingerprint, phase

    def checkpoint_lookup(self, *, system_prompt: str, user_prompt: str):
        fingerprint, phase = self._identity(system_prompt, user_prompt)
        with self._lock, self.session_factory() as db:
            job = _control(db, self.job_id)
            if fingerprint in self._active:
                raise ComparisonInterrupted("Identical model request is already in flight")
            row = db.scalar(select(ComparisonLLMCheckpoint).where(
                ComparisonLLMCheckpoint.job_id == self.job_id,
                ComparisonLLMCheckpoint.fingerprint == fingerprint,
            ))
            if row is None:
                return None
            if row.status == "succeeded":
                diagnostics.record(
                    "checkpoint.replay", fingerprint=fingerprint[:16],
                    phase=phase, calls_saved=row.attempts,
                )
                return deepcopy(row.response)
            if row.status == "truncated" and phase == "targeted":
                # Known provider finish_reason=length is deterministic evidence
                # for adaptive batch splitting; never pay again for the batch.
                diagnostics.record(
                    "checkpoint.truncated_replay", fingerprint=fingerprint[:16],
                    phase=phase,
                )
                raise DeepSeekResponseError(
                    "DeepSeek response was truncated; split targeted batch."
                )
            if not bool(job.params.get("retry_uncertain", False)):
                raise ComparisonUncertain(
                    "Ранее отправленный запрос не имеет сохранённого ответа. "
                    "Повтор может оплачиваться. Возобновите с подтверждением риска."
                )
            return None

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict:
        with self._lock:
            cached = self.checkpoint_lookup(
                system_prompt=system_prompt, user_prompt=user_prompt,
            )
            if cached is not None:
                return cached
            fingerprint, phase = self._identity(system_prompt, user_prompt)
            with self.session_factory() as db:
                job = _control(db, self.job_id)
                attempted = db.scalar(select(
                    func.coalesce(func.sum(ComparisonLLMCheckpoint.attempts), 0),
                ).where(ComparisonLLMCheckpoint.job_id == self.job_id)) or 0
                if attempted >= settings.requirements_llm_max_calls:
                    raise ComparisonInterrupted(
                        f"Общий лимит платных запросов исчерпан ({attempted}). "
                        "Увеличьте его осознанно и возобновите работу."
                    )
                if self.ledger is not None:
                    phase_count = db.scalar(select(
                        func.coalesce(func.sum(ComparisonLLMCheckpoint.attempts), 0),
                    ).where(
                        ComparisonLLMCheckpoint.job_id == self.job_id,
                        ComparisonLLMCheckpoint.phase == phase,
                    )) or 0
                    cap = self.ledger.phase_limits.get(phase)
                    if cap is not None and phase_count >= cap:
                        raise ComparisonInterrupted(
                            f"Лимит этапа {phase} исчерпан ({phase_count}/{cap})"
                        )
                row = db.scalar(select(ComparisonLLMCheckpoint).where(
                    ComparisonLLMCheckpoint.job_id == self.job_id,
                    ComparisonLLMCheckpoint.fingerprint == fingerprint,
                ))
                if row is None:
                    row = ComparisonLLMCheckpoint(
                        job_id=self.job_id, fingerprint=fingerprint, phase=phase,
                        status="sent", attempts=0,
                    )
                    db.add(row)
                elif not bool(job.params.get("retry_uncertain", False)):
                    raise ComparisonUncertain("Неизвестен результат ранее отправленного вызова")
                row.status = "sent"
                row.response = None
                row.last_error = None
                row.attempts += 1
                db.commit()
            self._active.add(fingerprint)
        try:
            diagnostics.record(
                "checkpoint.sent", fingerprint=fingerprint[:16], phase=phase,
            )
            try:
                result = self.model.complete_json(
                    system_prompt=system_prompt, user_prompt=user_prompt,
                )
                if not isinstance(result, dict):
                    raise ValueError("DeepSeek must return a JSON object")
                validate_phase_reply(phase, result)
            except Exception as exc:
                split_targeted = (
                    phase == "targeted"
                    and isinstance(exc, DeepSeekResponseError)
                    and "truncated" in str(exc).casefold()
                )
                with self._lock, self.session_factory() as db:
                    row = db.scalar(select(ComparisonLLMCheckpoint).where(
                        ComparisonLLMCheckpoint.job_id == self.job_id,
                        ComparisonLLMCheckpoint.fingerprint == fingerprint,
                    ))
                    if row is not None:
                        row.status = "truncated" if split_targeted else "failed"
                        row.last_error = f"{type(exc).__name__}: {str(exc)[:250]}"
                        db.commit()
                diagnostics.record(
                    "checkpoint.failed", fingerprint=fingerprint[:16],
                    phase=phase, error_type=type(exc).__name__,
                    split_targeted=split_targeted,
                )
                if split_targeted:
                    raise
                raise ComparisonInterrupted(
                    f"DeepSeek: {type(exc).__name__}. Ранее сохранённые ответы не потеряны. "
                    "Повтор запроса требует подтверждения из-за возможного списания."
                ) from exc

            with self._lock, self.session_factory() as db:
                row = db.scalar(select(ComparisonLLMCheckpoint).where(
                    ComparisonLLMCheckpoint.job_id == self.job_id,
                    ComparisonLLMCheckpoint.fingerprint == fingerprint,
                ))
                if row is None:
                    raise ComparisonInterrupted("Checkpoint disappeared before save")
                row.status = "succeeded"
                row.response = deepcopy(result)
                row.last_error = None
                db.commit()

            diagnostics.record(
                "checkpoint.saved", fingerprint=fingerprint[:16], phase=phase,
            )
            self.check_control()
            return result
        finally:
            with self._lock:
                self._active.discard(fingerprint)

    def close(self) -> None:
        if hasattr(self.model, "close"):
            self.model.close()
