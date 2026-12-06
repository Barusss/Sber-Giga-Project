"""Separate active token reservation from older uncertain attempts."""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "comparison_llm_checkpoints",
        sa.Column("tokens_in_flight", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_column("comparison_llm_checkpoints", "tokens_in_flight")
