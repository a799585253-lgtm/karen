"""Canonical encoding, hash chain, clock, ids, error taxonomy.

Nothing here knows about Karen's semantics; it is the substrate every other
module is checked against. The one rule that matters: a hash must cover every
semantic field, or the chain is decorative.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass

SCHEMA_VERSION = "2.0.2"
GENESIS = "0" * 64


# ---------------------------------------------------------------- errors
class KarenError(Exception):
    """Every failure carries a machine-readable code. Nothing returns a bare
    success and nothing swallows an exception into a friendly string."""

    code = "INTERNAL"

    def __init__(self, message: str, *, detail: dict | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class InvalidSchema(KarenError):
    code = "INVALID_SCHEMA"


class Unauthorized(KarenError):
    code = "UNAUTHORIZED"


class BudgetExhausted(KarenError):
    code = "BUDGET_EXHAUSTED"


class CallLimitExceeded(KarenError):
    """本轮消息的调用次数上限已到，不再发起新请求。"""
    code = "CALL_LIMIT_EXCEEDED"


class StaleState(KarenError):
    code = "STALE_STATE"


class Duplicate(KarenError):
    code = "DUPLICATE"


class ConflictingDuplicate(KarenError):
    code = "CONFLICTING_DUPLICATE"


class SourceUnverified(KarenError):
    code = "SOURCE_UNVERIFIED"


class ProviderUnavailable(KarenError):
    code = "PROVIDER_UNAVAILABLE"


class OutcomeUnknown(KarenError):
    code = "OUTCOME_UNKNOWN"


class SandboxViolation(KarenError):
    code = "SANDBOX_VIOLATION"


class MigrationFailed(KarenError):
    code = "MIGRATION_FAILED"


# ---------------------------------------------------------------- canonical form
def canon(obj) -> str:
    """Deterministic JSON. Sorted keys, no ambient whitespace, UTF-8 preserved.

    `ensure_ascii=False` matters: an escaped and an unescaped spelling of the
    same Chinese string must not hash differently.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload_hash(payload: dict) -> str:
    return sha256_text(canon(payload))


def event_hash(*, prev: str, seq: int, kind: str, producer: str, origin_kind: str,
               occurred_at: float, observed_at: float, payload_digest: str,
               causal_parents: list[int]) -> str:
    """Covers every semantic column. Omitting one lets a tamperer rewrite it
    without breaking the chain, which is the usual way hash chains fail."""
    material = canon({
        "prev": prev, "seq": seq, "kind": kind, "producer": producer,
        "origin_kind": origin_kind, "occurred_at": occurred_at,
        "observed_at": observed_at, "payload": payload_digest,
        "causal_parents": causal_parents,
    })
    return sha256_text(material)


# ---------------------------------------------------------------- clock
@dataclass
class Clock:
    """Wall clock for timestamps, monotonic for durations.

    A persisted deadline is compared against wall time; a measured duration uses
    the monotonic source. Mixing them silently is how "elapsed 3 seconds" turns
    into "elapsed -57 years" after a clock adjustment.
    """
    skew: float = 0.0

    def now(self) -> float:
        return time.time() + self.skew

    def monotonic(self) -> float:
        return time.monotonic()

    def iso(self, ts: float | None = None) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else self.now()))


# ---------------------------------------------------------------- ids
def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def utc_stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def atomic_write(path: str, data: bytes) -> None:
    """Write via a temp file in the same directory, then rename.

    A crash mid-write must leave either the old file or the new one, never a
    half-written artifact that would then be hashed as if it were real.
    """
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(path)}.tmp{os.getpid()}")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
