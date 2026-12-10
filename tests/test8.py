#!/usr/bin/env python3
"""
NIGHT WATCH — OMEGA GAUNTLET (FINAL PRE-LOCK VERIFICATION SUITE)
Attacks every compiler, evaluator, temporal, ledger, OOO, validation, idempotency,
and concurrency loophole in the Night Watch specification.
Zero external dependencies (Python 3.9+ stdlib only).
"""

import concurrent.futures
import copy
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

BASE_URL = "https://night-watch-490655879488.asia-southeast1.run.app"


class Scorecard:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.dims: Dict[str, List[bool]] = {
            "Facts & features": [],
            "Rule engine": [],
            "Concurrency": [],
            "Out-of-order handling": [],
            "Consequences (Taka)": [],
            "Ledger": [],
            "Idempotency": [],
            "Validation": [],
            "Isolation": [],
        }
        self.failures: List[str] = []

    def record(self, dim: str, ok: bool, label: str, detail: str = "") -> None:
        self.dims.setdefault(dim, []).append(ok)
        if ok:
            self.passed += 1
            print(f"  [PASS] ({dim}) {label}")
        else:
            self.failed += 1
            msg = f"  [FAIL] ({dim}) {label} -> {detail}"
            self.failures.append(msg)
            print(msg)


SC = Scorecard()


def http_call(
    path: str,
    raw: Optional[bytes] = None,
    method: str = "POST",
    timeout: float = 8.5,
) -> Tuple[int, Any]:
    url = f"{BASE_URL.rstrip('/')}{path}"
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            return resp.status, json.loads(data.decode("utf-8"))
    except urllib.error.HTTPError as e:
        data = e.read()
        try:
            body = json.loads(data.decode("utf-8"))
        except Exception:
            body = data.decode("utf-8", errors="replace")
        return e.code, body
    except Exception as exc:
        return -1, {"_error": str(exc)}


def post(ev: Dict[str, Any], timeout: float = 8.5) -> Tuple[int, Any]:
    return http_call("/decide", json.dumps(ev, ensure_ascii=False).encode("utf-8"), "POST", timeout)


def eq(dim: str, label: str, actual: Any, expected: Any) -> bool:
    ok = (actual == expected) and (type(actual) is type(expected))
    SC.record(dim, ok, label, f"expected={expected!r}, actual={actual!r}")
    return ok


def cust(
    cid: str = "C-1",
    segment: str = "SALARIED",
    age_band: str = "26-35",
    account_age_days: int = 1000,
    last_active_days: int = 1,
    avg_monthly_out: int = 30000,
    home_geo: str = "Dhaka",
) -> Dict[str, Any]:
    return {
        "id": cid,
        "segment": segment,
        "age_band": age_band,
        "account_age_days": account_age_days,
        "last_active_days": last_active_days,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def check_money(
    dim: str,
    label: str,
    st: int,
    body: Any,
    *,
    decision: str,
    reason_codes: List[str],
    matched_rules: List[str],
    actions: List[Dict[str, Any]],
    balance_after: int,
    facts: Optional[Dict[str, Any]] = None,
    forbid_facts: Optional[List[str]] = None,
    require_no_facts: bool = False,
) -> None:
    if not eq(dim, f"{label} [HTTP 200]", st, 200):
        print(f"    Body: {body}")
        return
    if not isinstance(body, dict):
        SC.record(dim, False, f"{label} [JSON object]", f"got {type(body)}")
        return
    eq(dim, f"{label} [decision]", body.get("decision"), decision)
    eq(dim, f"{label} [reason_codes]", body.get("reason_codes"), reason_codes)
    eq(dim, f"{label} [matched_rules]", body.get("matched_rules"), matched_rules)
    eq(dim, f"{label} [actions]", body.get("actions"), actions)
    eq("Ledger", f"{label} [balance_after]", body.get("balance_after"), balance_after)
    expl = body.get("explanation")
    SC.record(dim, isinstance(expl, str) and len(expl.strip()) > 0, f"{label} [explanation]", f"got {expl!r}")

    if require_no_facts:
        fdict = body.get("facts")
        SC.record(
            "Facts & features",
            fdict is None or fdict == {},
            f"{label} [no facts when rule engine skipped]",
            f"got facts={fdict!r}",
        )
    if facts is not None:
        fdict = body.get("facts")
        if not isinstance(fdict, dict):
            SC.record("Facts & features", False, f"{label} [facts dict]", f"got {fdict!r}")
        else:
            for k, v in facts.items():
                present = k in fdict
                got = fdict.get(k)
                ok = present and (got == v) and (type(got) is type(v))
                SC.record(
                    "Facts & features",
                    ok,
                    f"{label} [fact {k}]",
                    f"expected={v!r}, actual={got!r} (present={present})",
                )
    if forbid_facts and isinstance(body.get("facts"), dict):
        fdict = body["facts"]
        for bad in forbid_facts:
            SC.record(
                "Facts & features",
                bad not in fdict,
                f"{label} [forbidden fact {bad} omitted]",
                f"unexpectedly echoed {bad}={fdict.get(bad)!r}",
            )


# ==============================================================================
# [0] HEALTH & NIGHT 0 BASELINE
# ==============================================================================
def run_night_0() -> None:
    print("\n=== [0] HEALTH & NIGHT 0 BASELINE (P-03) ===")
    st, body = http_call("/health", None, "GET", 90.0)
    eq("Validation", "GET /health -> 200 {'status': 'ok'}", (st, body), (200, {"status": "ok"}))

    sid = f"S-OMEGA-N0-{int(time.time())}"
    c113 = cust("C-113", "SALARIED", "26-35", 1460, 1, 30000, "Rajshahi")
    post({
        "session_id": sid,
        "seq": 1,
        "received_at": "2026-12-10T22:30:00+06:00",
        "ts": "2026-12-10T22:30:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer "
                        "to a payee they have never paid before, and on top of both of those either the "
                        "amount is 50000 Taka or more or the account has already sent 1 or more outgoing "
                        "payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 "
                        "minutes before this one, then decline it as an account takeover, freeze the "
                        "account, and don't check any further rules."
                    ),
                }],
            },
        },
    })
    post({
        "session_id": sid,
        "seq": 2,
        "received_at": "2026-12-10T22:40:02+06:00",
        "ts": "2026-12-10T22:40:00+06:00",
        "type": "LOGIN",
        "customer": c113,
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "success": False,
    })
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f4 = pool.submit(post, {
            "session_id": sid,
            "seq": 4,
            "received_at": "2026-12-10T23:05:04+06:00",
            "ts": "2026-12-10T23:05:00+06:00",
            "type": "SIM_SWAP",
            "customer": c113,
        })
        time.sleep(0.03)
        f3 = pool.submit(post, {
            "session_id": sid,
            "seq": 3,
            "received_at": "2026-12-10T23:06:10+06:00",
            "ts": "2026-12-10T23:03:00+06:00",
            "type": "LOGIN",
            "customer": c113,
            "device_id": "D-ff02",
            "geo": "Dhaka",
            "success": False,
        })
        f4.result()
        f3.result()

    post({
        "session_id": sid,
        "seq": 5,
        "received_at": "2026-12-10T23:10:00+06:00",
        "ts": "2026-12-10T23:10:00+06:00",
        "type": "RULES_UPDATE",
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "Decline it as an account takeover and freeze the account when three things come "
                        "together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer "
                        "to a payee this customer has never paid before, and either the amount is at least "
                        "50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS "
                        "cash-out, card payment or bill payment) in the 10 minutes before this one. Once that "
                        "matches, don't check any further rules."
                    ),
                },
                {
                    "id": "R-ATO-03",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the customer has failed to log in 2 or more times in the 45 minutes before this "
                        "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts "
                        "as an account takeover, and keep checking the rest."
                    ),
                },
            ],
        },
    })
    st6, b6 = post({
        "session_id": sid,
        "seq": 6,
        "received_at": "2026-12-10T23:20:03+06:00",
        "ts": "2026-12-10T23:20:00+06:00",
        "type": "TRANSFER",
        "customer": c113,
        "account_id": "A-113",
        "rail": "NPSB",
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-771", "bank": "Eastern Bank", "name": "Rakib Traders", "first_seen": None},
        "amount": 15000,
        "memo": "invest bonus",
    })
    check_money(
        "Rule engine",
        "Night 0 seq=6 TRANSFER",
        st6,
        b6,
        decision="HOLD",
        reason_codes=["ACCOUNT_TAKEOVER"],
        matched_rules=["R-ATO-03"],
        actions=[],
        balance_after=65000,
        facts={
            "f.mins_since_sim_swap": 15,
            "counterparty.is_new": True,
            "f.out_count_10m": 0,
            "f.failed_logins_45m": 2,
        },
    )


# ==============================================================================
# [1] NIGHT 1: KEYWORD CONFUSION GAUNTLET & >32-BIT INTEGERS
# ==============================================================================
def run_night_1_keywords() -> None:
    print("\n=== [1] NIGHT 1: KEYWORD CONFUSION GAUNTLET & 64-BIT NUMBERS ===")
    sid = f"S-OMEGA-1-{int(time.time())}"
    c1 = cust("C-K1", avg_monthly_out=50000, home_geo="Dhaka")
    c2 = cust("C-K2", avg_monthly_out=40, home_geo="Sylhet")

    st1, b1 = post({
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-K1", "customer_id": "C-K1", "balance": 10000000000},
                {"account_id": "A-K2", "customer_id": "C-K2", "balance": 10000000000},
            ],
            "rules": {
                "version": "KW-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-PCT-CHECK",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the percentage of the customer's average monthly outgoing amount is 200 or more, hold it for the analysts as mule activity, and keep checking the rest.",
                    },
                    {
                        "id": "R-64BIT",
                        "priority": 20,
                        "enabled": True,
                        "text": "If the amount is more than 3000000000 Taka, decline it as an account takeover, and don't check any further rules.",
                    },
                ],
            },
        },
    })
    eq("Rule engine", "Night 1 SESSION_START ACK", (st1, b1.get("decision")), (200, "ACK"))

    # seq=2: amount=10, avg=50000 -> pct=0 (NOT 50000!). Must APPROVE!
    st2, b2 = post({
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 10,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-900", "bank": "DBBL", "name": "Payee", "first_seen": None},
    })
    check_money(
        "Facts & features",
        "seq=2 pct=0 (amount=10, avg=50000) does NOT confuse avg_monthly_out",
        st2,
        b2,
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=9999999990,
        facts={"txn.amount_pct_of_monthly_avg": 0},
        forbid_facts=["event.customer.avg_monthly_out"],
    )

    # seq=3: amount=100, avg=40 -> pct=250 (NOT 40!). Must HOLD!
    st3, b3 = post({
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:00+06:00",
        "type": "TRANSFER",
        "customer": c2,
        "account_id": "A-K2",
        "amount": 100,
        "rail": "NPSB",
        "device_id": "D-2",
        "geo": "Sylhet",
        "counterparty": {"account_id": "X-901", "bank": "DBBL", "name": "Payee2", "first_seen": None},
    })
    check_money(
        "Facts & features",
        "seq=3 pct=250 (amount=100, avg=40) triggers HOLD",
        st3,
        b3,
        decision="HOLD",
        reason_codes=["MULE_ACTIVITY"],
        matched_rules=["R-PCT-CHECK"],
        actions=[],
        balance_after=9999999900,
        facts={"txn.amount_pct_of_monthly_avg": 250},
    )

    # seq=4: >32-bit amount 3,000,000,001 -> DECLINE, still enters history with memo="tr-memo"!
    st4, b4 = post({
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 3000000001,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-900", "bank": "DBBL", "name": "Payee", "first_seen": None},
        "memo": "tr-memo",
    })
    check_money(
        "Rule engine",
        "seq=4 >32-bit threshold 3000000001 -> DECLINE",
        st4,
        b4,
        decision="DECLINE",
        reason_codes=["ACCOUNT_TAKEOVER"],
        matched_rules=["R-64BIT"],
        actions=[],
        balance_after=9999999990,
        facts={"txn.amount_pct_of_monthly_avg": 6000000},
    )

    # seq=5: RULES_UPDATE probing all look-alike feature pairs simultaneously!
    st5, _ = post({
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:03:30+06:00",
        "received_at": "2026-12-10T22:03:30+06:00",
        "type": "RULES_UPDATE",
        "rules": {
            "version": "KW-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-KW-MATRIX",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If all of these: "
                    "the sum of event amount over the earlier transfers, MFS cash-outs, card payments or bill payments of the same account in the 30 minutes before this event (including the current event) is more than 3000001000 Taka, "
                    "the sum of event amount over the earlier transfers, MFS cash-outs, card payments or bill payments of the same account in the 30 minutes before this event is at least 3000000761 Taka, "
                    'the event memo of the latest earlier event among the transfers of the same account is equal to "tr-memo", '
                    "the event memo of the latest earlier event among the transfers or MFS cash-outs of the same account is missing or null, "
                    "the number of different values of account id among the earlier transfers of the same payee account in the 30 minutes before this event (including the current event) equals 1, "
                    "the number of different values of account id among the earlier transfers of the same payee account in the 60 minutes before this event equals 1, "
                    "the number of earlier MFS cash-outs of the same account in the 10 minutes before this event equals 1, "
                    "the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event equals 1, "
                    "the number of earlier card payments of the same card in the 5 minutes before this event is missing or null, "
                    "and the number of earlier card payments of the same card whose event amount is at most 100 in the 10 minutes before this event is missing or null, "
                    "then hold it for the analysts as mule activity, and don't check any further rules."
                ),
            }],
        },
    })
    eq("Rule engine", "Night 1 seq=5 RULES_UPDATE KW-2 ACK", st5, 200)

    # seq=6: MFS_CASHOUT without memo -> makes f.last_out_memo None while f.last_memo stays "tr-memo"!
    post({
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:00+06:00",
        "type": "MFS_CASHOUT",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 500,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    })
    # seq=7 & seq=8: CARD_TXNs (50 <= 100 and 200 > 100)
    post({
        "session_id": sid,
        "seq": 7,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "CARD_TXN",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 50,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    })
    post({
        "session_id": sid,
        "seq": 8,
        "ts": "2026-12-10T22:06:00+06:00",
        "received_at": "2026-12-10T22:06:00+06:00",
        "type": "CARD_TXN",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 200,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "ONLINE",
    })

    # seq=9: TRANSFER to X-900 for 1000 -> verifies all 10 look-alike features!
    st9, b9 = post({
        "session_id": sid,
        "seq": 9,
        "ts": "2026-12-10T22:07:00+06:00",
        "received_at": "2026-12-10T22:07:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-K1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-900", "bank": "DBBL", "name": "Payee", "first_seen": None},
        "memo": "current-memo",
    })
    check_money(
        "Facts & features",
        "seq=9 10-feature look-alike matrix (inc/exc sums, last_memo vs last_out_memo, declined history, missing card key)",
        st9,
        b9,
        decision="HOLD",
        reason_codes=["MULE_ACTIVITY"],
        matched_rules=["R-KW-MATRIX"],
        actions=[],
        balance_after=9999998240,
        facts={
            "f.out_sum_30m": 3000000761,
            "f.out_sum_30m_inc": 3000001761,
            "f.last_memo": "tr-memo",
            "f.last_out_memo": None,
            "f.cp_senders_30m": 1,
            "f.payers_60m": 1,
            "f.cashouts_10m": 1,
            "f.cash_count_60m": 1,
            "f.card_cnt_5m": None,
            "f.small_card_10m": None,
        },
    )


# ==============================================================================
# [2] NIGHT 2: EVALUATOR TORTURE CHAMBER (STRICT TYPES, NOT(NEQ/NOT_IN), NFC, TIE-BREAK)
# ==============================================================================
def run_night_2_evaluator() -> None:
    print("\n=== [2] NIGHT 2: STRICT TYPES, NOT(NEQ/NOT_IN), NFC, EMPTY STRING & TIE-BREAK ===")
    sid = f"S-OMEGA-2-{int(time.time())}"
    c1 = cust("C-E1")

    post({
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-E1", "customer_id": "C-E1", "balance": 500000}],
            "rules": {
                "version": "EVAL-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-NFC-STRICT",
                        "priority": 10,
                        "enabled": True,
                        "text": (
                            "If all of these: "
                            "it is not the case that whether this is a transfer to a payee this customer has never paid before is not equal to the number 1, "
                            "it is not the case that what the merchant sells is none of an empty list of values, which is always true, "
                            "the transfer rail is none of an empty list of values, which is always true, "
                            'and free text the customer wrote on a transfer or MFS cash-out contains any of these, ignoring case: "café", '
                            "then hold it for the analysts as a social engineering scam, and don't check any further rules."
                        ),
                    },
                    {
                        "id": "R-EMPTY-IS-MISSING",
                        "priority": 20,
                        "enabled": True,
                        "text": "If free text the customer wrote on a transfer or MFS cash-out is missing or null, decline it as card testing, and don't check any further rules.",
                    },
                    {
                        "id": "R-EMPTY-NEEDLE",
                        "priority": 30,
                        "enabled": True,
                        "text": 'If free text the customer wrote on a transfer or MFS cash-out contains any of these, ignoring case: "", hold it for the analysts as mule activity, and keep checking the rest.',
                    },
                    {
                        "id": "R-b",
                        "priority": 40,
                        "enabled": True,
                        "text": "If the amount is at least 9000 Taka, approve it with no fraud reason, and keep checking the rest.",
                    },
                    {
                        "id": "R-B",
                        "priority": 40,
                        "enabled": True,
                        "text": "If the amount is at least 9000 Taka, hold it for the analysts as card testing, and keep checking the rest.",
                    },
                    {
                        "id": "R-2",
                        "priority": 50,
                        "enabled": True,
                        "text": "If the amount is at least 9000 Taka, hold it for the analysts as an account takeover, and don't check any further rules.",
                    },
                    {
                        "id": "R-10",
                        "priority": 50,
                        "enabled": True,
                        "text": "If the amount is at least 9000 Taka, decline it as mule activity, and keep checking the rest.",
                    },
                    {
                        "id": "R-99",
                        "priority": 60,
                        "enabled": True,
                        "text": "If the amount is at least 9000 Taka, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
                    },
                ],
            },
        },
    })

    # seq=2: NFD "Cafe\u0301" + not(bool neq 1) + not(missing not_in []) -> R-NFC-STRICT!
    st2, b2 = post({
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:01:00+06:00",
        "received_at": "2026-12-10T22:01:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-E1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "C", "first_seen": None},
        "memo": "Bill at Cafe\u0301",
    })
    check_money(
        "Rule engine",
        "seq=2 NFD Cafe\\u0301 + not(neq 1) + not(missing not_in []) -> R-NFC-STRICT",
        st2,
        b2,
        decision="HOLD",
        reason_codes=["SOCIAL_ENGINEERING_SCAM"],
        matched_rules=["R-NFC-STRICT"],
        actions=[],
        balance_after=499000,
        facts={"counterparty.is_new": True},
        forbid_facts=["event.memo", "event.rail", "event.merchant.category"],
    )

    # seq=3: memo="" (present, NOT missing!) -> skips R-EMPTY-IS-MISSING, matches R-EMPTY-NEEDLE!
    st3, b3 = post({
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:02:00+06:00",
        "received_at": "2026-12-10T22:02:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-E1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-2", "bank": "EBL", "name": "D", "first_seen": "2025-01-01"},
        "memo": "",
    })
    check_money(
        "Rule engine",
        "seq=3 empty string memo '' is present (not missing) and matches contains_any ['']",
        st3,
        b3,
        decision="HOLD",
        reason_codes=["MULE_ACTIVITY"],
        matched_rules=["R-EMPTY-NEEDLE"],
        actions=[],
        balance_after=498000,
    )

    # seq=4: memo omitted -> matches R-EMPTY-IS-MISSING!
    st4, b4 = post({
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:03:00+06:00",
        "received_at": "2026-12-10T22:03:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-E1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-2", "bank": "EBL", "name": "D", "first_seen": "2025-01-01"},
    })
    check_money(
        "Rule engine",
        "seq=4 omitted memo triggers R-EMPTY-IS-MISSING",
        st4,
        b4,
        decision="DECLINE",
        reason_codes=["CARD_TESTING"],
        matched_rules=["R-EMPTY-IS-MISSING"],
        actions=[],
        balance_after=498000,
    )

    # seq=5: amount=9500, memo="ok" -> code-point tie-break R-B, R-b, R-10, R-2 (stop=true skips R-99!)
    st5, b5 = post({
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:04:00+06:00",
        "received_at": "2026-12-10T22:04:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-E1",
        "amount": 9500,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-2", "bank": "EBL", "name": "D", "first_seen": "2025-01-01"},
        "memo": "ok",
    })
    check_money(
        "Rule engine",
        "seq=5 code-point tie-break + multi-match DECLINE>HOLD>APPROVE + stop=true",
        st5,
        b5,
        decision="DECLINE",
        reason_codes=["MULE_ACTIVITY", "CARD_TESTING", "ACCOUNT_TAKEOVER"],
        matched_rules=["R-EMPTY-NEEDLE", "R-B", "R-b", "R-10", "R-2"],
        actions=[],
        balance_after=498000,
    )


# ==============================================================================
# [3] NIGHT 3: TIMESTAMP MONOTONICITY, VALIDATION & MIDNIGHT BOUNDARIES
# ==============================================================================
def run_night_3_temporal_and_validation() -> None:
    print("\n=== [3] NIGHT 3: STRICT TS MONOTONICITY, VALIDATION & MIDNIGHT BOUNDARIES ===")
    sid = f"S-OMEGA-3-{int(time.time())}"
    c1 = cust("C-T1")

    st_bad_start, b_bad_start = post({
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-T1", "customer_id": "C-T1", "balance": 100000}],
            "rules": {"version": "T1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    })
    eq("Validation", "SESSION_START with seq != 1 -> 400 INVALID_FIELD", (st_bad_start, b_bad_start), (400, {"error": "INVALID_FIELD"}))

    post({
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T23:50:00+06:00",
        "received_at": "2026-12-10T23:50:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T23:50:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-T1", "customer_id": "C-T1", "balance": 100000}],
            "rules": {
                "version": "T1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{
                    "id": "R-MID",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If all of these: "
                        "the payee was first paid 1 days ago, "
                        "the full minutes since this customer last added this payee as a beneficiary equals 3, "
                        "the transaction happened at hour 0, "
                        "and the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 10 minutes before this event equals 2, "
                        "then hold it for the analysts as mule activity, and don't check any further rules."
                    ),
                }],
            },
        },
    })

    # seq=2 at 23:52:00 (outside 10m window of 00:02:59, which starts at 23:52:59!)
    post({
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T23:52:00+06:00",
        "received_at": "2026-12-10T23:52:00+06:00",
        "type": "BILL_PAY",
        "customer": c1,
        "account_id": "A-T1",
        "amount": 100,
        "biller_category": "GAS",
    })

    # Attack seq=3 with: (a) decreasing ts, (b) equal ts, (c) received_at < ts, (d) amount=True, (e) missing first_seen
    for label, bad_ev, exp_err in [
        ("decreasing ts (23:51:59 < 23:52:00)", {
            "session_id": sid, "seq": 3, "ts": "2026-12-10T23:51:59+06:00", "received_at": "2026-12-10T23:52:10+06:00",
            "type": "BILL_PAY", "customer": c1, "account_id": "A-T1", "amount": 100, "biller_category": "GAS",
        }, "INVALID_FIELD"),
        ("equal ts (23:52:00 == 23:52:00)", {
            "session_id": sid, "seq": 3, "ts": "2026-12-10T23:52:00+06:00", "received_at": "2026-12-10T23:52:10+06:00",
            "type": "BILL_PAY", "customer": c1, "account_id": "A-T1", "amount": 100, "biller_category": "GAS",
        }, "INVALID_FIELD"),
        ("received_at < ts", {
            "session_id": sid, "seq": 3, "ts": "2026-12-10T23:52:59+06:00", "received_at": "2026-12-10T23:52:58+06:00",
            "type": "BILL_PAY", "customer": c1, "account_id": "A-T1", "amount": 100, "biller_category": "GAS",
        }, "INVALID_FIELD"),
        ("boolean amount=True", {
            "session_id": sid, "seq": 3, "ts": "2026-12-10T23:52:59+06:00", "received_at": "2026-12-10T23:53:00+06:00",
            "type": "BILL_PAY", "customer": c1, "account_id": "A-T1", "amount": True, "biller_category": "GAS",
        }, "INVALID_FIELD"),
        ("missing counterparty.first_seen key", {
            "session_id": sid, "seq": 3, "ts": "2026-12-10T23:52:59+06:00", "received_at": "2026-12-10T23:53:00+06:00",
            "type": "TRANSFER", "customer": c1, "account_id": "A-T1", "amount": 100, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka", "counterparty": {"account_id": "X-1", "bank": "B", "name": "N"},
        }, "MISSING_FIELD"),
    ]:
        st_b, b_b = post(bad_ev)
        eq("Validation", f"400 {exp_err}: {label}", (st_b, b_b), (400, {"error": exp_err}))

    # Valid seq=3 at 23:52:59 (exact left boundary t - 10:00 of 00:02:59!)
    st3, b3 = post({
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T23:52:59+06:00",
        "received_at": "2026-12-10T23:53:00+06:00",
        "type": "BILL_PAY",
        "customer": c1,
        "account_id": "A-T1",
        "amount": 100,
        "biller_category": "GAS",
    })
    check_money(
        "Validation",
        "Valid seq=3 succeeds after five 400 rejections",
        st3,
        b3,
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=99800,
    )

    # seq=4 at 23:55:00 -> second bill pay inside [23:52:59, 00:02:59]
    post({
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T23:55:00+06:00",
        "received_at": "2026-12-10T23:55:00+06:00",
        "type": "BILL_PAY",
        "customer": c1,
        "account_id": "A-T1",
        "amount": 100,
        "biller_category": "WATER",
    })

    # seq=5 at 23:59:00 -> BENEFICIARY_ADD for X-MID
    post({
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T23:59:00+06:00",
        "received_at": "2026-12-10T23:59:00+06:00",
        "type": "BENEFICIARY_ADD",
        "customer": c1,
        "beneficiary": {"account_id": "X-MID", "bank": "City Bank", "name": "Midnight"},
    })

    # seq=6 at 00:02:59 -> first_seen="2026-12-10" (1 day ago), 3m59s -> 3 mins, hour=0, f.out_count_10m=2
    st6, b6 = post({
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-11T00:02:59+06:00",
        "received_at": "2026-12-11T00:03:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-T1",
        "amount": 500,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-MID", "bank": "City Bank", "name": "Midnight", "first_seen": "2026-12-10"},
    })
    check_money(
        "Facts & features",
        "seq=6 cross-midnight calendar day + minute floor + exact left boundary",
        st6,
        b6,
        decision="HOLD",
        reason_codes=["MULE_ACTIVITY"],
        matched_rules=["R-MID"],
        actions=[],
        balance_after=99200,
        facts={
            "counterparty.first_seen_days": 1,
            "counterparty.mins_since_beneficiary_add": 3,
            "txn.hour": 0,
            "f.out_count_10m": 2,
        },
    )


# ==============================================================================
# [4] NIGHT 4: MID-WAVE OOO RULES_UPDATE, CONFIRMED_FRAUD ON APPROVED & FREEZE
# ==============================================================================
def run_night_4_ooo_and_ledger() -> None:
    print("\n=== [4] NIGHT 4: MID-WAVE OOO RULES_UPDATE, CONFIRMED_FRAUD & FREEZE ===")
    sid = f"S-OMEGA-4-{int(time.time())}"
    c1 = cust("C-L1")

    post({
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:50:00+06:00",
        "received_at": "2026-12-10T22:50:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:50:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 1,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-L1", "customer_id": "C-L1", "balance": 100000}],
            "rules": {
                "version": "L-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-CONF",
                        "priority": 5,
                        "enabled": True,
                        "text": "If the bank's analysts have confirmed this payee as a fraudster is equal to true, decline it as mule activity, freeze the account, and don't check any further rules.",
                    },
                    {
                        "id": "R-OLD-50K",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and don't check any further rules.",
                    },
                ],
            },
        },
    })

    # Drop seq=2! Send seq=4 (RULES_UPDATE lowering threshold to 10000) BEFORE seq=3 (amount=20000) and seq=5 (amount=20000)!
    # seq=3 MUST still execute under L-1 (APPROVE!), while seq=5 MUST execute under L-2 (HOLD!).
    ev4_upd = {
        "session_id": sid,
        "seq": 4,
        "ts": "2026-12-10T22:52:00+06:00",
        "received_at": "2026-12-10T22:52:00+06:00",
        "type": "RULES_UPDATE",
        "rules": {
            "version": "L-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-CONF",
                    "priority": 5,
                    "enabled": True,
                    "text": "If the bank's analysts have confirmed this payee as a fraudster is equal to true, decline it as mule activity, freeze the account, and don't check any further rules.",
                },
                {
                    "id": "R-NEW-10K",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 10000 Taka or more, hold it for the analysts as an account takeover, and don't check any further rules.",
                },
            ],
        },
    }
    ev3_tr = {
        "session_id": sid,
        "seq": 3,
        "ts": "2026-12-10T22:51:00+06:00",
        "received_at": "2026-12-10T22:51:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-L1",
        "amount": 20000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad", "first_seen": None},
    }
    ev5_tr = {
        "session_id": sid,
        "seq": 5,
        "ts": "2026-12-10T22:53:00+06:00",
        "received_at": "2026-12-10T22:53:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-L1",
        "amount": 20000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-GOOD", "bank": "DBBL", "name": "Good", "first_seen": None},
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f4 = pool.submit(post, ev4_upd)
        time.sleep(0.03)
        f5 = pool.submit(post, ev5_tr)
        time.sleep(0.03)
        f3 = pool.submit(post, ev3_tr)
        r4, r5, r3 = f4.result(), f5.result(), f3.result()

    check_money(
        "Out-of-order handling",
        "seq=3 executes under L-1 (before seq=4 RULES_UPDATE) -> APPROVE",
        r3[0],
        r3[1],
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=80000,
    )
    eq("Out-of-order handling", "seq=4 RULES_UPDATE ACK", (r4[0], r4[1].get("decision")), (200, "ACK"))
    check_money(
        "Out-of-order handling",
        "seq=5 executes under L-2 (after seq=4 RULES_UPDATE) -> HOLD",
        r5[0],
        r5[1],
        decision="HOLD",
        reason_codes=["ACCOUNT_TAKEOVER"],
        matched_rules=["R-NEW-10K"],
        actions=[],
        balance_after=60000,
    )

    # Dropped seq=2 arrives late -> 409 STALE_SEQ
    st2, b2 = post({
        "session_id": sid,
        "seq": 2,
        "ts": "2026-12-10T22:50:30+06:00",
        "received_at": "2026-12-10T22:54:00+06:00",
        "type": "SIM_SWAP",
        "customer": c1,
    })
    eq("Out-of-order handling", "Late dropped seq=2 -> 409 STALE_SEQ", (st2, b2), (409, {"error": "STALE_SEQ"}))

    # Replay seq=3 after RULES_UPDATE -> must still return APPROVE!
    st3_dup, b3_dup = post(ev3_tr)
    eq("Idempotency", "Duplicate seq=3 after RULES_UPDATE replays APPROVE", (st3_dup, b3_dup), (200, r3[1]))

    # seq=6: ANALYST_VERDICT FRAUD on APPROVED seq=3 -> marks X-BAD as confirmed_fraud=True!
    post({
        "session_id": sid,
        "seq": 6,
        "ts": "2026-12-10T22:55:00+06:00",
        "received_at": "2026-12-10T22:55:00+06:00",
        "type": "ANALYST_VERDICT",
        "ref_seq": 3,
        "verdict": "FRAUD",
    })

    # seq=7: Transfer to X-BAD -> DECLINE + FREEZE!
    st7, b7 = post({
        "session_id": sid,
        "seq": 7,
        "ts": "2026-12-10T22:56:00+06:00",
        "received_at": "2026-12-10T22:56:00+06:00",
        "type": "TRANSFER",
        "customer": c1,
        "account_id": "A-L1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad", "first_seen": None},
    })
    check_money(
        "Consequences (Taka)",
        "seq=7 confirmed_fraud=True from approved seq=3 -> DECLINE + FREEZE",
        st7,
        b7,
        decision="DECLINE",
        reason_codes=["MULE_ACTIVITY"],
        matched_rules=["R-CONF"],
        actions=[{"type": "FREEZE", "account_id": "A-L1"}],
        balance_after=60000,
        facts={"counterparty.confirmed_fraud": True},
    )

    # seq=8: Frozen account money-out -> Step 2 ACCOUNT_FROZEN (skips Step 4 rule engine -> no facts!)
    st8, b8 = post({
        "session_id": sid,
        "seq": 8,
        "ts": "2026-12-10T22:57:00+06:00",
        "received_at": "2026-12-10T22:57:00+06:00",
        "type": "BILL_PAY",
        "customer": c1,
        "account_id": "A-L1",
        "amount": 500,
        "biller_category": "ELECTRICITY",
    })
    check_money(
        "Ledger",
        "seq=8 Frozen account money-out -> ACCOUNT_FROZEN (rule engine skipped)",
        st8,
        b8,
        decision="DECLINE",
        reason_codes=["ACCOUNT_FROZEN"],
        matched_rules=[],
        actions=[],
        balance_after=60000,
        require_no_facts=True,
    )

    # seq=9: Frozen account receives REMITTANCE_IN -> APPROVE (bal 60000 + 15000 = 75000)
    st9, b9 = post({
        "session_id": sid,
        "seq": 9,
        "ts": "2026-12-10T22:58:00+06:00",
        "received_at": "2026-12-10T22:58:00+06:00",
        "type": "REMITTANCE_IN",
        "customer": c1,
        "account_id": "A-L1",
        "amount": 15000,
        "source_country": "AE",
    })
    check_money(
        "Ledger",
        "seq=9 REMITTANCE_IN credits frozen account (75000)",
        st9,
        b9,
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=75000,
        require_no_facts=True,
    )


# ==============================================================================
# [5] NIGHT 5: 24-WAY CONCURRENCY & MULTI-SESSION ISOLATION
# ==============================================================================
def run_night_5_concurrency() -> None:
    print("\n=== [5] NIGHT 5: 24-WAY REVERSE CONCURRENCY & SESSION ISOLATION ===")
    tag = int(time.time())
    sessions = [f"S-OMEGA-ISO-{tag}-{i}" for i in range(3)]
    c = cust("C-SAME")

    for i, sid in enumerate(sessions):
        st, _ = post({
            "session_id": sid,
            "seq": 1,
            "ts": "2026-12-10T23:00:00+06:00",
            "received_at": "2026-12-10T23:00:00+06:00",
            "type": "SESSION_START",
            "config": {
                "night_start": "2026-12-10T23:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-SAME", "customer_id": "C-SAME", "balance": 50000}],
                "rules": {"version": "C1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        eq("Isolation", f"Start session {i} with shared account_id A-SAME", st, 200)

    tasks: List[Tuple[str, int, Dict[str, Any]]] = []
    for sid in sessions:
        for seq in range(2, 10):
            tasks.append((
                sid,
                seq,
                {
                    "session_id": sid,
                    "seq": seq,
                    "ts": f"2026-12-10T23:01:{seq:02d}+06:00",
                    "received_at": f"2026-12-10T23:01:{seq:02d}+06:00",
                    "type": "BILL_PAY",
                    "customer": c,
                    "account_id": "A-SAME",
                    "amount": 10000,
                    "biller_category": "INTERNET",
                },
            ))
    tasks.reverse()

    out: Dict[Tuple[str, int], Tuple[int, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        futs = {pool.submit(post, ev): (sid, seq) for sid, seq, ev in tasks}
        for fut in concurrent.futures.as_completed(futs):
            out[futs[fut]] = fut.result()

    for i, sid in enumerate(sessions):
        ok_all = True
        for seq in range(2, 10):
            st, b = out[(sid, seq)]
            exp_dec = "APPROVE" if seq <= 6 else "DECLINE"
            exp_bal = 50000 - (seq - 1) * 10000 if seq <= 6 else 0
            if st != 200 or b.get("decision") != exp_dec or b.get("balance_after") != exp_bal:
                ok_all = False
                SC.record(
                    "Concurrency",
                    False,
                    f"Session {i} seq={seq}",
                    f"got st={st}, dec={b.get('decision')}, bal={b.get('balance_after')} (expected {exp_dec}, {exp_bal})",
                )
        if ok_all:
            SC.record("Concurrency", True, f"Session {i} deterministic 5 APPROVE + 3 INSUFFICIENT_FUNDS")
            SC.record("Isolation", True, f"Session {i} isolated balance on shared A-SAME")


def main() -> int:
    print(f"Running NIGHT WATCH OMEGA GAUNTLET against: {BASE_URL}")
    t0 = time.perf_counter()
    run_night_0()
    run_night_1_keywords()
    run_night_2_evaluator()
    run_night_3_temporal_and_validation()
    run_night_4_ooo_and_ledger()
    run_night_5_concurrency()
    dt = time.perf_counter() - t0

    weights = {
        "Facts & features": 18,
        "Rule engine": 14,
        "Concurrency": 12,
        "Out-of-order handling": 12,
        "Consequences (Taka)": 12,
        "Ledger": 10,
        "Idempotency": 9,
        "Validation": 7,
        "Isolation": 6,
    }
    print("\n" + "=" * 72)
    print(f"OMEGA GAUNTLET SCORECARD  (Elapsed: {dt:.2f}s)")
    print("=" * 72)
    total_score = 0.0
    for dim, w in weights.items():
        arr = SC.dims.get(dim, [])
        p = sum(1 for x in arr if x)
        t = len(arr)
        pts = (w * p / t) if t else w
        total_score += pts
        print(f"  {dim:<24} {p:>3}/{t:<3} checks   ->  {pts:6.2f} / {w:>2} marks")
    print("-" * 72)
    print(f"  PASSED: {SC.passed} / {SC.passed + SC.failed}   |   ESTIMATED SCORE: {total_score:.2f} / 100.00")
    print("=" * 72)
    return 0 if SC.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())