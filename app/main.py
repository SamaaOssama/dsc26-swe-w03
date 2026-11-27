"""Rawaj Pay transfer API (DSC SWE week 3)."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.db import make_engine, make_session_factory
from app.models import Account, IdempotencyRecord, Transfer
from app.settings import Settings

PROBLEM_JSON = "application/problem+json"
PROBLEM_BASE = "https://rawaj.example/problems/"


# --------------------------------------------------------------------------- problems
class Problem(Exception):
    def __init__(self, status: int, slug: str, title: str, detail: str | None = None,
                 headers: dict[str, str] | None = None, extra: dict[str, Any] | None = None):
        self.status = status
        self.slug = slug
        self.title = title
        self.detail = detail
        self.headers = headers or {}
        self.extra = extra or {}

    def body(self) -> dict[str, Any]:
        doc: dict[str, Any] = {"type": PROBLEM_BASE + self.slug, "title": self.title,
                               "status": self.status}
        if self.detail:
            doc["detail"] = self.detail
        doc.update(self.extra)
        return doc


def problem_response(p: Problem) -> JSONResponse:
    return JSONResponse(p.body(), status_code=p.status, headers=p.headers,
                        media_type=PROBLEM_JSON)


def unauthorized() -> Problem:
    return Problem(401, "unauthorized", "Missing or invalid credentials",
                   "Send Authorization: Bearer <token>.",
                   headers={"WWW-Authenticate": "Bearer"})


def account_not_found() -> Problem:
    return Problem(404, "account-not-found", "Account not found")


def invalid(detail: str, errors: list[Any] | None = None) -> Problem:
    extra = {"errors": errors} if errors is not None else None
    return Problem(422, "validation-error", "Request is not valid", detail, extra=extra)


# --------------------------------------------------------------------------- input
class TransferIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_account_id: StrictStr = Field(min_length=1, max_length=32)
    to_account_id: StrictStr = Field(min_length=1, max_length=32)
    amount_piastres: StrictInt = Field(gt=0)
    memo: StrictStr | None = Field(default=None, max_length=140)


def transfer_json(t: Transfer) -> dict[str, Any]:
    return {"id": t.id, "from_account_id": t.from_account_id, "to_account_id": t.to_account_id,
            "amount_piastres": t.amount_piastres, "memo": t.memo, "status": t.status}


# --------------------------------------------------------------------------- rate limit
class TokenBucketLimiter:
    """One continuously refilled bucket per customer, driven by an injectable clock."""

    def __init__(self, capacity: int, refill_per_second: float, clock):
        self.capacity = float(capacity)
        self.rate = float(refill_per_second)
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # customer -> (tokens, last time)
        self._lock = threading.Lock()

    def take(self, customer_id: str) -> int | None:
        """Spend one token. Returns None if allowed, else Retry-After seconds (>= 1)."""
        with self._lock:
            now = self.clock()
            tokens, last = self._buckets.get(customer_id, (self.capacity, now))
            elapsed = max(0.0, now - last)
            tokens = min(self.capacity, tokens + elapsed * self.rate)
            if tokens >= 1.0:
                self._buckets[customer_id] = (tokens - 1.0, now)
                return None
            self._buckets[customer_id] = (tokens, now)
            if self.rate <= 0:
                return 60
            return max(1, math.ceil((1.0 - tokens) / self.rate))


# --------------------------------------------------------------------------- app
def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Rawaj Pay transfers", version="1.0.0")
    engine = make_engine(settings.database_url)
    app.state.engine = engine
    app.state.settings = settings
    session_factory = make_session_factory(engine)
    limiter = TokenBucketLimiter(settings.rate_limit_capacity,
                                 settings.rate_limit_refill_per_second, settings.clock)
    app.state.limiter = limiter
    # SQLite has one writer; serialising transfers in-process also keeps the
    # shared in-memory connection used by tests safe across worker threads.
    write_lock = threading.Lock()

    # ---- error handlers: everything leaves as application/problem+json
    @app.exception_handler(Problem)
    async def _problem(_: Request, exc: Problem):
        return problem_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        return problem_response(invalid("The request did not validate.",
                                        json.loads(json.dumps(exc.errors(), default=str))))

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        titles = {404: "Not found", 405: "Method not allowed"}
        return problem_response(Problem(exc.status_code, f"http-{exc.status_code}",
                                        titles.get(exc.status_code, str(exc.detail)),
                                        headers=dict(exc.headers or {})))

    # ---- helpers
    def authenticate(request: Request) -> str:
        header = request.headers.get("authorization")
        if not header:
            raise unauthorized()
        scheme, _, token = header.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise unauthorized()
        customer_id = settings.api_tokens.get(token)
        if customer_id is None:
            raise unauthorized()
        return customer_id

    def parse_body(raw: bytes) -> TransferIn:
        try:
            data = json.loads(raw) if raw else None
        except (ValueError, UnicodeDecodeError):
            raise invalid("Body must be valid JSON.")
        if not isinstance(data, dict):
            raise invalid("Body must be a JSON object.")
        try:
            body = TransferIn.model_validate(data)
        except ValidationError as e:
            raise invalid("The request body did not validate.",
                          json.loads(e.json(include_url=False, include_context=False)))
        if body.amount_piastres > settings.max_transfer_piastres:
            raise invalid(f"amount_piastres must be at most {settings.max_transfer_piastres}.")
        if body.from_account_id == body.to_account_id:
            raise invalid("Source and destination accounts must differ.")
        return body

    def request_hash(body: TransferIn) -> str:
        canonical = json.dumps(body.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def replay(record: IdempotencyRecord, req_hash: str) -> JSONResponse:
        if record.request_hash != req_hash:
            raise Problem(422, "idempotency-key-reused", "Idempotency key reused",
                          "This Idempotency-Key was already used with a different request body.")
        payload = json.loads(record.response_body)
        media = PROBLEM_JSON if record.response_status >= 400 else "application/json"
        return JSONResponse(payload, status_code=record.response_status, media_type=media,
                            headers={"Idempotent-Replayed": "true"})

    def find_record(session: Session, customer_id: str, key: str) -> IdempotencyRecord | None:
        return session.scalar(select(IdempotencyRecord).where(
            IdempotencyRecord.customer_id == customer_id, IdempotencyRecord.key == key))

    def execute_transfer(session: Session, customer_id: str,
                         body: TransferIn) -> tuple[int, dict[str, Any]]:
        """Runs inside the caller's transaction. Raises Problem for outcomes that are
        not stored (404 / 422); returns (status, payload) for stored outcomes."""
        source = session.scalar(select(Account).where(
            Account.id == body.from_account_id, Account.owner_id == customer_id))
        if source is None:
            raise account_not_found()
        destination = session.get(Account, body.to_account_id)
        if destination is None:
            raise invalid("Destination account does not exist.")

        # Funds check and debit in one statement: no gap for a concurrent transfer.
        debited = session.execute(
            update(Account)
            .where(Account.id == source.id, Account.owner_id == customer_id,
                   Account.balance_piastres >= body.amount_piastres)
            .values(balance_piastres=Account.balance_piastres - body.amount_piastres)
            .execution_options(synchronize_session=False)
        ).rowcount
        if debited != 1:
            return 409, Problem(409, "insufficient-funds", "Insufficient funds",
                                "The source account balance is too low for this transfer.").body()

        session.execute(
            update(Account).where(Account.id == destination.id)
            .values(balance_piastres=Account.balance_piastres + body.amount_piastres)
            .execution_options(synchronize_session=False)
        )
        transfer = Transfer(id="trf_" + secrets.token_hex(12),
                            from_account_id=source.id, to_account_id=destination.id,
                            amount_piastres=body.amount_piastres, memo=body.memo,
                            status="completed")
        session.add(transfer)
        session.flush()
        return 201, transfer_json(transfer)

    # ---- endpoints
    @app.post("/v1/transfers", status_code=201)
    async def create_transfer(request: Request):
        customer_id = authenticate(request)

        retry_after = limiter.take(customer_id)
        if retry_after is not None:
            raise Problem(429, "rate-limited", "Too many requests",
                          f"Retry after {retry_after} second(s).",
                          headers={"Retry-After": str(retry_after)})

        key = request.headers.get("idempotency-key")
        if key is None or key == "":
            raise Problem(400, "idempotency-key-required", "Idempotency-Key header required")

        body = parse_body(await request.body())  # schema failures are never stored
        req_hash = request_hash(body)

        with write_lock:
            for _ in range(2):
                session = session_factory()
                try:
                    with session.begin():
                        record = find_record(session, customer_id, key)
                        if record is not None:
                            return replay(record, req_hash)
                        status, payload = execute_transfer(session, customer_id, body)
                        # Same transaction as the money movement: both commit or neither.
                        session.add(IdempotencyRecord(
                            customer_id=customer_id, key=key, request_hash=req_hash,
                            response_status=status,
                            response_body=json.dumps(payload, separators=(",", ":")),
                        ))
                except IntegrityError:
                    # Another request with the same (customer, key) committed first:
                    # everything here rolled back, so loop once more and replay it.
                    continue
                finally:
                    session.close()
                media = PROBLEM_JSON if status >= 400 else "application/json"
                return JSONResponse(payload, status_code=status, media_type=media)
        raise Problem(409, "request-in-progress", "Request in progress",
                      "A request with this Idempotency-Key is still being processed.")

    @app.get("/v1/accounts/{account_id}")
    def get_account(account_id: str, request: Request):
        customer_id = authenticate(request)
        with session_factory() as session:
            account = session.scalar(select(Account).where(
                Account.id == account_id, Account.owner_id == customer_id))
            if account is None:
                raise account_not_found()
            return {"id": account.id, "balance_piastres": account.balance_piastres,
                    "currency": account.currency}

    @app.get("/v1/transfers/{transfer_id}")
    def get_transfer(transfer_id: str, request: Request):
        customer_id = authenticate(request)
        with session_factory() as session:
            owned = select(Account.id).where(Account.owner_id == customer_id)
            transfer = session.scalar(select(Transfer).where(
                Transfer.id == transfer_id,
                or_(Transfer.from_account_id.in_(owned), Transfer.to_account_id.in_(owned))))
            if transfer is None:
                raise Problem(404, "transfer-not-found", "Transfer not found")
            return transfer_json(transfer)

    return app
