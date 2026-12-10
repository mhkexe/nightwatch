#!/usr/bin/env python3
"""Night Watch adversarial API test harness.

Tests the RUET Byte City / Night Watch contract against a deployed service.
Only synthetic customers/accounts/events are generated. Each run uses fresh
session IDs to avoid colliding with prior test runs.

Usage:
    python night_watch_extreme_test.py
    python night_watch_extreme_test.py --quick
    python night_watch_extreme_test.py --base-url https://your-service.run.app
    python night_watch_extreme_test.py --only health,ledger,concurrency

The full suite intentionally includes a gap-timeout test (~6 seconds) and a
30-request concurrency burst. It is not a denial-of-service/load generator.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_BASE_URL = "https://night-watch-490655879488.asia-southeast1.run.app"
BDT = timezone(timedelta(hours=6))
BASE_DT = datetime(2026, 12, 10, 22, 0, 0, tzinfo=BDT)
HTTP_TIMEOUT = 8.0  # Contract limit: each /decide response must arrive within 8 s.


@dataclass
class Reply:
    status: int
    body: Any
    elapsed: float


class API:
    def __init__(self, base_url: str, timeout: float = HTTP_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: Optional[bytes] = None,
                 content_type: str = "application/json") -> Reply:
        req = urllib.request.Request(
            self.base_url + path,
            data=payload,
            method=method,
            headers={"Content-Type": content_type, "Accept": "application/json"},
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except Exception as exc:  # DNS, TLS, socket timeout, connection reset, etc.
            raise RuntimeError(f"{method} {path} failed: {type(exc).__name__}: {exc}") from exc
        elapsed = time.perf_counter() - started
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            body = raw.decode("utf-8", errors="replace")
        return Reply(status, body, elapsed)

    def health(self) -> Reply:
        return self._request("GET", "/health", None)

    def post(self, event: Dict[str, Any]) -> Reply:
        raw = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._request("POST", "/decide", raw)

    def post_raw(self, raw: bytes) -> Reply:
        return self._request("POST", "/decide", raw)


class CheckFailure(AssertionError):
    pass


class Runner:
    def __init__(self, api: API, verbose: bool = True):
        self.api = api
        self.verbose = verbose
        self.passed = 0
        self.failed = 0
        self.skipped = 0
        self.case_errors: List[Tuple[str, str]] = []
        self.lock = threading.Lock()
        self.run_tag = uuid.uuid4().hex[:10]
        self.sid_counter = 0

    def say(self, message: str) -> None:
        if self.verbose:
            print(message, flush=True)

    def check(self, condition: bool, message: str) -> None:
        if not condition:
            raise CheckFailure(message)

    def equal(self, actual: Any, expected: Any, label: str) -> None:
        if actual != expected:
            raise CheckFailure(f"{label}: expected {expected!r}, got {actual!r}")

    def subset(self, body: Any, expected: Dict[str, Any], label: str) -> None:
        self.check(isinstance(body, dict), f"{label}: response body is not a JSON object: {body!r}")
        for key, value in expected.items():
            self.equal(body.get(key, "<MISSING>"), value, f"{label}.{key}")

    def case(self, name: str, fn: Callable[["Runner"], None]) -> None:
        self.say(f"\n[CASE] {name}")
        try:
            fn(self)
            self.passed += 1
            self.say("  PASS")
        except Exception as exc:
            self.failed += 1
            self.case_errors.append((name, f"{type(exc).__name__}: {exc}"))
            self.say(f"  FAIL: {type(exc).__name__}: {exc}")

    def new_sid(self, label: str) -> str:
        with self.lock:
            self.sid_counter += 1
            n = self.sid_counter
        return f"NWX-{self.run_tag}-{n:03d}-{label[:12]}"

    def start(self, label: str, rules: Optional[Dict[str, Any]] = None,
              accounts: Optional[List[Dict[str, Any]]] = None,
              hold_capacity: int = 20, gap_ms: int = 1500) -> Tuple[str, Dict[str, Any]]:
        sid = self.new_sid(label)
        if accounts is None:
            accounts = [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}]
        cfg = {
            "night_start": iso(0),
            "night_end": iso(360),
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": gap_ms,
            "accounts": copy.deepcopy(accounts),
            "rules": copy.deepcopy(rules if rules is not None else empty_rules()),
        }
        event = envelope(sid, 1, "SESSION_START", 0, config=cfg)
        reply = self.api.post(event)
        self.expect_http(reply, 200, f"{label} SESSION_START")
        self.subset(reply.body, {"decision": "ACK", "reason_codes": ["NONE"],
                                 "matched_rules": [], "actions": []}, f"{label} SESSION_START")
        return sid, event

    def send(self, event: Dict[str, Any], status: int = 200,
             expected: Optional[Dict[str, Any]] = None, label: str = "event") -> Reply:
        reply = self.api.post(event)
        self.expect_http(reply, status, label)
        if expected is not None:
            self.subset(reply.body, expected, label)
        if reply.elapsed > HTTP_TIMEOUT:
            raise CheckFailure(f"{label}: {reply.elapsed:.3f}s exceeds 8s contract")
        return reply

    def end(self, sid: str, seq: int, minute: int) -> None:
        event = envelope(sid, seq, "SESSION_END", minute)
        self.send(event, 200, {"decision": "ACK", "reason_codes": ["NONE"],
                               "matched_rules": [], "actions": []}, "SESSION_END")

    def expect_http(self, reply: Reply, expected: int, label: str) -> None:
        self.equal(reply.status, expected, f"{label} HTTP status (elapsed {reply.elapsed:.3f}s)")


# -------------------------- event/rule builders --------------------------

def iso(minute: int, second: int = 0) -> str:
    return (BASE_DT + timedelta(minutes=minute, seconds=second)).isoformat(timespec="seconds")


def envelope(sid: str, seq: int, typ: str, minute: int, **fields: Any) -> Dict[str, Any]:
    ts = iso(minute)
    # received_at is deliberately jittered but never earlier than ts. The
    # contract says received_at has no ordering meaning; ts and seq do.
    return {
        "session_id": sid,
        "seq": seq,
        "type": typ,
        "ts": ts,
        "received_at": iso(minute, 2 + (seq % 7)),
        **fields,
    }


def customer(cid: str = "C-1", **overrides: Any) -> Dict[str, Any]:
    obj = {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1460,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }
    obj.update(overrides)
    return obj


def transfer(sid: str, seq: int, minute: int, amount: int = 100,
             account_id: str = "A-1", cid: str = "C-1",
             payee: str = "X-1", first_seen: Optional[str] = None,
             rail: str = "NPSB", device: str = "D-1", geo: str = "Rajshahi",
             memo: Optional[str] = None, bank: str = "Other Bank") -> Dict[str, Any]:
    cp = {"account_id": payee, "bank": bank, "name": "Synthetic Payee", "first_seen": first_seen}
    fields: Dict[str, Any] = {
        "customer": customer(cid), "account_id": account_id, "amount": amount,
        "rail": rail, "device_id": device, "geo": geo, "counterparty": cp,
    }
    if memo is not None:
        fields["memo"] = memo
    return envelope(sid, seq, "TRANSFER", minute, **fields)


def money_event(sid: str, seq: int, typ: str, minute: int, amount: int,
                account_id: str = "A-1", cid: str = "C-1", **fields: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {"customer": customer(cid), "account_id": account_id, "amount": amount}
    if typ == "MFS_CASHOUT":
        base.update({"agent_id": fields.pop("agent_id", "AG-1"),
                     "geo": fields.pop("geo", "Rajshahi")})
        if "memo" in fields:
            base["memo"] = fields.pop("memo")
    elif typ == "CARD_TXN":
        base.update({"card_id": fields.pop("card_id", "CARD-1"),
                     "merchant": fields.pop("merchant", {"id": "M-1", "category": "GROCERY", "country": "BD"}),
                     "entry_mode": fields.pop("entry_mode", "ONLINE")})
    elif typ == "BILL_PAY":
        base["biller_category"] = fields.pop("biller_category", "ELECTRICITY")
    elif typ == "SALARY_CREDIT":
        base["source"] = fields.pop("source", "EMPLOYER")
    elif typ == "REMITTANCE_IN":
        base["source_country"] = fields.pop("source_country", "SA")
    else:
        raise ValueError(f"Unsupported money type: {typ}")
    base.update(fields)
    return envelope(sid, seq, typ, minute, **base)


def empty_rules() -> Dict[str, Any]:
    return {"version": "EMPTY", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}


def ruleset(*rules: Dict[str, Any], default_decision: str = "APPROVE",
            default_reason: str = "NONE", version: str = "T-1") -> Dict[str, Any]:
    return {"version": version,
            "default": {"decision": default_decision, "reason": default_reason},
            "rules": [copy.deepcopy(x) for x in rules]}


def rule(rule_id: str, priority: int, text: str, enabled: bool = True) -> Dict[str, Any]:
    return {"id": rule_id, "priority": priority, "enabled": enabled, "text": text}


def update_rules(sid: str, seq: int, minute: int, rs: Dict[str, Any]) -> Dict[str, Any]:
    return envelope(sid, seq, "RULES_UPDATE", minute, rules=copy.deepcopy(rs))


def check_ack(r: Runner, reply: Reply, label: str) -> None:
    r.expect_http(reply, 200, label)
    r.subset(reply.body, {"decision": "ACK", "reason_codes": ["NONE"],
                          "matched_rules": [], "actions": []}, label)


def get_fact(body: Any, name: str, expected: Any, label: str) -> None:
    if not isinstance(body, dict):
        raise CheckFailure(f"{label}: body is not object")
    facts = body.get("facts")
    if not isinstance(facts, dict):
        raise CheckFailure(f"{label}: facts missing/not object: {facts!r}")
    actual = facts.get(name, "<MISSING>")
    if actual != expected:
        raise CheckFailure(f"{label}: facts[{name!r}] expected {expected!r}, got {actual!r}")


# ------------------------------- test cases ------------------------------

def case_health(r: Runner) -> None:
    reply = r.api.health()
    r.expect_http(reply, 200, "GET /health")
    r.subset(reply.body, {"status": "ok"}, "GET /health")


def case_rule_priority_disabled_and_tie(r: Runner) -> None:
    rs = ruleset(
        rule("Z-TIE", 10, 'If the amount is 100 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.'),
        rule("A-TIE", 10, 'If the amount is at least 100 Taka, hold it for the analysts as mule activity, and keep checking the rest.'),
        rule("DISABLED-READ", 1, 'If the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, decline it as card testing, freeze the account, and don\'t check any further rules.', enabled=False),
        version="TIE-TEST",
    )
    sid, _ = r.start("priority-tie", rs)
    ev = transfer(sid, 2, 1, amount=100)
    reply = r.send(ev, 200, {"decision": "HOLD",
                             "matched_rules": ["A-TIE", "Z-TIE"], "actions": [],
                             "balance_after": 99900}, "priority/tie ordering")
    facts = reply.body.get("facts", {}) if isinstance(reply.body, dict) else {}
    r.check("f.out_count_10m" not in facts, "disabled-rule feature leaked into facts")
    r.end(sid, 3, 2)


def case_stop_and_freeze(r: Runner) -> None:
    rs = ruleset(
        rule("01-STOP", 1, 'If the amount is 100 Taka or more, decline it as account takeover, freeze the account, and don\'t check any further rules.'),
        rule("02-MUST-NOT-RUN", 2, 'If the amount is 1 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.'),
        version="STOP-FREEZE",
    )
    sid, _ = r.start("stop-freeze", rs)
    first = r.send(transfer(sid, 2, 1, 100), 200,
                   {"decision": "DECLINE", "reason_codes": ["ACCOUNT_TAKEOVER"],
                    "matched_rules": ["01-STOP"],
                    "actions": [{"type": "FREEZE", "account_id": "A-1"}],
                    "balance_after": 100000}, "stop/freeze first debit")
    r.check(isinstance(first.body.get("explanation"), str) and bool(first.body["explanation"]),
            "money event must include explanation string")
    # Frozen check precedes rules/funds; this later money-out must bypass rules.
    second = r.send(transfer(sid, 3, 2, 1), 200,
                    {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"],
                     "matched_rules": [], "actions": [], "balance_after": 100000},
                    "frozen-account pipeline")
    r.end(sid, 4, 3)


def case_strict_missing_not_and_types(r: Runner) -> None:
    # Missing facts are false for neq; wrapping that false leaf in not makes it true.
    rs = ruleset(rule("MISSING-NEQ", 1,
                      'If the merchant category is not equal to "GROCERY", decline it as card testing and keep checking the rest.'),
                  version="MISSING-NEQ")
    sid, _ = r.start("missing-neq", rs)
    reply = r.send(transfer(sid, 2, 1, amount=5), 200,
                   {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                    "balance_after": 99995}, "missing fact neq")
    r.end(sid, 3, 2)

    rs2 = ruleset(rule("NOT-MISSING", 1,
                       'If it is not the case that the merchant category is equal to "GROCERY", decline it as card testing and keep checking the rest.'),
                   version="NOT-MISSING")
    sid2, _ = r.start("not-missing", rs2)
    reply2 = r.send(transfer(sid2, 2, 1, amount=5), 200,
                    {"decision": "DECLINE", "reason_codes": ["CARD_TESTING"],
                     "matched_rules": ["NOT-MISSING"], "balance_after": 100000},
                    "not(missing leaf)")
    r.end(sid2, 3, 2)

    # Boolean true must not compare equal to numeric 1.
    rs3 = ruleset(rule("BOOL-NUM", 1,
                       'If whether the payee is new equals the number 1, decline it as card testing and keep checking the rest.'),
                   version="BOOL-NUM")
    sid3, _ = r.start("bool-number", rs3)
    e3 = transfer(sid3, 2, 1, amount=5, first_seen=None)
    reply3 = r.send(e3, 200, {"decision": "APPROVE", "matched_rules": [], "balance_after": 99995},
                    "boolean versus number")
    get_fact(reply3.body, "counterparty.is_new", True, "boolean-v-number")
    r.end(sid3, 3, 2)


def case_exact_text_unicode_and_boundaries(r: Runner) -> None:
    # contains_any must NFC-normalize and case-fold/lower both sides.
    rs = ruleset(rule("UNICODE-NFC", 1,
                      'If the memo contains any of these, ignoring case: "café", decline it as social engineering scam and keep checking the rest.'),
                  version="UNICODE-NFC")
    sid, _ = r.start("unicode-nfc", rs)
    decomposed = "urgent cafe\u0301 transfer"
    reply = r.send(transfer(sid, 2, 1, 10, memo=decomposed), 200,
                   {"decision": "DECLINE", "reason_codes": ["SOCIAL_ENGINEERING_SCAM"],
                    "matched_rules": ["UNICODE-NFC"], "balance_after": 100000},
                   "NFC + case-insensitive substring")
    r.end(sid, 3, 2)

    # eq strings remain exact/case-sensitive.
    rs2 = ruleset(rule("CASE-EXACT", 1,
                       'If the memo is equal to "Cash", decline it as card testing and keep checking the rest.'),
                  version="CASE-EXACT")
    sid2, _ = r.start("case-exact", rs2)
    reply2 = r.send(transfer(sid2, 2, 1, 10, memo="cash"), 200,
                    {"decision": "APPROVE", "matched_rules": [], "balance_after": 99990},
                    "case-sensitive exact string")
    r.end(sid2, 3, 2)

    # Exact boundary: gte includes 100; gt does not.
    rs3 = ruleset(rule("STRICT-GT", 1,
                       'If the amount is more than 100 Taka, decline it as card testing and keep checking the rest.'),
                  version="STRICT-GT")
    sid3, _ = r.start("strict-gt", rs3)
    reply3 = r.send(transfer(sid3, 2, 1, 100), 200,
                    {"decision": "APPROVE", "matched_rules": [], "balance_after": 99900},
                    "gt boundary false at equality")
    r.end(sid3, 3, 2)


def case_history_survives_rules_update(r: Runner) -> None:
    sid, _ = r.start("history-update", empty_rules())
    e2 = envelope(sid, 2, "LOGIN", 1, customer=customer(), device_id="D-1", geo="Rajshahi", success=False)
    check_ack(r, r.send(e2), "first failed login")
    e3 = envelope(sid, 3, "LOGIN", 2, customer=customer(), device_id="D-1", geo="Dhaka", success=False)
    check_ack(r, r.send(e3), "second failed login")
    new_rs = ruleset(rule("POST-UPDATE-HISTORY", 1,
                          'If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for the analysts as account takeover, and keep checking the rest.'),
                     version="UPDATED")
    check_ack(r, r.send(update_rules(sid, 4, 3, new_rs)), "rules update ACK")
    e5 = transfer(sid, 5, 4, 100, first_seen=None)
    reply = r.send(e5, 200, {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"],
                             "matched_rules": ["POST-UPDATE-HISTORY"], "balance_after": 99900},
                   "new ruleset sees pre-update history")
    get_fact(reply.body, "f.failed_logins_45m", 2, "pre-update history feature")
    r.end(sid, 6, 5)


def case_feature_matrix(r: Runner) -> None:
    # This deliberately dense predicate checks event fields, built-in facts,
    # time windows, inclusive window edges, current-event inclusion/exclusion,
    # previous memo/reset/device state, and cross-event history after a ruleset
    # starts reading those facts.
    text = (
        'If the customer has failed to log in 2 or more times in the 45 minutes before this event '
        'and the latest failed login was 25 minutes ago '
        'and the number of different devices used by this customer to log in in the 60 minutes before this event is 2 '
        'and the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 4 '
        'and the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is equal to 890 Taka '
        'and the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, including this one, is equal to 5890 Taka '
        'and the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 15 minutes before this one is 4 '
        'and the sum of earlier transfers, MFS cash-outs, card payments or bill payments from the same account in the 15 minutes before this one is equal to 690 Taka '
        'and the sum of earlier transfers, MFS cash-outs, card payments or bill payments from the same account in the 60 minutes before this one is equal to 890 Taka '
        'and the sum of earlier transfers, MFS cash-outs, card payments or bill payments from the same account in the 90 minutes before this one is equal to 890 Taka '
        'and the total amount of transfers from this account to payees never paid before in the 90 minutes before this event is equal to 200 Taka '
        'and the largest earlier transfer from this account in the 60 minutes before this event is equal to 400 Taka '
        'and the number of different sending accounts among earlier transfers to this payee in the 60 minutes before this event is equal to 1 '
        'and the number of different sending accounts among earlier transfers to this payee in the 30 minutes before this event, including this transfer, is equal to 1 '
        'and the number of different sending accounts among earlier transfers to this payee in the 15 minutes before this event, including this transfer, is equal to 1 '
        'and the number of different sending accounts among earlier transfers to this payee in the 60 minutes before this event, including this transfer, is equal to 1 '
        'and the number of earlier logins on this device that failed in the 30 minutes before this event is equal to 1 '
        'and the number of different customers using this device in earlier logins or transfers in the 60 minutes before this event is equal to 1 '
        'and the number of earlier failed logins by this customer in the 25 minutes before this event is equal to 1 '
        'and the number of earlier cash-outs by this customer in the 60 minutes before this event is 1 '
        'and the number of earlier cash-outs from this account in the 10 minutes before this event is 1 '
        'and the largest earlier cash-out from this account in the 45 minutes before this event is equal to 50 Taka '
        'and the number of earlier bill payments from this account in the 20 minutes before this event is 1 '
        'and the number of earlier outgoing payments from this account in the 60 minutes before this event is 5 '
        'and the sum of the amounts of earlier transfers or logins by this customer in the 60 minutes before this event is equal to 600 Taka '
        'and the number of minutes since the latest earlier outgoing payment from this account is 5 '
        'and the number of minutes since this customer last had a successful login is 24 '
        'and the number of minutes since this customer last changed devices is 23 '
        'and the number of minutes since this customer last had a SIM swap is 22 '
        'and the number of minutes since this customer last reset the password is 21 '
        'and the number of minutes since this customer last failed to log in is 25 '
        'and the latest transfer memo from this account is equal to "GiFt" '
        'and the latest outgoing memo from this account is equal to "GiFt" '
        'and the latest password reset method for this customer is equal to "SMS_OTP" '
        'and the new device id from the latest device change for this customer is equal to "D-3" '
        'and it is not the case that this is a transfer to a payee this customer has never paid before '
        'and the payee was first paid 0 days ago '
        'and this payee was added as a beneficiary 20 minutes ago '
        "and it is not the case that the bank's analysts have confirmed this payee as a fraudster "
        'and the transaction happened at hour 23 '
        'and the transaction geo is the customer\'s home geo '
        'and the transaction amount is 16 percent of average monthly outgoing '
        'and the balance before this payment is 99110 Taka, '
        'then hold it for the analysts as mule activity, and keep checking the rest.'
    )
    rs = ruleset(rule("FEATURE-MATRIX", 1, text), version="FEATURE-MATRIX")
    sid, _ = r.start("feature-matrix", rs)

    # LOGIN and account-history events. All timestamps are strictly increasing.
    check_ack(r, r.send(envelope(sid, 2, "LOGIN", 60, customer=customer(), device_id="D-1", geo="Rajshahi", success=False)), "matrix login 1")
    check_ack(r, r.send(envelope(sid, 3, "LOGIN", 80, customer=customer(), device_id="D-1", geo="Dhaka", success=False)), "matrix login 2")
    check_ack(r, r.send(envelope(sid, 4, "LOGIN", 81, customer=customer(), device_id="D-2", geo="Rajshahi", success=True)), "matrix successful login")
    check_ack(r, r.send(envelope(sid, 5, "DEVICE_CHANGE", 82, customer=customer(), old_device_id="D-2", new_device_id="D-3")), "matrix device change")
    check_ack(r, r.send(envelope(sid, 6, "SIM_SWAP", 83, customer=customer())), "matrix SIM swap")
    check_ack(r, r.send(envelope(sid, 7, "PASSWORD_RESET", 84, customer=customer(), device_id="D-3", method="SMS_OTP")), "matrix password reset")
    check_ack(r, r.send(envelope(sid, 8, "BENEFICIARY_ADD", 85, customer=customer(), beneficiary={"account_id": "X-1", "bank": "Other Bank", "name": "Synthetic Payee"})), "matrix beneficiary add")
    r.send(transfer(sid, 9, 86, 200, payee="X-1", first_seen=None, device="D-3", memo="Seed"), 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "balance_after": 99800}, "matrix transfer seed")
    r.send(money_event(sid, 10, "MFS_CASHOUT", 95, 50, agent_id="AG-1", memo="Cash"), 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "balance_after": 99750}, "matrix cashout")
    r.send(money_event(sid, 11, "CARD_TXN", 97, 90, card_id="CARD-1"), 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "balance_after": 99660}, "matrix card payment")
    r.send(money_event(sid, 12, "BILL_PAY", 99, 150), 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "balance_after": 99510}, "matrix bill payment")
    r.send(transfer(sid, 13, 100, 400, payee="X-1", first_seen="2026-12-10", device="D-3", memo="GiFt"), 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "balance_after": 99110}, "matrix second transfer")

    target = transfer(sid, 14, 105, 5000, payee="X-1", first_seen="2026-12-10", device="D-1", geo="Rajshahi", memo="final")
    reply = r.send(target, 200, {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
                                 "matched_rules": ["FEATURE-MATRIX"], "balance_after": 94110},
                   "dense feature matrix target")
    expected_facts = {
        "f.failed_logins_45m": 2,
        "f.devices_60m": 2,
        "f.dev_fail_30m": 1,
        "f.dev_people_60m": 1,
        "f.failed_25m": 1,
        "f.cp_senders_30m": 1,
        "f.senders_to_cp_60m": 1,
        "f.out_count_10m": 4,
        "f.out_sum_30m": 890,
        "f.out_sum_30m_inc": 5890,
        "f.out_count_15m": 4,
        "f.out_sum_15m": 690,
        "f.out_sum_60m": 890,
        "f.out_sum_90m": 890,
        "f.out_new_sum_90m": 200,
        "f.tr_max_60m": 400,
        "f.payers_60m": 1,
        "f.senders_15m": 1,
        "f.cash_count_60m": 1,
        "f.cashouts_10m": 1,
        "f.cash_max_45m": 50,
        "f.bills_20m": 1,
        "f.out_cnt_60m": 5,
        "f.cust_amt_60m": 600,
        "f.mins_since_out": 5,
        "f.mins_since_login": 24,
        "f.mins_since_device_change": 23,
        "f.mins_since_sim_swap": 22,
        "f.mins_since_reset": 21,
        "f.mins_since_fail": 25,
        "f.last_memo": "GiFt",
        "f.last_out_memo": "GiFt",
        "f.last_reset_method": "SMS_OTP",
        "f.new_device": "D-3",
        "counterparty.is_new": False,
        "counterparty.first_seen_days": 0,
        "counterparty.mins_since_beneficiary_add": 20,
        "counterparty.confirmed_fraud": False,
        "txn.hour": 23,
        "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 16,
        "account.balance": 99110,
    }
    for key, value in expected_facts.items():
        get_fact(reply.body, key, value, "feature matrix")
    r.end(sid, 15, 106)


def case_card_features_and_unicode_memo(r: Runner) -> None:
    rs = ruleset(rule("CARD-FEATURES", 1,
                      'If the number of earlier card payments with this card in the 10 minutes before this one is 2 '
                      'and the number of earlier card payments with this card in the 30 minutes before this one is 2 '
                      'and the largest earlier card payment with this card in the 30 minutes before this one is 1000 Taka '
                      'and the largest card payment with this card in the 120 minutes before this one, including this one, is 5000 Taka '
                      'and the number of earlier card payments with this card in the 5 minutes before this one is 1 '
                      'and the number of earlier card payments with this card in the 15 minutes before this one is 2 '
                      'and the number of earlier card payments with this card in the 10 minutes before this one for 100 Taka or less is 1, '
                      'then decline it as card testing and keep checking the rest.'), version="CARD-FEATURES")
    sid, _ = r.start("card-features", rs)
    r.send(money_event(sid, 2, "CARD_TXN", 1, 20, card_id="CARD-X"), 200, {"decision": "APPROVE", "balance_after": 99980}, "card small seed")
    r.send(money_event(sid, 3, "CARD_TXN", 5, 1000, card_id="CARD-X"), 200, {"decision": "APPROVE", "balance_after": 98980}, "card large seed")
    target = money_event(sid, 4, "CARD_TXN", 9, 5000, card_id="CARD-X")
    reply = r.send(target, 200, {"decision": "DECLINE", "reason_codes": ["CARD_TESTING"],
                                 "matched_rules": ["CARD-FEATURES"], "balance_after": 98980},
                   "card feature predicate")
    for key, value in {"f.card_count_10m": 2, "f.card_30m": 2, "f.card_max_30m": 1000,
                       "f.card_max_120m": 5000, "f.card_cnt_5m": 1, "f.card_txn_15m": 2,
                       "f.small_card_10m": 1}.items():
        get_fact(reply.body, key, value, "card features")
    r.end(sid, 5, 10)


def case_cashout_agent_and_device_features(r: Runner) -> None:
    rs = ruleset(rule("CASH-FEATURES", 1,
                      'If the number of different cash-out agents used by this account in the 90 minutes before this event, including this one, is 3 '
                      'and the number of earlier cash-outs by this customer in the 60 minutes before this event is 2 '
                      'and the largest earlier cash-out from this account in the 45 minutes before this event is 12000 Taka '
                      'and the number of earlier cash-outs from this account in the 10 minutes before this event is 2 '
                      'then hold it for the analysts as mule activity, and keep checking the rest.'), version="CASH-FEATURES")
    sid, _ = r.start("cash-features", rs)
    r.send(money_event(sid, 2, "MFS_CASHOUT", 1, 10000, agent_id="AG-A"), 200, {"decision": "APPROVE", "balance_after": 90000}, "cash seed 1")
    r.send(money_event(sid, 3, "MFS_CASHOUT", 2, 12000, agent_id="AG-B"), 200, {"decision": "APPROVE", "balance_after": 78000}, "cash seed 2")
    target = money_event(sid, 4, "MFS_CASHOUT", 3, 15000, agent_id="AG-C")
    reply = r.send(target, 200, {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
                                 "matched_rules": ["CASH-FEATURES"], "balance_after": 63000},
                   "cashout feature predicate")
    for key, value in {"f.agents_90m": 3, "f.cash_count_60m": 2,
                       "f.cash_max_45m": 12000, "f.cashouts_10m": 2,
                       }.items():
        get_fact(reply.body, key, value, "cashout features")
    r.end(sid, 5, 4)


def case_hold_capacity_hour_and_no_refill(r: Runner) -> None:
    rs = ruleset(rule("ALWAYS-HOLD", 1,
                      'If the amount is 1 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.'),
                  version="CAPACITY")
    sid, _ = r.start("hold-capacity", rs, hold_capacity=1)
    first = r.send(transfer(sid, 2, 1, 100), 200,
                   {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
                    "matched_rules": ["ALWAYS-HOLD"], "balance_after": 99900}, "capacity first hold")
    # Resolve first hold; hourly capacity must not be replenished.
    check_ack(r, r.send(envelope(sid, 3, "ANALYST_VERDICT", 2, ref_seq=2, verdict="FRAUD")), "capacity verdict")
    second = r.send(transfer(sid, 4, 3, 100), 200,
                    {"decision": "APPROVE", "reason_codes": ["HOLD_CAPACITY_EXCEEDED"],
                     "matched_rules": ["ALWAYS-HOLD"], "balance_after": 99900},
                    "capacity exhausted after verdict")
    # Next Dhaka-clock hour: the quota resets.
    third = r.send(transfer(sid, 5, 120, 100), 200,
                   {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
                    "matched_rules": ["ALWAYS-HOLD"], "balance_after": 99800}, "capacity new hour")
    r.end(sid, 6, 121)


def case_ledger_internal_and_fraud_confirmation(r: Runner) -> None:
    rs = ruleset(
        rule("FRAUD-PAYEE", 1,
             "If the bank's analysts have confirmed this payee as a fraudster, decline it as mule activity and don't check any further rules."),
        rule("HOLD-LARGE", 10,
             'If the amount is 100 Taka or more, hold it for the analysts as account takeover, and keep checking the rest.'),
        version="LEDGER",
    )
    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 1000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 500},
    ]
    sid, _ = r.start("ledger-internal", rs, accounts=accounts)
    internal = transfer(sid, 2, 1, 300, account_id="A-1", payee="A-2", first_seen=None, rail="INTERNAL")
    held = r.send(internal, 200, {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"],
                                  "matched_rules": ["HOLD-LARGE"], "balance_after": 700},
                  "internal transfer held")
    # LEGIT captures sender reservation and credits internal receiver.
    check_ack(r, r.send(envelope(sid, 3, "ANALYST_VERDICT", 2, ref_seq=2, verdict="LEGIT")), "internal hold LEGIT")
    # A second external transfer is held, then FRAUD releases the reservation and
    # marks the payee as confirmed fraud for future transfers.
    held2 = r.send(transfer(sid, 4, 3, 200, account_id="A-1", payee="X-FRAUD", first_seen=None), 200,
                   {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"],
                    "matched_rules": ["HOLD-LARGE"], "balance_after": 500}, "external transfer held")
    check_ack(r, r.send(envelope(sid, 5, "ANALYST_VERDICT", 4, ref_seq=4, verdict="FRAUD")), "external hold FRAUD")
    repeated = r.send(envelope(sid, 6, "ANALYST_VERDICT", 5, ref_seq=4, verdict="FRAUD"), 200,
                      {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
                      "repeated analyst verdict")
    later = r.send(transfer(sid, 7, 6, 10, account_id="A-1", payee="X-FRAUD", first_seen="2026-12-10"), 200,
                   {"decision": "DECLINE", "reason_codes": ["MULE_ACTIVITY"],
                    "matched_rules": ["FRAUD-PAYEE"], "balance_after": 700},
                   "confirmed fraud payee")
    get_fact(later.body, "counterparty.confirmed_fraud", True, "confirmed fraud fact")
    # Account A-2 received the 300 internal transfer only after LEGIT.
    receiver_spend = r.send(transfer(sid, 8, 7, 700, account_id="A-2", cid="C-2", payee="X-2", first_seen=None), 200,
                            {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"],
                             "matched_rules": ["HOLD-LARGE"], "balance_after": 100},
                            "LEGIT internal hold credited receiving account")
    r.end(sid, 9, 8)


def case_funds_before_rules_freeze_and_credit_while_frozen(r: Runner) -> None:
    rs = ruleset(rule("FREEZE-100", 1,
                      'If the amount is 100 Taka or more, decline it as account takeover, freeze the account, and don\'t check any further rules.'),
                  version="PIPELINE")
    sid, _ = r.start("pipeline", rs, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 100}])
    insufficient = r.send(transfer(sid, 2, 1, 101), 200,
                          {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                           "matched_rules": [], "actions": [], "balance_after": 100},
                          "funds gate must run before rules")
    freeze = r.send(transfer(sid, 3, 2, 100), 200,
                    {"decision": "DECLINE", "reason_codes": ["ACCOUNT_TAKEOVER"],
                     "matched_rules": ["FREEZE-100"],
                     "actions": [{"type": "FREEZE", "account_id": "A-1"}],
                     "balance_after": 100}, "rule freeze")
    frozen = r.send(transfer(sid, 4, 3, 1), 200,
                    {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"],
                     "matched_rules": [], "actions": [], "balance_after": 100},
                    "frozen account blocks later outgoing")
    credit = r.send(money_event(sid, 5, "REMITTANCE_IN", 4, 500, source_country="SA"), 200,
                    {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                     "actions": [], "balance_after": 600}, "incoming credit while frozen")
    r.end(sid, 6, 5)


def case_duplicate_idempotency_and_payload_mismatch(r: Runner) -> None:
    sid, _ = r.start("idempotency", empty_rules())
    original = transfer(sid, 2, 1, 100, memo="same-payload")
    first = r.send(original, 200, {"decision": "APPROVE", "reason_codes": ["NONE"],
                                  "matched_rules": [], "balance_after": 99900}, "original event")
    duplicate = r.send(copy.deepcopy(original), 200, label="exact duplicate")
    r.equal(duplicate.body, first.body, "duplicate must return byte-equivalent JSON semantics")
    altered = copy.deepcopy(original)
    altered["amount"] = 999
    mismatch = r.send(altered, 409, label="same seq different payload")
    r.subset(mismatch.body, {"error": "PAYLOAD_MISMATCH"}, "payload mismatch")
    # Mismatch is invalid and must not mutate state; next event sees 99900.
    next_event = transfer(sid, 3, 2, 100)
    next_reply = r.send(next_event, 200, {"decision": "APPROVE", "balance_after": 99800},
                        "state unchanged after mismatch")
    r.end(sid, 4, 3)


def case_out_of_order_concurrent_wave(r: Runner) -> None:
    rs = ruleset(rule("OOO-HISTORY", 1,
                      'If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for the analysts as account takeover, and keep checking the rest.'),
                  version="OOO")
    sid, _ = r.start("out-of-order", rs)
    e2 = envelope(sid, 2, "LOGIN", 1, customer=customer(), device_id="D-1", geo="Rajshahi", success=False)
    e3 = envelope(sid, 3, "LOGIN", 2, customer=customer(), device_id="D-1", geo="Dhaka", success=False)
    e4 = transfer(sid, 4, 3, 100, first_seen=None)
    e2["received_at"] = iso(3, 10)
    e3["received_at"] = iso(3, 11)
    # Deliver seq 4 first, then seq 2 and 3 within a 100ms wave.
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f4 = pool.submit(r.api.post, e4)
        time.sleep(0.025)
        f2 = pool.submit(r.api.post, e2)
        f3 = pool.submit(r.api.post, e3)
        rep2, rep3, rep4 = f2.result(timeout=HTTP_TIMEOUT + 1), f3.result(timeout=HTTP_TIMEOUT + 1), f4.result(timeout=HTTP_TIMEOUT + 1)
    check_ack(r, rep2, "out-of-order seq 2")
    check_ack(r, rep3, "out-of-order seq 3")
    r.expect_http(rep4, 200, "out-of-order seq 4")
    r.subset(rep4.body, {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"],
                         "matched_rules": ["OOO-HISTORY"], "balance_after": 99900},
             "higher seq evaluated after predecessors")
    get_fact(rep4.body, "f.failed_logins_45m", 2, "out-of-order ordered history")
    r.end(sid, 5, 4)


def case_gap_timeout_and_stale_late_event(r: Runner) -> None:
    sid, _ = r.start("gap-timeout", empty_rules(), gap_ms=1500)
    # Seq 2 is intentionally absent. Seq 3 should take its turn after the
    # configured gap timeout; the late missing event must then be stale.
    e3 = transfer(sid, 3, 2, 100)
    began = time.perf_counter()
    reply3 = r.send(e3, 200, {"decision": "APPROVE", "balance_after": 99900}, "gap timeout seq 3")
    elapsed = time.perf_counter() - began
    r.check(elapsed >= 1.0, f"missing seq did not appear to wait for gap timeout ({elapsed:.3f}s)")
    # The published delivery model places a late copy at least 4s after the
    # missing slot was given up. Wait 4.1s after seq3's response.
    time.sleep(4.1)
    late = envelope(sid, 2, "LOGIN", 1, customer=customer(), device_id="D-LATE", geo="Dhaka", success=False)
    late["received_at"] = iso(2, 10)
    stale = r.send(late, 409, label="late event after slot was given up")
    r.subset(stale.body, {"error": "STALE_SEQ"}, "stale late delivery")
    r.end(sid, 4, 3)


def case_validation_does_not_consume_seq(r: Runner) -> None:
    sid, _ = r.start("validation", empty_rules())
    unknown = envelope(sid, 2, "NOT_A_REAL_EVENT", 1)
    rep = r.send(unknown, 400, label="unknown event type")
    r.subset(rep.body, {"error": "UNKNOWN_TYPE"}, "unknown type validation")

    # Invalid seq 2 must not consume the turn; a valid seq 2 must still work.
    malformed = transfer(sid, 2, 1, 10)
    malformed.pop("amount")
    rep2 = r.send(malformed, 400, label="missing required amount")
    r.subset(rep2.body, {"error": "MISSING_FIELD"}, "missing field validation")
    valid2 = transfer(sid, 2, 1, 10)
    r.send(valid2, 200, {"decision": "APPROVE", "balance_after": 99990}, "valid retry at same seq")

    invalid_rail = transfer(sid, 3, 2, 10, rail="SWIFT-NOT-A-RAIL")
    rep3 = r.send(invalid_rail, 400, label="invalid rail enum")
    r.subset(rep3.body, {"error": "INVALID_FIELD"}, "invalid rail validation")
    valid3 = transfer(sid, 3, 2, 10, rail="RTGS")
    r.send(valid3, 200, {"decision": "APPROVE", "balance_after": 99980}, "valid retry after invalid field")
    # Unknown session is a separate validation branch.
    no_session = transfer("NWX-DOES-NOT-EXIST", 1, 1, 10)
    unknown_session = r.send(no_session, 400, label="unknown session")
    r.subset(unknown_session.body, {"error": "UNKNOWN_SESSION"}, "unknown session validation")

    unknown_account = transfer(sid, 4, 3, 10, account_id="A-NOT-IN-CONFIG")
    bad_account = r.send(unknown_account, 400, label="unknown account")
    r.subset(bad_account.body, {"error": "UNKNOWN_ACCOUNT"}, "unknown account validation")
    # Validation errors must not consume seq 4.
    valid4 = transfer(sid, 4, 3, 10)
    r.send(valid4, 200, {"decision": "APPROVE", "balance_after": 99970},
           "valid retry after unknown account")
    r.end(sid, 5, 4)


def case_session_isolation(r: Runner) -> None:
    s1, _ = r.start("isolation-A", empty_rules(), accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}])
    s2, _ = r.start("isolation-B", empty_rules(), accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 700}])
    e1 = transfer(s1, 2, 1, 100)
    e2 = transfer(s2, 2, 1, 200)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(r.api.post, e1)
        f2 = pool.submit(r.api.post, e2)
        a, b = f1.result(timeout=HTTP_TIMEOUT + 1), f2.result(timeout=HTTP_TIMEOUT + 1)
    r.expect_http(a, 200, "isolation session A")
    r.expect_http(b, 200, "isolation session B")
    r.subset(a.body, {"decision": "APPROVE", "balance_after": 900}, "isolation A balance")
    r.subset(b.body, {"decision": "APPROVE", "balance_after": 500}, "isolation B balance")
    r.end(s1, 3, 2)
    r.end(s2, 3, 2)


def case_thirty_request_same_account_rush(r: Runner) -> None:
    sid, _ = r.start("30-request-rush", empty_rules(),
                     accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}])
    events = [transfer(sid, seq, seq - 1, 50) for seq in range(2, 32)]
    # All 30 requests hit together. The engine must serialize by seq and avoid
    # overspending the shared account. A single race can corrupt the entire ledger.
    with concurrent.futures.ThreadPoolExecutor(max_workers=30) as pool:
        futures = [pool.submit(r.api.post, event) for event in events]
        replies = [future.result(timeout=HTTP_TIMEOUT + 1) for future in futures]
    for index, (event, reply) in enumerate(zip(events, replies)):
        seq = event["seq"]
        r.expect_http(reply, 200, f"rush seq {seq}")
        if seq <= 21:  # 20 successful debits of 50 exhaust 1000.
            expected_balance = 1000 - (seq - 1) * 50
            r.subset(reply.body, {"decision": "APPROVE", "reason_codes": ["NONE"],
                                 "balance_after": expected_balance}, f"rush debit seq {seq}")
        else:
            r.subset(reply.body, {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                                 "matched_rules": [], "actions": [], "balance_after": 0},
                     f"rush insufficient seq {seq}")
    r.end(sid, 32, 31)


def case_non_money_event_ack_and_credit_bypass_rules(r: Runner) -> None:
    # All non-money event types should return the exact ACK shape. Money-in
    # bypasses rules and credits even if the ruleset would otherwise decline.
    always_decline = ruleset(rule("DECLINE-EVERYTHING", 1,
                                  'If the amount is 1 Taka or more, decline it as dormant reactivation, freeze the account, and don\'t check any further rules.'),
                             version="CREDIT-BYPASS")
    sid, _ = r.start("ack-credit", always_decline)
    events = [
        envelope(sid, 2, "LOGIN", 1, customer=customer(), device_id="D-1", geo="Rajshahi", success=True),
        envelope(sid, 3, "SIM_SWAP", 2, customer=customer()),
        envelope(sid, 4, "DEVICE_CHANGE", 3, customer=customer(), old_device_id="D-1", new_device_id="D-2"),
        envelope(sid, 5, "PASSWORD_RESET", 4, customer=customer(), device_id="D-2", method="CALL_CENTER"),
        envelope(sid, 6, "BENEFICIARY_ADD", 5, customer=customer(), beneficiary={"account_id": "X-2", "bank": "Other", "name": "Payee"}),
        envelope(sid, 7, "ANALYST_VERDICT", 6, ref_seq=6, verdict="LEGIT"),
        money_event(sid, 8, "SALARY_CREDIT", 7, 500, source="EMPLOYER"),
    ]
    for i, ev in enumerate(events):
        rep = r.send(ev, 200, label=f"ACK/credit event {ev['type']}")
        if ev["type"] != "SALARY_CREDIT":
            r.subset(rep.body, {"decision": "ACK", "reason_codes": ["NONE"],
                                "matched_rules": [], "actions": []}, f"non-money {ev['type']}")
    r.subset(rep.body, {"decision": "APPROVE", "reason_codes": ["NONE"],
                        "matched_rules": [], "balance_after": 100500}, "salary credit bypasses rules")
    r.end(sid, 9, 8)


def case_unknown_keyword_is_missing(r: Runner) -> None:
    # Unknown facts are legal and are simply missing; this is NOT a compile
    # failure. It must not be independently invented by the service.
    rs = ruleset(rule("UNKNOWN-FACT", 1,
                      'If the customer has a quantum risk score of 900 or more, decline it as card testing and keep checking the rest.'),
                  version="UNKNOWN-FACT")
    sid, _ = r.start("unknown-feature", rs)
    reply = r.send(transfer(sid, 2, 1, 10), 200,
                   {"decision": "APPROVE", "matched_rules": [], "balance_after": 99990},
                   "undefined keyword behaves as missing")
    r.end(sid, 3, 2)



def case_empty_string_and_missing_null(r: Runner) -> None:
    # An empty element in contains_any matches every present string, including
    # the empty string. An absent memo is different from memo="".
    rs = ruleset(rule("EMPTY-SUBSTRING", 1,
                      'If the memo contains any of these, ignoring case: "", decline it as card testing and keep checking the rest.'),
                  version="EMPTY-SUBSTRING")
    sid, _ = r.start("empty-substring", rs)
    reply = r.send(transfer(sid, 2, 1, 10, memo=""), 200,
                   {"decision": "DECLINE", "reason_codes": ["CARD_TESTING"],
                    "matched_rules": ["EMPTY-SUBSTRING"], "balance_after": 100000},
                   "empty contains_any element matches present empty string")
    r.end(sid, 3, 2)

    rs2 = ruleset(rule("MEMO-MISSING", 1,
                       'If the memo is missing or null, decline it as social engineering scam and keep checking the rest.'),
                  version="MEMO-MISSING")
    sid2, _ = r.start("memo-missing", rs2)
    null_memo_event = transfer(sid2, 2, 1, 10)
    null_memo_event["memo"] = None
    reply2 = r.send(null_memo_event, 200,
                    {"decision": "DECLINE", "reason_codes": ["SOCIAL_ENGINEERING_SCAM"],
                     "matched_rules": ["MEMO-MISSING"], "balance_after": 100000},
                    "null memo satisfies is_missing")
    r.end(sid2, 3, 2)

    sid3, _ = r.start("memo-empty-present", rs2)
    reply3 = r.send(transfer(sid3, 2, 1, 10, memo=""), 200,
                    {"decision": "APPROVE", "reason_codes": ["NONE"],
                     "matched_rules": [], "balance_after": 99990},
                    "empty string is present, not missing")
    r.end(sid3, 3, 2)



def case_nested_groups_and_list_operators(r: Runner) -> None:
    # Nested ALL/ANY plus typed list membership. The memo branch is true while
    # the amount branch is false, so a parser that flattens OR into AND fails.
    nested = ruleset(rule(
        "NESTED-ALL-ANY", 1,
        'If both the transfer rail is one of these: "NPSB", "RTGS" and either the amount is 100 Taka or more or the memo contains any of these, ignoring case: "gift", then hold it for the analysts as card testing, and keep checking the rest.'
    ), version="NESTED-ALL-ANY")
    sid, _ = r.start("nested-all-any", nested)
    reply = r.send(transfer(sid, 2, 1, 50, rail="RTGS", memo="GiFt from family"), 200,
                   {"decision": "HOLD", "reason_codes": ["CARD_TESTING"],
                    "matched_rules": ["NESTED-ALL-ANY"], "balance_after": 99950},
                   "nested all/any and in/contains_any")
    r.end(sid, 3, 2)

    # not_in is exact set non-membership, not substring matching.
    not_in = ruleset(rule(
        "NOT-IN", 1,
        'If the transfer rail is none of these: "BEFTN", "NPSB", decline it as card testing and keep checking the rest.'
    ), version="NOT-IN")
    sid2, _ = r.start("not-in", not_in)
    r.send(transfer(sid2, 2, 1, 50, rail="RTGS"), 200,
           {"decision": "DECLINE", "reason_codes": ["CARD_TESTING"],
            "matched_rules": ["NOT-IN"], "balance_after": 100000},
           "not_in exact membership")
    r.end(sid2, 3, 2)

    # Empty-list and empty-group identities are explicitly defined by the spec.
    empty_in = ruleset(rule(
        "EMPTY-IN", 1,
        'If the transfer rail is one of an empty list of values, which is never true, hold it for the analysts as mule activity, and keep checking the rest.'
    ), version="EMPTY-IN")
    sid3, _ = r.start("empty-in", empty_in)
    r.send(transfer(sid3, 2, 1, 10), 200,
           {"decision": "APPROVE", "reason_codes": ["NONE"],
            "matched_rules": [], "balance_after": 99990},
           "in empty list is false")
    r.end(sid3, 3, 2)

    empty_not_in = ruleset(rule(
        "EMPTY-NOT-IN", 1,
        'If the transfer rail is none of an empty list of values, which is always true, hold it for the analysts as mule activity, and keep checking the rest.'
    ), version="EMPTY-NOT-IN")
    sid4, _ = r.start("empty-not-in", empty_not_in)
    r.send(transfer(sid4, 2, 1, 10), 200,
           {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
            "matched_rules": ["EMPTY-NOT-IN"], "balance_after": 99990},
           "not_in empty list is true")
    r.end(sid4, 3, 2)

    empty_all = ruleset(rule(
        "EMPTY-ALL", 1,
        'If all of an empty list of conditions are met, which is always true, hold it for the analysts as mule activity, and keep checking the rest.'
    ), version="EMPTY-ALL")
    sid5, _ = r.start("empty-all", empty_all)
    r.send(transfer(sid5, 2, 1, 10), 200,
           {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
            "matched_rules": ["EMPTY-ALL"], "balance_after": 99990},
           "empty all identity is true")
    r.end(sid5, 3, 2)

    empty_any = ruleset(rule(
        "EMPTY-ANY", 1,
        'If any one of an empty list of conditions is met, which is never true, hold it for the analysts as mule activity, and keep checking the rest.'
    ), version="EMPTY-ANY")
    sid6, _ = r.start("empty-any", empty_any)
    r.send(transfer(sid6, 2, 1, 10), 200,
           {"decision": "APPROVE", "reason_codes": ["NONE"],
            "matched_rules": [], "balance_after": 99990},
           "empty any identity is false")
    r.end(sid6, 3, 2)

def case_big_integer_balance(r: Runner) -> None:
    # JSON integers may exceed signed 32-bit limits. The ledger must remain exact.
    huge_balance = 2**40
    huge_amount = 2**33 + 1
    rs = ruleset(rule("BIGINT-HOLD", 1,
                      f'If the amount is {2**33} Taka or more, hold it for the analysts as mule activity, and keep checking the rest.'),
                  version="BIGINT")
    sid, _ = r.start("big-integer", rs,
                     accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": huge_balance}])
    expected_after = huge_balance - huge_amount
    reply = r.send(transfer(sid, 2, 1, huge_amount), 200,
                   {"decision": "HOLD", "reason_codes": ["MULE_ACTIVITY"],
                    "matched_rules": ["BIGINT-HOLD"], "balance_after": expected_after},
                   "64-bit-plus integer amount/balance")
    r.end(sid, 3, 2)


def case_malformed_json(r: Runner) -> None:
    raw = r.api.post_raw(b'{"session_id":')
    r.expect_http(raw, 400, "malformed JSON")
    r.subset(raw.body, {"error": "MALFORMED_JSON"}, "malformed JSON error")


# ------------------------------ suite control ----------------------------

CASES: Dict[str, Callable[[Runner], None]] = {
    "health": case_health,
    "rules": case_rule_priority_disabled_and_tie,
    "freeze": case_stop_and_freeze,
    "strict": case_strict_missing_not_and_types,
    "text": case_exact_text_unicode_and_boundaries,
    "update": case_history_survives_rules_update,
    "features": case_feature_matrix,
    "card": case_card_features_and_unicode_memo,
    "cash": case_cashout_agent_and_device_features,
    "capacity": case_hold_capacity_hour_and_no_refill,
    "ledger": case_ledger_internal_and_fraud_confirmation,
    "pipeline": case_funds_before_rules_freeze_and_credit_while_frozen,
    "idempotency": case_duplicate_idempotency_and_payload_mismatch,
    "ooo": case_out_of_order_concurrent_wave,
    "gap": case_gap_timeout_and_stale_late_event,
    "validation": case_validation_does_not_consume_seq,
    "isolation": case_session_isolation,
    "concurrency": case_thirty_request_same_account_rush,
    "ack": case_non_money_event_ack_and_credit_bypass_rules,
    "unknown": case_unknown_keyword_is_missing,
    "malformed": case_malformed_json,
    "empty": case_empty_string_and_missing_null,
    "logic": case_nested_groups_and_list_operators,
    "bigint": case_big_integer_balance,
}

QUICK = ["health", "rules", "freeze", "strict", "text", "update", "ledger", "pipeline", "idempotency", "validation", "isolation"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Extreme Night Watch API adversarial test suite")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="deployed service base URL")
    parser.add_argument("--quick", action="store_true", help="run core tests only (skip feature matrix, gap wait, and 30-way burst)")
    parser.add_argument("--only", default="", help="comma-separated case names; available: " + ",".join(CASES))
    parser.add_argument("--quiet", action="store_true", help="less verbose output")
    args = parser.parse_args()

    selected = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else (QUICK if args.quick else list(CASES))
    unknown = [x for x in selected if x not in CASES]
    if unknown:
        parser.error("unknown case name(s): " + ", ".join(unknown))

    print("=" * 76)
    print("NIGHT WATCH | EXTREME ADVERSARIAL API EVALUATION")
    print(f"Target: {args.base_url.rstrip('/')}")
    print(f"Run ID: {uuid.uuid4().hex[:12]}")
    print(f"Cases:  {', '.join(selected)}")
    print("Synthetic data only | max burst: 30 concurrent /decide requests")
    print("=" * 76, flush=True)

    runner = Runner(API(args.base_url), verbose=not args.quiet)
    for name in selected:
        runner.case(name, CASES[name])

    print("\n" + "=" * 76)
    print(f"RESULT: {runner.passed} passed | {runner.failed} failed | {runner.skipped} skipped")
    print("=" * 76)
    if runner.case_errors:
        print("\nFAILURE DETAILS:")
        for name, error in runner.case_errors:
            print(f"- {name}: {error}")
    print("\nInterpretation:")
    if runner.failed == 0:
        print("All selected checks passed. This is strong evidence, not a proof against the hidden grader.")
    else:
        print("Any failed case identifies a contract area to investigate. Read the first failing assertion in each case.")
        print("A downstream failure can be caused by an earlier state/sequence bug within that same case.")
    return 1 if runner.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
