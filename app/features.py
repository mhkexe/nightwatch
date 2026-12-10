from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .models import MONEY_OUT, dhaka_date, parse_timestamp


@dataclass(frozen=True)
class Feature:
    event_types: frozenset[str]
    key: str
    past_key: str | None
    window: int | None
    include_current: bool = False
    operation: str = "count"
    value_field: str | None = None
    filter_field: str | None = None
    filter_value: Any = None
    distinct: bool = False


OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def _feature_table() -> dict[str, Feature]:
    table: dict[str, Feature] = {}

    def add(
        name: str,
        types: set[str],
        key: str,
        past_key: str | None = None,
        window: int | None = None,
        *,
        include: bool = False,
        operation: str = "count",
        value: str | None = None,
        filter_field: str | None = None,
        filter_value: Any = None,
        distinct: bool = False,
    ) -> None:
        table[name] = Feature(
            frozenset(types), key, past_key or key, window, include,
            operation, value, filter_field, filter_value, distinct,
        )

    add("f.agents_90m", {"MFS_CASHOUT"}, "account_id", window=90, include=True,
        value="agent_id", distinct=True)
    add("f.bills_20m", {"BILL_PAY"}, "account_id", window=20)
    for name, window in (("f.card_30m", 30), ("f.card_cnt_5m", 5),
                         ("f.card_count_10m", 10), ("f.card_txn_15m", 15)):
        add(name, {"CARD_TXN"}, "card_id", window=window)
    add("f.card_max_120m", {"CARD_TXN"}, "card_id", window=120, include=True,
        operation="max", value="amount")
    add("f.card_max_30m", {"CARD_TXN"}, "card_id", window=30,
        operation="max", value="amount")
    add("f.cash_count_60m", {"MFS_CASHOUT"}, "customer.id", window=60)
    add("f.cash_max_45m", {"MFS_CASHOUT"}, "account_id", window=45,
        operation="max", value="amount")
    add("f.cashouts_10m", {"MFS_CASHOUT"}, "account_id", window=10)
    add("f.cp_senders_30m", {"TRANSFER"}, "counterparty.account_id", "counterparty.account_id",
        30, include=True, value="account_id", distinct=True)
    add("f.cust_amt_60m", {"TRANSFER", "LOGIN"}, "customer.id", window=60,
        operation="sum", value="amount")
    add("f.dev_big_60m", {"TRANSFER", "MFS_CASHOUT"}, "device_id", window=60,
        filter_field="amount", filter_value=("gte", 10000))
    add("f.dev_fail_30m", {"LOGIN"}, "device_id", window=30,
        filter_field="success", filter_value=("eq", False))
    add("f.dev_people_60m", {"LOGIN", "TRANSFER"}, "device_id", window=60,
        value="customer.id", distinct=True)
    add("f.devices_60m", {"LOGIN"}, "customer.id", window=60,
        value="device_id", distinct=True)
    add("f.failed_25m", {"LOGIN"}, "customer.id", window=25,
        filter_field="success", filter_value=("eq", False))
    for window in (20, 30, 45, 60):
        add(f"f.failed_logins_{window}m", {"LOGIN"}, "customer.id", window=window,
            filter_field="success", filter_value=("eq", False))
    add("f.last_memo", {"TRANSFER"}, "account_id", operation="latest", value="memo")
    add("f.last_out_memo", {"TRANSFER", "MFS_CASHOUT"}, "account_id",
        operation="latest", value="memo")
    add("f.last_reset_method", {"PASSWORD_RESET"}, "customer.id",
        operation="latest", value="method")
    for name, types, key, filt in (
        ("f.mins_since_device_change", {"DEVICE_CHANGE"}, "customer.id", None),
        ("f.mins_since_fail", {"LOGIN"}, "customer.id", ("success", False)),
        ("f.mins_since_login", {"LOGIN"}, "customer.id", ("success", True)),
        ("f.mins_since_out", OUT, "account_id", None),
        ("f.mins_since_reset", {"PASSWORD_RESET"}, "customer.id", None),
        ("f.mins_since_sim_swap", {"SIM_SWAP"}, "customer.id", None),
    ):
        add(name, types, key, operation="minutes", filter_field=filt[0] if filt else None,
            filter_value=("eq", filt[1]) if filt else None)
    add("f.new_device", {"DEVICE_CHANGE"}, "customer.id",
        operation="latest", value="new_device_id")
    add("f.out_cnt_60m", OUT, "account_id", window=60)
    for window in (10, 15, 20, 25, 30):
        add(f"f.out_count_{window}m", OUT, "account_id", window=window)
    add("f.out_new_sum_90m", {"TRANSFER"}, "account_id", window=90,
        operation="sum", value="amount", filter_field="counterparty.first_seen",
        filter_value=("missing", None))
    add("f.out_sum_30m_inc", OUT, "account_id", window=30, include=True,
        operation="sum", value="amount")
    for window in (15, 30, 60, 90):
        add(f"f.out_sum_{window}m", OUT, "account_id", window=window,
            operation="sum", value="amount")
    add("f.payers_60m", {"TRANSFER"}, "counterparty.account_id",
        "counterparty.account_id", 60, value="account_id", distinct=True)
    add("f.senders_15m", {"TRANSFER"}, "counterparty.account_id",
        "counterparty.account_id", 15, include=True, value="account_id", distinct=True)
    add("f.senders_to_cp_60m", {"TRANSFER"}, "counterparty.account_id",
        "counterparty.account_id", 60, include=True, value="account_id", distinct=True)
    add("f.small_card_10m", {"CARD_TXN"}, "card_id", window=10,
        filter_field="amount", filter_value=("lte", 100))
    add("f.tr_max_60m", {"TRANSFER"}, "account_id", window=60,
        operation="max", value="amount")
    return table


FEATURES = _feature_table()


def get_path(obj: dict, path: str | None) -> Any:
    if path is None:
        return None
    value: Any = obj
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _typed(value: Any) -> tuple[type, Any]:
    return type(value), value


def _filter_matches(event: dict, spec: Feature) -> bool:
    if spec.filter_field is None:
        return True
    value = get_path(event, spec.filter_field)
    op, expected = spec.filter_value
    if op == "missing":
        return value is None
    if value is None or type(value) is not type(expected):
        return False
    if op == "gte":
        return type(value) is int and value >= expected
    if op == "lte":
        return type(value) is int and value <= expected
    return value == expected


def compute_feature(name: str, current: dict, history: list[dict]) -> Any:
    spec = FEATURES.get(name)
    if spec is None:
        return None
    current_key = get_path(current, spec.key)
    if current_key is None:
        return None
    current_ts = parse_timestamp(current["ts"])
    cutoff = current_ts - timedelta(minutes=spec.window or 0)
    candidates = list(history)
    if spec.include_current:
        candidates.append(current)
    matching = []
    for event in candidates:
        if event.get("type") not in spec.event_types:
            continue
        if _typed(get_path(event, spec.past_key)) != _typed(current_key):
            continue
        timestamp = parse_timestamp(event["ts"])
        if spec.window is not None and not (cutoff <= timestamp <= current_ts):
            continue
        if not _filter_matches(event, spec):
            continue
        matching.append(event)

    if spec.operation == "latest":
        if not matching:
            return None
        return get_path(matching[-1], spec.value_field)
    if spec.operation == "minutes":
        if not matching:
            return None
        delta = current_ts - parse_timestamp(matching[-1]["ts"])
        return int(delta.total_seconds() // 60)
    if spec.operation == "sum":
        return sum(
            value for event in matching
            if type(value := get_path(event, spec.value_field)) is int
        )
    if spec.operation == "max":
        values = [
            value for event in matching
            if type(value := get_path(event, spec.value_field)) is int
        ]
        return max(values) if values else None
    if spec.distinct:
        values = [get_path(event, spec.value_field) for event in matching]
        return len({_typed(value) for value in values if value is not None})
    return len(matching)


def compute_facts(references: list[str], event: dict, history: list[dict],
                  balance: int, confirmed_fraud: set[Any],
                  beneficiary_adds: list[dict]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    timestamp = parse_timestamp(event["ts"])
    kind = event["type"]
    for name in references:
        if name.startswith("event."):
            facts[name] = get_path(event, name[len("event."):])
        elif name in FEATURES:
            facts[name] = compute_feature(name, event, history)
        elif name == "account.balance":
            facts[name] = balance if kind in MONEY_OUT else None
        elif name == "txn.hour":
            facts[name] = timestamp.hour if kind in MONEY_OUT else None
        elif name == "txn.geo_is_home":
            geo = event.get("geo")
            home = get_path(event, "customer.home_geo")
            facts[name] = (
                geo == home
                if kind in {"TRANSFER", "MFS_CASHOUT"} and geo is not None
                else None
            )
        elif name == "txn.amount_pct_of_monthly_avg":
            avg = get_path(event, "customer.avg_monthly_out")
            facts[name] = (
                event["amount"] * 100 // max(1, avg)
                if kind in MONEY_OUT and type(avg) is int and "amount" in event else None
            )
        elif name == "counterparty.is_new":
            facts[name] = (
                event["counterparty"].get("first_seen") is None
                if kind == "TRANSFER"
                else None
            )
        elif name == "counterparty.first_seen_days":
            first_seen = event.get("counterparty", {}).get("first_seen")
            if kind == "TRANSFER" and first_seen is not None:
                facts[name] = (dhaka_date(timestamp) - date.fromisoformat(first_seen)).days
            else:
                facts[name] = None
        elif name == "counterparty.confirmed_fraud":
            cp = event.get("counterparty", {}).get("account_id")
            facts[name] = cp in confirmed_fraud if kind == "TRANSFER" else None
        elif name == "counterparty.mins_since_beneficiary_add":
            cp = event.get("counterparty", {}).get("account_id")
            customer_id = get_path(event, "customer.id")
            candidates = [
                prior for prior in beneficiary_adds
                if prior.get("type") == "BENEFICIARY_ADD"
                and prior.get("customer", {}).get("id") == customer_id
                and prior.get("beneficiary", {}).get("account_id") == cp
                and parse_timestamp(prior["ts"]) <= timestamp
            ]
            facts[name] = (
                int((timestamp - parse_timestamp(candidates[-1]["ts"])).total_seconds() // 60)
                if kind == "TRANSFER" and candidates else None
            )
    return facts
