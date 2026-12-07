"""Record actual usage and estimated reservations for durable comparison calls."""
import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

COLUMNS = ("tokens_used", "tokens_reserved", "usage_attempts", "reserved_attempts")


def upgrade():
    for name in COLUMNS:
        op.add_column(
            "comparison_llm_checkpoints",
            sa.Column(name, sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade():
    for name in reversed(COLUMNS):
        op.drop_column("comparison_llm_checkpoints", name)
