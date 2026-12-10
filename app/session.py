import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .engine import process_event
from .llm_compiler import GeminiRuleCompiler
from .models import RequestError, canonical_payload, event_fields, parse_timestamp


@dataclass
class PendingEvent:
    event: dict
    payload: str
    future: asyncio.Future
    deadline: float
    timeout_task: asyncio.Task | None = None


@dataclass
class SessionState:
    balances: dict[str, int]
    hold_capacity: int
    gap_timeout_ms: int
    next_expected_seq: int = 1
    last_processed_ts: datetime | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    history: list[dict] = field(default_factory=list)
    processed: dict[int, tuple[str, int, dict]] = field(default_factory=dict)
    processed_events: dict[int, dict] = field(default_factory=dict)
    pending: dict[int, PendingEvent] = field(default_factory=dict)
    ruleset: dict = field(default_factory=lambda: {
        "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [],
    })
    frozen: set[str] = field(default_factory=set)
    confirmed_fraud: set[Any] = field(default_factory=set)
    open_holds: dict[int, dict] = field(default_factory=dict)
    hold_counts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_start(cls, event: dict) -> "SessionState":
        config = event["config"]
        return cls(
            balances={item["account_id"]: item["balance"] for item in config["accounts"]},
            hold_capacity=config["hold_capacity_per_hour"],
            gap_timeout_ms=config["gap_timeout_ms"],
        )


class SessionStore:
    def __init__(self, gemini_compiler: GeminiRuleCompiler | None = None) -> None:
        self.sessions: dict[str, SessionState] = {}
        self.lock = asyncio.Lock()
        self.gemini_compiler = gemini_compiler or GeminiRuleCompiler()

    async def aclose(self) -> None:
        await self.gemini_compiler.aclose()

    async def submit(self, event: dict) -> tuple[int, dict]:
        loop = asyncio.get_running_loop()
        arrived = loop.time()
        session_id = event["session_id"]
        if event["type"] == "SESSION_START":
            async with self.lock:
                session = self.sessions.get(session_id)
                if session is None:
                    session = SessionState.from_start(event)
                    self.sessions[session_id] = session
        else:
            session = self.sessions.get(session_id)
            if session is None:
                raise RequestError("UNKNOWN_SESSION")

        self._validate_accounts(session, event)
        payload = canonical_payload(event)
        future: asyncio.Future | None = None
        async with session.lock:
            await self._expire_due(session, loop.time())
            processed = session.processed.get(event["seq"])
            if processed is not None:
                if processed[0] != payload:
                    raise RequestError("PAYLOAD_MISMATCH", 409)
                return processed[1], processed[2]
            pending = session.pending.get(event["seq"])
            if pending is not None:
                if pending.payload != payload:
                    raise RequestError("PAYLOAD_MISMATCH", 409)
                future = pending.future
            elif event["seq"] < session.next_expected_seq:
                raise RequestError("STALE_SEQ", 409)
            elif event["seq"] == session.next_expected_seq:
                result = await self._process_and_record(session, event, payload)
                await self._drain(session)
                return result
            else:
                future = loop.create_future()
                pending = PendingEvent(
                    event, payload, future,
                    arrived + min(session.gap_timeout_ms / 1000, 7.5),
                )
                session.pending[event["seq"]] = pending
                pending.timeout_task = asyncio.create_task(
                    self._wait_for_deadline(session, pending)
                )

        return await asyncio.shield(future)

    async def _wait_for_deadline(self, session: SessionState, pending: PendingEvent) -> None:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(max(0, pending.deadline - loop.time()))
        async with session.lock:
            await self._expire_due(session, loop.time())

    async def _expire_due(self, session: SessionState, now: float) -> None:
        while True:
            expired = [item for item in session.pending.values() if item.deadline <= now]
            if not expired:
                return
            target = min(expired, key=lambda item: item.deadline).event["seq"]
            while target in session.pending:
                session.next_expected_seq = min(session.pending)
                await self._drain(session)

    @staticmethod
    def _validate_accounts(session: SessionState, event: dict) -> None:
        if event["type"] in {"TRANSFER", "BILL_PAY", "CARD_TXN", "MFS_CASHOUT",
                             "SALARY_CREDIT", "REMITTANCE_IN"}:
            if event["account_id"] not in session.balances:
                raise RequestError("UNKNOWN_ACCOUNT")
        if (
            event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
            and event["counterparty"]["account_id"] not in session.balances
        ):
            raise RequestError("UNKNOWN_ACCOUNT")

    async def _process_and_record(
        self, session: SessionState, event: dict, payload: str,
    ) -> tuple[int, dict]:
        timestamp = parse_timestamp(event["ts"])
        if session.last_processed_ts is not None and timestamp <= session.last_processed_ts:
            raise RequestError("INVALID_FIELD")
        event = event_fields(event)
        status, response = await process_event(session, event, self.gemini_compiler)
        result = (status, response)
        session.processed[event["seq"]] = (payload, status, response)
        session.processed_events[event["seq"]] = event
        session.next_expected_seq = event["seq"] + 1
        session.last_processed_ts = timestamp
        return result

    async def _drain(self, session: SessionState) -> None:
        while session.next_expected_seq in session.pending:
            seq = session.next_expected_seq
            pending = session.pending.pop(seq)
            if (
                pending.timeout_task is not None
                and pending.timeout_task is not asyncio.current_task()
            ):
                pending.timeout_task.cancel()
            try:
                result = await self._process_and_record(
                    session, pending.event, pending.payload,
                )
                if not pending.future.done():
                    pending.future.set_result(result)
            except RequestError as exc:
                if not pending.future.done():
                    pending.future.set_exception(exc)
                break
            except Exception as exc:
                if not pending.future.done():
                    pending.future.set_exception(exc)
                raise
