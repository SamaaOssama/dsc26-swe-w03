"""transfers and idempotency_records

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "transfers",
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("from_account_id", sa.String(32), nullable=False),
        sa.Column("to_account_id", sa.String(32), nullable=False),
        sa.Column("amount_piastres", sa.Integer(), nullable=False),
        sa.Column("memo", sa.String(140), nullable=True),
        sa.Column("status", sa.String(16), server_default=sa.text("'completed'"), nullable=False),
        sa.CheckConstraint("amount_piastres > 0", name="ck_transfers_amount_positive"),
        sa.ForeignKeyConstraint(["from_account_id"], ["accounts.id"]),
        sa.ForeignKeyConstraint(["to_account_id"], ["accounts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("transfers") as batch:
        batch.create_index("ix_transfers_from_account_id", ["from_account_id"])
        batch.create_index("ix_transfers_to_account_id", ["to_account_id"])

    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("customer_id", sa.String(64), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), server_default=sa.text("''"), nullable=False),
        sa.Column("response_status", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("response_body", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("customer_id", "key", name="uq_idempotency_records_customer_key"),
    )


def downgrade() -> None:
    # Only the week-3 tables go; accounts and its rows are untouched.
    op.drop_table("idempotency_records")
    with op.batch_alter_table("transfers") as batch:
        batch.drop_index("ix_transfers_to_account_id")
        batch.drop_index("ix_transfers_from_account_id")
    op.drop_table("transfers")
