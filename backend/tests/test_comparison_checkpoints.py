"""Durable DeepSeek checkpoints: replay, crash ambiguity, pause and restart.

All tests use a fake in-process model and SQLite. No paid API calls.
"""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
import pytest

from app.core.db import Base
from app.core.models import (
    ComparisonLLMCheckpoint, OperationJob, Project,
)
from app.core.config import settings
from app.requirements.checkpoints import (
    CheckpointedDeepSeek, ComparisonInterrupted, ComparisonPause,
    ComparisonUncertain, checkpoint_counts, request_fingerprint,
)
from app import operations


@pytest.fixture
def database(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'checkpoints.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Factory() as db:
        project = Project(name="checkpoint test")
        db.add(project)
        db.flush()
        job = OperationJob(
            project_id=project.id, kind="comparison", status="running",
            stage="verifying", params={"pair_ids":[]},
            message="working",
        )
        db.add(job)
        db.commit()
        key = job.id
    yield Factory, key
    engine.dispose()


class Spy:
    def __init__(self):
        self.calls = 0

    def complete_json(self, **kwargs):
        self.calls += 1
        return {"links": [], "search_more": False}


def test_saved_response_replayed_after_worker_reconstruction_without_new_charge(database):
    Factory, job_id = database
    fake = Spy()
    first = CheckpointedDeepSeek(job_id, fake, Factory)
    payload = '{"znp_atom":{"id":"a1"},"tu_candidates":[]}'
    response = first.complete_json(system_prompt="compare", user_prompt=payload)
    assert response == {"links": [], "search_more": False}

    after_restart = CheckpointedDeepSeek(job_id, fake, Factory)
    assert after_restart.complete_json(
        system_prompt="compare", user_prompt=payload,
    ) == response
    assert fake.calls == 1
    assert checkpoint_counts(job_id, Factory)["saved"] == 1


def test_unknown_sent_request_requires_explicit_replay_consent(database):
    Factory, job_id = database

    class Crash:
        def __init__(self):
            self.calls = 0

        def complete_json(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt("simulated hard process exit")
            return {"links":[]}

    provider = Crash()
    request = '{"znp_atom":{"id":"a3"},"tu_candidates":[]}'
    with pytest.raises(KeyboardInterrupt):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="compare", user_prompt=request,
        )
    with Factory() as db:
        row = db.scalar(select(ComparisonLLMCheckpoint))
        assert row.status == "sent"
    with pytest.raises(ComparisonUncertain):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="compare", user_prompt=request,
        )
    assert provider.calls == 1
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "retry_uncertain": True}
        db.commit()
    assert CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
        system_prompt="compare", user_prompt=request,
    ) == {"links":[]}
    assert provider.calls == 2


def test_pause_blocks_even_a_cached_request(database):
    Factory, job_id = database
    fake = Spy()
    req = '{"znp_atom":{"id":"a4"},"tu_candidates":[]}'
    model = CheckpointedDeepSeek(job_id, fake, Factory)
    model.complete_json(system_prompt="x", user_prompt=req)
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.pause_requested = True
        db.commit()
    with pytest.raises(ComparisonPause):
        model.complete_json(system_prompt="x", user_prompt=req)
    assert fake.calls == 1


def test_total_budget_is_persistent_across_restart(database, monkeypatch):
    Factory, job_id = database
    fake = Spy()
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 1)
    CheckpointedDeepSeek(job_id, fake, Factory).complete_json(
        system_prompt="x", user_prompt='{"znp_atom":{"id":"a1"}}',
    )
    with pytest.raises(ComparisonInterrupted):
        CheckpointedDeepSeek(job_id, fake, Factory).complete_json(
            system_prompt="x", user_prompt='{"znp_atom":{"id":"a2"}}',
        )
    assert fake.calls == 1


def test_prompt_or_model_change_invalidates_replay(database, monkeypatch):
    Factory, job_id = database
    fake = Spy()
    original = request_fingerprint("system", '{"znp_atom":{}}')
    assert original != request_fingerprint("system-v2", '{"znp_atom":{}}')
    monkeypatch.setattr(settings, "deepseek_max_tokens", 12001)
    assert original != request_fingerprint("system", '{"znp_atom":{}}')


def test_restart_requeues_safe_job_and_pauses_uncertain_one(database, monkeypatch):
    Factory, first_id = database
    with Factory() as db:
        first = db.get(OperationJob, first_id)
        first.status = "running"
        second = OperationJob(
            project_id=first.project_id, kind="comparison",
            status="running", stage="verifying",
            params={"pair_ids":[]}, message="old",
        )
        db.add(second)
        db.flush()
        second_id = second.id
        paused = OperationJob(
            project_id=first.project_id, kind="comparison", status="paused",
            stage="budget_paused", params={"pair_ids": [], "llm_token_budget": 1000},
            message="budget paused",
        )
        db.add(paused)
        db.flush()
        paused_id = paused.id
        db.add(ComparisonLLMCheckpoint(
            job_id=second_id, fingerprint="a"*64, phase="matching",
            status="sent", attempts=1,
        ))
        db.commit()

    monkeypatch.setattr(operations, "SessionLocal", Factory)
    monkeypatch.setattr(settings, "database_url", "sqlite:///recovery-test.db")
    submitted = []
    monkeypatch.setattr(
        operations._workers, "submit",
        lambda callback, ident: submitted.append(ident),
    )
    operations.recover_pending_operations()

    with Factory() as db:
        assert db.get(OperationJob, first_id).status == "queued"
        assert db.get(OperationJob, second_id).status == "paused"
        assert db.get(OperationJob, paused_id).stage == "budget_paused"
    assert submitted == [first_id]


def test_targeted_truncation_reuses_failure_to_split_without_repaying(database):
    from app.ai.deepseek import DeepSeekResponseError

    Factory, job_id = database

    class Model:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, system_prompt, user_prompt):
            import json
            self.calls += 1
            count = len(json.loads(user_prompt)["znp_candidates"])
            if count > 2:
                raise DeepSeekResponseError(
                    "DeepSeek response was truncated; increase DEEPSEEK_MAX_TOKENS."
                )
            return {"links": []}

    import json
    provider = Model()
    full = json.dumps({
        "phase": "targeted", "tu_requirement": {"id": "t1"},
        "znp_candidates": [{"atom_id": f"a{i}"} for i in range(4)],
    })
    small = json.dumps({
        "phase": "targeted", "tu_requirement": {"id": "t1"},
        "znp_candidates": [{"atom_id": f"a{i}"} for i in range(2)],
    })
    with pytest.raises(DeepSeekResponseError, match="truncated"):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="targeted", user_prompt=full,
        )
    assert provider.calls == 1
    # A restarted worker can safely split without paying for full batch again.
    with pytest.raises(DeepSeekResponseError, match="truncated"):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="targeted", user_prompt=full,
        )
    assert provider.calls == 1
    result = CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
        system_prompt="targeted", user_prompt=small,
    )
    assert result == {"links": []}
    assert provider.calls == 2
    assert checkpoint_counts(job_id, Factory)["saved"] == 1
    assert checkpoint_counts(job_id, Factory)["uncertain"] == 0


def test_cancel_takes_precedence_over_pause_even_for_cached_response(database):
    from app.requirements.checkpoints import ComparisonCancelled

    Factory, job_id = database
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.cancel_requested = True
        job.pause_requested = True
        db.commit()
    provider = Spy()
    with pytest.raises(ComparisonCancelled):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="x", user_prompt='{"znp_atom":{"id":"a1"}}',
        )
    assert provider.calls == 0



def test_parallel_checkpoint_reservations_cannot_exceed_budget(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock
    from app.requirements.llm_tracking import TrackedRequirementsLLM, LLMCallLimitExceeded

    Factory, job_id = database
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 3)

    class ConcurrentSpy(Spy):
        def __init__(self):
            super().__init__()
            self.lock = Lock()

        def complete_json(self, **kwargs):
            with self.lock:
                return super().complete_json(**kwargs)

    provider = ConcurrentSpy()
    ledger = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, provider, Factory), max_calls=3)

    def call(i):
        try:
            ledger.complete_json(system_prompt="compare", user_prompt='{"znp_atom":{"id":"a%d"}}' % i)
            return True
        except LLMCallLimitExceeded:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(call, range(16)))
    assert sum(results) == provider.calls == 3
    assert checkpoint_counts(job_id, Factory)["saved"] == 3
    assert ledger.total == 3


def test_token_budget_pause_and_resume_replays_saved_answers(database, monkeypatch):
    from app.requirements.checkpoints import ComparisonTokenBudget

    Factory, job_id = database
    monkeypatch.setattr(settings, "deepseek_max_tokens", 100)
    provider = Spy()
    first = '{"znp_atom":{"id":"a1"}}'
    second = '{"znp_atom":{"id":"a2"}}'
    from app.requirements.checkpoints import estimate_reservation
    reserve = estimate_reservation("compare", first)
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": reserve}
        db.commit()
    wrapper = CheckpointedDeepSeek(job_id, provider, Factory)
    wrapper.complete_json(system_prompt="compare", user_prompt=first)
    with pytest.raises(ComparisonTokenBudget):
        wrapper.complete_json(system_prompt="compare", user_prompt=second)
    assert provider.calls == 1
    totals = checkpoint_counts(job_id, Factory)
    assert totals["tokens_used"] == 0
    assert totals["tokens_reserved"] == 0
    assert totals["tokens_uncertain"] == reserve
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": reserve * 2}
        db.commit()
    restarted = CheckpointedDeepSeek(job_id, provider, Factory)
    restarted.complete_json(system_prompt="compare", user_prompt=first)
    restarted.complete_json(system_prompt="compare", user_prompt=second)
    assert provider.calls == 2
    third = '{"znp_atom":{"id":"a3"}}'
    with pytest.raises(ComparisonTokenBudget):
        restarted.complete_json(system_prompt="compare", user_prompt=third)
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": reserve * 3}
        db.commit()
    CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
        system_prompt="compare", user_prompt=third,
    )
    assert provider.calls == 3


def test_actual_usage_releases_reservation_and_warns_at_eighty_percent(database, monkeypatch):
    Factory, job_id = database
    monkeypatch.setattr(settings, "deepseek_max_tokens", 100)
    class Metered(Spy):
        def last_usage_total(self):
            return 400
    provider = Metered()
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": 500}
        db.commit()
    CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
        system_prompt="x", user_prompt='{"znp_atom":{"id":"a"}}',
    )
    totals = checkpoint_counts(job_id, Factory)
    assert totals["tokens_used"] == 400
    assert totals["tokens_reserved"] == 0
    assert totals["tokens_uncertain"] == 0
    assert totals["token_budget_warning"] is True


@pytest.mark.parametrize("parallelism", [1, 10, 50, 100])
def test_real_parallel_admission_with_local_model(database, monkeypatch, parallelism):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    Factory, job_id = database
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 200)
    gate = Barrier(parallelism, timeout=30) if parallelism > 1 else None
    lock = Lock()
    active = 0
    peak = 0

    class Model:
        def complete_json(self, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            if gate:
                gate.wait()
            with lock:
                active -= 1
            return {"links": []}

    wrapper = CheckpointedDeepSeek(job_id, Model(), Factory)
    def call(i):
        return wrapper.complete_json(
            system_prompt="parallel", user_prompt='{"znp_atom":{"id":"a%d"}}' % i,
        )
    with ThreadPoolExecutor(max_workers=parallelism) as pool:
        assert len(list(pool.map(call, range(parallelism)))) == parallelism
    assert peak == parallelism
    assert checkpoint_counts(job_id, Factory)["saved"] == parallelism


def test_parallel_token_budget_never_admits_more_than_reserved(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.requirements.checkpoints import ComparisonTokenBudget, estimate_reservation

    Factory, job_id = database
    monkeypatch.setattr(settings, "deepseek_max_tokens", 100)
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 100)
    payloads = ['{"znp_atom":{"id":"a%02d"}}' % i for i in range(10)]
    reserve = estimate_reservation("compare", payloads[0])
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": reserve * 3}
        db.commit()
    release = Event()
    class Model(Spy):
        def complete_json(self, **kwargs):
            self.calls += 1
            assert release.wait(10)
            return {"links": []}
    model = Model()
    wrapper = CheckpointedDeepSeek(job_id, model, Factory)
    def call(payload):
        try:
            wrapper.complete_json(system_prompt="compare", user_prompt=payload)
            return True
        except ComparisonTokenBudget:
            return False
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(call, payload) for payload in payloads]
        from time import monotonic, sleep
        deadline = monotonic() + 10
        while monotonic() < deadline:
            counts = checkpoint_counts(job_id, Factory)
            if counts["requests_attempted"] == 3:
                break
            sleep(.01)
        assert counts["requests_attempted"] == 3
        assert counts["tokens_reserved"] == reserve * 3
        release.set()
        assert sum(f.result() for f in futures) == 3
    assert model.calls == 3


def test_parallel_token_budget_waits_for_known_usage_and_keeps_cumulative_cap(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.requirements.checkpoints import estimate_reservation

    Factory, job_id = database
    monkeypatch.setattr(settings, "deepseek_max_tokens", 100)
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 100)
    payloads = ['{"znp_atom":{"id":"a%02d"}}' % i for i in range(4)]
    reserve = estimate_reservation("compare", payloads[0])
    budget = reserve + 3
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": budget}
        db.commit()
    release = Event()
    entered = Event()

    class Model(Spy):
        def complete_json(self, **kwargs):
            self.calls += 1
            counts = checkpoint_counts(job_id, Factory)
            assert counts["tokens_used"] + counts["tokens_reserved"] + counts["tokens_uncertain"] <= budget
            entered.set()
            assert release.wait(5)
            return {"links": []}

        def last_usage_total(self):
            return 1

    model = Model()
    wrapper = CheckpointedDeepSeek(job_id, model, Factory)
    def call(payload):
        return wrapper.complete_json(system_prompt="compare", user_prompt=payload)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(call, payload) for payload in payloads]
        assert entered.wait(5)
        assert model.calls == 1
        release.set()
        assert [f.result(timeout=5) for f in futures] == [{"links": []}] * 4
    totals = checkpoint_counts(job_id, Factory)
    assert totals["tokens_used"] == 4
    assert totals["tokens_reserved"] == totals["tokens_uncertain"] == 0
    assert totals["requests_attempted"] == 4


@pytest.mark.parametrize("failure", ["402", "429", "timeout", "invalid_json"])
def test_provider_failure_keeps_uncertain_reserve_without_automatic_retry(database, failure):
    import httpx
    from app.ai.deepseek import DeepSeekClient
    from app.core.config import Settings

    Factory, job_id = database
    calls = 0
    def handler(request):
        nonlocal calls
        calls += 1
        if failure == "timeout":
            raise httpx.ReadTimeout("local timeout")
        if failure == "invalid_json":
            return httpx.Response(200, json={"choices": [{
                "message": {"content": "invalid"}, "finish_reason": "stop",
            }]})
        return httpx.Response(int(failure), text="local test error")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        model = DeepSeekClient(
            config=Settings(_env_file=None, deepseek_api_key="fake-for-local-test"),
            http_client=http,
        )
        payload = '{"znp_atom":{"id":"a1"}}'
        with pytest.raises(ComparisonInterrupted) as interrupted:
            CheckpointedDeepSeek(job_id, model, Factory).complete_json(
                system_prompt="compare", user_prompt=payload,
            )
        expected = {"402": "HTTP 402", "429": "HTTP 429", "timeout": "timed out"}
        if failure in expected:
            assert expected[failure] in str(interrupted.value)
        assert "local test error" not in str(interrupted.value)
        assert calls == 1
        totals = checkpoint_counts(job_id, Factory)
        assert totals["tokens_used"] == totals["tokens_reserved"] == 0
        assert totals["tokens_uncertain"] > 0
        with pytest.raises(ComparisonUncertain):
            CheckpointedDeepSeek(job_id, model, Factory).complete_json(
                system_prompt="compare", user_prompt=payload,
            )
        assert calls == 1


def test_retry_displays_old_uncertainty_separately_from_new_active_reserve(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.requirements.checkpoints import estimate_reservation

    Factory, job_id = database
    monkeypatch.setattr(settings, "deepseek_max_tokens", 100)
    payload = '{"znp_atom":{"id":"retry"}}'
    reserve = estimate_reservation("compare", payload)
    started = Event()
    release = Event()
    class Model:
        def __init__(self): self.calls = 0
        def complete_json(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("uncertain delivery")
            started.set()
            assert release.wait(5)
            return {"links": []}
    model = Model()
    with pytest.raises(ComparisonInterrupted):
        CheckpointedDeepSeek(job_id, model, Factory).complete_json(
            system_prompt="compare", user_prompt=payload,
        )
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "retry_uncertain": True}
        db.commit()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            CheckpointedDeepSeek(job_id, model, Factory).complete_json,
            system_prompt="compare", user_prompt=payload,
        )
        assert started.wait(5)
        counts = checkpoint_counts(job_id, Factory)
        assert counts["tokens_reserved"] == reserve
        assert counts["tokens_uncertain"] == reserve
        release.set()
        assert future.result() == {"links": []}


def test_legacy_checkpoint_without_usage_blocks_new_billable_calls(database):
    Factory, job_id = database
    with Factory() as db:
        db.add(ComparisonLLMCheckpoint(
            job_id=job_id, fingerprint="c" * 64, phase="matching",
            status="succeeded", response={"links": []}, attempts=1,
        ))
        db.commit()
    provider = Spy()
    counts = checkpoint_counts(job_id, Factory)
    assert counts["unaccounted_attempts"] == 1
    with pytest.raises(ComparisonInterrupted, match="старые запросы"):
        CheckpointedDeepSeek(job_id, provider, Factory).complete_json(
            system_prompt="compare", user_prompt='{"znp_atom":{"id":"new"}}',
        )
    assert provider.calls == 0


def test_grouped_checkpoint_replays_partial_result_and_truncated_batch(database):
    import json
    from app.ai.deepseek import DeepSeekResponseError
    from app.requirements.llm_tracking import TrackedRequirementsLLM

    Factory, job_id = database

    class Model:
        calls = 0

        def complete_json(self, *, system_prompt, user_prompt):
            self.calls += 1
            if len(json.loads(user_prompt)["znp_atoms"]) > 2:
                raise DeepSeekResponseError("DeepSeek response was truncated")
            return {"links": [{"atom_id": "a0", "role": "technical",
                               "role_reason": "technical", "links": [],
                               "search_more": False}]}

    model = Model()
    def prompt(n):
        return json.dumps({"phase": "matching",
                           "znp_atoms": [{"id": f"a{i}"} for i in range(n)],
                           "tu_candidates": {}})

    for _ in range(2):
        llm = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, model, Factory))
        with pytest.raises(DeepSeekResponseError, match="truncated"):
            llm.complete_json(system_prompt="group", user_prompt=prompt(3))
    assert model.calls == 1
    for _ in range(2):
        llm = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, model, Factory))
        answer = llm.complete_json(system_prompt="group", user_prompt=prompt(2))
        assert answer["links"][0]["atom_id"] == "a0"
    assert model.calls == 2
    with Factory() as db:
        records = db.scalars(select(ComparisonLLMCheckpoint).where(
            ComparisonLLMCheckpoint.job_id == job_id)).all()
        assert {record.phase for record in records} == {"matching"}
        assert {record.status for record in records} == {"truncated", "succeeded"}


def test_targeted_has_no_separate_cap_across_restart(database, monkeypatch):
    from app.requirements.llm_tracking import TrackedRequirementsLLM, LLMCallLimitExceeded
    import json

    Factory, job_id = database
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 40)
    monkeypatch.setattr(settings, "requirements_llm_token_budget", 1_000_000)
    monkeypatch.setattr(settings, "requirements_llm_targeted_calls", 35)

    class Metered(Spy):
        def last_usage_total(self):
            return 100

    provider = Metered()

    def request(index):
        return json.dumps({"phase": "targeted", "tu_requirement": {"id": f"t{index}"},
                           "znp_candidates": []})

    def ledger():
        return TrackedRequirementsLLM(
            CheckpointedDeepSeek(job_id, provider, Factory), max_calls=40,
        )

    first = ledger()
    assert first.phase_limits["targeted"] is None
    for i in range(35):
        first.complete_json(system_prompt="targeted", user_prompt=request(i))
    assert not first.phase_exhausted("targeted")

    restarted = ledger()
    for i in range(40):
        restarted.complete_json(system_prompt="targeted", user_prompt=request(i))
    assert provider.calls == 40
    assert restarted.replayed["targeted"] == 35
    assert checkpoint_counts(job_id, Factory)["saved"] == 40
    # The persistent global budget still wins after reconstructing the ledger.
    with pytest.raises(ComparisonInterrupted, match="Общий лимит"):
        restarted.complete_json(system_prompt="targeted", user_prompt=request(40))
    assert provider.calls == 40

    direct = TrackedRequirementsLLM(Spy(), max_calls=2)
    for i in range(2):
        direct.complete_json(system_prompt="targeted", user_prompt=request(i))
    with pytest.raises(LLMCallLimitExceeded) as error:
        direct.complete_json(system_prompt="targeted", user_prompt=request(2))
    assert error.value.scope == "global"

def test_operation_profile_isolated_and_pinned(monkeypatch):
    from app.requirements.operation_profile import new_profile, profile_config
    from app.requirements.checkpoints import estimate_reservation

    monkeypatch.setattr(settings, "deepseek_model", "original-model")
    monkeypatch.setattr(settings, "deepseek_thinking", "disabled")
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_output_target", None)
    monkeypatch.setattr(settings, "requirements_expert_max_tokens", 32000)
    standard = new_profile("standard")
    expert = new_profile("expert", use_tools=True)
    assert "deepseek_api_key" not in expert["config"]
    assert settings.deepseek_thinking == "disabled"
    monkeypatch.setattr(settings, "deepseek_model", "changed-model")
    a, b = profile_config(standard), profile_config(expert)
    assert a.deepseek_model == b.deepseek_model == "original-model"
    assert a.deepseek_thinking == "disabled"
    assert b.deepseek_thinking == "enabled"
    assert b.deepseek_max_tokens == 32000
    assert a.grouped_output_target == b.grouped_output_target == 6000
    assert a.deepseek_connect_attempts == b.deepseek_connect_attempts == 1
    assert request_fingerprint("system", "user", config=a) != request_fingerprint("system", "user", config=b)
    assert estimate_reservation("system", "user", config=b) - estimate_reservation("system", "user", config=a) == 26000
    with pytest.raises(ValueError):
        new_profile("standard", use_tools=True)
    with pytest.raises(ValueError):
        profile_config({**expert, "version": -1})


def _matching_tool_packet():
    import json
    return json.dumps({
        "phase": "matching",
        "znp_atoms": [{"id": "a", "clause_number": "1", "text_id": "za",
                       "candidate_ids": ["r"], "context_candidate_ids": []}],
        "tu_candidates": {"r": {"clause_number": "2", "text_id": "tr"}},
        "text_pool": {"za": "Frequency 55 Hz", "tr": "Frequency 50 Hz"},
        "source_pool": {},
    })


def test_tool_selection_is_saved_before_pause_and_final_resumes(database):
    import json
    from app.core.config import Settings
    from app.requirements.matching_tools import complete_matching
    from app.requirements.llm_tracking import TrackedRequirementsLLM

    Factory, job_id = database

    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=100)
        selections = 0
        finals = 0

        def last_usage_total(self):
            return 23

        def complete_tool_selection(self, **kwargs):
            self.selections += 1
            with Factory() as db:
                db.get(OperationJob, job_id).pause_requested = True
                db.commit()
            return {"reasoning_content": "not for user journal", "tool_calls": [{
                "id": "one", "type": "function", "function": {
                    "name": "get_candidate_context",
                    "arguments": json.dumps({"atom_id": "a", "requirement_ids": ["r"]}),
                },
            }]}

        def complete_json(self, *, system_prompt, user_prompt):
            self.finals += 1
            payload = json.loads(user_prompt)
            assert payload["phase"] == "matching"
            assert payload["tool_results"][0]["result"]["tu"][0]["text"] == "Frequency 50 Hz"
            return {"links": []}

    fake = Model()
    first = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, fake, Factory))
    with pytest.raises(ComparisonPause):
        complete_matching(first, "Compare", _matching_tool_packet())
    with Factory() as db:
        rows = db.scalars(select(ComparisonLLMCheckpoint)).all()
        assert len(rows) == 1 and rows[0].status == "succeeded"
        assert "reasoning_content" not in rows[0].response
        assert rows[0].phase == "matching"
        db.get(OperationJob, job_id).pause_requested = False
        db.commit()
    resumed = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, fake, Factory))
    assert complete_matching(resumed, "Compare", _matching_tool_packet()) == {"links": []}
    assert (fake.selections, fake.finals) == (1, 1)
    assert resumed.trace()["replayed_by_phase"]["matching"] == 1
    assert resumed.trace()["attempted_by_phase"]["matching"] == 1
    totals = checkpoint_counts(job_id, Factory)
    assert totals["requests_attempted"] == 2
    assert totals["tokens_used"] == 46
    assert totals["by_phase"] == {"matching": 2}


def test_tool_selection_direct_json_does_not_pay_for_final(database):
    from app.core.config import Settings
    from app.requirements.matching_tools import complete_matching
    from app.requirements.llm_tracking import TrackedRequirementsLLM

    Factory, job_id = database

    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=100)
        selections = 0

        def last_usage_total(self):
            return 15

        def complete_tool_selection(self, **kwargs):
            self.selections += 1
            return {"content": '{"links": []}'}

        def complete_json(self, **kwargs):
            pytest.fail("A direct answer must not trigger a final request")

    fake = Model()
    for _ in range(2):
        wrapped = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, fake, Factory))
        assert complete_matching(wrapped, "Compare", _matching_tool_packet()) == {"links": []}
    assert fake.selections == 1
    assert checkpoint_counts(job_id, Factory)["requests_attempted"] == 1


def test_tool_selection_fingerprint_contains_schemas():
    from app.requirements.matching_tools import MATCHING_TOOLS

    plain = request_fingerprint("compare", _matching_tool_packet())
    selection = request_fingerprint("compare", _matching_tool_packet(), tools=MATCHING_TOOLS)
    assert plain != selection
    assert selection != request_fingerprint("compare", _matching_tool_packet(), tools=MATCHING_TOOLS[:1])

def test_expert_generation_increase_replays_success_and_retries_only_truncated(database):
    from app.ai.deepseek import DeepSeekResponseError
    from app.core.config import Settings
    from app.requirements.checkpoints import ComparisonGenerationLimit
    from app.requirements.operation_profile import new_profile

    Factory, job_id = database
    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=48000,
                          deepseek_thinking="enabled")
        def __init__(self):
            self.calls = []
        def last_usage_total(self):
            return 100
        def complete_json(self, *, system_prompt, user_prompt, max_tokens=None):
            limit = self.config.deepseek_max_tokens if max_tokens is None else max_tokens
            self.calls.append((system_prompt, limit))
            if system_prompt == "incomplete" and limit == 48000:
                raise DeepSeekResponseError("DeepSeek response was truncated")
            return {"links": []}

    fake = Model()
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_profile": new_profile("expert")}
        db.commit()
    payload = '{"phase":"matching","znp_atoms":[]}'
    first = CheckpointedDeepSeek(job_id, fake, Factory)
    assert first.complete_json(system_prompt="finished", user_prompt=payload) == {"links": []}
    with pytest.raises(ComparisonGenerationLimit):
        first.complete_json(system_prompt="incomplete", user_prompt=payload)
    with pytest.raises(ComparisonGenerationLimit):
        first.complete_json(system_prompt="incomplete", user_prompt=payload)
    assert fake.calls == [("finished", 48000), ("incomplete", 48000)]
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "generation_limit_increases": [64000]}
        db.commit()
    resumed = CheckpointedDeepSeek(job_id, fake, Factory)
    assert resumed.complete_json(system_prompt="finished", user_prompt=payload) == {"links": []}
    assert resumed.complete_json(system_prompt="incomplete", user_prompt=payload) == {"links": []}
    assert resumed.complete_json(system_prompt="new", user_prompt=payload) == {"links": []}
    assert fake.calls == [("finished", 48000), ("incomplete", 48000),
                          ("incomplete", 64000), ("new", 64000)]
    assert checkpoint_counts(job_id, Factory)["requests_attempted"] == 4
    assert checkpoint_counts(job_id, Factory)["tokens_used"] == 400
    assert fake.config.deepseek_max_tokens == 48000


def test_generation_increase_does_not_bypass_uncertain_old_request(database):
    from app.ai.deepseek import DeepSeekAPIError
    from app.core.config import Settings
    from app.requirements.operation_profile import new_profile

    Factory, job_id = database
    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=48000)
        calls = 0
        def complete_json(self, **kwargs):
            self.calls += 1
            raise DeepSeekAPIError("timeout")
    fake = Model()
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_profile": new_profile("expert")}
        db.commit()
    payload = '{"phase":"matching","znp_atoms":[]}'
    with pytest.raises(ComparisonInterrupted):
        CheckpointedDeepSeek(job_id, fake, Factory).complete_json(
            system_prompt="unknown", user_prompt=payload)
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "generation_limit_increases": [64000]}
        db.commit()
    with pytest.raises(ComparisonUncertain):
        CheckpointedDeepSeek(job_id, fake, Factory).complete_json(
            system_prompt="unknown", user_prompt=payload)
    assert fake.calls == 1

def test_authorized_uncertain_retry_uses_increased_limit_and_keeps_old_reservation(database):
    from app.ai.deepseek import DeepSeekAPIError
    from app.core.config import Settings
    from app.requirements.checkpoints import ComparisonTokenBudget
    from app.requirements.operation_profile import new_profile

    Factory, job_id = database

    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=48000)
        def __init__(self):
            self.calls = []
        def last_usage_total(self):
            return None if len(self.calls) == 1 else 100
        def complete_json(self, *, system_prompt, user_prompt, max_tokens=None):
            self.calls.append(max_tokens or self.config.deepseek_max_tokens)
            if len(self.calls) == 1:
                raise DeepSeekAPIError("timeout")
            return {"links": []}

    fake = Model()
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_profile": new_profile("expert")}
        db.commit()
    payload = '{"phase":"matching","znp_atoms":[]}'
    def call():
        return CheckpointedDeepSeek(job_id, fake, Factory).complete_json(
            system_prompt="compare", user_prompt=payload)
    with pytest.raises(ComparisonInterrupted):
        call()
    old_reserved = checkpoint_counts(job_id, Factory)["tokens_uncertain"]
    assert old_reserved > 48000
    with Factory() as db:
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "generation_limit_increases": [64000],
                      "retry_uncertain": True, "llm_token_budget": old_reserved + 1}
        db.commit()
    with pytest.raises(ComparisonTokenBudget):
        call()
    with Factory() as db:
        assert db.scalar(select(ComparisonLLMCheckpoint)).status == "failed"
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "llm_token_budget": 2000000}
        db.commit()
    assert call() == {"links": []}
    with Factory() as db:
        rows = db.scalars(select(ComparisonLLMCheckpoint)).all()
        assert {row.status for row in rows} == {"superseded", "succeeded"}
        job = db.get(OperationJob, job_id)
        job.params = {**job.params, "retry_uncertain": False}
        db.commit()
    assert call() == {"links": []}
    assert fake.calls == [48000, 64000]
    counts = checkpoint_counts(job_id, Factory)
    assert counts["tokens_uncertain"] == old_reserved
    assert counts["tokens_used"] == 100
    assert counts["requests_attempted"] == 2
    assert counts["uncertain"] == 0
    assert counts["saved"] == 1


def test_targeted_no_tools_selection_checkpoint_can_resume_final(database):
    import json
    from types import SimpleNamespace
    from app.core.config import Settings
    from app.requirements.matching_tools import complete_targeted
    from app.requirements.llm_tracking import TrackedRequirementsLLM

    Factory, job_id = database
    rows = [{"clause_id": aid, "obligation_ids": ["claim"]} for aid in ("a", "b", "c")]
    atoms = {aid: SimpleNamespace(text="Служебное примечание", context_sources=[])
             for aid in ("a", "b", "c")}
    atoms["c"].text = "Насос Н-1 предусмотрен."

    def packet(selected):
        return {"phase": "targeted", "tu_requirement": {"id": "r", "text": "Насос Н-1"},
                "obligations": [{"id": "claim", "text": "Насос Н-1"}],
                "znp_candidates": [{"atom_id": row["clause_id"], "text": atoms[row["clause_id"]].text,
                                     "obligation_ids": row["obligation_ids"]} for row in selected]}

    class Model:
        config = Settings(_env_file=None, deepseek_max_tokens=100)
        selections = finals = 0

        def last_usage_total(self):
            return 15

        def complete_tool_selection(self, **kwargs):
            self.selections += 1
            with Factory() as db:
                db.get(OperationJob, job_id).pause_requested = True
                db.commit()
            return {"content": '{"no_tools":true}'}

        def complete_json(self, **kwargs):
            self.finals += 1
            assert [r["atom_id"] for r in json.loads(kwargs["user_prompt"])["znp_candidates"]] == ["a", "b", "c"]
            return {"links": [], "no_links": []}

    model = Model()
    first = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, model, Factory))
    with pytest.raises(ComparisonPause):
        complete_targeted(first, "Compare", packet, rows, atoms, {"claim": "Насос Н-1"})
    with Factory() as db:
        records = db.scalars(select(ComparisonLLMCheckpoint)).all()
        assert len(records) == 1 and records[0].status == "succeeded"
        db.get(OperationJob, job_id).pause_requested = False
        db.commit()
    resumed = TrackedRequirementsLLM(CheckpointedDeepSeek(job_id, model, Factory))
    answer, selected = complete_targeted(resumed, "Compare", packet, rows, atoms, {"claim": "Насос Н-1"})
    assert answer == {"links": [], "no_links": []}
    assert len(selected) == 3 and (model.selections, model.finals) == (1, 1)
    assert checkpoint_counts(job_id, Factory)["requests_attempted"] == 2
