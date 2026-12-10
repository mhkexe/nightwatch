import asyncio
import json
import logging
import os
import re
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .compiler import VALID_FACTS, correct_percentage_facts, validate_condition
from .features import FEATURES


MODEL_ID = "gemini-3.5-flash-lite"
logger = logging.getLogger(__name__)
HEDGE_AFTER_SECONDS = 2.0
HARD_TIMEOUT_SECONDS = 6.5
RETRY_BUDGET_SECONDS = 2.5


def _describe_feature(name: str, feature: Any) -> str:
    kinds = "/".join(sorted(feature.event_types))
    parts = [f"{feature.operation}"]
    if feature.value_field:
        parts.append(f"of {feature.value_field}" + (" (distinct)" if feature.distinct else ""))
    parts.append(f"over {kinds} events with the same {feature.key}")
    if feature.filter_field:
        parts.append(f"where {feature.filter_field} {feature.filter_value[0]} {feature.filter_value[1]}")
    if feature.window is not None:
        parts.append(
            f"in the last {feature.window} minutes, "
            + ("including" if feature.include_current else "excluding")
            + " the current event"
        )
    return f"{name}: " + " ".join(parts)


FEATURE_GUIDE = "\n".join(
    _describe_feature(name, feature) for name, feature in sorted(FEATURES.items())
)
BUILTIN_GUIDE = """account.balance: balance the customer could still spend (money-out events)
txn.hour: Dhaka clock hour 0-23 (money-out events)
txn.geo_is_home: whether the event geo equals the customer's home geo
txn.amount_pct_of_monthly_avg: amount as a percentage of the customer's average monthly outgoing amount
counterparty.is_new: whether the payee has never been paid before (boolean)
counterparty.first_seen_days: days since the customer first paid this payee
counterparty.confirmed_fraud: analysts confirmed this payee as a fraudster
counterparty.mins_since_beneficiary_add: full minutes since the payee was added as a beneficiary"""
SYSTEM_PROMPT = f"""Compile the Night Watch rule text into an exact flat AST.
Return nodes in an array where index 0 is the root. A leaf has kind "leaf", a
fact, an operator, and value_json containing the exact JSON encoding of the
literal (for example 1 as "1", the string 7000 as "\\"7000\\"", or true as
"true"). Composite nodes have kind "all", "any", or "not" and child indices.

Use only the operators eq, neq, gt, gte, lt, lte, in, not_in, contains_any,
and is_missing. For is_missing, omit value_json. Values for in, not_in, and
contains_any are JSON arrays. Map "at least" and "or more" to gte, "at most"
and "or less" to lte, "more than" to gt, "less than" to lt, "is" to eq,
"is not equal to" to neq, "is one of" to in, "is none of" to not_in, and
"contains any of these, ignoring case" to contains_any. Negated conditions
use a not node. "None of an empty list" is not_in with value_json "[]",
not a constant: missing facts still do not match. Preserve every quoted literal
in lists, including placeholders for empty strings. An empty string is present.

Use event.<path> for fields on the current event. The event fields are:
event.type, event.amount, event.account_id, event.customer.id,
event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY,
GENERAL), event.customer.age_band (18-25, 26-35, 36-45, 46-59, 60+),
event.customer.account_age_days, event.customer.last_active_days,
event.customer.avg_monthly_out, event.customer.home_geo, event.geo,
event.device_id, event.rail (NPSB, BEFTN, RTGS, INTERNAL), event.memo,
event.counterparty.account_id, event.counterparty.bank,
event.counterparty.name, event.counterparty.first_seen, event.agent_id,
event.card_id, event.merchant.id, event.merchant.category,
event.merchant.country, event.entry_mode (ONLINE, POS), event.biller_category,
event.source, event.source_country, event.success, event.old_device_id,
event.new_device_id, event.method, event.beneficiary.account_id,
event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict.
Never invent a path outside this list. Event fields describe the current event:
"the transfer memo", "the memo", "the amount", "the transfer rail" are
event.memo, event.amount and event.rail. Features and f.* facts are used only
when the text speaks of history ("earlier", "last", "latest", a window in
minutes, "different"); for example f.last_memo is only "the memo on the last
transfer", never plain "the transfer memo". Use exact built-in fact and feature
names from this supported fact list: {", ".join(sorted(VALID_FACTS))}.

Built-in facts:
{BUILTIN_GUIDE}

Features (pick the one whose event types, key, window, aggregate and
current-event inclusion match the text exactly; "earlier" in the text means the
current event is excluded, "including this event" means included):
{FEATURE_GUIDE}

Disambiguate these similarly worded facts exactly:
- The percentage of the customer's average monthly outgoing amount is
  txn.amount_pct_of_monthly_avg, never event.customer.avg_monthly_out.
  The raw average monthly outgoing amount is event.customer.avg_monthly_out.
- Outgoing sums excluding the current event are f.out_sum_15m, f.out_sum_30m,
  f.out_sum_60m, and f.out_sum_90m. The only inclusive outgoing sum is
  f.out_sum_30m_inc. No inclusive 15, 60 or 90 minute sum is defined.
- Latest earlier transfer memo is f.last_memo; latest earlier transfer or MFS
  cash-out memo is f.last_out_memo.
- Distinct account IDs transferring to the same payee: inclusive 15, 30 and
  60 minutes are f.senders_15m, f.cp_senders_30m and f.senders_to_cp_60m;
  exclusive 60 minutes is f.payers_60m.
- Cash-outs of the same account in 10 minutes are f.cashouts_10m; of the same
  customer in 60 minutes are f.cash_count_60m.
- Earlier card payment counts of the same card: 5, 10, 15, 30 minutes are
  f.card_cnt_5m, f.card_count_10m, f.card_txn_15m, f.card_30m; 10 minutes
  with amount at most 100 is f.small_card_10m.
- Earlier outgoing payment counts of the same account: 10, 15, 20, 25 and
  30 minutes are f.out_count_10m, f.out_count_15m, f.out_count_20m,
  f.out_count_25m, f.out_count_30m; 60 minutes is f.out_cnt_60m.
- Failed logins of the same customer: 20, 30, 45, 60 minutes are
  f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m,
  f.failed_logins_60m; 25 minutes is f.failed_25m.
- Largest card amount: 120 minutes including the current event is
  f.card_max_120m; 30 minutes excluding it is f.card_max_30m.
- Minutes since the latest SIM swap, device change, reset, successful login,
  failed login or outgoing payment are respectively f.mins_since_sim_swap,
  f.mins_since_device_change, f.mins_since_reset, f.mins_since_login,
  f.mins_since_fail and f.mins_since_out; minutes since this payee was added
  as beneficiary is counterparty.mins_since_beneficiary_add.

If a metric, field or feature window is not in these lists (for example a
risk score), use unknown.undefined; keep the comparison and any enclosing not.
For outgoing payments from the same account, including transfers, cash-outs,
card payments and bill payments, use the exact count or sum keyword listed
above for the specified window and current-event inclusion.
Never convert a literal to another type: "the number 1" is 1, "the string
\\"7000\\"" is "7000", true and false are booleans. Do not reject mismatched
types; compile them as written. A list of one element is still in or not_in.
Only these six features include the current event: f.agents_90m,
f.card_max_120m, f.cp_senders_30m, f.out_sum_30m_inc, f.senders_15m, and
f.senders_to_cp_60m.

Map approve, hold, and decline to APPROVE, HOLD, and DECLINE. Set freeze only
when the rule says to freeze the account after a decline. Set stop=true when
the rule says not to check further rules, and false when it says to keep
checking the rest. Every double-quoted string in the rule text has been replaced
by a placeholder such as "__S0__". Copy the placeholder exactly as the string
value (inside value_json or list elements); never write the original text."""

QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')


def _mask_literals(text: str) -> tuple[str, list[str]]:
    literals: list[str] = []

    def replace(match: re.Match) -> str:
        literals.append(match.group())
        return f'"__S{len(literals) - 1}__"'

    return QUOTED.sub(replace, text), literals


def _restore_literals(condition: dict[str, Any], literals: list[str]) -> None:
    def restore(value: Any) -> Any:
        if isinstance(value, str):
            found = re.fullmatch(r"__S(\d+)__", value)
            if found is None:
                if "__S" in value:
                    raise ValueError("Unresolved string placeholder")
                return value
            index = int(found.group(1))
            if index >= len(literals):
                raise ValueError("Unknown string placeholder")
            return json.loads(literals[index])
        if isinstance(value, list):
            return [restore(item) for item in value]
        return value

    if "fact" in condition:
        condition["value"] = restore(condition["value"])
        return
    for child in condition.get("all", condition.get("any", [condition.get("not")])):
        _restore_literals(child, literals)


class ConditionNode(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["leaf", "all", "any", "not"]
    children: list[int] = Field(
        default_factory=list,
        description="Child node indices for all, any, or not nodes",
    )
    fact: str | None = Field(default=None, description="Supported fact name")
    op: Literal[
        "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in",
        "contains_any", "is_missing",
    ] | None = Field(default=None, description="Comparison operator for leaf nodes")
    value_json: str | None = Field(
        default=None,
        description="Exact JSON encoding of the comparison literal",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_missing_value(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("op") == "is_missing":
            data = dict(data)
            data.pop("value", None)
            data["value_json"] = None
        return data


class CompiledRuleFlat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    nodes: list[ConditionNode] = Field(
        min_length=1,
        description="Flattened condition tree; index 0 is the root",
    )
    decision: Literal["APPROVE", "HOLD", "DECLINE"]
    reason: Literal[
        "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
    ]
    freeze: bool = False
    stop: bool


def _normalize_fact(fact: str | None) -> str:
    if fact in VALID_FACTS:
        return fact
    return "unknown.undefined"


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _build_tree(nodes: list[ConditionNode]) -> dict[str, Any]:
    active: set[int] = set()
    visited: set[int] = set()

    def build(index: int, depth: int) -> dict[str, Any]:
        if depth > 5 or index < 0 or index >= len(nodes):
            raise ValueError("Invalid condition tree depth or index")
        if index in active:
            raise ValueError("Cycle detected in condition tree")
        if index in visited:
            raise ValueError("Condition tree reuses a node")
        active.add(index)
        visited.add(index)
        node = nodes[index]
        try:
            if node.kind == "leaf":
                if node.children or node.fact is None or node.op is None:
                    raise ValueError("Invalid leaf node")
                if node.op == "is_missing":
                    value = None
                else:
                    if not isinstance(node.value_json, str):
                        raise ValueError(f"Leaf operator {node.op} requires a string value_json")
                    try:
                        value = json.loads(node.value_json, parse_constant=_reject_json_constant)
                    except json.JSONDecodeError:
                        value = node.value_json
                return {
                    "fact": _normalize_fact(node.fact),
                    "op": node.op,
                    "value": value,
                }

            if node.fact is not None or node.op is not None or node.value_json is not None:
                raise ValueError("Composite node contains leaf fields")
            if node.kind == "not":
                if len(node.children) != 1:
                    raise ValueError("'not' node must have exactly one child")
                return {"not": build(node.children[0], depth + 1)}
            return {node.kind: [build(child, depth + 1) for child in node.children]}
        finally:
            active.remove(index)

    tree = build(0, 0)
    if len(visited) != len(nodes):
        raise ValueError("Condition tree contains unreachable nodes")
    if not validate_condition(tree):
        raise ValueError("Invalid condition tree")
    return tree


class GeminiRuleCompiler:
    def __init__(self) -> None:
        self._client: genai.Client | None = None
        self._cache: dict[str, dict[str, Any]] = {}
        self._inflight: dict[str, asyncio.Lock] = {}
        self._semaphore = asyncio.Semaphore(10)

    def _get_client(self) -> genai.Client:
        if self._client is not None:
            return self._client

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
        location = os.getenv("GOOGLE_CLOUD_LOCATION", "global").strip() or "global"
        http_options = types.HttpOptions(
            api_version="v1",
            timeout=6500,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        if api_key:
            self._client = genai.Client(api_key=api_key, http_options=http_options)
        elif project:
            self._client = genai.Client(
                enterprise=True,
                project=project,
                location=location,
                http_options=http_options,
            )
        else:
            raise RuntimeError(
                "Gemini rule compilation requires GOOGLE_CLOUD_PROJECT with ADC "
                "or GEMINI_API_KEY"
            )
        return self._client

    async def warm_up(self) -> None:
        """Pay client, credential and TLS setup costs before the first real rule."""
        try:
            client = self._get_client()
            await asyncio.wait_for(
                self._generate_content(
                    client,
                    model=MODEL_ID,
                    contents="Reply with OK.",
                    config=types.GenerateContentConfig(
                        thinking_config=types.ThinkingConfig(
                            thinking_level=types.ThinkingLevel.MINIMAL,
                        ),
                    ),
                ),
                timeout=HARD_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("Gemini warm-up failed: %r", exc)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aio.aclose()
            self._client = None

    async def compile_rule(
        self, rule_id: str, priority: int, enabled: bool, text: str,
    ) -> dict[str, Any]:
        return await asyncio.wait_for(
            self._compile_rule(rule_id, priority, enabled, text),
            timeout=HARD_TIMEOUT_SECONDS,
        )

    async def _compile_rule(
        self, rule_id: str, priority: int, enabled: bool, text: str,
    ) -> dict[str, Any]:
        if text in self._cache:
            return self._with_metadata(self._cache[text], rule_id, priority, enabled)

        lock = self._inflight.setdefault(text, asyncio.Lock())
        async with lock:
            if text in self._cache:
                return self._with_metadata(self._cache[text], rule_id, priority, enabled)

            client = self._get_client()
            started = asyncio.get_running_loop().time()
            masked, literals = _mask_literals(text)
            for attempt in range(2):
                response = await self._generate_hedged(client, masked)
                try:
                    if not response.text:
                        raise ValueError("Gemini returned an empty rule compilation")
                    parsed = CompiledRuleFlat.model_validate_json(response.text)
                    when = _build_tree(parsed.nodes)
                    _restore_literals(when, literals)
                    correct_percentage_facts(text, when)
                    break
                except ValueError:
                    elapsed = asyncio.get_running_loop().time() - started
                    if attempt == 1 or elapsed > RETRY_BUDGET_SECONDS:
                        raise
            compiled = {
                "when": when,
                "then": {
                    "decision": parsed.decision,
                    "reason": parsed.reason,
                    "freeze": parsed.freeze if parsed.decision == "DECLINE" else False,
                },
                "stop": parsed.stop,
            }
            self._cache[text] = compiled
            return self._with_metadata(compiled, rule_id, priority, enabled)

    async def _generate_content(self, client: genai.Client, **kwargs: Any) -> Any:
        async with self._semaphore:
            return await client.aio.models.generate_content(**kwargs)

    async def _generate_hedged(self, client: genai.Client, text: str) -> Any:
        """Start a second identical call if the first is slow; first success wins."""
        def start() -> asyncio.Task:
            return asyncio.ensure_future(self._generate_content(
                client,
                model=MODEL_ID,
                contents=f"Compile this rule text:\n{text}",
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0,
                    response_schema=CompiledRuleFlat,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.MINIMAL,
                    ),
                ),
            ))

        loop = asyncio.get_running_loop()
        deadline = loop.time() + HARD_TIMEOUT_SECONDS
        tasks = [start()]
        hedged = False
        last_error: BaseException | None = None
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("Gemini rule compilation timed out")
                wait = remaining if hedged else min(remaining, HEDGE_AFTER_SECONDS)
                done, _ = await asyncio.wait(
                    tasks, timeout=wait, return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    tasks.remove(task)
                    if task.exception() is None:
                        return task.result()
                    last_error = task.exception()
                if not hedged:
                    hedged = True
                    tasks.append(start())
                elif not tasks:
                    raise last_error
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _with_metadata(
        compiled: dict[str, Any], rule_id: str, priority: int, enabled: bool,
    ) -> dict[str, Any]:
        return {
            **compiled,
            "id": rule_id,
            "priority": priority,
            "enabled": enabled,
        }
