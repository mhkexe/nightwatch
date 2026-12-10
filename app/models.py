import json
import re
from collections.abc import Set
from datetime import date, datetime, timedelta, timezone
from typing import Any


EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN",
    "DEVICE_CHANGE", "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET",
    "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT", "SESSION_END",
    "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"BILL_PAY", "CARD_TXN", "MFS_CASHOUT", "TRANSFER"}
MONEY_TYPES = MONEY_IN | MONEY_OUT
CUSTOMER_FIELDS = {
    "id": str,
    "segment": {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"},
    "age_band": {"18-25", "26-35", "36-45", "46-59", "60+"},
    "account_age_days": int,
    "last_active_days": int,
    "avg_monthly_out": int,
    "home_geo": str,
}
REQUIRED_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq", "verdict"},
    "BENEFICIARY_ADD": {"customer", "beneficiary"},
    "BILL_PAY": {"customer", "account_id", "amount", "biller_category"},
    "CARD_TXN": {"customer", "account_id", "amount", "card_id", "merchant", "entry_mode"},
    "DEVICE_CHANGE": {"customer", "old_device_id", "new_device_id"},
    "LOGIN": {"customer", "device_id", "geo", "success"},
    "MFS_CASHOUT": {"customer", "account_id", "amount", "agent_id", "geo"},
    "PASSWORD_RESET": {"customer", "device_id", "method"},
    "REMITTANCE_IN": {"customer", "account_id", "amount", "source_country"},
    "RULES_UPDATE": {"rules"},
    "SALARY_CREDIT": {"customer", "account_id", "amount", "source"},
    "SESSION_END": set(),
    "SESSION_START": {"config"},
    "SIM_SWAP": {"customer"},
    "TRANSFER": {"customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"},
}
ENVELOPE = {"session_id", "seq", "type", "ts", "received_at"}
TIMESTAMP_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00$")


class RequestError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code = code
        self.status = status


def _is_int(value: Any) -> bool:
    return type(value) is int


def _expect(value: Any, expected: type | set[str], *, positive: bool = False) -> bool:
    if expected is int:
        return _is_int(value) and (not positive or value > 0)
    if expected is str:
        return isinstance(value, str)
    return isinstance(value, str) and value in expected


def parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not TIMESTAMP_RE.fullmatch(value):
        raise RequestError("INVALID_FIELD")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError as exc:
        raise RequestError("INVALID_FIELD") from exc


def _required_object(data: dict, key: str) -> dict:
    value = data.get(key)
    if value is None:
        raise RequestError("MISSING_FIELD")
    if not isinstance(value, dict):
        raise RequestError("INVALID_FIELD")
    return value


def _check_customer(value: Any) -> None:
    if value is None:
        raise RequestError("MISSING_FIELD")
    if not isinstance(value, dict):
        raise RequestError("INVALID_FIELD")
    missing = set(CUSTOMER_FIELDS) - value.keys()
    if missing or any(value.get(key) is None for key in CUSTOMER_FIELDS):
        raise RequestError("MISSING_FIELD")
    for key, expected in CUSTOMER_FIELDS.items():
        if not _expect(value[key], expected):
            raise RequestError("INVALID_FIELD")
        if expected is int and value[key] < 0:
            raise RequestError("INVALID_FIELD")


def _check_strings(
    block: Any,
    fields: Set[str],
    *,
    nullable: Set[str] = frozenset(),
) -> None:
    if block is None:
        raise RequestError("MISSING_FIELD")
    if not isinstance(block, dict):
        raise RequestError("INVALID_FIELD")
    if fields - block.keys():
        raise RequestError("MISSING_FIELD")
    if any(block[key] is None for key in fields - nullable):
        raise RequestError("MISSING_FIELD")
    if any(not isinstance(block[key], str) for key in fields - nullable):
        raise RequestError("INVALID_FIELD")


def _check_config(config: Any) -> None:
    if config is None:
        raise RequestError("MISSING_FIELD")
    if not isinstance(config, dict):
        raise RequestError("INVALID_FIELD")
    required = {
        "night_start", "night_end", "hold_capacity_per_hour",
        "gap_timeout_ms", "accounts", "rules",
    }
    if required - config.keys():
        raise RequestError("MISSING_FIELD")
    if any(config.get(key) is None for key in required):
        raise RequestError("MISSING_FIELD")
    for key in ("night_start", "night_end"):
        parse_timestamp(config[key])
    for key in ("hold_capacity_per_hour", "gap_timeout_ms"):
        if not _is_int(config[key]) or config[key] < 0:
            raise RequestError("INVALID_FIELD")
    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise RequestError("INVALID_FIELD")
    seen = set()
    for account in accounts:
        if not isinstance(account, dict):
            raise RequestError("INVALID_FIELD")
        fields = {"account_id", "customer_id", "balance"}
        if fields - account.keys() or any(account.get(k) is None for k in fields):
            raise RequestError("MISSING_FIELD")
        if (
            not isinstance(account["account_id"], str)
            or not isinstance(account["customer_id"], str)
        ):
            raise RequestError("INVALID_FIELD")
        if (
            not _is_int(account["balance"])
            or account["balance"] < 0
            or account["account_id"] in seen
        ):
            raise RequestError("INVALID_FIELD")
        seen.add(account["account_id"])
    if not isinstance(config["rules"], dict):
        raise RequestError("INVALID_FIELD")


def validate_request(event: Any) -> dict:
    if not isinstance(event, dict):
        raise RequestError("MALFORMED_JSON")
    if ENVELOPE - event.keys() or any(event.get(k) is None for k in ENVELOPE):
        raise RequestError("MISSING_FIELD")
    if not isinstance(event["session_id"], str) or not event["session_id"]:
        raise RequestError("INVALID_FIELD")
    if not _is_int(event["seq"]) or event["seq"] <= 0:
        raise RequestError("INVALID_FIELD")
    if not isinstance(event["type"], str):
        raise RequestError("INVALID_FIELD")
    timestamp = parse_timestamp(event["ts"])
    received_at = parse_timestamp(event["received_at"])
    if received_at < timestamp:
        raise RequestError("INVALID_FIELD")
    kind = event["type"]
    if kind not in EVENT_TYPES:
        raise RequestError("UNKNOWN_TYPE")
    if kind == "SESSION_START" and event["seq"] != 1:
        raise RequestError("INVALID_FIELD")
    required = REQUIRED_FIELDS[kind]
    if required - event.keys() or any(event.get(key) is None for key in required):
        raise RequestError("MISSING_FIELD")

    if "customer" in required:
        _check_customer(event["customer"])
    if kind in MONEY_TYPES:
        if not isinstance(event["account_id"], str) or not event["account_id"]:
            raise RequestError("INVALID_FIELD")
        if not _is_int(event["amount"]) or event["amount"] <= 0:
            raise RequestError("INVALID_FIELD")
    string_fields = {
        "device_id", "geo", "agent_id", "card_id", "biller_category", "source",
        "source_country", "old_device_id", "new_device_id", "method",
    }
    for key in string_fields & required:
        if not isinstance(event[key], str):
            raise RequestError("INVALID_FIELD")
    if kind == "TRANSFER":
        if (
            not isinstance(event["rail"], str)
            or event["rail"] not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
        ):
            raise RequestError("INVALID_FIELD")
        cp = _required_object(event, "counterparty")
        _check_strings(cp, {"account_id", "bank", "name", "first_seen"}, nullable={"first_seen"})
        first_seen = cp["first_seen"]
        if first_seen is not None:
            try:
                seen_date = date.fromisoformat(first_seen)
                if len(first_seen) != 10:
                    raise ValueError
                if seen_date > timestamp.date():
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise RequestError("INVALID_FIELD") from exc
    if kind in {"TRANSFER", "MFS_CASHOUT"}:
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            raise RequestError("INVALID_FIELD")
    if kind == "CARD_TXN":
        if not isinstance(event["entry_mode"], str) or event["entry_mode"] not in {"ONLINE", "POS"}:
            raise RequestError("INVALID_FIELD")
        _check_strings(event["merchant"], {"id", "category", "country"})
    if kind == "BENEFICIARY_ADD":
        _check_strings(event["beneficiary"], {"account_id", "bank", "name"})
    if kind == "LOGIN" and not isinstance(event["success"], bool):
        raise RequestError("INVALID_FIELD")
    if kind == "ANALYST_VERDICT":
        if not _is_int(event["ref_seq"]) or event["ref_seq"] <= 0:
            raise RequestError("INVALID_FIELD")
        if not isinstance(event["verdict"], str) or event["verdict"] not in {"FRAUD", "LEGIT"}:
            raise RequestError("INVALID_FIELD")
    if kind == "SESSION_START":
        _check_config(event["config"])
    if kind == "RULES_UPDATE" and not isinstance(event["rules"], dict):
        raise RequestError("INVALID_FIELD")
    return event


def canonical_payload(event: dict) -> str:
    payload = {key: value for key, value in event.items() if key != "received_at"}
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def event_fields(event: dict) -> dict:
    kind = event["type"]
    allowed = ENVELOPE | REQUIRED_FIELDS[kind]
    if kind in {"TRANSFER", "MFS_CASHOUT"}:
        allowed = allowed | {"memo"}
    result = {key: value for key, value in event.items() if key in allowed}
    for key, fields in (
        ("customer", CUSTOMER_FIELDS.keys()),
        ("counterparty", {"account_id", "bank", "name", "first_seen"}),
        ("beneficiary", {"account_id", "bank", "name"}),
        ("merchant", {"id", "category", "country"}),
    ):
        if key in result:
            result[key] = {name: value for name, value in result[key].items() if name in fields}
    return result


def dhaka_date(value: datetime) -> date:
    return value.astimezone(timezone(timedelta(hours=6))).date()
