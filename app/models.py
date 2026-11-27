"""Database models. `Base` and `Account` are provided by DSC: do not change them
(migration 0001 creates `accounts` exactly like this).

Add `Transfer` (table `transfers`) and `IdempotencyRecord` (table `idempotency_records`)
below, then write migrations/versions/0002_*.py so that `alembic upgrade head` creates
exactly what these models describe.
"""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Account(Base):  # provided by DSC (migration 0001)
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(32), index=True)
    balance_piastres: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    __table_args__ = (CheckConstraint("balance_piastres >= 0", name="ck_accounts_balance_non_negative"),)


# ---------------------------------------------------------------------------
# Week 3 additions
# ---------------------------------------------------------------------------
class Transfer(Base):
    __tablename__ = "transfers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # "trf_" + 24 hex chars
    from_account_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("accounts.id"), index=True
    )
    to_account_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("accounts.id"), index=True
    )
    amount_piastres: Mapped[int] = mapped_column(Integer)
    memo: Mapped[str | None] = mapped_column(String(140))
    status: Mapped[str] = mapped_column(
        String(16), default="completed", server_default=text("'completed'")
    )

    __table_args__ = (
        CheckConstraint("amount_piastres > 0", name="ck_transfers_amount_positive"),
    )


class IdempotencyRecord(Base):
    """One stored outcome per (customer, Idempotency-Key), replayed on retries."""

    __tablename__ = "idempotency_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(255))
    # sha256 of the canonical request body; detects a reused key with a different body
    request_hash: Mapped[str] = mapped_column(String(64), server_default=text("''"))
    response_status: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    response_body: Mapped[str] = mapped_column(Text, server_default=text("''"))

    __table_args__ = (
        UniqueConstraint("customer_id", "key", name="uq_idempotency_records_customer_key"),
    )