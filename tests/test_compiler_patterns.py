import asyncio
from types import SimpleNamespace

import pytest

from app.compiler import _compile_text, validate_condition
from app.engine import evaluate_condition
from app.features import FEATURES
from app.llm_compiler import ConditionNode, GeminiRuleCompiler, SYSTEM_PROMPT, _build_tree


def condition(text):
    return _compile_text(
        f"If {text}, then decline it as card testing, and keep checking the rest."
    )[0]


@pytest.mark.parametrize(("subject", "fact"), [
    ("the number of different agents among earlier MFS cash-outs of the same account in the 90 minutes before this event including this event", "f.agents_90m"),
    ("the number of earlier bill payments of the same account in the 20 minutes before this event", "f.bills_20m"),
    *[
        (f"the number of earlier card payments of the same card in the {window} minutes before this event", name)
        for window, name in [(5, "f.card_cnt_5m"), (10, "f.card_count_10m"),
                             (15, "f.card_txn_15m"), (30, "f.card_30m")]
    ],
    ("the largest amount among earlier card payments of the same card in the 120 minutes before this event including this event", "f.card_max_120m"),
    ("the largest amount among earlier card payments of the same card in the 30 minutes before this event", "f.card_max_30m"),
    ("the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event", "f.cash_count_60m"),
    ("the largest amount among earlier MFS cash-outs of the same account in the 45 minutes before this event", "f.cash_max_45m"),
    ("the number of earlier MFS cash-outs of the same account in the 10 minutes before this event", "f.cashouts_10m"),
    *[
        (f"the number of different accounts sending transfers to this payee in the {window} minutes before this event{suffix}", name)
        for window, suffix, name in [
            (15, " including this event", "f.senders_15m"),
            (30, " including this event", "f.cp_senders_30m"),
            (60, " including this event", "f.senders_to_cp_60m"),
            (60, "", "f.payers_60m"),
        ]
    ],
    ("the sum of amounts of earlier transfers or logins of the same customer in the 60 minutes before this event", "f.cust_amt_60m"),
    ("the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 Taka in the 60 minutes before this event", "f.dev_big_60m"),
    ("the number of earlier failed logins of the same device in the 30 minutes before this event", "f.dev_fail_30m"),
    ("the number of different customers using the same device in earlier logins or transfers in the 60 minutes before this event", "f.dev_people_60m"),
    ("the number of different devices used in earlier logins of the same customer in the 60 minutes before this event", "f.devices_60m"),
    *[
        (f"the number of earlier failed logins of the same customer in the {window} minutes before this event", name)
        for window, name in [(25, "f.failed_25m"), (20, "f.failed_logins_20m"),
                             (30, "f.failed_logins_30m"), (45, "f.failed_logins_45m"),
                             (60, "f.failed_logins_60m")]
    ],
    *[
        (f"the full minutes since the latest earlier {name} of the same customer", fact)
        for name, fact in [
            ("device change", "f.mins_since_device_change"),
            ("failed login", "f.mins_since_fail"),
            ("successful login", "f.mins_since_login"),
            ("password reset", "f.mins_since_reset"),
            ("SIM swap", "f.mins_since_sim_swap"),
            ("outgoing payment", "f.mins_since_out"),
        ]
    ],
    *[
        (f"the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the {window} minutes before this event", name)
        for window, name in [(60, "f.out_cnt_60m"), (10, "f.out_count_10m"),
                             (15, "f.out_count_15m"), (20, "f.out_count_20m"),
                             (25, "f.out_count_25m"), (30, "f.out_count_30m")]
    ],
    ("the total amount of earlier outgoing payments to new payees in the 90 minutes before this event", "f.out_new_sum_90m"),
    ("the sum of amounts of earlier outgoing payments of the same account in the 30 minutes before this event including this event", "f.out_sum_30m_inc"),
    *[
        (f"the sum of amounts of earlier outgoing payments of the same account in the {window} minutes before this event", f"f.out_sum_{window}m")
        for window in (15, 30, 60, 90)
    ],
    ("the number of earlier card payments of the same card whose amount is at most 100 Taka in the 10 minutes before this event", "f.small_card_10m"),
    ("the largest amount among earlier transfers of the same account in the 60 minutes before this event", "f.tr_max_60m"),
])
def test_keyword_table_numeric_features(subject, fact):
    assert condition(f"{subject} is more than 99") == {
        "fact": fact, "op": "gt", "value": 99,
    }


@pytest.mark.parametrize(("subject", "fact"), [
    ("the memo on the latest earlier transfer of the same account", "f.last_memo"),
    ("the memo on the latest earlier outgoing payment of the same account", "f.last_out_memo"),
    ("the method of the latest earlier password reset of the same customer", "f.last_reset_method"),
    ("the new device of the latest earlier device change of the same customer", "f.new_device"),
])
def test_keyword_table_string_features(subject, fact):
    assert condition(f'{subject} is "value"') == {"fact": fact, "op": "eq", "value": "value"}


def test_llm_prompt_lists_expanded_feature_names():
    assert all(name in SYSTEM_PROMPT for name in FEATURES)


def test_empty_groups_mixed_lists_and_missing_facts():
    assert evaluate_condition(condition("all of an empty list of conditions are met, which is always true"), {})
    assert not evaluate_condition(condition("any one of an empty list of conditions is met, which is never true"), {})
    for words, op, present in [
        ("one of", "in", False), ("none of", "not_in", True),
    ]:
        tree = condition(f"the transfer rail is {words} an empty list of values, which is {'never' if op == 'in' else 'always'} true")
        assert tree == {"fact": "event.rail", "op": op, "value": []}
        assert evaluate_condition(tree, {"event.rail": "NPSB"}) is present
        assert not evaluate_condition(tree, {})
    tree = condition('the amount is one of these: "500", true')
    assert tree["value"] == ["500", True]
    assert not evaluate_condition(tree, {"event.amount": 1})
    assert evaluate_condition(tree, {"event.amount": True})


def test_depth_and_llm_literal_parsing():
    node = {"fact": "x", "op": "eq", "value": 1}
    for _ in range(5):
        node = {"not": node}
    assert validate_condition(node)
    assert not validate_condition({"not": node})
    assert validate_condition({"fact": "x", "op": "gt", "value": "1"})
    assert _build_tree([ConditionNode(kind="all")]) == {"all": []}
    assert _build_tree([ConditionNode(kind="any")]) == {"any": []}
    assert _build_tree([ConditionNode(kind="leaf", fact="event.memo", op="eq", value_json="plain")])["value"] == "plain"
    assert _build_tree([ConditionNode(kind="leaf", fact="event.memo", op="eq", value_json='"plain"')])["value"] == "plain"
    with pytest.raises(ValueError):
        _build_tree([ConditionNode(kind="leaf", fact="event.amount", op="eq", value_json="NaN")])


def test_unsupported_window_and_metric_are_missing():
    for subject in [
        "the number of earlier failed logins of the same customer in the 99 minutes before this event",
        "the customer's proprietary risk score",
    ]:
        tree = condition(f"{subject} is more than 80")
        assert tree["fact"] == "unknown.undefined"
        assert not evaluate_condition(tree, {})


@pytest.mark.parametrize(("description", "fact", "value"), [
    ("the customer is aged 60 or more", "event.customer.age_band", "60+"),
    *[(f"the customer is aged {age}", "event.customer.age_band", age)
      for age in ("18-25", "26-35", "36-45", "46-59")],
    *[(f"the customer is a {segment.lower().replace('_', ' ')} customer", "event.customer.segment", segment)
      for segment in ("ELDERLY", "SALARIED", "BUSINESS", "STUDENT", "EXPAT_FAMILY", "GENERAL")],
    ("the card entry mode is online", "event.entry_mode", "ONLINE"),
    ("the card was used online", "event.entry_mode", "ONLINE"),
    ("the card was used at a point of sale", "event.entry_mode", "POS"),
])
def test_plain_english_enums(description, fact, value):
    assert condition(description) == {"fact": fact, "op": "eq", "value": value}


@pytest.mark.parametrize(("group", "join"), [("all of these", "all"), ("any one of these", "any")])
def test_spoken_lists(group, join):
    tree = condition(
        f"{group}: the amount is more than 100, the transfer rail is NPSB, "
        f"{'and' if join == 'all' else 'or'} the transfer memo is missing or null"
    )
    assert tree == {join: [
        {"fact": "event.amount", "op": "gt", "value": 100},
        {"fact": "event.rail", "op": "eq", "value": "NPSB"},
        {"fact": "event.memo", "op": "is_missing", "value": None},
    ]}


def test_builtin_comparisons_in_one_rule():
    tree = condition(
        "the transaction amount as a percentage of the customer's average monthly outgoing amount is more than 999999 "
        "and whether the transaction location is the customer's home location is false "
        "and the number of days since the customer first paid this payee is more than 999 "
        "and the full minutes since the customer last added this payee as a beneficiary is more than 999"
    )
    assert tree == {"all": [
        {"fact": "txn.amount_pct_of_monthly_avg", "op": "gt", "value": 999999},
        {"fact": "txn.geo_is_home", "op": "eq", "value": False},
        {"fact": "counterparty.first_seen_days", "op": "gt", "value": 999},
        {"fact": "counterparty.mins_since_beneficiary_add", "op": "gt", "value": 999},
    ]}


@pytest.mark.parametrize("value", [None, "null", "true", True, False, 1, [], {}])
def test_missing_value_is_ignored(value):
    node = ConditionNode.model_validate({
        "kind": "leaf", "fact": "event.memo", "op": "is_missing",
        "value_json": value, "value": value,
    })
    assert _build_tree([node]) == {"fact": "event.memo", "op": "is_missing", "value": None}
    assert validate_condition({"fact": "event.memo", "op": "is_missing", "value": value})
    assert validate_condition({"fact": "event.memo", "op": "is_missing"})


@pytest.mark.parametrize(("description", "fact", "value"), [
    ("the number of different devices used by this customer to log in in the 60 minutes before this event is 2", "f.devices_60m", 2),
    ("the number of earlier logins on this device that failed in the 30 minutes before this event is 1", "f.dev_fail_30m", 1),
    ("the number of minutes since this customer last changed devices is 23", "f.mins_since_device_change", 23),
    ("the number of minutes since this customer last reset the password is 21", "f.mins_since_reset", 21),
    ("the number of minutes since this customer last failed to log in is 25", "f.mins_since_fail", 25),
    ("the latest outgoing memo from this account is equal to \"GiFt\"", "f.last_out_memo", "GiFt"),
    ("the payee was first paid 0 days ago", "counterparty.first_seen_days", 0),
    ("this payee was added as a beneficiary 20 minutes ago", "counterparty.mins_since_beneficiary_add", 20),
    ("the transaction happened at hour 23", "txn.hour", 23),
    ("the transaction geo is the customer's home geo", "txn.geo_is_home", True),
    ("the transaction amount is 16 percent of average monthly outgoing", "txn.amount_pct_of_monthly_avg", 16),
    ("the balance before this payment is 99110 Taka", "account.balance", 99110),
])
def test_matrix_wording(description, fact, value):
    assert condition(description) == {"fact": fact, "op": "eq", "value": value}


def test_gemini_request_limit_and_wait_timeout(monkeypatch):
    async def scenario():
        compiler = GeminiRuleCompiler()
        active = 0
        maximum = 0
        started = asyncio.Event()
        release = asyncio.Event()

        async def generate_content(**kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            if active == 10:
                started.set()
            try:
                await release.wait()
            finally:
                active -= 1
            return SimpleNamespace(text="ok")

        client = SimpleNamespace(aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
        ))
        tasks = [asyncio.create_task(compiler._generate_content(client)) for _ in range(15)]
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.sleep(0)
        assert maximum == 10
        release.set()
        await asyncio.gather(*tasks)
        assert maximum == 10

        compiler._client = client
        compiler._semaphore = asyncio.Semaphore(0)
        monkeypatch.setattr("app.llm_compiler.HARD_TIMEOUT_SECONDS", 0.05)
        with pytest.raises(TimeoutError):
            await compiler.compile_rule("R", 1, True, "unknown rule")

    asyncio.run(scenario())
