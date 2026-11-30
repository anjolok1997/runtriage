import pytest

from runtriage.models import FailedNode, FailureType, RunContext
from runtriage.rules import diagnose, match_message


@pytest.mark.parametrize("message, ftype, column", [
    ('Binder Error: Referenced column "customer_id" not found in FROM clause!', FailureType.MISSING_COLUMN, "customer_id"),
    ('Binder Error: Table "src" does not have a column named "customer_id"', FailureType.MISSING_COLUMN, "customer_id"),
    ('column "cust_id" does not exist', FailureType.MISSING_COLUMN, "cust_id"),
    ("Unrecognized name: order_total at [3:5]", FailureType.MISSING_COLUMN, "order_total"),
    ("SQL compilation error: invalid identifier 'O.AMOUNT'", FailureType.MISSING_COLUMN, "AMOUNT"),
    ("Could not convert string 'N/A' to INT32", FailureType.TYPE_MISMATCH, None),
    ("Could not convert string 'N/A' to INT32 when casting from source column amount_cents", FailureType.TYPE_MISMATCH, "amount_cents"),
    ('relation "analytics.stg_orders" does not exist', FailureType.MISSING_RELATION, None),
    ("permission denied for schema raw", FailureType.PERMISSION_DENIED, None),
])
def test_signatures_across_adapters(message, ftype, column):
    hit = match_message(message)
    assert hit is not None
    sig, groups = hit
    assert sig.failure_type == ftype
    if column:
        assert groups["column"] == column


# Signatures the cases above do not exercise. Each string is one an engine or runtime actually raises.
@pytest.mark.parametrize("message, ftype, group, needs_agent", [
    (
        "Code: 47. DB::Exception: Missing columns: 'user_id' while processing query: "
        "'SELECT user_id FROM events', required columns: 'user_id', maybe you meant: ['event_id']. (UNKNOWN_IDENTIFIER)",
        FailureType.MISSING_COLUMN, ("column", "user_id"), False,
    ),
    (
        'Catalog Error: Table with name stg_orders does not exist!\nDid you mean "main.orders"?',
        FailureType.MISSING_RELATION, ("relation", "stg_orders"), False,
    ),
    (
        "404 Not found: Table my-project:analytics.stg_payments was not found in location US",
        FailureType.MISSING_RELATION, ("relation", "my-project:analytics.stg_payments"), False,
    ),
    (
        'ERROR:  invalid input syntax for type integer: "12.50"',
        FailureType.TYPE_MISMATCH, ("type", "integer"), False,
    ),
    (
        "Error while reading data, error message: JSON parsing error in row starting at position 0: Bad int64 value: N/A",
        FailureType.TYPE_MISMATCH, ("type", "int64"), False,
    ),
    (
        'ERROR:  out of memory\nDETAIL:  Failed on request of size 16777216 in memory context "HashBatchContext".',
        FailureType.OUT_OF_MEMORY, None, False,
    ),
    (
        "json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)",
        FailureType.BAD_PAYLOAD, None, True,
    ),
])
def test_remaining_signatures_match_real_errors(message, ftype, group, needs_agent):
    hit = match_message(message)
    assert hit is not None, message
    sig, groups = hit
    assert sig.failure_type == ftype
    assert sig.needs_agent is needs_agent
    if group:
        assert groups[group[0]] == group[1]
    node = FailedNode("model.p.orders", "orders", "model", "error", message)
    [d] = diagnose(RunContext(project_dir=".", failed=[node], root_failures=[node]))
    assert d.failure_type == ftype and d.needs_agent is needs_agent
    if group and group[0] == "column":
        assert d.column == group[1]


def test_unknown_message_escalates_to_agent():
    node = FailedNode("model.p.m", "m", "model", "error", "Something odd happened")
    ctx = RunContext(project_dir=".", failed=[node], root_failures=[node])
    [d] = diagnose(ctx)
    assert d.failure_type == FailureType.UNKNOWN
    assert d.needs_agent


def test_failing_unique_test_is_a_symptom():
    node = FailedNode("test.p.unique_x_id", "unique_x_id", "test", "fail", "Got 5 results",
                      attached_model="model.p.x", test_name="unique", column="id", failures=5)
    ctx = RunContext(project_dir=".", failed=[node], root_failures=[node], skipped=["model.p.y"])
    [d] = diagnose(ctx)
    assert d.failure_type == FailureType.SOURCE_DATA_DUPLICATES
    assert d.needs_agent and d.model == "x" and d.related_failures == ["model.p.y"]


def test_parse_error_finds_model_and_missing_ref():
    text = ("Compilation Error\n  Model 'model.shop.orders' (models/marts/orders.sql) depends on a node "
            "named 'stg_payments' which was not found")
    [d] = diagnose(RunContext(project_dir=".", parse_error=text))
    assert d.failure_type == FailureType.MISSING_RELATION
    assert d.model == "orders"
