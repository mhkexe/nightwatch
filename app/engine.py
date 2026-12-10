from typing import Any

from .compiler import compile_ruleset_with_fallback, referenced_facts
from .features import compute_facts
from .models import MONEY_IN, MONEY_OUT, parse_timestamp


def _strict_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def evaluate_condition(condition: dict, facts: dict[str, Any]) -> bool:
    if "all" in condition:
        return all(evaluate_condition(child, facts) for child in condition["all"])
    if "any" in condition:
        return any(evaluate_condition(child, facts) for child in condition["any"])
    if "not" in condition:
        return not evaluate_condition(condition["not"], facts)
    name, op, expected = condition["fact"], condition["op"], condition.get("value")
    actual = facts.get(name)
    if op == "is_missing":
        return actual is None
    if actual is None:
        return False
    if op in {"eq", "neq"}:
        if type(actual) is not type(expected):
            return False
        return actual == expected if op == "eq" else actual != expected
    if op in {"gt", "gte", "lt", "lte"}:
        if type(actual) is not int or type(expected) is not int:
            return False
        return {
            "gt": actual > expected,
            "gte": actual >= expected,
            "lt": actual < expected,
            "lte": actual <= expected,
        }[op]
    if op in {"in", "not_in"}:
        if not isinstance(expected, list):
            return False
        found = any(_strict_equal(actual, item) for item in expected)
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(actual, str) or not isinstance(expected, list) or not all(
            isinstance(item, str) for item in expected
        ):
            return False
        import unicodedata
        haystack = unicodedata.normalize("NFC", actual).lower()
        needles = [unicodedata.normalize("NFC", item).lower() for item in expected]
        return any(needle in haystack for needle in needles)
    return False


def run_rules(ruleset: dict, facts: dict[str, Any]) -> tuple[str, list[str], list[str], bool]:
    default = ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
    decision = "APPROVE"
    reasons: list[str] = []
    severity = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
    matched: list[str] = []
    freeze = False
    rules = sorted(
        (rule for rule in ruleset.get("rules", []) if rule.get("enabled")),
        key=lambda rule: (rule["priority"], rule["id"]),
    )
    for rule in rules:
        if evaluate_condition(rule["when"], facts):
            matched.append(rule["id"])
            rule_decision = rule["then"]["decision"]
            reason = rule["then"]["reason"]
            if severity[rule_decision] > severity[decision]:
                decision = rule_decision
            if reason != "NONE" and reason not in reasons:
                reasons.append(reason)
            if rule_decision == "DECLINE" and rule["then"].get("freeze", False):
                freeze = True
            if rule.get("stop", False):
                break
    if not matched:
        return default["decision"], [default["reason"]], matched, False
    reason_codes = reasons or ["NONE"]
    return decision, reason_codes, matched, freeze


async def process_event(session: Any, event: dict, gemini_compiler: Any) -> tuple[int, dict]:
    kind = event["type"]
    if kind == "SESSION_START":
        ruleset = event["config"]["rules"]
        try:
            session.ruleset = await compile_ruleset_with_fallback(ruleset, gemini_compiler)
            session.history.append(event)
            return 200, _ack()
        except ValueError:
            default = ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
            session.ruleset = {"default": default, "rules": []}
            return 422, {"error": "COMPILATION_FAILED"}

    if kind == "RULES_UPDATE":
        try:
            new_ruleset = await compile_ruleset_with_fallback(
                event["rules"], gemini_compiler,
            )
            session.ruleset = new_ruleset
            session.history.append(event)
            return 200, _ack()
        except ValueError:
            return 422, {"error": "COMPILATION_FAILED"}

    if kind == "SESSION_END":
        session.history.append(event)
        return 200, _ack()

    if kind == "ANALYST_VERDICT":
        _apply_verdict(session, event)
        session.history.append(event)
        return 200, _ack()

    if kind not in MONEY_IN | MONEY_OUT:
        session.history.append(event)
        return 200, _ack()

    account_id = event["account_id"]
    if kind in MONEY_IN:
        session.balances[account_id] += event["amount"]
        response = _money_response(
            "APPROVE", ["NONE"], [], [], session.balances[account_id],
            "Money credited to the account.",
        )
        session.history.append(event)
        return 200, response

    available = session.balances[account_id]
    if account_id in session.frozen:
        decision, reason_codes, matched, actions = "DECLINE", ["ACCOUNT_FROZEN"], [], []
        facts: dict[str, Any] | None = None
    elif available < event["amount"]:
        decision, reason_codes, matched, actions = "DECLINE", ["INSUFFICIENT_FUNDS"], [], []
        facts = None
    else:
        references = referenced_facts(session.ruleset)
        computed = compute_facts(
            references, event, session.history, available,
            session.confirmed_fraud, session.history,
        )
        decision, reason_codes, matched, freeze = run_rules(session.ruleset, computed)
        facts = {name: value for name, value in computed.items() if not name.startswith("event.")}
        timestamp = parse_timestamp(event["ts"])
        hour = timestamp.strftime("%Y-%m-%dT%H")
        if decision == "HOLD":
            used = session.hold_counts.get(hour, 0)
            if used >= session.hold_capacity:
                decision, reason_codes = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                session.hold_counts[hour] = used + 1
        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            session.frozen.add(account_id)

    if decision == "APPROVE":
        session.balances[account_id] -= event["amount"]
        if event.get("type") == "TRANSFER" and event.get("rail") == "INTERNAL":
            recipient = event["counterparty"]["account_id"]
            session.balances[recipient] += event["amount"]
    elif decision == "HOLD":
        session.balances[account_id] -= event["amount"]
        session.open_holds[event["seq"]] = dict(event)

    explain = _explanation(decision, reason_codes, matched, facts)
    response = _money_response(
        decision, reason_codes, matched, actions, session.balances[account_id], explain, facts,
    )
    session.history.append(event)
    return 200, response


def _apply_verdict(session: Any, event: dict) -> None:
    ref_seq = event["ref_seq"]
    target = session.processed_events.get(ref_seq)
    if target and target.get("type") == "TRANSFER" and event["verdict"] == "FRAUD":
        session.confirmed_fraud.add(target["counterparty"]["account_id"])
    held = session.open_holds.pop(ref_seq, None)
    if held is None:
        return
    if event["verdict"] == "FRAUD":
        session.balances[held["account_id"]] += held["amount"]
    elif held.get("type") == "TRANSFER" and held.get("rail") == "INTERNAL":
        recipient = held["counterparty"]["account_id"]
        session.balances[recipient] += held["amount"]


def _ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def _money_response(
    decision: str, reason_codes: list[str], matched: list[str], actions: list[dict],
    balance: int, explanation: str, facts: dict[str, Any] | None = None,
) -> dict:
    response = {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched,
        "actions": actions,
        "balance_after": balance,
        "explanation": explanation,
    }
    if facts is not None:
        response["facts"] = facts
    return response


def _explanation(
    decision: str, reason_codes: list[str], matched: list[str],
    facts: dict[str, Any] | None,
) -> str:
    if matched:
        detail = ", ".join(f"{key}={value!r}" for key, value in (facts or {}).items())
        return f"{decision} by {', '.join(matched)} ({', '.join(reason_codes)}); facts: {detail}."
    return f"{decision}: {', '.join(reason_codes)}."
