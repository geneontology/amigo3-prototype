"""Hosted chat eligibility and durable, account-scoped spending reservations."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class ChatPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_ids: list[StrictInt]
    member_daily_cents: StrictInt = Field(ge=0)
    public_daily_cents: StrictInt = Field(default=0, ge=0)
    site_daily_cents: StrictInt = Field(gt=0)
    source: dict = Field(default_factory=dict)

    def allowance(self, user_id: int) -> int:
        """Return the daily allowance in millionths of a dollar."""
        if type(user_id) is not int or user_id <= 0:
            return 0
        cents = self.member_daily_cents if user_id in self.member_ids else self.public_daily_cents
        return cents * 10_000


def read_policy(path: Path) -> ChatPolicy:
    policy = ChatPolicy.model_validate_json(path.read_text())
    if any(identifier <= 0 for identifier in policy.member_ids):
        raise ValueError("Member IDs must be positive GitHub account IDs")
    return policy


def eligibility(path: Path):
    """A test of which accounts may chat, from one read of the policy file."""
    try:
        policy = read_policy(path)
    except (OSError, ValueError):
        return lambda user_id: False
    return lambda user_id: policy.allowance(user_id) > 0


def eligible(path: Path, user_id: int) -> bool:
    return eligibility(path)(user_id)


class BudgetExceeded(ValueError):
    pass


class BudgetLedger:
    """Reserve before provider calls, settle only when actual usage is known.

    Reservations survive cancellation, ambiguous provider errors and process loss.
    Concurrent sessions and repeated logins share the numeric GitHub identity.
    Days are UTC; an in-flight reservation remains on its original day.
    """

    def __init__(self, path: Path):
        self.path = path
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS spend ("
                "id TEXT PRIMARY KEY, day TEXT NOT NULL, user_id INTEGER NOT NULL, "
                "amount INTEGER NOT NULL CHECK(amount >= 0), settled INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS spend_day_user ON spend(day, user_id)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, user_id: int, amount: int, policy: ChatPolicy, *, day: str | None = None) -> str:
        if type(amount) is not int or amount <= 0:
            raise ValueError("Reserve a positive integer number of microdollars")
        allowance = policy.allowance(user_id)
        if not allowance:
            raise BudgetExceeded("Chat is currently available to approved GOC users only.")
        day = day or datetime.now(UTC).date().isoformat()
        reservation = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            total, own = db.execute(
                "SELECT coalesce(sum(amount),0), "
                "coalesce(sum(CASE WHEN user_id=? THEN amount ELSE 0 END),0) FROM spend WHERE day=?",
                (user_id, day),
            ).fetchone()
            if total + amount > policy.site_daily_cents * 10_000:
                raise BudgetExceeded(
                    "The site's daily chat budget is exhausted. Please try again tomorrow (UTC)."
                )
            if own + amount > allowance:
                raise BudgetExceeded(
                    "Your daily chat allowance is exhausted. Please try again tomorrow (UTC)."
                )
            db.execute(
                "INSERT INTO spend(id,day,user_id,amount) VALUES(?,?,?,?)",
                (reservation, day, user_id, amount),
            )
        return reservation

    def settle(self, reservation: str, amount: int):
        if type(amount) is not int or amount < 0:
            raise ValueError("Usage must be a nonnegative integer number of microdollars")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT amount,settled FROM spend WHERE id=?", (reservation,)).fetchone()
            if row is None or row[1]:
                raise ValueError("Unknown or already settled reservation")
            if amount > row[0]:
                # Keep all actual spend even if the provider violated our upper bound.
                db.execute("UPDATE spend SET amount=?,settled=1 WHERE id=?", (amount, reservation))
                db.commit()
                raise ValueError("Provider usage exceeded its reserved maximum; review model pricing")
            db.execute("UPDATE spend SET amount=?,settled=1 WHERE id=?", (amount, reservation))

    def usage(self, user_id: int) -> dict:
        day = datetime.now(UTC).date().isoformat()
        with self.connect() as db:
            amount = db.execute(
                "SELECT coalesce(sum(amount),0) FROM spend WHERE day=? AND user_id=?", (day, user_id)
            ).fetchone()[0]
        return {"day": day, "used_or_reserved_usd": f"{amount / 1_000_000:.6f}"}
