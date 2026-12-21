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
from threading import Condition, RLock

from sqlalchemy import case, func, select

from app.ai import diagnostics
from app.ai.deepseek import DeepSeekError, DeepSeekResponseError
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.models import ComparisonLLMCheckpoint, OperationJob

CHECKPOINT_SCHEMA = "comparison-llm-v1"


def validate_phase_reply(phase: str, reply: dict, *, grouped: bool = False) -> None:
    """Do not persist malformed model output as a reusable checkpoint."""
    if grouped and phase in {"coverage", "source_recovery", "targeted", "contradictions"}:
        if not isinstance(reply.get("results"), list):
            raise ValueError(f"DeepSeek returned invalid grouped {phase} payload: missing results")
        # Per-ID completeness and individual decision validation happen in
        # the phase consumer; partial responses stay available for manual review.
        return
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


class ComparisonTokenBudget(ComparisonPause):
    """User can increase the cumulative budget and resume the same operation."""


class _ReservationPending(Exception):
    """An active reservation may be released; no request was admitted."""


class ComparisonGenerationLimit(ComparisonPause):
    """Expert generation ended at its output cap; explicit increase is required."""


class ComparisonCancelled(ComparisonPause):
    """User cancelled an operation, not a resumable pause."""


class ComparisonUncertain(ComparisonPause):
    """Sent request has no durable answer; re-sending can incur another charge."""


class ComparisonInterrupted(ComparisonPause):
    """Model failed, but earlier successful calls remain safely checkpointed."""


def grouped_phase(phase: str, user_prompt: str) -> bool:
    try:
        payload = json.loads(user_prompt)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and (
        (phase in {"coverage", "targeted", "contradictions"} and "stage_jobs" in payload)
        or (phase == "matching" and "znp_atoms" in payload)
        or (phase == "coverage" and "obligations" in payload)
        or (phase == "source_recovery" and "targets" in payload)
    )


def request_fingerprint(system_prompt: str, user_prompt: str, *, config=None, tools=None) -> str:
    config = config if config is not None else settings
    request = {
        "schema": CHECKPOINT_SCHEMA,
        "model": config.deepseek_model,
        "thinking": config.deepseek_thinking,
        "max_tokens": config.deepseek_max_tokens,
        "system": system_prompt,
        "user": user_prompt,
    }
    # Preserve historical JSON fingerprints. Tool selection has a distinct
    # identity that includes the exact function schemas sent to the provider.
    if tools is not None:
        request["tools"] = tools
        request["tool_choice"] = "auto"
    payload = json.dumps(request, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def token_budget(job: OperationJob) -> int:
    return int(job.params.get("llm_token_budget", settings.requirements_llm_token_budget))


def token_totals(db, job_id: str) -> dict:
    job = db.get(OperationJob, job_id)
    in_flight = job is not None and job.status == "running"
    used, reserved, active, unknown = db.execute(select(
        func.coalesce(func.sum(ComparisonLLMCheckpoint.tokens_used), 0),
        func.coalesce(func.sum(ComparisonLLMCheckpoint.tokens_reserved), 0),
        func.coalesce(func.sum(ComparisonLLMCheckpoint.tokens_in_flight), 0),
        func.coalesce(func.sum(
            ComparisonLLMCheckpoint.attempts - ComparisonLLMCheckpoint.usage_attempts
            - ComparisonLLMCheckpoint.reserved_attempts
        ), 0),
    ).where(ComparisonLLMCheckpoint.job_id == job_id)).one()
    active = min(int(active), int(reserved)) if in_flight else 0
    return {
        "tokens_used": int(used),
        "tokens_reserved": active,
        "tokens_uncertain": int(reserved) - active,
        "unaccounted_attempts": int(unknown),
    }


def estimate_reservation(system_prompt: str, user_prompt: str, *, config=None, tools=None) -> int:
    # Conservative UTF-8 byte estimate plus framing and maximum completion.
    # This is not an exact tokenizer or a provider billing guarantee.
    config = config if config is not None else settings
    tool_bytes = len(json.dumps(tools, ensure_ascii=False).encode("utf-8")) + 512 if tools is not None else 0
    return (len(system_prompt.encode("utf-8")) + len(user_prompt.encode("utf-8"))
            + 256 + config.deepseek_max_tokens + tool_bytes)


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
        job = db.get(OperationJob, job_id)
        tokens = token_totals(db, job_id)
        limit = token_budget(job) if job is not None else settings.requirements_llm_token_budget
        return {
            **tokens, "token_budget": limit,
            "token_budget_warning": (
                tokens["tokens_used"] + tokens["tokens_reserved"] + tokens["tokens_uncertain"]
            ) * 5 >= limit * 4,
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
        self._capacity = Condition(self._lock)
        self._active: set[str] = set()
        self._generation_stop = None

    @property
    def config(self):
        return getattr(self.model, "config", settings)

    def bind_ledger(self, ledger) -> None:
        self.ledger = ledger

    def check_control(self) -> None:
        with self._lock, self.session_factory() as db:
            _control(db, self.job_id)

    def _request_row(self, db, job, system_prompt, user_prompt, tools):
        from app.requirements.llm_tracking import TrackedRequirementsLLM
        phase = TrackedRequirementsLLM.phase(user_prompt)
        config = self.config
        expert = self._expert(job)
        limits = [config.deepseek_max_tokens]
        if expert:
            limits.extend(job.params.get("generation_limit_increases", []))
        # Retain the exact output cap in each fingerprint. A success or an
        # uncertain delivery at an older cap cannot be silently bypassed.
        choices = []
        for limit in limits:
            actual = config if limit == config.deepseek_max_tokens else config.model_copy(
                update={"deepseek_max_tokens": limit},
            )
            fingerprint = request_fingerprint(system_prompt, user_prompt, config=actual, tools=tools)
            if fingerprint in self._active:
                raise ComparisonInterrupted("Identical model request is already in flight")
            choices.append((fingerprint, actual))
        rows = {row.fingerprint: row for row in db.scalars(select(ComparisonLLMCheckpoint).where(
            ComparisonLLMCheckpoint.job_id == self.job_id,
            ComparisonLLMCheckpoint.fingerprint.in_([key for key, _ in choices]),
        )).all()}
        superseded = None
        for fingerprint, actual in choices:
            row = rows.get(fingerprint)
            if row is None:
                continue
            if not expert:
                return fingerprint, phase, actual, row, None
            if row.status in ("truncated", "superseded"):
                continue
            if (row.status in ("sent", "failed")
                    and bool(job.params.get("retry_uncertain", False))
                    and actual.deepseek_max_tokens < choices[-1][1].deepseek_max_tokens):
                # Consent covers another attempt, including an explicitly
                # increased cap. Keep historical usage and reservations.
                superseded = row
                continue
            return fingerprint, phase, actual, row, superseded
        fingerprint, actual = choices[-1]
        return fingerprint, phase, actual, rows.get(fingerprint), superseded

    @staticmethod
    def _expert(job):
        return (job.params.get("llm_profile") or {}).get("mode") == "expert"

    @staticmethod
    def _generation_pause(config):
        return ComparisonGenerationLimit(
            f"Исчерпан лимит генерации ({config.deepseek_max_tokens} токенов). "
            "Увеличьте его и продолжите. Завершённые ответы сохранятся; "
            "незавершённый запрос будет оплачен повторно."
        )

    def checkpoint_lookup(self, *, system_prompt: str, user_prompt: str, tools=None):
        with self._lock, self.session_factory() as db:
            job = _control(db, self.job_id)
            fingerprint, phase, config, row, _ = self._request_row(
                db, job, system_prompt, user_prompt, tools,
            )
            if row is None:
                return None
            if row.status == "succeeded":
                call_id = "replay-" + fingerprint[:32]
                # Reuse a single logical ID for this cached call in the current
                # trace. The body is not sent again; usage is deliberately zero.
                diagnostics.record(
                    "checkpoint.replay", fingerprint=fingerprint[:16],
                    phase=phase, calls_saved=row.attempts, call_id=call_id,
                    substage="selection" if tools is not None else "json",
                )
                diagnostics.capture(call_id, "request", {
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "replayed": True, "model": config.deepseek_model,
                    "max_tokens": config.deepseek_max_tokens,
                    **({"tools": tools, "tool_choice": "auto"} if tools is not None else {}),
                })
                diagnostics.capture(call_id, "response", {
                    "answer": row.response, "replayed": True,
                })
                return deepcopy(row.response)
            if row.status == "truncated" and self._expert(job):
                self._generation_stop = config
                raise self._generation_pause(config)
            if row.status == "truncated" and (phase == "targeted" or grouped_phase(phase, user_prompt)):
                # Known provider finish_reason=length is deterministic evidence
                # for adaptive batch splitting; never pay again for the batch.
                diagnostics.record(
                    "checkpoint.truncated_replay", fingerprint=fingerprint[:16],
                    phase=phase,
                )
                raise DeepSeekResponseError(
                    "DeepSeek response was truncated; split batch."
                )
            if not bool(job.params.get("retry_uncertain", False)):
                raise ComparisonUncertain(
                    "Ранее отправленный запрос не имеет сохранённого ответа. "
                    "Повтор может оплачиваться. Возобновите с подтверждением риска."
                )
            return None

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict:
        return self._complete(system_prompt=system_prompt, user_prompt=user_prompt)

    def complete_tool_selection(self, *, system_prompt: str, user_prompt: str, tools) -> dict:
        return self._complete(system_prompt=system_prompt, user_prompt=user_prompt, tools=tools)

    def _reserve_request(self, *, system_prompt, user_prompt, tools):
        cached = self.checkpoint_lookup(
            system_prompt=system_prompt, user_prompt=user_prompt, tools=tools,
        )
        if cached is not None:
            return cached, None
        with self.session_factory() as db:
            job = _control(db, self.job_id)
            expert = self._expert(job)
            if expert and self._generation_stop is not None:
                raise self._generation_pause(self._generation_stop)
            fingerprint, phase, config, row, superseded = self._request_row(
                db, job, system_prompt, user_prompt, tools,
            )
            reserve = estimate_reservation(system_prompt, user_prompt, config=config, tools=tools)
            if expert and reserve > config.requirements_grouped_context_tokens:
                raise ComparisonInterrupted("Повышенный лимит генерации не помещается вместе с исходным контекстом. Запрос не отправлен.")
            attempted = db.scalar(select(
                func.coalesce(func.sum(ComparisonLLMCheckpoint.attempts), 0),
            ).where(ComparisonLLMCheckpoint.job_id == self.job_id)) or 0
            if attempted >= self.config.requirements_llm_max_calls:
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
            if row is None:
                row = ComparisonLLMCheckpoint(
                    job_id=self.job_id, fingerprint=fingerprint, phase=phase,
                    status="sent", attempts=0,
                )
                db.add(row)
            elif not bool(job.params.get("retry_uncertain", False)):
                raise ComparisonUncertain("Неизвестен результат ранее отправленного вызова")
            # The wrapper lock serializes admission and settlement of all
            # parallel calls within this comparison. Historical unknown
            # usage is shown separately and is never represented as exact.
            totals = token_totals(db, self.job_id)
            if totals["unaccounted_attempts"] > 0:
                raise ComparisonInterrupted(
                    "В этом запуске есть старые запросы без учёта токенов. "
                    "Безопасно продолжить его с бюджетом нельзя; начните новую сверку."
                )
            committed = totals["tokens_used"] + totals["tokens_uncertain"]
            if committed + totals["tokens_reserved"] + reserve > token_budget(job):
                # If only the in-flight reservation prevents admission, wait
                # outside the DB session and retry after settlement. Never
                # release unknown charges or lower the conservative bound.
                if (self._active and totals["tokens_reserved"] > 0
                        and committed + reserve <= token_budget(job)):
                    raise _ReservationPending()
                raise ComparisonTokenBudget(
                    "Достигнут бюджет токенов: следующий запрос не помещается в резерв. "
                    "Увеличьте бюджет и продолжите сверку."
                )
            if superseded is not None:
                # Only retire the old request identity after all admission
                # checks succeed. Its unknown billing remains reserved.
                superseded.status = "superseded"
                superseded.tokens_in_flight = 0
            row.tokens_reserved = (row.tokens_reserved or 0) + reserve
            row.tokens_in_flight = reserve
            row.reserved_attempts = (row.reserved_attempts or 0) + 1
            row.status = "sent"
            row.response = None
            row.last_error = None
            row.attempts += 1
            db.commit()
        self._active.add(fingerprint)
        return None, (fingerprint, phase, config, reserve, expert)

    def _complete(self, *, system_prompt: str, user_prompt: str, tools=None) -> dict:
        with self._capacity:
            while True:
                try:
                    cached, admitted = self._reserve_request(
                        system_prompt=system_prompt, user_prompt=user_prompt, tools=tools,
                    )
                except _ReservationPending:
                    # Timed wait also observes external pause/cancel changes.
                    # Condition releases the wrapper lock while HTTP calls settle.
                    self._capacity.wait(timeout=0.5)
                    continue
                if cached is not None:
                    return cached
                fingerprint, phase, config, reserve, expert = admitted
                break
        try:
            diagnostics.record(
                "checkpoint.sent", fingerprint=fingerprint[:16], phase=phase,
                substage="selection" if tools is not None else "json",
            )
            try:
                overrides = ({"max_tokens": config.deepseek_max_tokens}
                             if config.deepseek_max_tokens != self.config.deepseek_max_tokens else {})
                if tools is not None:
                    from app.requirements.matching_tools import validate_selection, validate_targeted_selection
                    result = self.model.complete_tool_selection(
                        system_prompt=system_prompt, user_prompt=user_prompt, tools=tools, **overrides,
                    )
                    result = (validate_targeted_selection(result) if phase == "targeted"
                              else validate_selection(result))
                else:
                    result = self.model.complete_json(
                        system_prompt=system_prompt, user_prompt=user_prompt, **overrides,
                    )
                    if not isinstance(result, dict):
                        raise ValueError("DeepSeek must return a JSON object")
                    validate_phase_reply(phase, result, grouped=grouped_phase(phase, user_prompt))
            except Exception as exc:
                truncated = isinstance(exc, DeepSeekResponseError) and "truncated" in str(exc).casefold()
                split_targeted = truncated and (phase == "targeted" or grouped_phase(phase, user_prompt))
                with self._lock, self.session_factory() as db:
                    if expert and truncated:
                        self._generation_stop = config
                    row = db.scalar(select(ComparisonLLMCheckpoint).where(
                        ComparisonLLMCheckpoint.job_id == self.job_id,
                        ComparisonLLMCheckpoint.fingerprint == fingerprint,
                    ))
                    if row is not None:
                        self._settle_usage(row, reserve)
                        row.status = "truncated" if split_targeted or (expert and truncated) else "failed"
                        row.last_error = f"{type(exc).__name__}: {str(exc)[:250]}"
                        db.commit()
                diagnostics.record(
                    "checkpoint.failed", fingerprint=fingerprint[:16],
                    phase=phase, error_type=type(exc).__name__,
                    split_targeted=split_targeted,
                )
                if expert and truncated:
                    raise self._generation_pause(config) from exc
                if split_targeted:
                    raise
                # Provider exceptions are sanitized in the DeepSeek client.
                # Other exceptions can include document data; keep only their type.
                reason = str(exc)[:250] if isinstance(exc, DeepSeekError) else type(exc).__name__
                raise ComparisonInterrupted(
                    f"DeepSeek: {reason}. Ранее сохранённые ответы не потеряны. "
                    "Повтор запроса требует подтверждения из-за возможного списания."
                ) from exc

            with self._lock, self.session_factory() as db:
                row = db.scalar(select(ComparisonLLMCheckpoint).where(
                    ComparisonLLMCheckpoint.job_id == self.job_id,
                    ComparisonLLMCheckpoint.fingerprint == fingerprint,
                ))
                if row is None:
                    raise ComparisonInterrupted("Checkpoint disappeared before save")
                self._settle_usage(row, reserve)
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
            with self._capacity:
                self._active.discard(fingerprint)
                self._capacity.notify_all()

    def _settle_usage(self, row, reserve: int) -> None:
        row.tokens_in_flight = 0
        read_usage = getattr(self.model, "last_usage_total", None)
        actual = read_usage() if callable(read_usage) else None
        if type(actual) is int and actual >= 0:
            row.tokens_used += actual
            row.tokens_reserved -= reserve
            row.reserved_attempts -= 1
            row.usage_attempts += 1
        # Unknown usage (including an interrupted HTTP call) keeps its
        # reservation. No subsequent retry may erase that uncertainty.

    def close(self) -> None:
        if hasattr(self.model, "close"):
            self.model.close()
