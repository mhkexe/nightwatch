import asyncio
import sys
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
    "segment": "BUSINESS",
    "age_band": "36-45",
    "avg_monthly_out": 50000,
    "home_geo": "Chittagong",
    "account_age_days": 800,
    "last_active_days": 2,
}


def check(cond: bool, msg: str):
    if not cond:
        raise AssertionError(f"LOOPHOLE FOUND -> {msg}")


def check_eq(actual, expected, label: str):
    if actual != expected:
        raise AssertionError(f"LOOPHOLE FOUND [{label}]:\n  Expected: {expected}\n  Actual:   {actual}")


async def post(client: httpx.AsyncClient, payload: dict) -> tuple[int, dict]:
    r = await client.post(f"{BASE_URL}/decide", json=payload)
    return r.status_code, r.json()


async def test_1_missing_key_features_and_last_memo(client: httpx.AsyncClient):
    """
    Traps tested:
    - Missing grouping key on count features (f.card_30m on TRANSFER, f.cp_senders_30m on BILL_PAY) MUST be null, NOT 0!
    - f.last_memo MUST become null when the latest earlier transfer has no memo (must NOT fall back to older transfer's memo).
    - f.dev_people_60m counts BOTH failed and succeeded LOGINs + TRANSFERs (and ignores MFS_CASHOUT).
    """
    sid = f"S-BRUTAL-1-{RUN}"
    st, _ = await post(client, {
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
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 100000},
            ],
            "rules": {
                "version": "B-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-CARD-ZERO",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the number of earlier card payments of the same card in the 30 minutes before this event is 0, then decline it as card testing, and don't check any further rules.",
                    },
                    {
                        "id": "R-CP-ZERO",
                        "priority": 11,
                        "enabled": True,
                        "text": "If the number of different accounts sending transfers to this payee in the 30 minutes before this event including this event is 0, then decline it as mule activity, and don't check any further rules.",
                    },
                    {
                        "id": "R-LAST-MEMO",
                        "priority": 12,
                        "enabled": True,
                        "text": 'If the memo of the latest earlier transfer of the same account is "secret" and the number of different customers using the same device in logins or transfers in the 60 minutes before this event is 2 or more, then decline it as account takeover, and don\'t check any further rules.',
                    },
                ],
            },
        },
    })
    check_eq(st, 200, "S-BRUTAL-1 start")

    # seq 2: C-2 fails login on shared device D-SHARED
    await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "LOGIN",
        "customer": CUST_2,
        "device_id": "D-SHARED",
        "geo": "Dhaka",
        "success": False,
    })

    # seq 3: C-1 transfers with memo="secret" on D-SHARED -> MUST APPROVE (f.card_30m MUST be null, NOT 0!)
    _, b3 = await post(client, {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-SHARED",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        "memo": "secret",
    })
    check_eq(b3["facts"]["f.card_30m"], None, "f.card_30m on TRANSFER must be null, not 0")
    check_eq(b3["decision"], "APPROVE", "R-CARD-ZERO must not fire when card_id is missing")

    # seq 4: C-1 transfers again with NO memo (null) -> overwrites latest earlier transfer's memo with null!
    await post(client, {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-SHARED",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
    })

    # seq 5: C-1 transfers again on D-SHARED -> f.last_memo MUST be null (not "secret"!), f.dev_people_60m MUST be 2 (C-1 & C-2)
    _, b5 = await post(client, {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-SHARED",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        "memo": "check",
    })
    check_eq(b5["facts"]["f.last_memo"], None, "f.last_memo must be null when latest transfer had no memo")
    check_eq(b5["facts"]["f.dev_people_60m"], 2, "f.dev_people_60m must count failed LOGIN + TRANSFER")
    check_eq(b5["decision"], "APPROVE", "R-LAST-MEMO must not trigger on stale memo from seq 3")

    # seq 6: BILL_PAY -> f.cp_senders_30m MUST be null, NOT 0!
    _, b6 = await post(client, {
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 500,
        "biller_category": "GAS",
    })
    check_eq(b6["facts"]["f.cp_senders_30m"], None, "f.cp_senders_30m on BILL_PAY must be null, not 0")
    check_eq(b6["decision"], "APPROVE", "R-CP-ZERO must not fire on BILL_PAY")
    print("PASS 1/4: Missing-key null features, f.last_memo reset, and f.dev_people_60m")


async def test_2_ooo_rules_update_and_duplicate_session_start(client: httpx.AsyncClient):
    """
    Traps tested:
    - seq 3 (TRANSFER) arrives BEFORE seq 2 (RULES_UPDATE) -> seq 3 MUST wait and use the NEW ruleset!
    - Duplicate seq 1 (SESSION_START) arriving mid-night returns 200 ACK without wiping balances/history!
    """
    sid = f"S-BRUTAL-2-{RUN}"
    start_payload = {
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
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000}],
            "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }
    st, _ = await post(client, start_payload)
    check_eq(st, 200, "S-BRUTAL-2 start")

    async def send_seq3():
        await asyncio.sleep(0.02)
        return await post(client, {
            "session_id": sid,
            "seq": 3,
            "ts": "2026-12-10T22:02:00+06:00",
            "received_at": "2026-12-10T22:02:01+06:00",
            "type": "TRANSFER",
            "customer": CUST_1,
            "account_id": "A-1",
            "amount": 5000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        })

    async def send_seq2():
        await asyncio.sleep(0.12)
        return await post(client, {
            "session_id": sid,
            "seq": 2,
            "ts": "2026-12-10T22:01:00+06:00",
            "received_at": "2026-12-10T22:01:05+06:00",
            "type": "RULES_UPDATE",
            "rules": {
                "version": "V2",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-NEW-RULE",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 5000 Taka or more, then decline it as account takeover, and don't check any further rules.",
                    }
                ],
            },
        })

    (_, b3), (_, b2) = await asyncio.gather(send_seq3(), send_seq2())
    check_eq(b2["decision"], "ACK", "seq 2 RULES_UPDATE ACK")
    check_eq((b3["decision"], b3["matched_rules"]), ("DECLINE", ["R-NEW-RULE"]), "seq 3 must use seq 2 RULES_UPDATE")

    # Resend duplicate SESSION_START -> must return 200 ACK and NOT crash or reset rules
    st_dup, b_dup = await post(client, start_payload)
    check_eq((st_dup, b_dup["decision"]), (200, "ACK"), "Duplicate SESSION_START idempotent")
    print("PASS 2/4: Out-of-order RULES_UPDATE ordering & duplicate SESSION_START idempotency")


async def test_3_frozen_receiver_internal_and_hold_cap_verdict(client: httpx.AsyncClient):
    """
    Traps tested:
    - Approved INTERNAL transfer into a FROZEN account still credits the frozen account.
    - HOLD converted to APPROVE via HOLD_CAPACITY_EXCEEDED debits sender; subsequent FRAUD verdict does NOT refund sender,
      but DOES set counterparty.confirmed_fraud = True.
    """
    sid = f"S-BRUTAL-3-{RUN}"
    await post(client, {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 0,  # Zero hold capacity!
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": {
                "version": "B-3",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-FREEZE-C2",
                        "priority": 5,
                        "enabled": True,
                        "text": "If the customer's segment is BUSINESS and the amount is 2000 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.",
                    },
                    {
                        "id": "R-HOLD-RTGS",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the transfer rail is RTGS, then hold it for the analysts as account takeover, and don't check any further rules.",
                    },
                    {
                        "id": "R-FRAUD-PAYEE",
                        "priority": 20,
                        "enabled": True,
                        "text": "If the payee has been confirmed as a fraudster by the bank's analysts, then decline it as account takeover, and don't check any further rules.",
                    },
                ],
            },
        },
    })

    # seq 2: Freeze A-2 via R-FREEZE-C2
    _, b2 = await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "BILL_PAY",
        "customer": CUST_2,
        "account_id": "A-2",
        "amount": 2000,
        "biller_category": "INTERNET",
    })
    check_eq(b2["actions"], [{"type": "FREEZE", "account_id": "A-2"}], "A-2 frozen")

    # seq 3: A-1 sends INTERNAL transfer 4000 to frozen A-2 -> APPROVE (A-1=46000, A-2=14000)
    _, b3 = await post(client, {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 4000,
        "rail": "INTERNAL",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "A-2", "bank": "Byte City Bank", "name": "C2", "first_seen": None},
    })
    check_eq((b3["decision"], b3["balance_after"]), ("APPROVE", 46000), "INTERNAL transfer to frozen A-2 approved")

    # seq 4: A-1 sends RTGS 6000 to X-CROOK -> R-HOLD-RTGS -> HOLD_CAPACITY_EXCEEDED -> APPROVE, balance_after = 40000
    _, b4 = await post(client, {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 6000,
        "rail": "RTGS",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-CROOK", "bank": "EBL", "name": "Crook", "first_seen": None},
    })
    check_eq((b4["decision"], b4["reason_codes"], b4["balance_after"]), ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], 40000), "seq 4 HOLD_CAPACITY_EXCEEDED")

    # seq 5: Analyst says FRAUD on seq 4 -> must NOT refund 6000 (since stored decision was APPROVE), MUST mark X-CROOK fraud
    await post(client, {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:00+06:00",
        "type": "ANALYST_VERDICT",
        "ref_seq": 4,
        "verdict": "FRAUD",
    })

    # seq 6: Transfer 1000 to X-CROOK -> DECLINE by R-FRAUD-PAYEE, balance MUST remain 40000 (not 46000!)
    _, b6 = await post(client, {
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-CROOK", "bank": "EBL", "name": "Crook", "first_seen": None},
    })
    check_eq((b6["decision"], b6["matched_rules"], b6["balance_after"]), ("DECLINE", ["R-FRAUD-PAYEE"], 40000), "No refund on HOLD_CAPACITY_EXCEEDED + confirmed_fraud set")
    print("PASS 3/4: Frozen receiver INTERNAL credit & HOLD_CAPACITY_EXCEEDED + FRAUD verdict")


async def test_4_validation_traps(client: httpx.AsyncClient):
    """
    Traps tested:
    - Omitting counterparty.first_seen key -> 400 MISSING_FIELD
    - Extra unknown fields on event -> ignored (200)
    - Empty list not_in [] on present fact -> true; contains_any [""] on present string -> true
    """
    sid = f"S-BRUTAL-4-{RUN}"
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
            "rules": {
                "version": "B-4",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-EMPTY-LISTS",
                        "priority": 10,
                        "enabled": True,
                        "text": 'If the transfer rail is none of an empty list of values, which is always true, and the transfer memo contains any of these, ignoring case: "", then decline it as card testing, and don\'t check any further rules.',
                    }
                ],
            },
        },
    })

    # seq 2: Missing first_seen key -> 400 MISSING_FIELD (must not consume seq 2)
    st, b = await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test"},
    })
    check_eq((st, b), (400, {"error": "MISSING_FIELD"}), "Missing counterparty.first_seen key must be 400 MISSING_FIELD")

    # seq 2 retry with extra unknown field + empty memo "" -> 200 DECLINE
    st2, b2 = await post(client, {
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "TRANSFER",
        "customer": CUST_1,
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
        "memo": "",
        "extra_unlisted_field": {"nested": [1, 2, 3]},
    })
    check_eq((st2, b2["decision"], b2["matched_rules"]), (200, "DECLINE", ["R-EMPTY-LISTS"]), "Empty list operators + unknown field ignored")
    print("PASS 4/4: counterparty.first_seen key check, empty lists, & unlisted fields")


async def main():
    async with httpx.AsyncClient(timeout=20.0) as client:
        await test_1_missing_key_features_and_last_memo(client)
        await test_2_ooo_rules_update_and_duplicate_session_start(client)
        await test_3_frozen_receiver_internal_and_hold_cap_verdict(client)
        await test_4_validation_traps(client)
    print("\nALL 4 BRUTAL EDGE-CASE SUITES PASSED!")


if __name__ == "__main__":
    asyncio.run(main())