"""Remove standalone IEC/EN references from extracted normative data.

They cannot be confirmed by Rosstandart and only inflate normative lists and
statistics. ГОСТ IEC / ГОСТ Р МЭК are Russian standards and stay untouched.
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _code_from_value(value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="ignore")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, dict):
        code = value.get("code")
        return code if isinstance(code, str) else None
    return None


def _ignored(code: str | None) -> bool:
    if not code:
        return False
    normalized = " ".join(code.upper().split())
    return normalized.startswith(("IEC ", "EN ", "IEC/", "EN/")) or normalized in {"IEC", "EN"}


def _table(name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), autoload_with=op.get_bind())


def upgrade():
    bind = op.get_bind()
    facts = _table("facts")
    evidence = _table("fact_evidence")
    ignored_ids = []
    for row in bind.execute(sa.select(facts.c.id, facts.c.value)).all():
        if _ignored(_code_from_value(row.value)):
            ignored_ids.append(row.id)
    if ignored_ids:
        bind.execute(sa.delete(evidence).where(evidence.c.fact_id.in_(ignored_ids)))
        bind.execute(sa.delete(facts).where(facts.c.id.in_(ignored_ids)))

    # Unknown IEC/EN snapshots would otherwise keep the code in the expert
    # report even after the source fact is gone.
    bind.execute(sa.text(
        "DELETE FROM normative_verifications "
        "WHERE UPPER(code) LIKE 'IEC %' OR UPPER(code) LIKE 'EN %' "
        "OR UPPER(code) LIKE 'IEC/%' OR UPPER(code) LIKE 'EN/%' "
        "OR UPPER(code) IN ('IEC', 'EN')"
    ))

    # Findings are only created for obsolete documents; filter their JSON
    # evidence so a legacy manual IEC/EN status cannot leak into the UI.
    findings = _table("findings")
    finding_ids = []
    for row in bind.execute(sa.select(findings.c.id, findings.c.evidence)).all():
        items = row.evidence
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except (TypeError, ValueError):
                items = []
        if isinstance(items, list) and any(
            isinstance(item, dict) and _ignored(item.get("normative_code"))
            for item in items
        ):
            finding_ids.append(row.id)
    if finding_ids:
        bind.execute(sa.delete(findings).where(findings.c.id.in_(finding_ids)))


def downgrade():
    # Deleted unsupported references are intentionally not restored.
    pass
