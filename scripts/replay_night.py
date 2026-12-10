import asyncio
import json
import sys
import time
import traceback
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import httpx

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = (
    REPOSITORY_ROOT / "tests" / "fixtures" / "night-watch-night-0.json"
)
RESULTS_DIR = REPOSITORY_ROOT / "test-results"
BASE_URL = (
    sys.argv[1]
    if len(sys.argv) > 1
    else "https://night-watch-490655879488.asia-southeast1.run.app"
).rstrip("/")
RUN_ID = uuid.uuid4().hex


class Tee:
    def __init__(self, console, result):
        self.console = console
        self.result = result

    def write(self, text):
        self.console.write(text)
        self.result.write(text)
        self.result.flush()

    def flush(self):
        self.console.flush()
        self.result.flush()


def open_result():
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"night-watch-replay-{RUN_ID[:8]}.log"
    return path.open("x", encoding="utf-8")


class TestClient(httpx.AsyncClient):
    async def post(self, url, *args, **kwargs):
        event = kwargs.get("json")
        if isinstance(event, dict) and isinstance(event.get("session_id"), str):
            kwargs["json"] = {**event, "session_id": f"{event['session_id']}-{RUN_ID}"}
        return await super().post(url, *args, **kwargs)


def assert_eq(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"[{label}] Mismatch:\n  Expected: {expected}\n  Actual:   {actual}")


async def test_health(client: httpx.AsyncClient):
    r = await client.get(f"{BASE_URL}/health")
    assert_eq(r.status_code, 200, "health status")
    assert_eq(r.json(), {"status": "ok"}, "health body")
    print("PASS 1/7: GET /health")


async def test_night_0_and_idempotency(client: httpx.AsyncClient):
    with FIXTURE_PATH.open(encoding="utf-8") as f:
        night0 = json.load(f)

    by_seq = {d["event"]["seq"]: d for d in night0["deliveries"]}

    async def send_delivery(seq: int, delay: float = 0.0):
        if delay:
            await asyncio.sleep(delay)
        d = by_seq[seq]
        r = await client.post(f"{BASE_URL}/decide", json=d["event"])
        assert_eq(r.status_code, d["status"], f"Night0 seq={seq} status")
        body = r.json()
        for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
            if key in d["body"]:
                assert_eq(body.get(key), d["body"][key], f"Night0 seq={seq} {key}")
        if "explanation" in d["body"]:
            assert isinstance(body.get("explanation"), str) and len(body["explanation"]) > 0, (
                f"Night0 seq={seq} missing explanation string"
            )
        return body

    # seq 1 & 2 sequential
    await send_delivery(1)
    await send_delivery(2)

    # OOO wave: [4, 3] sent out of order within 100ms stagger
    await asyncio.gather(
        send_delivery(4, delay=0.0),
        send_delivery(3, delay=0.03),
    )

    # seq 5, 6, 7 sequential
    await send_delivery(5)
    seq6_first = await send_delivery(6)
    await send_delivery(7)

    # Idempotency: replay seq 6 exact same payload -> must return identical first response (not re-debit)
    r_dup = await client.post(f"{BASE_URL}/decide", json=by_seq[6]["event"])
    assert_eq(r_dup.status_code, 200, "idempotent status")
    assert_eq(r_dup.json(), seq6_first, "idempotent exact body")

    # Payload mismatch: same seq 6 with modified amount -> 409 PAYLOAD_MISMATCH
    bad_seq6 = json.loads(json.dumps(by_seq[6]["event"]))
    bad_seq6["amount"] = 16000
    r_mis = await client.post(f"{BASE_URL}/decide", json=bad_seq6)
    assert_eq(r_mis.status_code, 409, "payload mismatch status")
    assert_eq(r_mis.json(), {"error": "PAYLOAD_MISMATCH"}, "payload mismatch body")

    print("PASS 2/7: Night 0 replay (OOO [4, 3] + rules + facts) & Idempotency")


async def test_validation_400(client: httpx.AsyncClient):
    # 1. Malformed JSON
    r = await client.post(
        f"{BASE_URL}/decide",
        content="{not-valid-json",
        headers={"Content-Type": "application/json"},
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "MALFORMED_JSON"}), "MALFORMED_JSON")

    # 2. Unknown session
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-DOES-NOT-EXIST",
            "seq": 2,
            "type": "SESSION_END",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
        },
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "UNKNOWN_SESSION"}), "UNKNOWN_SESSION")

    # Start valid session S-VAL
    start_evt = {
        "session_id": "S-VAL",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }
    r = await client.post(f"{BASE_URL}/decide", json=start_evt)
    assert_eq(r.status_code, 200, "S-VAL start")

    cust = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
        "account_age_days": 400,
        "last_active_days": 1,
    }

    # 3. UNKNOWN_TYPE
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-VAL",
            "seq": 2,
            "type": "WIRE_MAGIC",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
        },
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "UNKNOWN_TYPE"}), "UNKNOWN_TYPE")

    # 4. MISSING_FIELD (rail missing on TRANSFER)
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-VAL",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 1000,
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        },
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "MISSING_FIELD"}), "MISSING_FIELD")

    # 5. INVALID_FIELD (negative amount)
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-VAL",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": -500,
            "biller_category": "ELECTRICITY",
        },
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "INVALID_FIELD"}), "INVALID_FIELD")

    # 6. UNKNOWN_ACCOUNT
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-VAL",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "customer": cust,
            "account_id": "A-999",
            "amount": 500,
            "biller_category": "ELECTRICITY",
        },
    )
    assert_eq((r.status_code, r.json()), (400, {"error": "UNKNOWN_ACCOUNT"}), "UNKNOWN_ACCOUNT")

    # 7. Verify 400s did NOT consume seq=2
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-VAL",
            "seq": 2,
            "type": "SESSION_END",
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:32:00+06:00",
        },
    )
    assert_eq(r.status_code, 200, "400 did not consume seq=2")
    print("PASS 3/7: All 400 validations & non-consumption of seq")


async def test_gap_timeout_and_stale_seq(client: httpx.AsyncClient):
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-GAP",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:30:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        },
    )
    assert_eq(r.status_code, 200, "S-GAP start")

    # Skip seq=2, send seq=3 -> should wait ~1.5s for gap_timeout_ms and succeed
    started = time.monotonic()
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-GAP",
            "seq": 3,
            "type": "SESSION_END",
            "ts": "2026-12-10T22:35:00+06:00",
            "received_at": "2026-12-10T22:35:00+06:00",
        },
    )
    assert_eq(r.status_code, 200, "S-GAP seq=3 after timeout")
    elapsed = time.monotonic() - started
    assert 1.4 <= elapsed < 8, f"S-GAP timeout took {elapsed:.3f}s, expected 1.4-8s"

    # Now send seq=2 late -> 409 STALE_SEQ
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-GAP",
            "seq": 2,
            "type": "SIM_SWAP",
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:40:00+06:00",
            "customer": {
                "id": "C-1",
                "segment": "SALARIED",
                "age_band": "26-35",
                "avg_monthly_out": 20000,
                "home_geo": "Dhaka",
                "account_age_days": 400,
                "last_active_days": 1,
            },
        },
    )
    assert_eq((r.status_code, r.json()), (409, {"error": "STALE_SEQ"}), "STALE_SEQ")
    print("PASS 4/7: Gap timeout & 409 STALE_SEQ")


async def test_pipeline_mechanics(client: httpx.AsyncClient):
    cust = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
        "account_age_days": 400,
        "last_active_days": 1,
    }

    # Start with hold_capacity_per_hour=1, balance=10000, and 3 rules testing HOLD, FREEZE, and confirmed_fraud
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:30:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {
                    "version": "V1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 3000 Taka or more and the transfer rail is RTGS, then hold it for the analysts as mule activity, and don't check any further rules.",
                        },
                        {
                            "id": "R-FREEZE",
                            "priority": 20,
                            "enabled": True,
                            "text": 'If the transfer memo contains any of these, ignoring case: "urgent", and the amount is 8000 Taka or more, then decline it as a social engineering scam, freeze the account, and don\'t check any further rules.',
                        },
                        {
                            "id": "R-FRAUD-CP",
                            "priority": 30,
                            "enabled": True,
                            "text": "If the payee has been confirmed as a fraudster by the bank's analysts, then decline it as mule activity, and don't check any further rules.",
                        },
                    ],
                },
            },
        },
    )
    assert_eq((r.status_code, r.json()), (200, {
        "decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
    }), "S-PIPE start")

    # seq 2: 3000 RTGS -> HOLD (uses 1/1 capacity for 22:00 hour), balance_after = 7000
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 3000,
            "rail": "RTGS",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad Actor", "first_seen": None},
        },
    )
    b = r.json()
    assert_eq((b["decision"], b["reason_codes"], b["balance_after"]), ("HOLD", ["MULE_ACTIVITY"], 7000), "seq 2 HOLD")

    # seq 3: another 3000 RTGS in same hour -> HOLD_CAPACITY_EXCEEDED -> APPROVE, balance_after = 4000
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:32:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 3000,
            "rail": "RTGS",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-OK", "bank": "DBBL", "name": "Good", "first_seen": None},
        },
    )
    b = r.json()
    assert_eq(
        (b["decision"], b["reason_codes"], b["matched_rules"], b["balance_after"]),
        ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 4000),
        "seq 3 HOLD_CAPACITY_EXCEEDED",
    )

    # seq 4: ANALYST_VERDICT FRAUD on seq 2 -> releases 3000 (balance back to 7000) & marks X-BAD confirmed_fraud=True
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 4,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:33:00+06:00",
            "received_at": "2026-12-10T22:33:00+06:00",
            "ref_seq": 2,
            "verdict": "FRAUD",
        },
    )
    assert_eq(r.status_code, 200, "seq 4 ANALYST_VERDICT")

    # seq 5: transfer to X-BAD -> matched R-FRAUD-CP -> DECLINE, balance stays 7000
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 5,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:34:00+06:00",
            "received_at": "2026-12-10T22:34:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 1000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad Actor", "first_seen": None},
        },
    )
    b = r.json()
    assert_eq(
        (b["decision"], b["matched_rules"], b["facts"].get("counterparty.confirmed_fraud"), b["balance_after"]),
        ("DECLINE", ["R-FRAUD-CP"], True, 7000),
        "seq 5 confirmed_fraud",
    )

    # seq 6: 9000 > 7000 -> INSUFFICIENT_FUNDS before rules (matched_rules=[])
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 6,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:35:00+06:00",
            "received_at": "2026-12-10T22:35:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 9000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-OK", "bank": "DBBL", "name": "Good", "first_seen": None},
            "memo": "URGENT",
        },
    )
    b = r.json()
    assert_eq(
        (b["decision"], b["reason_codes"], b["matched_rules"], b["balance_after"]),
        ("DECLINE", ["INSUFFICIENT_FUNDS"], [], 7000),
        "seq 6 INSUFFICIENT_FUNDS before rules",
    )

    # seq 7: SALARY_CREDIT +5000 -> balance = 12000
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 7,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:36:00+06:00",
            "received_at": "2026-12-10T22:36:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 5000,
            "source": "Employer",
        },
    )
    assert_eq(r.json()["balance_after"], 12000, "seq 7 SALARY_CREDIT")

    # seq 8: 8000 with memo "URGENT" -> R-FREEZE -> DECLINE + FREEZE action
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 8,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:37:00+06:00",
            "received_at": "2026-12-10T22:37:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 8000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-OK", "bank": "DBBL", "name": "Good", "first_seen": None},
            "memo": "URGENT",
        },
    )
    b = r.json()
    assert_eq(
        (b["decision"], b["actions"], b["balance_after"]),
        ("DECLINE", [{"type": "FREEZE", "account_id": "A-1"}], 12000),
        "seq 8 FREEZE",
    )

    # seq 9: any money-out on frozen account -> ACCOUNT_FROZEN before rules
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 9,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:38:00+06:00",
            "received_at": "2026-12-10T22:38:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 100,
            "biller_category": "GAS",
        },
    )
    b = r.json()
    assert_eq((b["decision"], b["reason_codes"], b["matched_rules"]), ("DECLINE", ["ACCOUNT_FROZEN"], []), "seq 9 FROZEN")

    # seq 10: REMITTANCE_IN into frozen account still credits -> balance = 15000
    r = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-PIPE",
            "seq": 10,
            "type": "REMITTANCE_IN",
            "ts": "2026-12-10T22:39:00+06:00",
            "received_at": "2026-12-10T22:39:00+06:00",
            "customer": cust,
            "account_id": "A-1",
            "amount": 3000,
            "source_country": "UK",
        },
    )
    assert_eq((r.json()["decision"], r.json()["balance_after"]), ("APPROVE", 15000), "seq 10 REMITTANCE_IN on frozen")

    print("PASS 5/7: Full decision pipeline (hold cap, verdict, fraud cp, freeze, money-in)")


async def test_concurrency_burst(client: httpx.AsyncClient):
    cust = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
        "account_age_days": 400,
        "last_active_days": 1,
    }
    started = await client.post(
        f"{BASE_URL}/decide",
        json={
            "session_id": "S-CONC",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:30:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        },
    )
    assert_eq(started.status_code, 200, "S-CONC start")

    # Fire 20 concurrent 1000-Taka debits against 10000 balance -> exactly 10 approve, 10 insufficient funds
    tasks = []
    for seq in range(2, 22):
        tasks.append(
            client.post(
                f"{BASE_URL}/decide",
                json={
                    "session_id": "S-CONC",
                    "seq": seq,
                    "type": "BILL_PAY",
                    "ts": f"2026-12-10T22:31:{seq:02d}+06:00",
                    "received_at": "2026-12-10T22:31:30+06:00",
                    "customer": cust,
                    "account_id": "A-1",
                    "amount": 1000,
                    "biller_category": "ELECTRICITY",
                },
            )
        )
    responses = await asyncio.gather(*tasks)
    assert_eq([r.status_code for r in responses], [200] * len(tasks), "concurrency statuses")
    bodies = [r.json() for r in responses]
    approved = [b for b in bodies if b["decision"] == "APPROVE"]
    insuff = [b for b in bodies if b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]

    assert_eq(len(approved), 10, "concurrency approved count")
    assert_eq(len(insuff), 10, "concurrency insufficient funds count")
    assert_eq(bodies[-1]["balance_after"], 0, "concurrency final balance_after == 0")
    print("PASS 6/7: 20-request concurrent burst (zero overdrafts)")


async def main():
    async with TestClient(timeout=8.0) as client:
        await test_health(client)
        await test_night_0_and_idempotency(client)
        await test_validation_400(client)
        await test_gap_timeout_and_stale_seq(client)
        await test_pipeline_mechanics(client)
        await test_concurrency_burst(client)
    print("\nPASS 7/7: ALL CHECKS PASSED 100%!")


if __name__ == "__main__":
    with open_result() as result:
        with redirect_stdout(Tee(sys.stdout, result)), redirect_stderr(Tee(sys.stderr, result)):
            try:
                asyncio.run(main())
            except BaseException:
                traceback.print_exc(file=result)
                raise