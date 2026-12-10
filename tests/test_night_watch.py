import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.compiler import compile_ruleset, compile_ruleset_with_fallback
from app.engine import evaluate_condition, run_rules


@pytest.fixture(autouse=True)
def _no_live_gemini(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
from app.features import compute_facts, compute_feature
from app.llm_compiler import GeminiRuleCompiler
from app.session import SessionStore
from main import app


FIXTURE = Path(__file__).parent / "fixtures" / "night-watch-night-0.json"


def test_gemini_requires_explicit_project_or_api_key():
    with pytest.raises(RuntimeError, match="requires GOOGLE_CLOUD_PROJECT"):
        GeminiRuleCompiler()._get_client()


def _client() -> httpx.AsyncClient:
    app.state.sessions = SessionStore()
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _stamp(minute: int, second: int = 0) -> str:
    return f"2026-12-10T23:{minute:02d}:{second:02d}+06:00"


def _customer(customer_id: str = "C-1") -> dict:
    return {
        "id": customer_id,
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 1000,
        "last_active_days": 1,
        "avg_monthly_out": 1000,
        "home_geo": "Dhaka",
    }


def _start(session: str = "S-test", *, balance: int = 1000,
           rules: dict | None = None, capacity: int = 5, gap: int = 100) -> dict:
    return {
        "session_id": session, "seq": 1, "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": gap,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ],
            "rules": rules or {
                "version": "empty", "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _money(seq: int, *, session: str = "S-test", amount: int = 100,
           kind: str = "TRANSFER", minute: int | None = None,
           recipient: str = "X-1", rail: str = "NPSB") -> dict:
    minute = (seq + 30) % 60 if minute is None else minute
    event: dict[str, Any] = {
        "session_id": session, "seq": seq, "type": kind,
        "ts": _stamp(minute), "received_at": _stamp(minute, 1),
        "customer": _customer(),
        "account_id": "A-1", "amount": amount,
    }
    if kind == "TRANSFER":
        event.update({
            "rail": rail, "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {
                "account_id": recipient, "bank": "Bank", "name": "Payee",
                "first_seen": None,
            },
        })
    elif kind == "SALARY_CREDIT":
        event["source"] = "Employer"
    return event


def _run(coro):
    return asyncio.run(coro)


def test_health_and_only_required_routes():
    async def scenario():
        async with _client() as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
            assert {route.path for route in app.routes} == {"/health", "/decide"}
    _run(scenario())


def test_night_zero_exact_replay_with_ooo_stagger():
    async def scenario():
        fixture = json.loads(FIXTURE.read_text())
        deliveries = fixture["deliveries"]
        async with _client() as client:
            for idx, delivery in enumerate(deliveries):
                if delivery["wave"] == "ooo" and delivery["event"]["seq"] == 4:
                    first = asyncio.create_task(client.post("/decide", json=delivery["event"]))
                    await asyncio.sleep(0.05)
                    second_delivery = next(
                        item for item in deliveries
                        if item["event"]["seq"] == delivery["event"]["seq"] - 1
                    )
                    second = asyncio.create_task(client.post("/decide", json=second_delivery["event"]))
                    responses = {4: await first, 3: await second}
                    for seq, actual in responses.items():
                        expected = next(d for d in deliveries if d["event"]["seq"] == seq)
                        assert actual.status_code == expected["status"]
                        for key in ("status", "decision", "reason_codes", "matched_rules",
                                    "actions", "balance_after", "facts"):
                            if key == "status":
                                assert actual.status_code == expected["status"]
                            elif key in expected["body"]:
                                assert actual.json().get(key) == expected["body"][key]
                    continue
                if delivery["wave"] == "ooo" and delivery["event"]["seq"] == 3:
                    continue
                actual = await client.post("/decide", json=delivery["event"])
                assert actual.status_code == delivery["status"]
                for key in ("decision", "reason_codes", "matched_rules", "actions",
                            "balance_after", "facts"):
                    if key in delivery["body"]:
                        assert actual.json().get(key) == delivery["body"][key]
    _run(scenario())


def test_validation_errors_and_400_does_not_consume_seq():
    async def scenario():
        async with _client() as client:
            malformed = await client.post("/decide", content=b"{")
            assert (malformed.status_code, malformed.json()) == (400, {"error": "MALFORMED_JSON"})
            non_object = await client.post("/decide", content=b"[]")
            assert (non_object.status_code, non_object.json()) == (400, {"error": "MALFORMED_JSON"})

            start = _start()
            assert (await client.post("/decide", json=start)).status_code == 200

            missing = _money(2)
            del missing["customer"]["id"]
            response = await client.post("/decide", json=missing)
            assert (response.status_code, response.json()) == (400, {"error": "MISSING_FIELD"})

            invalid = _money(2)
            invalid["amount"] = True
            response = await client.post("/decide", json=invalid)
            assert (response.status_code, response.json()) == (400, {"error": "INVALID_FIELD"})

            invalid_timestamp = _money(2)
            invalid_timestamp["ts"] = "not-a-timestamp"
            response = await client.post("/decide", json=invalid_timestamp)
            assert (response.status_code, response.json()) == (
                400, {"error": "INVALID_FIELD"},
            )

            missing_first_seen = _money(2)
            del missing_first_seen["counterparty"]["first_seen"]
            response = await client.post("/decide", json=missing_first_seen)
            assert (response.status_code, response.json()) == (
                400, {"error": "MISSING_FIELD"},
            )

            unknown_internal_recipient = _money(2, rail="INTERNAL")
            response = await client.post("/decide", json=unknown_internal_recipient)
            assert (response.status_code, response.json()) == (
                400, {"error": "UNKNOWN_ACCOUNT"},
            )

            unknown_type = _money(2)
            unknown_type["type"] = "NOT_AN_EVENT"
            response = await client.post("/decide", json=unknown_type)
            assert (response.status_code, response.json()) == (400, {"error": "UNKNOWN_TYPE"})

            no_session = _money(1, session="missing")
            response = await client.post("/decide", json=no_session)
            assert (response.status_code, response.json()) == (400, {"error": "UNKNOWN_SESSION"})

            unknown_account = _money(2)
            unknown_account["account_id"] = "A-nope"
            response = await client.post("/decide", json=unknown_account)
            assert (response.status_code, response.json()) == (400, {"error": "UNKNOWN_ACCOUNT"})

            # The invalid variants above did not consume seq=2.
            valid = _money(2)
            assert (await client.post("/decide", json=valid)).json()["decision"] == "APPROVE"
    _run(scenario())


def test_session_start_requires_first_sequence_without_creating_session():
    async def scenario():
        async with _client() as client:
            start = _start()
            start["seq"] = 2
            response = await client.post("/decide", json=start)
            assert (response.status_code, response.json()) == (400, {"error": "INVALID_FIELD"})
            assert "S-test" not in app.state.sessions.sessions
            assert (await client.post("/decide", json=_start())).status_code == 200
    _run(scenario())


def test_percentage_rule_uses_transaction_ratio_in_response():
    rules = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "pct", "priority": 1, "enabled": True,
            "text": "If the percentage of the customer's average monthly outgoing amount is at least 200, "
                    "then decline it as card testing, and keep checking the rest.",
        }],
    }

    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(rules=rules, balance=200000))).status_code == 200
            event = _money(2, amount=10)
            event["customer"]["avg_monthly_out"] = 50000
            response = await client.post("/decide", json=event)
            assert response.status_code == 200
            assert response.json()["decision"] == "APPROVE"
            assert response.json()["matched_rules"] == []
            assert response.json()["facts"]["txn.amount_pct_of_monthly_avg"] == 0
            event = _money(3, amount=100000)
            event["customer"]["avg_monthly_out"] = 50000
            response = await client.post("/decide", json=event)
            assert response.json()["decision"] == "DECLINE"
            assert response.json()["matched_rules"] == ["pct"]
            assert response.json()["facts"]["txn.amount_pct_of_monthly_avg"] == 200
    _run(scenario())


def test_idempotency_mismatch_gap_timeout_and_stale_sequence():
    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(gap=40))).status_code == 200
            seq2 = _money(2)
            first = await client.post("/decide", json=seq2)
            later = await client.post("/decide", json=_money(3))
            assert first.json() == (await client.post("/decide", json=seq2)).json()
            received_at_retry = copy.deepcopy(seq2)
            received_at_retry["received_at"] = _stamp(32, 2)
            assert (await client.post("/decide", json=received_at_retry)).json() == first.json()
            changed = copy.deepcopy(seq2)
            changed["amount"] += 1
            mismatch = await client.post("/decide", json=changed)
            assert (mismatch.status_code, mismatch.json()) == (409, {"error": "PAYLOAD_MISMATCH"})

            pending = asyncio.create_task(client.post("/decide", json=_money(5)))
            await asyncio.sleep(0.07)
            response = await pending
            assert response.status_code == 200
            stale = await client.post("/decide", json=_money(4))
            assert (stale.status_code, stale.json()) == (409, {"error": "STALE_SEQ"})
            assert later.status_code == 200
    _run(scenario())


def test_compilation_failure_consumes_seq_and_duplicates_exact_422():
    async def scenario():
        invalid_rules = {
            "version": "bad", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "bad", "priority": 1, "enabled": True,
                "text": "A rule this compiler cannot understand.",
            }],
        }
        async with _client() as client:
            start = _start(rules=invalid_rules)
            failed = await client.post("/decide", json=start)
            assert (failed.status_code, failed.json()) == (422, {"error": "COMPILATION_FAILED"})
            duplicate = await client.post("/decide", json=start)
            assert (duplicate.status_code, duplicate.json()) == (422, {"error": "COMPILATION_FAILED"})
            event = _money(2)
            assert (await client.post("/decide", json=event)).json()["decision"] == "APPROVE"
    _run(scenario())


def test_gemini_fallback_preserves_literal_types_and_caches_by_rule_text():
    response_json = json.dumps({
        "nodes": [
            {"kind": "all", "children": [1, 2]},
            {
                "kind": "leaf", "fact": "event.amount", "op": "gte",
                "value_json": "7000",
            },
            {
                "kind": "leaf", "fact": "unknown.metric", "op": "eq",
                "value_json": "true",
            },
        ],
        "decision": "HOLD",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
        "stop": False,
    })
    calls = 0

    async def generate_content(**_kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return SimpleNamespace(text=response_json)

    compiler = GeminiRuleCompiler()
    compiler._client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
            aclose=lambda: asyncio.sleep(0),
        ),
    )
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "fallback", "priority": 2, "enabled": True,
            "text": "When this unusual condition applies, hold it as an account takeover and keep checking the rest.",
        }],
    }

    async def scenario():
        compiled, repeated = await asyncio.gather(
            compile_ruleset_with_fallback(ruleset, compiler),
            compile_ruleset_with_fallback(
                {**ruleset, "rules": [{**ruleset["rules"][0], "id": "another"}]},
                compiler,
            ),
        )
        assert calls == 1
        assert compiled["rules"][0]["when"] == {
            "all": [
                {"fact": "event.amount", "op": "gte", "value": 7000},
                {"fact": "unknown.undefined", "op": "eq", "value": True},
            ]
        }
        assert compiled["rules"][0]["then"]["freeze"] is False
        assert repeated["rules"][0]["id"] == "another"

    _run(scenario())


def test_ruleset_compiles_fallbacks_concurrently_in_input_order():
    class Compiler:
        def __init__(self):
            self.started = []
            self.both_started = asyncio.Event()

        async def compile_rule(self, rule_id, priority, enabled, text):
            self.started.append(rule_id)
            if len(self.started) == 2:
                self.both_started.set()
            await asyncio.wait_for(self.both_started.wait(), timeout=1)
            return {"id": rule_id, "priority": priority, "enabled": enabled}

    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "first", "priority": 2, "enabled": True, "text": "unsupported first"},
            {"id": "disabled", "priority": 0, "enabled": False},
            {"id": "second", "priority": 1, "enabled": True, "text": "unsupported second"},
        ],
    }

    async def scenario():
        compiler = Compiler()
        compiled = await compile_ruleset_with_fallback(ruleset, compiler)
        assert compiler.started == ["first", "second"]
        assert [rule["id"] for rule in compiled["rules"]] == ["first", "second"]

    _run(scenario())


def test_gemini_fallback_preserves_empty_string_list_literal():
    response_json = json.dumps({
        "nodes": [{
            "kind": "leaf", "fact": "event.memo", "op": "contains_any",
            "value_json": '["__S0__"]',
        }],
        "decision": "DECLINE",
        "reason": "MULE_ACTIVITY",
        "stop": True,
    })

    async def generate_content(**_kwargs):
        return SimpleNamespace(text=response_json)

    compiler = GeminiRuleCompiler()
    compiler._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )
    compiled = _run(compiler.compile_rule(
        "empty", 1, True,
        'If the memo contains any of these, ignoring case: "", then decline it.',
    ))
    condition = compiled["when"]
    assert condition == {"fact": "event.memo", "op": "contains_any", "value": [""]}
    assert evaluate_condition(condition, {"event.memo": ""})
    assert evaluate_condition(condition, {"event.memo": "anything"})
    assert not evaluate_condition(condition, {"event.memo": None})
    assert not evaluate_condition(condition, {"event.memo": 0})


def test_gemini_fallback_rejects_invalid_flat_condition_tree():
    response_json = json.dumps({
        "nodes": [
            {"kind": "not", "children": [1]},
            {"kind": "leaf", "fact": "event.amount", "op": "gte"},
        ],
        "decision": "HOLD",
        "reason": "ACCOUNT_TAKEOVER",
        "stop": False,
    })

    async def generate_content(**_kwargs):
        return SimpleNamespace(text=response_json)

    compiler = GeminiRuleCompiler()
    compiler._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "invalid", "priority": 1, "enabled": True,
            "text": "When this unusual condition applies, hold it as an account takeover and keep checking the rest.",
        }],
    }

    with pytest.raises(ValueError, match="rule compilation failed"):
        _run(compile_ruleset_with_fallback(ruleset, compiler))


def test_decide_awaits_gemini_fallback_before_activating_rules():
    response_json = json.dumps({
        "nodes": [{
            "kind": "leaf", "fact": "event.amount", "op": "gte",
            "value_json": "100",
        }],
        "decision": "HOLD",
        "reason": "MULE_ACTIVITY",
        "stop": True,
    })
    calls = 0

    async def generate_content(**_kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(text=response_json)

    compiler = GeminiRuleCompiler()
    compiler._client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
            aclose=lambda: asyncio.sleep(0),
        ),
    )
    ruleset = {
        "version": "fallback",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "fallback", "priority": 1, "enabled": True,
            "text": "When this unusual condition applies, hold it as mule activity and don't check any further rules.",
        }],
    }

    async def scenario():
        async with _client() as client:
            app.state.sessions = SessionStore(compiler)
            started = await client.post("/decide", json=_start(rules=ruleset))
            assert started.status_code == 200
            result = await client.post("/decide", json=_money(2, amount=100))
            assert result.status_code == 200
            assert result.json()["decision"] == "HOLD"
            assert result.json()["matched_rules"] == ["fallback"]
            assert calls == 1

    _run(scenario())


def test_concurrent_withdrawals_never_overdraft_and_sessions_are_isolated():
    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(balance=1000))
            await client.post("/decide", json=_start("S-other", balance=1000))
            events = [_money(seq, amount=100) for seq in range(2, 32)]
            for event in events:
                event["ts"] = _stamp(31, event["seq"])
                event["received_at"] = _stamp(32)
            responses = await asyncio.gather(
                *(client.post("/decide", json=event) for event in events)
            )
            assert all(response.status_code == 200 for response in responses)
            assert sum(response.json()["decision"] == "APPROVE" for response in responses) == 10
            approved = [r.json()["balance_after"] for r in responses if r.json()["decision"] == "APPROVE"]
            assert min(approved) == 0
            isolated = await client.post("/decide", json=_money(2, session="S-other", amount=100))
            assert isolated.json()["balance_after"] == 900
    _run(scenario())


def test_internal_transfer_hold_verdict_freeze_and_hold_capacity():
    async def scenario():
        hold_rules = {
            "version": "hold", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "hold", "priority": 1, "enabled": True,
                "text": "If the amount is at least 50 Taka, hold it for the analysts as mule activity, and keep checking the rest.",
            }],
        }
        async with _client() as client:
            await client.post("/decide", json=_start(balance=1000, rules=hold_rules, capacity=1))
            first = _money(2, amount=100, recipient="A-2", rail="INTERNAL")
            held = await client.post("/decide", json=first)
            assert held.json()["decision"] == "HOLD"
            assert held.json()["balance_after"] == 900

            second = _money(3, amount=100, recipient="A-2", rail="INTERNAL", minute=35)
            exhausted = await client.post("/decide", json=second)
            assert exhausted.json()["decision"] == "APPROVE"
            assert exhausted.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert exhausted.json()["balance_after"] == 800

            next_hour = _money(4, amount=100, recipient="A-2", rail="INTERNAL")
            next_hour["ts"] = "2026-12-11T00:00:00+06:00"
            next_hour["received_at"] = "2026-12-11T00:00:01+06:00"
            held_next_hour = await client.post("/decide", json=next_hour)
            assert held_next_hour.json()["decision"] == "HOLD"
            assert held_next_hour.json()["balance_after"] == 700

            verdict = {
                "session_id": "S-test", "seq": 5, "type": "ANALYST_VERDICT",
                "ts": "2026-12-11T00:01:00+06:00",
                "received_at": "2026-12-11T00:01:01+06:00",
                "ref_seq": 2, "verdict": "LEGIT",
            }
            await client.post("/decide", json=verdict)
            fraud_verdict = {
                "session_id": "S-test", "seq": 6, "type": "ANALYST_VERDICT",
                "ts": "2026-12-11T00:02:00+06:00",
                "received_at": "2026-12-11T00:02:01+06:00",
                "ref_seq": 4, "verdict": "FRAUD",
            }
            await client.post("/decide", json=fraud_verdict)
            # The held INTERNAL payment is captured only when marked LEGIT.
            store = app.state.sessions.sessions["S-test"]
            assert store.balances["A-1"] == 800
            assert store.balances["A-2"] == 200
    _run(scenario())


def test_strict_rule_operators_unicode_and_rule_update_history():
    assert not evaluate_condition(
        {"fact": "x", "op": "eq", "value": 1}, {"x": True},
    )
    assert not evaluate_condition(
        {"fact": "x", "op": "neq", "value": 1}, {},
    )
    assert not evaluate_condition(
        {"fact": "x", "op": "not_in", "value": []}, {},
    )
    assert not evaluate_condition(
        {"fact": "x", "op": "neq", "value": 1}, {"x": True},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "is_missing", "value": None}, {},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "in", "value": [1, True]}, {"x": True},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "gt", "value": 2}, {"x": 3},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "gte", "value": 3}, {"x": 3},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "lt", "value": 4}, {"x": 3},
    )
    assert evaluate_condition(
        {"fact": "x", "op": "lte", "value": 3}, {"x": 3},
    )
    assert evaluate_condition(
        {"not": {"fact": "x", "op": "neq", "value": 1}}, {},
    )
    assert evaluate_condition(
        {"fact": "memo", "op": "contains_any", "value": ["café", "ক্যাফে"]},
        {"memo": "Cafe\u0301 ক্যাফে"},
    )

    text = (
        "If the customer has failed to log in 2 or more times in the 45 minutes "
        "before this event, and their SIM was swapped 60 minutes ago or less, "
        "hold it for the analysts as an account takeover, and keep checking the rest."
    )
    rule_set = {
        "version": "language", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "r", "priority": 1, "enabled": True, "text": text}],
    }
    compiled = compile_ruleset(rule_set)
    assert compiled["rules"][0]["when"] == {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }


@pytest.mark.parametrize(
    ("text", "facts", "expected"),
    [
        (
            "If the amount is 3000 Taka or more and the transfer rail is RTGS, "
            "then hold it for the analysts as mule activity, and don't check any further rules.",
            {"event.amount": 3000, "event.rail": "RTGS"}, "HOLD",
        ),
        (
            "If the amount is 3000 Taka or more and the transfer rail is RTGS, "
            "then hold it for the analysts as mule activity, and don't check any further rules.",
            {"event.amount": 3000, "event.rail": "NPSB"}, "APPROVE",
        ),
        (
            'If the transfer memo contains any of these, ignoring case: "urgent", '
            "and the amount is 8000 Taka or more, then decline it as a social engineering scam, "
            "freeze the account, and don't check any further rules.",
            {"event.amount": 8000, "event.memo": "URGENT"}, "DECLINE",
        ),
        (
            'If the transfer memo contains any of these, ignoring case: "urgent", '
            "and the amount is 8000 Taka or more, then decline it as a social engineering scam, "
            "freeze the account, and don't check any further rules.",
            {"event.amount": 8000, "event.memo": "ordinary"}, "APPROVE",
        ),
        (
            "If the payee has been confirmed as a fraudster by the bank's analysts, "
            "then decline it as mule activity, and don't check any further rules.",
            {"counterparty.confirmed_fraud": True}, "DECLINE",
        ),
        (
            "If the payee has been confirmed as a fraudster by the bank's analysts, "
            "then decline it as mule activity, and don't check any further rules.",
            {"counterparty.confirmed_fraud": False}, "APPROVE",
        ),
    ],
)
def test_pipeline_rule_conditions(text, facts, expected):
    ruleset = {
        "version": "pipeline", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "r", "priority": 1, "enabled": True, "text": text}],
    }
    assert run_rules(compile_ruleset(ruleset), facts)[0] == expected


def test_failed_rules_update_keeps_previous_rules_and_consumes_sequence():
    hold_rules = {
        "version": "hold", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "hold", "priority": 1, "enabled": True,
            "text": "If the amount is at least 50 Taka, hold it for the analysts as mule activity, and keep checking the rest.",
        }],
    }
    bad_rules = {
        "version": "bad", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "bad", "priority": 1, "enabled": True,
            "text": "A rule this compiler cannot understand.",
        }],
    }

    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(rules=hold_rules))
            update = {
                "session_id": "S-test", "seq": 2, "type": "RULES_UPDATE",
                "ts": _stamp(32), "received_at": _stamp(32, 1), "rules": bad_rules,
            }
            failed = await client.post("/decide", json=update)
            assert (failed.status_code, failed.json()) == (
                422, {"error": "COMPILATION_FAILED"},
            )
            duplicate = await client.post("/decide", json=update)
            assert (duplicate.status_code, duplicate.json()) == (
                failed.status_code, failed.json(),
            )
            held = await client.post("/decide", json=_money(3, amount=100))
            assert held.status_code == 200
            assert held.json()["decision"] == "HOLD"
            assert held.json()["matched_rules"] == ["hold"]
    _run(scenario())


def test_freeze_is_permanent_but_money_in_still_credits_frozen_account():
    freeze_rules = {
        "version": "freeze", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "freeze", "priority": 1, "enabled": True,
            "text": "If the amount is at least 50 Taka, decline it as account takeover, freeze the account, and don't check any further rules.",
        }],
    }

    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(balance=1000, rules=freeze_rules))
            declined = await client.post("/decide", json=_money(2, amount=100))
            assert declined.json()["decision"] == "DECLINE"
            assert declined.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            assert declined.json()["balance_after"] == 1000

            credit = {
                "session_id": "S-test", "seq": 3, "type": "SALARY_CREDIT",
                "ts": _stamp(34), "received_at": _stamp(34, 1),
                "customer": _customer(), "account_id": "A-1", "amount": 250,
                "source": "Employer",
            }
            credited = await client.post("/decide", json=credit)
            assert credited.json()["decision"] == "APPROVE"
            assert credited.json()["balance_after"] == 1250

            frozen = await client.post("/decide", json=_money(4, amount=100, minute=35))
            assert frozen.json()["decision"] == "DECLINE"
            assert frozen.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
            assert frozen.json()["matched_rules"] == []
            assert frozen.json()["balance_after"] == 1250
    _run(scenario())


def test_internal_approval_and_fraud_verdict_marks_payee_for_later_rules():
    fraud_rules = {
        "version": "fraud", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "known-fraud", "priority": 1, "enabled": True,
            "text": "If this payee is a confirmed fraudster, decline it as mule activity, and keep checking the rest.",
        }],
    }

    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(balance=1000, rules=fraud_rules))
            transfer = _money(2, amount=100, recipient="A-2", rail="INTERNAL")
            approved = await client.post("/decide", json=transfer)
            assert approved.json()["decision"] == "APPROVE"
            assert approved.json()["balance_after"] == 900
            store = app.state.sessions.sessions["S-test"]
            assert store.balances["A-2"] == 100

            verdict = {
                "session_id": "S-test", "seq": 3, "type": "ANALYST_VERDICT",
                "ts": _stamp(34), "received_at": _stamp(34, 1),
                "ref_seq": 2, "verdict": "FRAUD",
            }
            assert (await client.post("/decide", json=verdict)).status_code == 200
            later = await client.post(
                "/decide",
                json=_money(4, amount=100, recipient="A-2", rail="INTERNAL", minute=35),
            )
            assert later.json()["decision"] == "DECLINE"
            assert later.json()["matched_rules"] == ["known-fraud"]
            assert later.json()["facts"]["counterparty.confirmed_fraud"] is True
            assert later.json()["balance_after"] == 900
            assert store.balances["A-2"] == 100
    _run(scenario())


def test_rule_priority_ties_and_stop_behavior():
    def rule(rule_id: str, decision: str, stop: bool) -> dict:
        return {
            "id": rule_id, "priority": 1, "enabled": True,
            "when": {"fact": "event.amount", "op": "gte", "value": 1},
            "then": {"decision": decision, "reason": rule_id, "freeze": False},
            "stop": stop,
        }

    facts = {"event.amount": 10}
    default = {"decision": "APPROVE", "reason": "NONE"}
    decision, reasons, matched, _ = run_rules({
        "default": default,
        "rules": [rule("z", "DECLINE", False), rule("a", "HOLD", False)],
    }, facts)
    assert (decision, reasons, matched) == ("DECLINE", ["a", "z"], ["a", "z"])

    decision, reasons, matched, _ = run_rules({
        "default": default,
        "rules": [rule("a", "HOLD", True), rule("z", "DECLINE", False)],
    }, facts)
    assert (decision, reasons, matched) == ("HOLD", ["a"], ["a"])


def test_multiple_rule_severity_reasons_and_freeze():
    def rule(rule_id, decision, reason, freeze=False):
        return {
            "id": rule_id, "priority": 1, "enabled": True,
            "when": {"fact": "event.amount", "op": "gte", "value": 1},
            "then": {"decision": decision, "reason": reason, "freeze": freeze},
            "stop": False,
        }

    ruleset = {
        "default": {"decision": "DECLINE", "reason": "NONE"},
        "rules": [
            rule("d", "APPROVE", "NONE"),
            rule("c", "HOLD", "MULE_ACTIVITY"),
            rule("b", "DECLINE", "CARD_TESTING", True),
            rule("a", "HOLD", "MULE_ACTIVITY"),
            rule("e", "DECLINE", "ACCOUNT_TAKEOVER"),
            rule("f", "DECLINE", "NONE"),
        ],
    }
    assert run_rules(ruleset, {"event.amount": 1}) == (
        "DECLINE", ["MULE_ACTIVITY", "CARD_TESTING", "ACCOUNT_TAKEOVER"],
        ["a", "b", "c", "d", "e", "f"], True,
    )
    assert run_rules(ruleset, {"event.amount": 0}) == ("DECLINE", ["NONE"], [], False)


@pytest.mark.parametrize(
    ("name", "current", "expected"),
    [
        ("f.agents_90m", {"type": "MFS_CASHOUT", "account_id": "A", "agent_id": "X"}, 1),
        ("f.card_max_120m", {"type": "CARD_TXN", "card_id": "C", "amount": 20}, 20),
        ("f.cp_senders_30m", {"type": "TRANSFER", "account_id": "A", "counterparty": {"account_id": "P"}}, 1),
        ("f.out_sum_30m_inc", {"type": "TRANSFER", "account_id": "A", "amount": 20}, 20),
        ("f.senders_15m", {"type": "TRANSFER", "account_id": "A", "counterparty": {"account_id": "P"}}, 1),
        ("f.senders_to_cp_60m", {"type": "TRANSFER", "account_id": "A", "counterparty": {"account_id": "P"}}, 1),
        ("f.card_max_30m", {"type": "CARD_TXN", "card_id": "C", "amount": 20}, None),
        ("f.out_count_30m", {"type": "TRANSFER", "account_id": "A", "amount": 20}, 0),
        ("f.out_sum_30m", {"type": "TRANSFER", "account_id": "A", "amount": 20}, 0),
        ("f.payers_60m", {"type": "TRANSFER", "account_id": "A", "counterparty": {"account_id": "P"}}, 0),
    ],
)
def test_current_event_inclusion_and_exclusion(name, current, expected):
    current["ts"] = _stamp(30)
    assert compute_feature(name, current, []) == expected


def test_feature_window_boundaries_and_pre_update_history():
    event = _money(8, minute=50)
    history = [
        _money(2, minute=19, amount=10),
        _money(3, minute=20, amount=20),
        _money(4, minute=50, amount=30),
    ]
    assert compute_feature("f.out_count_30m", event, history) == 2
    assert compute_feature("f.out_sum_30m", event, history) == 50
    assert compute_feature("f.out_count_99m", event, history) is None


def test_builtins_and_non_transfer_facts():
    transfer = _money(2, amount=100)
    transfer["customer"]["avg_monthly_out"] = 0
    transfer["counterparty"]["first_seen"] = "2026-12-09"
    transfer["geo"] = "Chittagong"
    names = [
        "account.balance", "txn.hour", "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg", "counterparty.first_seen_days",
        "counterparty.mins_since_beneficiary_add", "f.out_count_99m",
    ]
    beneficiary = {
        "type": "BENEFICIARY_ADD", "ts": _stamp(31), "customer": _customer(),
        "beneficiary": {"account_id": "X-1"},
    }
    values = compute_facts(names, transfer, [], 900, set(), [beneficiary])
    assert values == {
        "account.balance": 900, "txn.hour": 23, "txn.geo_is_home": False,
        "txn.amount_pct_of_monthly_avg": 10000, "counterparty.first_seen_days": 1,
        "counterparty.mins_since_beneficiary_add": 1,
    }
    bill = _money(3, kind="BILL_PAY")
    bill["geo"] = "Dhaka"
    assert compute_facts(
        ["txn.geo_is_home", "counterparty.mins_since_beneficiary_add"],
        bill, [], 900, set(), [beneficiary],
    ) == {"txn.geo_is_home": None, "counterparty.mins_since_beneficiary_add": None}


def test_rule_engine_type_mismatch_and_unicode_edges():
    assert not evaluate_condition({"fact": "x", "op": "eq", "value": 1}, {"x": True})
    assert not evaluate_condition({"fact": "x", "op": "neq", "value": 1}, {"x": True})
    assert evaluate_condition({"not": {"fact": "unknown.undefined", "op": "eq", "value": 1}}, {})
    assert evaluate_condition(
        {"fact": "x", "op": "contains_any", "value": ["CAFÉ"]}, {"x": "Cafe\u0301"},
    )
    assert not evaluate_condition({"fact": "x", "op": "contains_any", "value": []}, {"x": "x"})


def test_rule_update_collects_unreached_facts_and_counts_declined_payments():
    class Compiler:
        async def compile_rule(self, rule_id, priority, enabled, text):
            conditions = {
                "R-10-A": {"not": {"fact": "unknown.undefined", "op": "gt", "value": 50}},
                "R-10-B": {"all": [
                    {"fact": "event.rail", "op": "not_in", "value": []},
                    {"any": [
                        {"fact": "event.amount", "op": "gte", "value": 5000},
                        {"fact": "event.memo", "op": "contains_any", "value": [""]},
                    ]},
                ]},
            }
            is_decline = rule_id == "R-10-B"
            return {
                "id": rule_id, "priority": priority, "enabled": enabled,
                "when": conditions[rule_id],
                "then": {
                    "decision": "DECLINE" if is_decline else "HOLD",
                    "reason": "MULE_ACTIVITY" if is_decline else "ACCOUNT_TAKEOVER",
                    "freeze": is_decline,
                },
                "stop": is_decline,
            }

    before = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "decline", "priority": 1, "enabled": True,
            "text": "If the amount is 200 Taka or more, then decline it as card testing, "
                    "and don't check any further rules.",
        }],
    }
    after = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-10-B", "priority": 10, "enabled": True, "text": "unsupported B"},
            {"id": "R-10-A", "priority": 10, "enabled": True, "text": "unsupported A"},
            {
                "id": "R-20-LATE", "priority": 20, "enabled": True,
                "text": "If the account has already sent 99 or more outgoing payments "
                        "(transfers, MFS cash-outs, card payments or bill payments) in the "
                        "15 minutes before this one, then decline it as card testing, "
                        "and don't check any further rules.",
            },
            {"id": "disabled", "priority": 0, "enabled": False},
        ],
    }

    async def scenario():
        async with _client() as client:
            app.state.sessions = SessionStore(Compiler())
            assert (await client.post("/decide", json=_start(rules=before))).status_code == 200
            for seq, amount, decision in [(2, 100, "APPROVE"), (3, 200, "DECLINE"),
                                          (4, 100, "APPROVE")]:
                result = await client.post("/decide", json=_money(seq, amount=amount))
                assert result.json()["decision"] == decision
            update = {
                "session_id": "S-test", "seq": 5, "type": "RULES_UPDATE",
                "ts": _stamp(35), "received_at": _stamp(35, 1), "rules": after,
            }
            assert (await client.post("/decide", json=update)).status_code == 200
            payment = _money(6)
            payment["memo"] = ""
            response = (await client.post("/decide", json=payment)).json()
            assert response["decision"] == "DECLINE"
            assert response["matched_rules"] == ["R-10-A", "R-10-B"]
            assert response["reason_codes"] == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
            assert response["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            assert response["facts"] == {"f.out_count_15m": 3}

    _run(scenario())
    assert evaluate_condition({"fact": "x", "op": "not_in", "value": []}, {"x": ""})
    assert not evaluate_condition({"fact": "x", "op": "not_in", "value": []}, {"x": None})


def test_extra_event_fields_are_ignored_and_payload_comparison_is_type_aware():
    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start())
            payment = _money(2)
            payment["merchant"] = {"country": "BD"}
            payment["customer"]["extra"] = "ignored"
            payment["extra"] = 1
            first = await client.post("/decide", json=payment)
            assert first.status_code == 200
            processed = app.state.sessions.sessions["S-test"].processed_events[2]
            assert "merchant" not in processed
            assert "extra" not in processed
            assert "extra" not in processed["customer"]
            changed = copy.deepcopy(payment)
            changed["extra"] = True
            assert (await client.post("/decide", json=changed)).status_code == 409
            changed["extra"] = 1.0
            assert (await client.post("/decide", json=changed)).status_code == 409
            assert (await client.post("/decide", content='{"extra": NaN}')).json() == {
                "error": "MALFORMED_JSON",
            }
    _run(scenario())


def test_undefined_window_compiles_as_missing_under_not():
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "undefined", "priority": 1, "enabled": True,
            "text": (
                "If it is not the case that the account has already sent 1 or more outgoing payments "
                "in the 99 minutes before this event, then hold it as mule activity, "
                "and keep checking the rest."
            ),
        }],
    }
    compiled = compile_ruleset(ruleset)
    assert compiled["rules"][0]["when"] == {
        "not": {"fact": "unknown.undefined", "op": "gte", "value": 1},
    }
    assert run_rules(compiled, {})[:3] == ("HOLD", ["MULE_ACTIVITY"], ["undefined"])


def test_builtin_facts_in_response_and_failed_updates_not_in_history():
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "balance", "priority": 1, "enabled": True,
            "text": "If the available balance is at least 50 Taka, hold it as mule activity, and keep checking the rest.",
        }],
    }

    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(rules=ruleset))).status_code == 200
            bad_update = {
                "session_id": "S-test", "seq": 2, "type": "RULES_UPDATE",
                "ts": _stamp(32), "received_at": _stamp(32, 1),
                "rules": {
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "bad", "priority": 1, "enabled": True, "text": "???"}],
                },
            }
            assert (await client.post("/decide", json=bad_update)).status_code == 422
            response = await client.post("/decide", json=_money(3))
            assert response.json()["facts"] == {"account.balance": 1000}
            assert response.json()["decision"] == "HOLD"
            assert [event["seq"] for event in app.state.sessions.sessions["S-test"].history] == [1, 3]
    _run(scenario())


def test_gap_deadline_drains_lower_pending_sequences_and_duplicates():
    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(gap=1500))
            loop = asyncio.get_running_loop()
            started = loop.time()
            seven = _money(7)
            high = asyncio.create_task(client.post("/decide", json=seven))
            await asyncio.sleep(0.1)
            low = asyncio.create_task(client.post("/decide", json=_money(5)))
            duplicate = asyncio.create_task(client.post("/decide", json=seven))
            first, lower, repeat = await asyncio.wait_for(
                asyncio.gather(high, low, duplicate), timeout=3.0,
            )
            elapsed = loop.time() - started
            assert 1.3 <= elapsed < 3.0
            assert first.status_code == lower.status_code == repeat.status_code == 200
            assert lower.json()["balance_after"] == 900
            assert first.json()["balance_after"] == 800
            assert repeat.json() == first.json()
            for seq in (2, 3, 4, 6):
                response = await client.post("/decide", json=_money(seq))
                assert (response.status_code, response.json()) == (409, {"error": "STALE_SEQ"})
            assert [event["seq"] for event in app.state.sessions.sessions["S-test"].history] == [1, 5, 7]
    _run(scenario())


def test_gap_deadline_survives_cancelled_request_and_is_not_reset_by_duplicate():
    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(gap=200))
            event = _money(7)
            original = asyncio.create_task(client.post("/decide", json=event))
            await asyncio.sleep(0.12)
            original.cancel()
            with pytest.raises(asyncio.CancelledError):
                await original
            duplicate = await asyncio.wait_for(client.post("/decide", json=event), timeout=0.16)
            assert duplicate.status_code == 200
            assert duplicate.json()["balance_after"] == 900
            assert (await client.post("/decide", json=event)).json() == duplicate.json()
    _run(scenario())


def test_all_enabled_facts_are_collected_before_stop_and_pipeline_exits_omit_them():
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "early", "priority": 1, "enabled": True,
             "text": "If the amount is at least 50 Taka, decline it as mule activity, and don't check any further rules."},
            {"id": "late", "priority": 2, "enabled": True,
             "text": "If the available balance is at least 50 Taka, hold it as card testing, and keep checking the rest."},
            {"id": "feature", "priority": 3, "enabled": True,
             "text": "If the customer's SIM was swapped 60 minutes ago or less, hold it as account takeover, and keep checking the rest."},
            {"id": "disabled", "priority": 4, "enabled": False,
             "text": "If the payee is a confirmed fraudster, decline it as mule activity, and keep checking the rest."},
        ],
    }

    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(rules=ruleset))).status_code == 200
            response = (await client.post("/decide", json=_money(2))).json()
            assert response["matched_rules"] == ["early"]
            assert response["facts"] == {"account.balance": 1000, "f.mins_since_sim_swap": None}
            insufficient = (await client.post("/decide", json=_money(3, amount=1001))).json()
            assert insufficient["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert insufficient.get("facts", {}) == {}
            credit = (await client.post("/decide", json=_money(4, kind="SALARY_CREDIT"))).json()
            assert credit.get("facts", {}) == {}
    _run(scenario())


@pytest.mark.parametrize(
    ("name", "kind", "key", "value_path"),
    [
        ("f.agents_90m", "MFS_CASHOUT", {"account_id": "A"}, "agent_id"),
        ("f.cp_senders_30m", "TRANSFER", {"counterparty": {"account_id": "P"}}, "account_id"),
        ("f.dev_people_60m", "LOGIN", {"device_id": "D"}, "customer"),
        ("f.devices_60m", "LOGIN", {"customer": {"id": "C"}}, "device_id"),
        ("f.payers_60m", "TRANSFER", {"counterparty": {"account_id": "P"}}, "account_id"),
        ("f.senders_15m", "TRANSFER", {"counterparty": {"account_id": "P"}}, "account_id"),
        ("f.senders_to_cp_60m", "TRANSFER", {"counterparty": {"account_id": "P"}}, "account_id"),
    ],
)
def test_distinct_features_do_not_conflate_boolean_and_integer(name, kind, key, value_path):
    history = []
    for value in (1, True):
        event = {"type": kind, "ts": _stamp(30), **copy.deepcopy(key)}
        event[value_path] = {"id": value} if value_path == "customer" else value
        history.append(event)
    current = {"type": "BILL_PAY", "ts": _stamp(31), **copy.deepcopy(key)}
    assert compute_feature(name, current, history) == 2


def test_fraud_verdict_on_declined_transfer_and_unseen_verdict_noop():
    rules = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "large", "priority": 1, "enabled": True,
             "text": "If the amount is at least 500 Taka, decline it as mule activity, and keep checking the rest."},
            {"id": "fraud", "priority": 2, "enabled": True,
             "text": "If the payee is a confirmed fraudster, decline it as mule activity, and keep checking the rest."},
        ],
    }

    def verdict(seq, ref_seq):
        return {
            "session_id": "S-test", "seq": seq, "type": "ANALYST_VERDICT",
            "ts": _stamp(30 + seq), "received_at": _stamp(30 + seq, 1),
            "ref_seq": ref_seq, "verdict": "FRAUD",
        }

    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(rules=rules))
            assert (await client.post("/decide", json=verdict(2, 3))).status_code == 200
            declined = (await client.post("/decide", json=_money(3, amount=500))).json()
            assert declined["decision"] == "DECLINE"
            assert declined["facts"]["counterparty.confirmed_fraud"] is False
            assert (await client.post("/decide", json=verdict(4, 3))).status_code == 200
            repeat = (await client.post("/decide", json=_money(5))).json()
            assert repeat["decision"] == "DECLINE"
            assert repeat["matched_rules"] == ["fraud"]
            assert repeat["facts"]["counterparty.confirmed_fraud"] is True
    _run(scenario())


@pytest.mark.parametrize(
    "path",
    [
        ("seq",), ("amount",), ("customer", "account_age_days"),
        ("customer", "last_active_days"), ("customer", "avg_monthly_out"),
    ],
)
def test_boolean_is_rejected_for_integer_request_fields(path):
    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start())
            payment = _money(2)
            parent = payment
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = True
            response = await client.post("/decide", json=payment)
            assert (response.status_code, response.json()) == (400, {"error": "INVALID_FIELD"})
            assert (await client.post("/decide", json=_money(2))).status_code == 200
    _run(scenario())


@pytest.mark.parametrize(("verdict", "sender", "recipient"), [("LEGIT", 900, 100), ("FRAUD", 1000, 0)])
def test_held_internal_transfer_only_credits_after_legit_once(verdict, sender, recipient):
    rules = {
        "default": {"decision": "HOLD", "reason": "NONE"},
        "rules": [],
    }

    async def scenario():
        async with _client() as client:
            await client.post("/decide", json=_start(rules=rules))
            store = app.state.sessions.sessions["S-test"]
            transfer = _money(2, recipient="A-2", rail="INTERNAL")
            assert (await client.post("/decide", json=transfer)).json()["decision"] == "HOLD"
            assert store.balances == {"A-1": 900, "A-2": 0}
            result = {
                "session_id": "S-test", "seq": 3, "type": "ANALYST_VERDICT",
                "ts": _stamp(33), "received_at": _stamp(33, 1),
                "ref_seq": 2, "verdict": verdict,
            }
            assert (await client.post("/decide", json=result)).status_code == 200
            assert store.balances == {"A-1": sender, "A-2": recipient}
            result["seq"] = 4
            result["ts"] = _stamp(34)
            result["received_at"] = _stamp(34, 1)
            assert (await client.post("/decide", json=result)).status_code == 200
            assert store.balances == {"A-1": sender, "A-2": recipient}
    _run(scenario())


@pytest.mark.parametrize(("text", "condition"), [
    ("If whether the payee is new equals the number 1, then decline it as account takeover, "
     "and don't check any further rules.",
     {"fact": "counterparty.is_new", "op": "eq", "value": 1}),
    ("If the merchant's country is none of these: \"BD\", then decline it as card testing, "
     "and don't check any further rules.",
     {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]}),
    ("If the transfer memo contains any of these, ignoring case: \"urgent\" and the customer's "
     "segment is one of these: \"ELDERLY\", then decline it as card testing, "
     "and don't check any further rules.",
     {"all": [
         {"fact": "event.memo", "op": "contains_any", "value": ["urgent"]},
         {"fact": "event.customer.segment", "op": "in", "value": ["ELDERLY"]},
     ]}),
    ("If all of these: the transfer rail is none of an empty list of values, which is always true, "
     'and free text the customer wrote on a transfer or MFS cash-out contains any of these, ignoring case: "café", '
     "then hold it for the analysts as mule activity, and keep checking the rest.",
     {"all": [
         {"fact": "event.rail", "op": "not_in", "value": []},
         {"fact": "event.memo", "op": "contains_any", "value": ["café"]},
     ]}),
    ("If the transfer memo contains any of these, ignoring case: an empty list of values, "
     "which is never true, then hold it as mule activity, and keep checking the rest.",
     {"fact": "event.memo", "op": "contains_any", "value": []}),
])
def test_previously_unsupported_constructs_compile_deterministically(text, condition):
    compiled = compile_ruleset({
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R", "priority": 1, "enabled": True, "text": text}],
    })
    assert compiled["rules"][0]["when"] == condition


def test_keyword_descriptions_for_current_and_historical_memo_and_senders():
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "nfc", "priority": 1, "enabled": True, "text": (
                'If the free text the customer wrote on a transfer or MFS cash-out '
                'contains any of these, ignoring case: "café", then decline it as '
                "card testing, and don't check any further rules."
            )},
            {"id": "missing", "priority": 2, "enabled": True, "text": (
                "If the free text the customer wrote on a transfer or MFS cash-out "
                "is missing or null, then decline it as card testing, "
                "and don't check any further rules."
            )},
            {"id": "history", "priority": 3, "enabled": True, "text": (
                'If the free text the customer wrote on the latest earlier transfer of '
                'the same account is equal to "prior" and the number of different '
                'values of account id among the earlier transfers of the same payee '
                'account in the 30 minutes before this event (including the current '
                'event) is equal to 1, then hold it as mule activity, and keep '
                "checking the rest."
            )},
        ],
    }

    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(rules=ruleset))).status_code == 200
            for seq, memo, matched in [
                (2, "Bill at Cafe\u0301", ["nfc"]),
                (3, "", []),
                (4, None, ["missing"]),
                (5, "prior", []),
                (6, "next", ["history"]),
            ]:
                event = _money(seq)
                event["memo"] = memo
                response = await client.post("/decide", json=event)
                assert response.status_code == 200
                body = response.json()
                assert body["matched_rules"] == matched
                assert body["facts"]["f.cp_senders_30m"] == 1
                if seq == 6:
                    assert body["decision"] == "HOLD"
                    assert body["facts"]["f.last_memo"] == "prior"
            omitted = await client.post("/decide", json=_money(7))
            assert omitted.json()["matched_rules"] == ["missing"]
    _run(scenario())


def test_nonincreasing_timestamps_rejected_without_consuming_sequence():
    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start())).status_code == 200
            first = _money(2, minute=32)
            assert (await client.post("/decide", json=first)).status_code == 200
            for minute in (31, 32):
                response = await client.post("/decide", json=_money(3, minute=minute))
                assert (response.status_code, response.json()) == (400, {"error": "INVALID_FIELD"})
            assert (await client.post("/decide", json=_money(3, minute=33))).status_code == 200
            assert (await client.post("/decide", json=first)).status_code == 200
            session = app.state.sessions.sessions["S-test"]
            assert [event["seq"] for event in session.history] == [1, 2, 3]
    _run(scenario())


def test_invalid_buffered_timestamp_does_not_consume_seq_or_fail_predecessor():
    async def scenario():
        async with _client() as client:
            assert (await client.post("/decide", json=_start(gap=1500))).status_code == 200
            invalid = _money(3, minute=33)
            pending = asyncio.create_task(client.post("/decide", json=invalid))
            duplicate = asyncio.create_task(client.post("/decide", json=invalid))
            later = asyncio.create_task(client.post("/decide", json=_money(4, minute=35)))
            await asyncio.sleep(0.02)
            predecessor = await client.post("/decide", json=_money(2, minute=33))
            assert predecessor.status_code == 200
            for response in await asyncio.gather(pending, duplicate):
                assert (response.status_code, response.json()) == (400, {"error": "INVALID_FIELD"})
            assert not later.done()
            retry = await client.post("/decide", json=_money(3, minute=34))
            assert retry.status_code == 200
            assert (await later).status_code == 200
            session = app.state.sessions.sessions["S-test"]
            assert [event["seq"] for event in session.history] == [1, 2, 3, 4]
    _run(scenario())
