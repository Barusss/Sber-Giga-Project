"""Structural checks for decoded benchmark answers."""
import copy
import json

from app.benchmarks.answer_checks import AnswerCheckResult, check_answer
from app.benchmarks.schema import RELATIONS
from app.requirements.grouped_matching import split_reply, technical_content, validate_part_checks
from benchmark_fixtures import default_answer_rows, make_answer_content, make_payload


def decoded_answer(payload):
    return json.loads(make_answer_content(payload))


def test_check_answer_accepts_valid_link():
    payload = make_payload()
    result = check_answer(payload, decoded_answer(payload))
    assert result == AnswerCheckResult(
        valid=True,
        actual_links=frozenset({("znp-1", "tu-1", "conflicts")}),
        error=None,
        technical_role_errors=0,
        invalid_links=0,
    )


def test_check_answer_rejects_missing_or_duplicate_atom_rows():
    payload = make_payload()
    decoded = decoded_answer(payload)

    missing = copy.deepcopy(decoded)
    missing["links"] = [row for row in missing["links"] if row["atom_id"] != "znp-2"]
    result = check_answer(payload, missing)
    assert result.valid is False
    assert result.error == "invalid_answer_rows"
    assert result.actual_links == frozenset()

    duplicate = copy.deepcopy(decoded)
    duplicate["links"].append(copy.deepcopy(duplicate["links"][0]))
    result = check_answer(payload, duplicate)
    assert result.valid is False
    assert result.error == "invalid_answer_rows"


def test_check_answer_rejects_technical_text_in_metadata_role():
    payload = make_payload()
    decoded = decoded_answer(payload)
    decoded["links"][0]["role"] = "metadata"
    decoded["links"][0]["links"] = []
    assert technical_content(payload["text_pool"]["t2"])
    result = check_answer(payload, decoded)
    assert result.valid is False
    assert result.technical_role_errors == 1
    assert result.actual_links == frozenset()


def test_check_answer_rejects_link_outside_candidate_scope_and_unknown_relation():
    payload = make_payload()

    outside = decoded_answer(payload)
    outside["links"][0]["links"][0]["requirement_id"] = "tu-2"
    result = check_answer(payload, outside)
    assert result.valid is False
    assert result.invalid_links == 1
    assert result.actual_links == frozenset()

    relation = decoded_answer(payload)
    relation["links"][0]["links"][0]["relation"] = "unknown"
    result = check_answer(payload, relation)
    assert result.valid is False
    assert result.invalid_links == 1


def test_check_answer_rejects_non_string_relation_without_raising():
    payload = make_payload()
    for relation in (["supports"], {"value": "supports"}):
        decoded = decoded_answer(payload)
        decoded["links"][0]["links"][0]["relation"] = relation
        result = check_answer(payload, decoded)
        assert result.valid is False
        assert result.invalid_links == 1
        assert result.actual_links == frozenset()


def test_check_answer_rejects_bad_quotes():
    payload = make_payload()

    wrong = decoded_answer(payload)
    wrong["links"][0]["links"][0]["znp_quote"] = "нет такого текста"
    result = check_answer(payload, wrong)
    assert result.valid is False
    assert result.invalid_links == 1

    empty = decoded_answer(payload)
    empty["links"][0]["links"][0]["znp_quote"] = "   "
    result = check_answer(payload, empty)
    assert result.valid is False
    assert result.invalid_links == 1

    long_payload = copy.deepcopy(payload)
    long_payload["text_pool"]["t2"] = "а" * 601
    long_quote = decoded_answer(payload)
    long_quote["links"][0]["links"][0]["znp_quote"] = "а" * 601
    result = check_answer(long_payload, long_quote)
    assert result.valid is False
    assert result.invalid_links == 1


def test_check_answer_ignores_extra_reasoning_and_confidence_fields():
    payload = make_payload()
    decoded = decoded_answer(payload)
    decoded["confidence"] = 0.42
    decoded["links"][0]["reasoning"] = "Дополнительный текст"
    decoded["links"][0]["confidence"] = 0.9
    decoded["links"][0]["links"][0]["reasoning"] = "Пояснение"
    result = check_answer(payload, decoded)
    assert result.valid is True
    assert result.actual_links == frozenset({("znp-1", "tu-1", "conflicts")})


def test_check_answer_validates_part_checks_when_review_parts_present():
    payload = make_payload()
    payload["znp_atoms"][0]["review_parts"] = [
        {"part": 1, "text_id": "t2"},
        {"part": 2, "text_id": "t2"},
    ]
    decoded = decoded_answer(payload)
    row = decoded["links"][0]
    row["part_checks"] = [
        {"part": 1, "status": "linked"},
        {"part": 2, "status": "linked"},
    ]
    result = check_answer(payload, decoded)
    assert result.valid is True
    assert result.actual_links == frozenset({("znp-1", "tu-1", "conflicts")})

    incomplete = copy.deepcopy(decoded)
    incomplete["links"][0]["part_checks"] = [{"part": 1, "status": "linked"}]
    result = check_answer(payload, incomplete)
    assert result.valid is False

    uncertain = copy.deepcopy(decoded)
    uncertain["links"][0]["part_checks"][1]["status"] = "uncertain"
    result = check_answer(payload, uncertain)
    assert result.valid is False


def test_check_answer_does_not_depend_on_reasoning_in_split_reply():
    payload = make_payload()
    decoded = decoded_answer(payload)
    assert split_reply(decoded, {atom["id"] for atom in payload["znp_atoms"]})
    assert RELATIONS == frozenset({"supports", "partial", "conflicts"})
    assert validate_part_checks is not None
