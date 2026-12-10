import asyncio
import json
import logging
import re
import unicodedata
from functools import lru_cache
from typing import Any

from .features import FEATURES

logger = logging.getLogger(__name__)

EVENT_FACTS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out",
    "event.customer.home_geo", "event.geo", "event.device_id", "event.rail",
    "event.memo", "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen", "event.agent_id",
    "event.card_id", "event.merchant.id", "event.merchant.category",
    "event.merchant.country", "event.entry_mode", "event.biller_category",
    "event.source", "event.source_country", "event.success", "event.old_device_id",
    "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq", "event.verdict",
}
BUILTIN_FACTS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}
VALID_FACTS = EVENT_FACTS | BUILTIN_FACTS | set(FEATURES)

OPERATORS = {
    "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in",
    "contains_any", "is_missing",
}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {
    "NONE", "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION",
}

ALIASES: dict[str, tuple[str, ...]] = {
    "account.balance": (r"available balance", r"what (?:the customer|they) could still spend"),
    "txn.hour": (r"hour (?:in )?(?:dhaka|bangladesh)", r"hour (?:the )?clock (?:in )?dhaka"),
    "txn.geo_is_home": (r"(?:geo|location) (?:is|matches|equals) (?:their |the customer's )?home(?: city| location)?", r"at home"),
    "txn.amount_pct_of_monthly_avg": (r"amount (?:as a percentage|percent) of (?:the customer's )?(?:average|avg) monthly outgoing",),
    "counterparty.is_new": (r"(?:payee|recipient) (?:they|the customer|this customer) (?:have |has )?never (?:paid|sent money to)", r"payee (?:is )?new"),
    "counterparty.first_seen_days": (r"days ago (?:the customer )?first paid (?:this )?(?:payee|recipient)",),
    "counterparty.confirmed_fraud": (r"(?:payee|recipient) (?:is )?(?:a )?confirmed fraudster", r"analysts have confirmed (?:this )?(?:payee|recipient)", r"(?:payee|recipient) has been confirmed as a fraudster by the bank's analysts"),
    "counterparty.mins_since_beneficiary_add": (r"minutes? (?:since|after) (?:this customer )?(?:last )?added (?:this )?(?:payee|recipient) as a beneficiary",),
    "f.mins_since_sim_swap": (r"(?:customer's|their) (?:latest )?sim (?:card )?(?:was )?swapped", r"sim swap"),
    "f.mins_since_device_change": (r"(?:customer's|their) latest device change", r"minutes? since (?:the )?device change"),
    "f.mins_since_fail": (r"minutes? since (?:the )?last failed login", r"last failed login"),
    "f.mins_since_login": (r"minutes? since (?:the )?last successful login", r"last successful login"),
    "f.mins_since_out": (r"minutes? since (?:the )?last outgoing payment", r"last outgoing payment"),
    "f.mins_since_reset": (r"minutes? since (?:the )?last password reset", r"last password reset"),
    "f.new_device": (r"(?:latest|last) device change(?:'s)? new device", r"new device from (?:the )?latest device change"),
    "f.last_memo": (r"(?:memo|message) on (?:the )?last transfer", r"last transfer(?:'s)? memo"),
    "f.last_out_memo": (r"(?:memo|message) on (?:the )?last outgoing payment", r"last outgoing payment(?:'s)? memo"),
    "f.last_reset_method": (r"method of (?:the )?last password reset", r"last password reset method"),
    "f.agents_90m": (r"(?:different )?(?:mfs )?agents? (?:used|visited|at)",),
    "f.bills_20m": (r"(?:bill payments|bills) (?:in|during|over)",),
    "f.card_30m": (r"card payments (?:on|using) (?:the )?same card",),
    "f.card_cnt_5m": (r"card payments (?:on|using) (?:the )?same card",),
    "f.card_count_10m": (r"card payments (?:on|using) (?:the )?same card",),
    "f.card_max_120m": (r"largest (?:card payment|card transaction)",),
    "f.card_max_30m": (r"largest (?:card payment|card transaction)",),
    "f.card_txn_15m": (r"card payments (?:on|using) (?:the )?same card",),
    "f.cash_count_60m": (r"(?:mfs )?cash-outs? (?:by|from) (?:the )?same customer",),
    "f.cash_max_45m": (r"largest (?:mfs )?cash-out",),
    "f.cashouts_10m": (r"(?:mfs )?cash-outs? (?:from|on) (?:the )?same account",),
    "f.cp_senders_30m": (r"(?:different )?(?:accounts|senders) (?:that )?sent (?:money )?to (?:the )?same payee",),
    "f.cust_amt_60m": (r"(?:total )?amount (?:of )?(?:transfers? or logins|money) (?:by|for) (?:the )?same customer",),
    "f.dev_big_60m": (r"(?:transfers? or cash-outs?) (?:of )?at least 10000 (?:from|on) (?:the )?same device",),
    "f.dev_fail_30m": (r"failed logins? (?:on|from) (?:the )?same device",),
    "f.dev_people_60m": (r"(?:different )?customers (?:using|on) (?:the )?same device",),
    "f.devices_60m": (r"(?:different )?devices? (?:used|by) (?:the )?same customer",),
    "f.failed_25m": (r"failed logins? (?:by|for) (?:the )?same customer",),
    "f.failed_logins_{N}m": (r"failed (?:attempts? to )?log ?ins? (?:by|for) (?:the )?same customer", r"failed to log in"),
    "f.out_cnt_60m": (r"outgoing payments? (?:from|by) (?:the )?same account",),
    "f.out_count_{N}m": (r"outgoing payments? (?:from|by) (?:the )?same account", r"account (?:has )?(?:already )?(?:sent|made)"),
    "f.out_new_sum_90m": (r"(?:total )?amount sent to new payees", r"outgoing amount to payees never paid before"),
    "f.out_sum_30m_inc": (r"total amount of outgoing payments? (?:from|by) (?:the )?same account",),
    "f.out_sum_{N}m": (r"total amount of outgoing payments? (?:from|by) (?:the )?same account",),
    "f.payers_60m": (r"(?:different )?(?:accounts|customers) (?:that )?paid (?:this )?(?:payee|recipient)",),
    "f.senders_15m": (r"(?:different )?(?:accounts|customers) (?:that )?sent (?:money )?to (?:this )?(?:payee|recipient)",),
    "f.senders_to_cp_60m": (r"(?:different )?(?:accounts|customers) (?:that )?sent (?:money )?to (?:this )?(?:payee|recipient)",),
    "f.small_card_10m": (r"card payments? (?:of|for) 100 or less",),
    "f.tr_max_60m": (r"largest transfer",),
    "event.rail": (r"\b(?:transfer )?rail\b",),
    "event.memo": (r"\b(?:transfer |cash-out )?memo\b",),
    "event.amount": (r"\bamount\b",),
}


def _is_int(value: Any) -> bool:
    return type(value) is int


def validate_condition(condition: Any, depth: int = 0) -> bool:
    if depth > 5 or not isinstance(condition, dict):
        return False
    if set(condition) == {"all"} or set(condition) == {"any"}:
        return isinstance(condition[next(iter(condition))], list) and all(
            validate_condition(child, depth + 1) for child in condition[next(iter(condition))]
        )
    if set(condition) == {"not"}:
        return validate_condition(condition["not"], depth + 1)
    if set(condition) == {"fact", "op"} and condition.get("op") == "is_missing":
        return isinstance(condition["fact"], str)
    if set(condition) != {"fact", "op", "value"}:
        return False
    fact, op, value = condition["fact"], condition["op"], condition["value"]
    if not isinstance(fact, str) or not isinstance(op, str) or op not in OPERATORS:
        return False
    if op in {"gt", "gte", "lt", "lte"}:
        return value is None or isinstance(value, (str, bool, int))
    if op in {"in", "not_in"}:
        return isinstance(value, list)
    if op == "contains_any":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return op == "is_missing" or value is None or isinstance(value, (str, bool, int))


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def _outcome(text: str) -> tuple[str, str, bool, bool]:
    lowered = text.lower()
    decisions = [
        ("DECLINE", r"\bdecline(?: it)?\b"),
        ("HOLD", r"\bhold(?: it)?\b"),
        ("APPROVE", r"\bapprove(?: it)?\b"),
    ]
    decision = next((name for name, pattern in decisions if re.search(pattern, lowered)), None)
    reason_phrases = {
        "ACCOUNT_TAKEOVER": r"account takeover",
        "MULE_ACTIVITY": r"mule activity",
        "SOCIAL_ENGINEERING_SCAM": r"social engineering scam",
        "CARD_TESTING": r"card testing",
        "DORMANT_REACTIVATION": r"dormant reactivation",
        "NONE": r"no fraud reason",
    }
    reason = next((name for name, pattern in reason_phrases.items() if re.search(pattern, lowered)), None)
    if decision is None or reason is None:
        raise ValueError("rule outcome is incomplete")
    freeze = bool(re.search(r"\bfreeze the account\b", lowered))
    stop = bool(re.search(r"\b(?:don't|do not) check any further rules\b", lowered))
    if not stop and not re.search(r"\bkeep checking the rest\b", lowered):
        raise ValueError("rule stop flag is missing")
    return decision, reason, freeze, stop


def _fact_matches(condition_text: str) -> list[tuple[int, int, dict]]:
    candidates: list[tuple[int, int, str]] = []
    quoted = list(re.finditer(r'"(?:\\.|[^"\\])*"', condition_text))
    for fact, aliases in ALIASES.items():
        for alias in aliases:
            for match in re.finditer(alias, condition_text, re.IGNORECASE):
                overlaps_quote = any(
                    match.start() < item.end() and match.end() > item.start()
                    for item in quoted
                )
                if overlaps_quote:
                    continue
                candidates.append((match.start(), match.end(), fact))
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, str]] = []
    for candidate in candidates:
        if any(candidate[0] < other[1] and candidate[1] > other[0] for other in selected):
            continue
        selected.append(candidate)

    leaves = []
    for index, (start, end, fact_template) in enumerate(selected):
        context = condition_text[
            max(0, start - 100):min(len(condition_text), end + 140)
        ]
        next_start = (
            selected[index + 1][0]
            if index + 1 < len(selected)
            else len(condition_text)
        )
        comparison = condition_text[end:next_start]
        fact = fact_template
        if "{N}" in fact:
            windows = list(
                re.finditer(
                    r"\b(\d+)\s*(?:minutes?|mins?)\b",
                    condition_text,
                    re.IGNORECASE,
                )
            )
            minutes = min(
                windows,
                key=lambda item: min(abs(item.start() - end), abs(item.end() - start)),
            ).group(1) if windows else None
            minutes = int(minutes) if minutes is not None else None
            permitted = {
                "f.failed_logins_{N}m": {20, 30, 45, 60},
                "f.out_count_{N}m": {10, 15, 20, 25, 30},
                "f.out_sum_{N}m": {15, 30, 60, 90},
            }
            if minutes is None:
                raise ValueError("feature window is missing")
            fact = (
                fact.replace("{N}", str(minutes))
                if minutes in permitted[fact]
                else "unknown.undefined"
            )
        if fact == "event.rail":
            rail = re.search(
                r"\b(?:is|equals|is equal to)\s+(NPSB|BEFTN|RTGS|INTERNAL)\b",
                comparison,
                re.IGNORECASE,
            )
            if rail is None:
                raise ValueError("could not parse transfer rail")
            leaves.append((
                start,
                end,
                {"fact": fact, "op": "eq", "value": rail.group(1).upper()},
            ))
            continue
        if fact == "event.memo":
            contains_any = re.search(
                r"\bcontains any of these,\s*ignoring case\s*:",
                comparison,
                re.IGNORECASE,
            )
            if not contains_any:
                raise ValueError("could not parse memo comparison")
            values = [
                json.loads(item.group())
                for item in re.finditer(r'"(?:\\.|[^"\\])*"', comparison)
            ]
            residue = re.sub(r'"(?:\\.|[^"\\])*"', "", comparison[contains_any.end():])
            if re.sub(r"\b(?:and|or|both|either|the)\b|[\s,.;]", "", residue, flags=re.IGNORECASE):
                raise ValueError("memo comparison has unsupported trailing conditions")
            if not values:
                raise ValueError("memo comparison has no values")
            leaves.append((start, end, {"fact": fact, "op": "contains_any", "value": values}))
            continue
        value: Any = None
        op = None
        if fact == "counterparty.is_new":
            previously_paid = re.search(
                r"\b(?:previously|already|ever)\s+paid\b|(?<!never )\bpaid before\b",
                context,
                re.IGNORECASE,
            )
            op, value = "eq", not bool(previously_paid)
        elif fact in {"txn.geo_is_home", "counterparty.confirmed_fraud"}:
            negative = bool(re.search(
                r"\b(?:not|never|no longer|isn't|is not)\b",
                context,
                re.IGNORECASE,
            ))
            op, value = "eq", not negative
        number_matches = list(re.finditer(r"-?\d+", condition_text))
        number_match = min(
            number_matches,
            key=lambda item: min(abs(item.start() - end), abs(item.end() - start)),
        ) if number_matches else None
        if number_match:
            number = int(number_match.group())
            nearby = condition_text[
                max(0, number_match.start() - 45):
                min(len(condition_text), number_match.end() + 35)
            ].lower()
            if fact not in {"counterparty.is_new", "txn.geo_is_home", "counterparty.confirmed_fraud"}:
                number_pattern = re.escape(str(number))
                if re.search(r"\b(?:at least|at most|no more than)\s+" + number_pattern, nearby) or re.search(
                    r"\b" + number_pattern + r"\s*(?:(?:taka|minutes?|mins?)\s*(?:ago\s*)?)?(?:or more|or fewer|or less|or below|or under)",
                    nearby,
                ):
                    if re.search(r"\b(?:at least)\s+" + number_pattern + r"|" + number_pattern + r"\s*(?:(?:taka|minutes?|mins?)\s*(?:ago\s*)?)?or more", nearby):
                        op = "gte"
                    else:
                        op = "lte"
                elif re.search(r"\bmore than\s+" + number_pattern, nearby):
                    op = "gt"
                elif re.search(r"\bless than\s+" + number_pattern, nearby):
                    op = "lt"
                elif re.search(r"\b(?:equal(?:s)? to|is|was|were)\s+" + number_pattern, nearby):
                    op = "eq"
                elif re.search(r"\bago or less\b", nearby):
                    op = "lte"
                else:
                    op = "gte"
                value = number
        if op is None:
            if re.search(r"\b(?:is missing or null|missing or null)\b", context, re.IGNORECASE):
                op, value = "is_missing", None
        if op is None:
            raise ValueError(f"could not parse comparison for {fact}")
        if op in {"is_missing"}:
            leaf = {"fact": fact, "op": op, "value": None}
        else:
            leaf = {"fact": fact, "op": op, "value": value}
        leaves.append((start, end, leaf))
    return leaves


# Constructs the pattern parser cannot represent faithfully. Rules using them
# must go to the LLM compiler instead of being silently mis-compiled.
_NEEDS_LLM = re.compile(
    r"\bthe (?:number|string)\b"
    r"|\b(?:one|none) of\b"
    r"|\bequals?\b|\bis equal to\b|\bnot equal\b|\bother than\b"
    r"|\b(?:true|false|null)\b"
    r"|\b(?:segment|age band|aged|elderly|students?|salaried|expat|country|category"
    r"|merchant|biller|entry mode|online|pos)\b",
    re.IGNORECASE,
)


def _requires_llm(condition_text: str) -> bool:
    without_missing = re.sub(r"\bmissing or null\b", "", condition_text, flags=re.IGNORECASE)
    return bool(_NEEDS_LLM.search(without_missing))


_SEPARATOR = re.compile(
    r"(?:,\s*(?:(and|or)\b\s+)?|\s+\b(and|or)\b\s+)"
    r"(?=(?:the\b|this\b|their\b|whether\b|it is not\b|free text\b|what\b|"
    r"either\b|both\b|all of\b|any one of\b|"
    r"(?:a|an)\s+(?:elderly|salaried|business|student|expat|general)\b))",
    re.IGNORECASE,
)
_COMPARISON = re.compile(
    r"\b(?:is\s+)?(?P<op>is not equal to|is something other than|"
    r"not equal to|something other than|is none of|none of|is one of|one of|"
    r"contains any of these,\s*ignoring case|is missing or null|missing or null|"
    r"is equal to|equals|equal to|is at least|is at most|is more than|is less than|"
    r"at least|at most|no more than|more than|less than|is|was|were)\b",
    re.IGNORECASE,
)
_WINDOW = re.compile(r"\b(?:in|during|over)\s+(?:the\s+)?(\d+)\s+minutes?\b", re.I)
_STRING = r'"(?:\\.|[^"\\])*"'
_MEMO_DESCRIPTION = re.compile(
    r"\bfree text (?:the customer|they) wrote (?:on|in|for) "
    r"(?:(?:a|an|the|their) )?(?:(?:latest|last|earlier) )*"
    r"(?:transfer|(?:mfs )?cash-outs?)\b",
    re.I,
)
_DISTINCT_ACCOUNT_IDS = re.compile(
    r"\bdifferent values of (?:event\.)?account[ _]id\b", re.I,
)
_ELAPSED_PATTERNS = tuple(
    (re.compile(pattern, re.I), fact)
    for pattern, fact in (
        (r"the latest failed login was (\d+) minutes ago", "f.mins_since_fail"),
        (r"the payee was first paid (\d+) days ago", "counterparty.first_seen_days"),
        (r"this payee was added as a beneficiary (\d+) minutes ago", "counterparty.mins_since_beneficiary_add"),
        (r"the transaction happened at hour (\d+)", "txn.hour"),
        (r"the transaction amount is (\d+) percent of average monthly outgoing", "txn.amount_pct_of_monthly_avg"),
    )
)
_BOOLEAN_PATTERNS = tuple(
    (re.compile(pattern, re.I), fact)
    for pattern, fact in (
        (r"(?:this is a transfer to a )?payee (?:this customer|the customer|they) has never paid before", "counterparty.is_new"),
        (r"the bank's analysts have confirmed this payee as a fraudster", "counterparty.confirmed_fraud"),
        (r"the transaction geo is the customer's home geo", "txn.geo_is_home"),
    )
)


def _feature_fact(subject: str) -> str | None:
    s = subject.lower()
    window_match = _WINDOW.search(s)
    window = int(window_match.group(1)) if window_match else None
    included = bool(re.search(
        r"\bincluding (?:this (?:event|one|transfer)|the current event)\b|"
        r"current event (?:also )?counts", s,
    ))
    earlier = bool(re.search(r"\bearlier\b|\bbefore\b|\blast\b|\blatest\b", s))
    if not earlier and window is None:
        return None
    if "new device" in s and "device change" in s:
        return "f.new_device"
    if "method" in s and "password reset" in s:
        return "f.last_reset_method"
    if "memo" in s or "message" in s or _MEMO_DESCRIPTION.search(s):
        if "outgoing" in s or ("transfer" in s and "cash-out" in s):
            return "f.last_out_memo"
        if "transfer" in s:
            return "f.last_memo"
    if "minutes since" in s or "minutes that" in s:
        for phrase, name in (
            ("device change", "f.mins_since_device_change"),
            ("changed devices", "f.mins_since_device_change"),
            ("password reset", "f.mins_since_reset"),
            ("reset the password", "f.mins_since_reset"),
            ("failed login", "f.mins_since_fail"),
            ("failed to log in", "f.mins_since_fail"),
            ("successful login", "f.mins_since_login"),
            ("outgoing payment", "f.mins_since_out"),
            ("sim swap", "f.mins_since_sim_swap"),
        ):
            if phrase in s:
                return name
    if window is None:
        return None
    name = None
    outgoing_kinds = all(kind in s for kind in ("transfer", "cash-out", "card payment", "bill payment"))
    if "never paid before" in s and "transfer" in s and ("sum" in s or "total amount" in s):
        name = "f.out_new_sum_90m" if window == 90 and not included else None
    elif ("outgoing" in s and ("payment" in s or "amount" in s)) or outgoing_kinds:
        if "new payee" in s or "never paid" in s:
            name = "f.out_new_sum_90m" if window == 90 and not included else None
        elif "sum" in s or "total amount" in s:
            if included:
                name = "f.out_sum_30m_inc" if window == 30 else None
            elif window in {15, 30, 60, 90}:
                name = f"f.out_sum_{window}m"
        elif not included:
            if window == 60:
                name = "f.out_cnt_60m"
            elif window in {10, 15, 20, 25, 30}:
                name = f"f.out_count_{window}m"
    elif "card" in s and ("payment" in s or "transaction" in s):
        if "largest" in s or "maximum" in s:
            name = {30: "f.card_max_30m", 120: "f.card_max_120m"}.get(window)
            if included != (window == 120):
                name = None
        elif not included:
            if re.search(r"(?:100\s*(?:taka\s*)?or less|(?:at most|no more than)\s*100)", s):
                name = "f.small_card_10m" if window == 10 else None
            else:
                name = {5: "f.card_cnt_5m", 10: "f.card_count_10m",
                        15: "f.card_txn_15m", 30: "f.card_30m"}.get(window)
    elif (
        "sender" in s or "sending" in s or "accounts" in s or "payers" in s
        or (_DISTINCT_ACCOUNT_IDS.search(s) and "transfer" in s)
    ) and ("payee" in s or "recipient" in s):
        if window == 15 and included:
            name = "f.senders_15m"
        elif window == 30 and included:
            name = "f.cp_senders_30m"
        elif window == 60:
            name = "f.senders_to_cp_60m" if included else "f.payers_60m"
    elif "device" in s and ("failed login" in s or ("login" in s and "failed" in s)):
        name = "f.dev_fail_30m" if window == 30 and not included else None
    elif "different device" in s and ("login" in s or "log in" in s):
        name = "f.devices_60m" if window == 60 and not included else None
    elif "different customer" in s and "device" in s:
        name = "f.dev_people_60m" if window == 60 and not included else None
    elif "device" in s and "transfer" in s and "cash-out" in s:
        name = "f.dev_big_60m" if window == 60 and not included and "10000" in s else None
    elif "failed login" in s or "failed to log in" in s:
        if not included and window == 25:
            name = "f.failed_25m"
        elif not included and window in {20, 30, 45, 60}:
            name = f"f.failed_logins_{window}m"
    elif "transfer" in s and "login" in s and ("sum" in s or "amount" in s):
        name = "f.cust_amt_60m" if window == 60 and not included else None
    elif "cash-out" in s:
        if "agent" in s:
            name = "f.agents_90m" if window == 90 and included else None
        elif "largest" in s:
            name = "f.cash_max_45m" if window == 45 and not included else None
        elif "customer" in s:
            name = "f.cash_count_60m" if window == 60 and not included else None
        else:
            name = "f.cashouts_10m" if window == 10 and not included else None
    elif "bill payment" in s:
        name = "f.bills_20m" if window == 20 and not included else None
    elif "transfer" in s and "largest" in s:
        name = "f.tr_max_60m" if window == 60 and not included else None
    return name or "unknown.undefined"


def _literal(text: str) -> Any:
    text = re.sub(r"^(?:the\s+)?(?:number|string)\s+", "", text.strip(), flags=re.I)
    if re.fullmatch(_STRING, text):
        return json.loads(text)
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text.lower() in {"true", "false", "null"}:
        return {"true": True, "false": False, "null": None}[text.lower()]
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*", text):
        return text.upper()
    raise ValueError("unrecognized literal")


def _subject_fact(subject: str) -> str:
    s = subject.lower()
    if re.search(r"\b(?:percent|percentage)\b", s) and re.search(
        r"\b(?:average|avg) monthly outgoing\b", s,
    ):
        return "txn.amount_pct_of_monthly_avg"
    feature = _feature_fact(subject)
    if feature:
        return feature
    fields = (
        (r"\bamount as a percentage of\b", "txn.amount_pct_of_monthly_avg"),
        (r"\b(?:location|geo) is (?:the customer's |their )?home", "txn.geo_is_home"),
        (r"\bdays since (?:the )?customer first paid (?:this )?(?:payee|recipient)\b", "counterparty.first_seen_days"),
        (r"\bminutes since (?:the )?customer last added (?:this )?(?:payee|recipient) as a beneficiary\b", "counterparty.mins_since_beneficiary_add"),
        (r"\b(?:whether )?(?:the )?payee is new\b", "counterparty.is_new"),
        (r"\b(?:customer'?s? )?(?:segment|(?:elderly|salaried|business|student|expat family|general) customer)\b", "event.customer.segment"),
        (r"\b(?:age band|aged)\b", "event.customer.age_band"),
        (r"\b(?:entry mode|used online|at a point of sale)\b", "event.entry_mode"),
        (r"\bmerchant'?s? country\b", "event.merchant.country"),
        (r"\bmerchant'?s? category\b|\bwhat the merchant sells\b", "event.merchant.category"),
        (r"\b(?:merchant'?s? (?:id|identifier)|identifier of the merchant)\b", "event.merchant.id"),
        (r"\b(?:biller|bill) category\b|\bwhat kind of bill\b", "event.biller_category"),
        (r"\b(?:customer'?s? )?account age (?:in )?days\b|\bdays since (?:the )?account was opened\b", "event.customer.account_age_days"),
        (r"\bdays since (?:the )?customer (?:was )?last active\b", "event.customer.last_active_days"),
        (r"\b(?:customer'?s? )?(?:average|avg) monthly outgoing\b", "event.customer.avg_monthly_out"),
        (r"\b(?:customer'?s? )?(?:home city|home geo|usual city or district)\b", "event.customer.home_geo"),
        (r"\b(?:customer'?s? (?:id|identifier)|identifier of the customer)\b", "event.customer.id"),
        (r"\b(?:saved payee|beneficiary)'?s? account\b", "event.beneficiary.account_id"),
        (r"\b(?:saved payee|beneficiary)'?s? bank\b", "event.beneficiary.bank"),
        (r"\b(?:saved payee|beneficiary)'?s? name\b", "event.beneficiary.name"),
        (r"\b(?:payee|recipient)'?s? (?:account|account id|account identifier)\b", "event.counterparty.account_id"),
        (r"\b(?:payee|recipient)'?s? bank\b", "event.counterparty.bank"),
        (r"\b(?:payee|recipient)'?s? name\b", "event.counterparty.name"),
        (r"\b(?:date (?:this )?customer first paid (?:this )?(?:payee|recipient)|(?:payee|recipient)'?s? first seen date)\b", "event.counterparty.first_seen"),
        (r"\b(?:customer'?s? own account|account id of (?:this|the) event)\b", "event.account_id"),
        (r"\b(?:event type|type of (?:this|the) event)\b", "event.type"),
        (r"\b(?:event location|event geo|where this event was made)\b", "event.geo"),
        (r"\b(?:device used|device id of (?:this|the) event)\b", "event.device_id"),
        (r"\b(?:mfs )?agent (?:id|identifier|who paid the cash out)\b", "event.agent_id"),
        (r"\b(?:card (?:id|identifier|used)|identifier of the card)\b", "event.card_id"),
        (r"\b(?:salary source|who paid the salary)\b", "event.source"),
        (r"\b(?:remittance source country|where the remittance came from)\b", "event.source_country"),
        (r"\b(?:whether the login worked|login success)\b", "event.success"),
        (r"\b(?:old device|device before the change)\b", "event.old_device_id"),
        (r"\b(?:new device|device after the change)\b", "event.new_device_id"),
        (r"\b(?:reset method|how the password was reset)\b", "event.method"),
        (r"\b(?:verdict reference sequence|sequence of the earlier event the verdict is about)\b", "event.ref_seq"),
        (r"\b(?:analyst verdict|verdict)\b", "event.verdict"),
        (r"\b(?:transfer )?rail\b", "event.rail"),
        (r"\b(?:transfer |cash-out )?memo\b", "event.memo"),
        (_MEMO_DESCRIPTION, "event.memo"),
        (r"\bavailable balance\b", "account.balance"),
        (r"\bbalance before (?:this|the) payment\b", "account.balance"),
        (r"\bamount\b", "event.amount"),
    )
    for pattern, fact in fields:
        if re.search(pattern, s):
            return fact
    for fact, aliases in ALIASES.items():
        if "{N}" not in fact and any(re.search(alias, subject, re.I) for alias in aliases):
            return fact
    return "unknown.undefined"


def _parse_leaf(text: str) -> dict:
    text = text.strip(" ,.")
    lowered = text.lower()
    if lowered.startswith("all of an empty") and re.fullmatch(r"all of an empty list of conditions are met,? which is always true", text, re.I):
        return {"all": []}
    if lowered.startswith("any one of an empty") and re.fullmatch(r"any one of an empty list of conditions is met,? which is never true", text, re.I):
        return {"any": []}
    age = re.search(r"\baged\s+(60 or more|18-25|26-35|36-45|46-59)\b", text, re.I) if "aged" in lowered else None
    if age:
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+" if age.group(1).lower() == "60 or more" else age.group(1)}
    segment = re.search(r"\b(elderly|salaried|business|student|expat family|general) customers?\b", text, re.I) if "customer" in lowered else None
    if segment:
        return {"fact": "event.customer.segment", "op": "eq", "value": segment.group(1).upper().replace(" ", "_")}
    if ("used online" in lowered or "at a point of sale" in lowered) and re.search(r"\b(?:used online|at a point of sale)\b", text, re.I):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE" if re.search(r"\bonline\b", text, re.I) else "POS"}

    failed_count = re.fullmatch(
        r"the customer has failed to log in (\d+) or more times in the (\d+) minutes before this event",
        text, re.I,
    ) if "has failed to log in" in lowered else None
    if failed_count:
        window = int(failed_count.group(2))
        fact = (
            "f.failed_25m" if window == 25
            else f"f.failed_logins_{window}m" if window in {20, 30, 45, 60}
            else "unknown.undefined"
        )
        return {"fact": fact, "op": "gte", "value": int(failed_count.group(1))}
    if " ago" in lowered or "happened at hour" in lowered or "percent of average" in lowered:
        for pattern, fact in _ELAPSED_PATTERNS:
            match = pattern.fullmatch(text)
            if match:
                return {"fact": fact, "op": "eq", "value": int(match.group(1))}
    if "payee" in lowered or "transaction geo" in lowered:
        for pattern, fact in _BOOLEAN_PATTERNS:
            if pattern.fullmatch(text):
                return {"fact": fact, "op": "eq", "value": True}

    matches = list(_COMPARISON.finditer(text))
    for match in reversed(matches):
        subject, tail = text[:match.start()], text[match.end():].strip(" ,.")
        if not subject.strip():
            continue
        op_text = match.group("op").lower()
        if op_text in {"is missing or null", "missing or null"}:
            if tail:
                continue
            return {"fact": _subject_fact(subject), "op": "is_missing", "value": None}
        if "one of" in op_text or "none of" in op_text or op_text.startswith("contains"):
            op = "not_in" if "none of" in op_text else "in" if "one of" in op_text else "contains_any"
            tail = re.sub(r"^(?:these\s*)?:?\s*", "", tail, flags=re.I)
            tail = re.sub(r"^an empty list of values,?\s*which is (?:never|always) true$", "", tail, flags=re.I)
            if not tail:
                values = []
            else:
                parts = re.split(r'\s*,\s*|\s+and\s+', tail)
                try:
                    values = [_literal(part) for part in parts]
                except ValueError:
                    continue
            return {"fact": _subject_fact(subject), "op": op, "value": values}
        numeric = re.fullmatch(r"(-?\d+)\s*(?:taka|minutes?)?\s*(or more|or less|or fewer)?", tail, re.I)
        if numeric:
            value = int(numeric.group(1))
            boundary = (numeric.group(2) or "").lower()
            op = ("gte" if boundary == "or more" else "lte") if boundary else (
                "gte" if "at least" in op_text else "lte" if "at most" in op_text or "no more than" in op_text
                else "gt" if "more than" in op_text else "lt" if "less than" in op_text
                else "neq" if "other than" in op_text or "not equal" in op_text else "eq")
        else:
            try:
                value = _literal(tail)
            except ValueError:
                continue
            op = "neq" if "other than" in op_text or "not equal" in op_text else "eq"
        return {"fact": _subject_fact(subject), "op": op, "value": value}
    raise ValueError("unrecognized comparison")


def _parse_structured_condition(text: str) -> dict:
    start = re.search(r"\b(?:if|when)\b", text, re.I)
    if not start:
        raise ValueError("condition marker missing")
    text = text[start.end():]
    outcome = re.search(r"\bthen\b|\b(?:decline|hold|approve) it\b", text, re.I)
    if outcome:
        text = text[:outcome.start()]
    text = re.split(r"\.\s+(?:once that matches|(?:don't|do not) check|keep checking)", text, maxsplit=1, flags=re.I)[0]
    text = re.sub(r"^\s*(?:(?:two|three|four|five) things (?:hold|come together)\s*:|(?:the following|that)\s+)", "", text, flags=re.I).strip(" ,.")
    list_group = re.match(r"^(all of these|any one of these)\s*:\s*", text, re.I)
    list_join = None
    if list_group:
        list_join = "and" if list_group.group(1).lower().startswith("all") else "or"
        text = text[list_group.end():]

    # Protect quoted strings and parenthesized event-type lists from separators.
    protected = list(text)
    quoted = False
    escaped = False
    parentheses = 0
    for i, char in enumerate(text):
        if quoted:
            protected[i] = "#"
            if char == '"' and not escaped:
                quoted = False
            escaped = char == "\\" and not escaped
        elif char == '"':
            quoted = True
            protected[i] = "#"
        elif char == "(":
            parentheses += 1
            protected[i] = "#"
        elif char == ")" and parentheses:
            parentheses -= 1
            protected[i] = "#"
        elif parentheses:
            protected[i] = "#"
    separators = list(_SEPARATOR.finditer("".join(protected)))
    parts, connectors = [], []
    pos = 0
    for separator in separators:
        parts.append(text[pos:separator.start()].strip(" ,"))
        connectors.append((separator.group(1) or separator.group(2) or list_join or "").lower())
        pos = separator.end()
    parts.append(text[pos:].strip(" ,"))
    index = 0

    def operand() -> dict:
        nonlocal index
        if index >= len(parts):
            raise ValueError("missing grouped condition")
        part = parts[index]
        index += 1
        negated = bool(re.match(r"it is not the case that\s+", part, re.I))
        part = re.sub(r"^it is not the case that\s+", "", part, flags=re.I)
        group = re.match(r"^(both|either)\s+", part, re.I)
        if group:
            kind = "all" if group.group(1).lower() == "both" else "any"
            parts[index - 1] = part[group.end():]
            index -= 1
            left = operand()
            expected = "and" if kind == "all" else "or"
            if index - 1 >= len(connectors) or connectors[index - 1] != expected:
                raise ValueError("invalid grouped condition")
            right = operand()
            result = {kind: [left, right]}
        else:
            result = _parse_leaf(part)
        return {"not": result} if negated else result

    first = operand()
    children = [first]
    join = list_join
    while index < len(parts):
        connector = connectors[index - 1]
        if not connector or (join is not None and connector != join):
            raise ValueError("ambiguous condition grouping")
        join = connector
        children.append(operand())
    return {("all" if join == "and" else "any"): children} if join else first


def _parse_condition(text: str) -> dict:
    try:
        return _parse_structured_condition(text)
    except ValueError:
        pass
    condition_text = text
    condition_start = re.search(r"\b(?:if|when)\b", text, re.IGNORECASE)
    if condition_start:
        condition_text = text[condition_start.end():]
    outcome_start = re.search(
        r"\bthen\b|\b(?:decline|hold|approve)(?: it)?\b",
        condition_text,
        re.IGNORECASE,
    )
    if outcome_start:
        condition_text = condition_text[:outcome_start.start()]
    if _requires_llm(condition_text):
        raise ValueError("condition needs the LLM compiler")
    condition_text = re.sub(r"^(?:the following|that)\s+", "", condition_text, flags=re.IGNORECASE)
    leaves = _fact_matches(condition_text)
    if not leaves:
        raise ValueError("condition has no supported facts")
    result_leaves = [leaf for _, _, leaf in leaves]
    # "either ... or ..." is the desk's explicit marker for a nested disjunction.
    either = re.search(r"\beither\b", condition_text, re.IGNORECASE)
    if either and len(result_leaves) >= 2:
        if len(result_leaves) > 2:
            return {"all": result_leaves[:-2] + [{"any": result_leaves[-2:]}]}
        return {"any": result_leaves}
    if len(result_leaves) == 1:
        condition = result_leaves[0]
    elif re.search(r"\b(?:or|either)\b", condition_text, re.IGNORECASE) and not re.search(
        r"\b(?:and|both|three things|four things)\b", condition_text, re.IGNORECASE
    ):
        condition = {"any": result_leaves}
    else:
        condition = {"all": result_leaves}
    if re.search(r"\bit is not the case that\b", condition_text, re.IGNORECASE):
        condition = {"not": condition}
    return condition


@lru_cache(maxsize=1024)
def _compile_text(text: str) -> tuple[dict, str]:
    normalized = _normalize(text)
    decision, reason, freeze, stop = _outcome(normalized)
    condition = _parse_condition(normalized)
    _normalize_condition_facts(condition)
    if not validate_condition(condition):
        raise ValueError("invalid compiled condition")
    return condition, f"{decision}|{reason}|{int(freeze)}|{int(stop)}"


def _condition_leaves(condition: dict) -> list[dict]:
    if "fact" in condition:
        return [condition]
    if "not" in condition:
        return _condition_leaves(condition["not"])
    return [
        leaf
        for child in condition.get("all", condition.get("any", []))
        for leaf in _condition_leaves(child)
    ]


def _normalize_condition_facts(condition: dict) -> None:
    for leaf in _condition_leaves(condition):
        if leaf["fact"] not in VALID_FACTS:
            leaf["fact"] = "unknown.undefined"


def correct_percentage_facts(text: str, condition: dict) -> None:
    unquoted = re.sub(_STRING, '""', text)
    if not re.search(
        r"\b(?:percent|percentage)\b[^,;]*\b(?:average|avg) monthly outgoing\b"
        r"|\b(?:average|avg) monthly outgoing\b[^,;]*\b(?:percent|percentage)\b",
        unquoted, re.I,
    ):
        return
    leaves = _condition_leaves(condition)
    if len(leaves) == 1 and leaves[0]["fact"] == "txn.amount_pct_of_monthly_avg":
        return
    try:
        expected = _condition_leaves(_parse_structured_condition(_normalize(text)))
    except ValueError:
        expected = []
    if expected and not any(
        leaf["fact"] == "txn.amount_pct_of_monthly_avg" for leaf in expected
    ):
        return
    if len(expected) != len(leaves):
        raise ValueError("cannot safely disambiguate percentage and monthly average")
    if any(
        actual.get("op") != parsed.get("op") or actual.get("value") != parsed.get("value")
        for actual, parsed in zip(leaves, expected)
    ):
        raise ValueError("cannot safely align percentage comparison")
    for actual, parsed in zip(leaves, expected):
        if parsed["fact"] == "txn.amount_pct_of_monthly_avg":
            actual["fact"] = "txn.amount_pct_of_monthly_avg"
        elif (
            parsed["fact"] == "event.customer.avg_monthly_out"
            and actual["fact"] == "txn.amount_pct_of_monthly_avg"
        ):
            actual["fact"] = "event.customer.avg_monthly_out"


def _ruleset_inputs(ruleset: dict) -> tuple[dict, list[tuple[str, int, str]]]:
    default = ruleset["default"]
    if (
        not isinstance(default, dict)
        or default.get("decision") not in DECISIONS
        or default.get("reason") not in REASONS
        or not isinstance(ruleset.get("rules"), list)
    ):
        raise ValueError("invalid ruleset")
    enabled_rules = []
    for rule in ruleset["rules"]:
        if not isinstance(rule, dict):
            raise ValueError("invalid rule")
        if not isinstance(rule.get("id"), str) or not _is_int(rule.get("priority")):
            raise ValueError("invalid rule metadata")
        if not isinstance(rule.get("enabled"), bool):
            raise ValueError("invalid enabled flag")
        if not rule["enabled"]:
            continue
        text = rule.get("text")
        if not isinstance(text, str):
            raise ValueError("missing rule text")
        enabled_rules.append((rule["id"], rule["priority"], text))
    return dict(default), enabled_rules


def _compiled_rule(rule_id: str, priority: int, when: dict, encoded: str) -> dict:
    decision, reason, freeze, stop = encoded.split("|")
    return {
        "id": rule_id,
        "priority": priority,
        "enabled": True,
        "when": when,
        "then": {
            "decision": decision,
            "reason": reason,
            "freeze": freeze == "1",
        },
        "stop": stop == "1",
    }


def compile_ruleset(ruleset: dict) -> dict:
    try:
        default, enabled_rules = _ruleset_inputs(ruleset)
        compiled = [
            _compiled_rule(rule_id, priority, *_compile_text(text))
            for rule_id, priority, text in enabled_rules
        ]
        return {"default": default, "rules": compiled}
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise ValueError("rule compilation failed") from exc


async def compile_ruleset_with_fallback(ruleset: dict, gemini_compiler: Any) -> dict:
    async def compile_one(rule_id: str, priority: int, text: str) -> dict:
        try:
            when, encoded = _compile_text(text)
        except ValueError:
            try:
                return await gemini_compiler.compile_rule(rule_id, priority, True, text)
            except Exception as exc:
                logger.warning("LLM compilation of rule %s failed: %r", rule_id, exc)
                raise ValueError("rule compilation failed") from exc
        return _compiled_rule(rule_id, priority, when, encoded)

    try:
        default, enabled_rules = _ruleset_inputs(ruleset)
        tasks = [
            asyncio.create_task(compile_one(rule_id, priority, text))
            for rule_id, priority, text in enabled_rules
        ]
        try:
            compiled = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return {"default": default, "rules": compiled}
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise ValueError("rule compilation failed") from exc


def referenced_facts(ruleset: dict) -> list[str]:
    facts: set[str] = set()

    def walk(condition: dict) -> None:
        if "fact" in condition:
            facts.add(condition["fact"])
        elif "not" in condition:
            walk(condition["not"])
        else:
            for child in condition.get("all", condition.get("any", [])):
                walk(child)

    for rule in ruleset.get("rules", []):
        if rule.get("enabled"):
            walk(rule["when"])
    return sorted(facts)
