import pytest

from runtriage.lineage import find_root_failures
from runtriage.guardrails import Budget, GuardrailError, check_read_only_sql
from runtriage.knowledge import BM25Index, Chunk
from runtriage.models import FailedNode


@pytest.mark.parametrize("sql", [
    "select * from orders",
    "with a as (select 1) select * from a",
    "select 1 union all select 2",
])
def test_read_only_allowed(sql):
    assert check_read_only_sql(sql) == sql


@pytest.mark.parametrize("sql", [
    "delete from orders",
    "drop table orders",
    "insert into orders select * from x",
    "select 1; drop table orders",
    "create table x as select 1",
])
def test_writes_refused(sql):
    with pytest.raises(GuardrailError):
        check_read_only_sql(sql)


def test_step_cap():
    b = Budget(max_steps=2)
    b.step()
    b.step()
    with pytest.raises(GuardrailError):
        b.step()


def test_cascade_keeps_only_the_root():
    up = FailedNode("test.p.unique_stg_id", "unique_stg_id", "test", "fail", "", attached_model="model.p.stg")
    down = FailedNode("test.p.unique_mart_id", "unique_mart_id", "test", "fail", "", attached_model="model.p.mart")
    parents = {"model.p.mart": ["model.p.stg"], "model.p.stg": ["seed.p.raw"]}
    assert find_root_failures([up, down], parents) == [up]


def test_bm25_finds_exact_names_and_returns_nothing_when_irrelevant():
    idx = BM25Index([
        Chunk("a", "incident", "stg_orders failed: column customer_id renamed to cust_id", "a.md"),
        Chunk("b", "incident", "payments amount had text values", "b.md"),
    ])
    hits = idx.search("customer_id not found in stg_orders")
    assert hits and hits[0][0].id == "a"
    assert idx.search("kubernetes pod eviction") == []
