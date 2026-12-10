import asyncio
import json
import sys
import time
import uuid
import httpx

RUN = uuid.uuid4().hex[:8]

BASE_URL = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "https://night-watch-490655879488.asia-southeast1.run.app"

CUST_1 = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Dhaka",
    "account_age_days": 500,
    "last_active_days": 1,
}

CUST_2 = {
    "id": "C-2",
    "segment": "ELDERLY",
    "age_band": "60+",
    "avg_monthly_out": 0,
    "home_geo": "Rajshahi",
    "account_age_days": 1200,
    "last_active_days": 400,
}


def check(cond: bool, msg: str):
    if not cond:
        raise AssertionError(f"LOOPHOLE FOUND -> {msg}")


def check_eq(actual, expected, label: str):
    if actual != expected:
        raise AssertionError(f"LOOPHOLE FOUND [{label}]:\n  Expected: {expected}\n  Actual:   {actual}")


async def post(client: httpx.AsyncClient, payload: dict) -> tuple[int, dict, float]:
    t0 = time.perf_counter()
    r = await client.post(f"{BASE_URL}/decide", json=payload)
    elapsed = time.perf_counter() - t0
    check(elapsed < 8.0, f"Request seq={payload.get('seq')} took {elapsed:.2f}s (> 8.0s hard limit!)")
    return r.status_code, r.json(), elapsed


async def test_1_gemini_compiler_traps(client: httpx.AsyncClient):
    """
    Tests:
    - Strict type mismatch trap: counterparty.is_new == the number 1 (MUST be false, not true!)
    - 'not' wrapping an undefined metric ("proprietary risk score" -> missing -> false -> inverted to true)
    - Missing field on TRANSFER (event.merchant.country not_in ["BD"] -> MUST be false, not true!)
    - Bangla Unicode NFC contains_any ("জরুরি")
    - Priority tie-breaking by ascending id ("R-A-HOLD" before "R-B-FREEZE")
    - stop: false escalation (HOLD + DECLINE -> DECLINE, ordered reason_codes, freeze: true)
    - Disabled rule facts (f.bills_20m) & event.* fields excluded from response.facts
    """
    sid = f"S-HARD-GEMINI-{RUN}"
    st, _, _ = await post(client, {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {
                "version": "G-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-TYPE-TRAP",
                        "priority": 5,
                        "enabled": True,
                        "text": "If whether the payee is new equals the number 1, then decline it as account takeover, and don't check any further rules.",
                    },
                    {
                        "id": "R-MISSING-OP",
                        "priority": 6,
                        "enabled": True,
                        "text": 'If the merchant\'s country is none of these: "BD", then decline it as card testing, and don\'t check any further rules.',
                    },
                    {
                        "id": "R-BANGLA",
                        "priority": 10,
                        "enabled": True,
                        "text": 'If the transfer memo contains any of these, ignoring case: "জরুরি" and the customer\'s segment is one of these: "ELDERLY", "SALARIED", then decline it as a social engineering scam, and don\'t check any further rules.',
                    },
                    {
                        "id": "R-DISABLED",
                        "priority": 1,
                        "enabled": False,
                        "text": "If the number of earlier bill payments of the same account in the 20 minutes before this event is 0 or more, then decline it as card testing, and don't check any further rules.",
                    },
                ],
            },
        },
    })
    check_eq(st, 200, "Gemini SESSION_START status")

    # seq 2: Normal transfer to NEW payee, no Bangla memo -> R-TYPE-TRAP and R-MISSING-OP MUST NOT match!
    st, b, _ = await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:01+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        "memo": "normal payment",
    })
    check_eq(st, 200, "seq 2 status")
    check_eq(b["decision"], "APPROVE", "seq 2 type-trap & missing-op must not trigger")
    check_eq(b["matched_rules"], [], "seq 2 matched_rules")
    check("f.bills_20m" not in b.get("facts", {}), "disabled rule fact leaked into response.facts")
    check("event.amount" not in b.get("facts", {}), "event.* field leaked into response.facts")
    check_eq(b.get("facts", {}).get("counterparty.is_new"), True, "counterparty.is_new fact value")

    # seq 3: Bangla memo -> R-BANGLA MUST match
    st, b, _ = await post(client, {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:01+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        "memo": "এটা জরুরি টাকা",
    })
    check_eq((b["decision"], b["reason_codes"], b["matched_rules"]), ("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-BANGLA"]), "Bangla contains_any")

    # seq 4: RULES_UPDATE testing:
    # 1) 'not' over undefined metric ("proprietary risk score" > 80) -> true!
    # 2) Priority tie (priority=15 for both R-B-FREEZE and R-A-HOLD) -> R-A-HOLD runs first, stop:false -> R-B-FREEZE runs second!
    st, _, _ = await post(client, {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "RULES_UPDATE",
        "rules": {
            "version": "G-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-B-FREEZE",
                    "priority": 15,
                    "enabled": True,
                    "text": "If the amount is 5000 Taka or more, then decline it as mule activity, freeze the account, and keep checking the rest.",
                },
                {
                    "id": "R-A-HOLD",
                    "priority": 15,
                    "enabled": True,
                    "text": "If it is not the case that the customer's proprietary risk score is more than 80, then hold it for the analysts as card testing, and keep checking the rest.",
                },
            ],
        },
    })
    check_eq(st, 200, "Gemini RULES_UPDATE G-2 status")

    st, b, _ = await post(client, {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:01+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 5000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-2", "bank": "EBL", "name": "Test2", "first_seen": None},
    })
    check_eq(b["matched_rules"], ["R-A-HOLD", "R-B-FREEZE"], "Priority tie-break by ascending id")
    check_eq(b["decision"], "DECLINE", "Severity escalation HOLD + DECLINE -> DECLINE")
    check_eq(b["reason_codes"], ["CARD_TESTING", "MULE_ACTIVITY"], "Ordered reason_codes across matched rules")
    check_eq(b["actions"], [{"type": "FREEZE", "account_id": "A-1"}], "Freeze action from second matched rule")

    print("PASS 1/5: Gemini compiler traps (types, undefined+not, Bangla, tie-break, multi-rule escalation)")


async def test_2_features_and_builtins(client: httpx.AsyncClient):
    """
    Tests:
    - Inclusive vs exclusive current event (f.out_sum_30m_inc vs f.out_sum_30m, f.senders_to_cp_60m vs f.payers_60m)
    - Exact [t - W, t] boundary using ts (NOT received_at)
    - Built-in facts: txn.amount_pct_of_monthly_avg (avg_monthly_out=0), txn.geo_is_home (null on CARD_TXN),
      counterparty.first_seen_days (Dhaka calendar), counterparty.mins_since_beneficiary_add
    """
    sid = f"S-HARD-FEAT-{RUN}"
    await post(client, {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T21:59:00+06:00",
        "received_at": "2026-12-10T21:59:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-2", "customer_id": "C-2", "balance": 100000}],
            "rules": {
                "version": "F-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-FEATS",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the sum of amounts of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this event including this event is more than 999999 and the sum of amounts of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this event is more than 999999 and the number of different accounts sending transfers to this payee in the 60 minutes before this event including this event is more than 99 and the number of earlier different accounts sending transfers to this payee in the 60 minutes before this event is more than 99 and the number of earlier bill payments of the same account in the 20 minutes before this event is more than 99 and the transaction amount as a percentage of the customer's average monthly outgoing amount is more than 999999 and whether the transaction location is the customer's home location is false and the number of days since the customer first paid this payee is more than 999 and the full minutes since the customer last added this payee as a beneficiary is more than 999, then decline it as mule activity, and don't check any further rules.",
                    }
                ],
            },
        },
    })

    # seq 2: BILL_PAY at ts=22:00:00 (received_at delayed to 22:05:00)
    await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 500,
        "biller_category": "WATER",
    })

    # seq 3: BENEFICIARY_ADD for X-BEN at ts=22:10:00
    await post(client, {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:10:00+06:00",
        "received_at": "2026-12-10T22:10:01+06:00",
        "type": "BENEFICIARY_ADD",
        "customer": CUST_2,
        "beneficiary": {"account_id": "X-BEN", "bank": "BRAC", "name": "Ben"},
    })

    # seq 4: TRANSFER at ts=22:20:00 (exact 20m boundary from seq 2!)
    st, b, _ = await post(client, {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:20:00+06:00",
        "received_at": "2026-12-10T22:20:01+06:00",
        "type": "TRANSFER",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 1000,
        "rail": "BEFTN",
        "device_id": "D-2",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-BEN", "bank": "BRAC", "name": "Ben", "first_seen": "2026-12-08"},
    })
    facts = b["facts"]
    check_eq(facts["f.out_sum_30m_inc"], 1500, "f.out_sum_30m_inc includes current event (500 + 1000)")
    check_eq(facts["f.out_sum_30m"], 500, "f.out_sum_30m excludes current event (500)")
    check_eq(facts["f.senders_to_cp_60m"], 1, "f.senders_to_cp_60m includes current event (1)")
    check_eq(facts["f.payers_60m"], 0, "f.payers_60m excludes current event (0)")
    check_eq(facts["f.bills_20m"], 1, "f.bills_20m inclusive [t-20m, t] boundary using ts")
    check_eq(facts["txn.amount_pct_of_monthly_avg"], 100000, "avg_monthly_out=0 -> max(1, 0)=1 -> 1000*100/1")
    check_eq(facts["txn.geo_is_home"], False, "Dhaka != Rajshahi")
    check_eq(facts["counterparty.first_seen_days"], 2, "2026-12-10 - 2026-12-08 = 2 days")
    check_eq(facts["counterparty.mins_since_beneficiary_add"], 10, "22:20:00 - 22:10:00 = 10 mins")

    # seq 5: CARD_TXN -> txn.geo_is_home MUST be None (null)
    st, b5, _ = await post(client, {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:21:00+06:00",
        "received_at": "2026-12-10T22:21:01+06:00",
        "type": "CARD_TXN",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 200,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    })
    check_eq(b5["facts"]["txn.geo_is_home"], None, "txn.geo_is_home must be null on CARD_TXN")

    print("PASS 2/5: Features & built-in facts (inclusive vs exclusive, [t-W, t], Dhaka dates, nulls)")


async def test_3_cascading_gap_and_bool_int_validation(client: httpx.AsyncClient):
    """
    Tests:
    - bool rejected as int in validation (amount: true -> 400 INVALID_FIELD, does NOT consume seq)
    - 4 consecutive dropped seqs (2, 3, 4, 5) before seq 6 -> MUST NOT cascade 4 * 1.5s = 6s!
    - Skipped seqs 2..5 all return 409 STALE_SEQ afterward
    """
    sid = f"S-HARD-GAP-{RUN}"
    await post(client, {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    })

    # bool as amount -> 400 INVALID_FIELD
    st, b, _ = await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": True,
        "biller_category": "GAS",
    })
    check_eq((st, b), (400, {"error": "INVALID_FIELD"}), "bool as amount must be 400 INVALID_FIELD")

    # Skip seq 2, 3, 4, 5 and send seq 6 -> must finish around ~1.5s, NOT 6.0s+
    st, b, elapsed = await post(client, {
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "SESSION_END",
    })
    check_eq(st, 200, "seq 6 after 4 dropped seqs")
    check(elapsed < 3.5, f"Cascading gap timeout loophole! seq 6 took {elapsed:.2f}s (expected ~1.5s)")

    for skipped in (2, 5):
        st_s, b_s, _ = await post(client, {
            "session_id": sid,
            "seq": skipped,
            "ts": "2026-12-10T22:01:00+06:00",
            "received_at": "2026-12-10T22:06:00+06:00",
            "type": "SIM_SWAP",
            "customer": CUST_1,
        })
        check_eq((st_s, b_s), (409, {"error": "STALE_SEQ"}), f"Skipped seq={skipped} must be 409 STALE_SEQ")

    print(f"PASS 3/5: Non-cascading gap timeout ({elapsed:.2f}s for 4 dropped seqs) & strict bool!=int validation")


async def test_4_internal_transfers_and_verdicts(client: httpx.AsyncClient):
    """
    Tests:
    - Held INTERNAL transfer does NOT credit recipient until ANALYST_VERDICT LEGIT
    - FRAUD verdict on an APPROVE'd transfer still marks counterparty.confirmed_fraud = True without refunding
    - Premature ANALYST_VERDICT for a future ref_seq is a complete no-op
    """
    sid = f"S-HARD-INT-{RUN}"
    await post(client, {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 20000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
            ],
            "rules": {
                "version": "I-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-INT-HOLD",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the transfer rail is INTERNAL and the amount is 5000 Taka or more, then hold it for the analysts as mule activity, and don't check any further rules.",
                    },
                    {
                        "id": "R-CP-FRAUD",
                        "priority": 20,
                        "enabled": True,
                        "text": "If the payee has been confirmed as a fraudster by the bank's analysts, then decline it as account takeover, and don't check any further rules.",
                    },
                ],
            },
        },
    })

    # seq 2: Premature verdict on ref_seq=5 (future) -> no-op
    await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "ANALYST_VERDICT",
        "ref_seq": 5,
        "verdict": "FRAUD",
    })

    # seq 3: INTERNAL transfer 6000 from A-1 to A-2 -> HOLD (A-1=14000, A-2 still 1000!)
    _, b3, _ = await post(client, {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 6000,
        "rail": "INTERNAL",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "A-2", "bank": "Byte City Bank", "name": "C2", "first_seen": None},
    })
    check_eq((b3["decision"], b3["balance_after"]), ("HOLD", 14000), "seq 3 INTERNAL HOLD")

    # seq 4: A-2 tries 5000 bill pay -> MUST fail INSUFFICIENT_FUNDS because held transfer hasn't credited A-2 yet!
    _, b4, _ = await post(client, {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 5000,
        "biller_category": "ELECTRICITY",
    })
    check_eq(b4["reason_codes"], ["INSUFFICIENT_FUNDS"], "A-2 must not have funds from unapproved HOLD")

    # seq 5: Analyst says LEGIT on seq 3 -> credits A-2 (+6000 = 7000)
    await post(client, {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:00+06:00",
        "type": "ANALYST_VERDICT",
        "ref_seq": 3,
        "verdict": "LEGIT",
    })

    # seq 6: A-2 retries 5000 bill pay -> NOW succeeds with balance_after = 2000!
    _, b6, _ = await post(client, {
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 5000,
        "biller_category": "ELECTRICITY",
    })
    check_eq((b6["decision"], b6["balance_after"]), ("APPROVE", 2000), "A-2 credited after LEGIT verdict")

    # seq 7: A-1 sends 2000 to X-SCAM -> APPROVE (balance 12000)
    _, b7, _ = await post(client, {
        "session_id": sid,
        "seq": 7,
        "ts": "2026-12-10T22:06:00+06:00",
        "received_at": "2026-12-10T22:06:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 2000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-SCAM", "bank": "DBBL", "name": "Scam", "first_seen": None},
    })
    check_eq((b7["decision"], b7["balance_after"]), ("APPROVE", 12000), "seq 7 approved transfer to X-SCAM")

    # seq 8: Analyst says FRAUD on seq 7 (even though it was APPROVE'd!) -> marks X-SCAM confirmed_fraud=True, no refund
    await post(client, {
        "session_id": sid,
        "seq": 8,
        "ts": "2026-12-10T22:07:00+06:00",
        "received_at": "2026-12-10T22:07:00+06:00",
        "type": "ANALYST_VERDICT",
        "ref_seq": 7,
        "verdict": "FRAUD",
    })

    # seq 9: Next transfer to X-SCAM -> DECLINE by R-CP-FRAUD, balance remains 12000
    _, b9, _ = await post(client, {
        "session_id": sid,
        "seq": 9,
        "ts": "2026-12-10T22:08:00+06:00",
        "received_at": "2026-12-10T22:08:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-SCAM", "bank": "DBBL", "name": "Scam", "first_seen": None},
    })
    check_eq((b9["decision"], b9["matched_rules"], b9["balance_after"]), ("DECLINE", ["R-CP-FRAUD"], 12000), "confirmed_fraud after APPROVE+FRAUD verdict")

    print("PASS 4/5: INTERNAL transfer holds/credits & confirmed_fraud on non-HOLD transfers")


async def test_5_rush_hour_multi_session_burst(client: httpx.AsyncClient):
    """
    Fires 30 concurrent requests across 3 simultaneous sessions (including live Gemini rule compilation)
    and verifies zero timeouts, zero overdrafts, and strict session isolation.
    """
    sessions = [f"S-BURST-{n}-{RUN}" for n in (1, 2, 3)]
    for sid in sessions:
        st, _, _ = await post(client, {
            "session_id": sid,
            "seq": 1,
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "type": "SESSION_START",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
                "rules": {
                    "version": "B-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-BURST-LLM",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the biller category is one of these: \"INTERNET\" and the amount is more than 9000 Taka, then decline it as card testing, and don't check any further rules.",
                        }
                    ],
                },
            },
        })
        check_eq(st, 200, f"{sid} start")

    # 10 concurrent 1000-Taka debits per session = 30 simultaneous requests against 5000 balance each
    tasks = []
    for sid in sessions:
        for seq in range(2, 12):
            tasks.append(post(client, {
                "session_id": sid,
                "seq": seq,
                "ts": f"2026-12-10T22:01:{seq:02d}+06:00",
                "received_at": "2026-12-10T22:01:30+06:00",
                "type": "BILL_PAY",
                "customer": CUST_1,
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "INTERNET",
            }))

    results = await asyncio.gather(*tasks)
    for idx, sid in enumerate(sessions):
        chunk = results[idx * 10 : (idx + 1) * 10]
        approved = sum(1 for st, b, _ in chunk if st == 200 and b["decision"] == "APPROVE")
        insuff = sum(1 for st, b, _ in chunk if st == 200 and b["reason_codes"] == ["INSUFFICIENT_FUNDS"])
        check_eq((approved, insuff), (5, 5), f"{sid} exact 5 approvals & 5 insufficient funds")

    print("PASS 5/5: 30-request multi-session burst with Gemini compilation (zero overdrafts/timeouts)")


async def main():
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.get(f"{BASE_URL}/health")
        check_eq((r.status_code, r.json()), (200, {"status": "ok"}), "GET /health")
        await test_1_gemini_compiler_traps(client)
        await test_2_features_and_builtins(client)
        await test_3_cascading_gap_and_bool_int_validation(client)
        await test_4_internal_transfers_and_verdicts(client)
        await test_5_rush_hour_multi_session_burst(client)
    print("\nALL 5 ADVERSARIAL LOOPHOLE SUITES PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())