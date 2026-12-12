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


@pytest.mark.parametrize("sql,dialect", [
    ("select * from duckdb_secrets()", "duckdb"),
    ("select * from duckdb_settings()", "duckdb"),
    ("select current_setting('s3_secret_access_key')", "duckdb"),
    ("select query_to_xml('delete from t', true, true, '')", "postgres"),
    ("select query_to_json('delete from t')", None),
    ("select table_to_xml('t', true, true, '')", "postgres"),
    ("select pg_advisory_lock(1)", "postgres"),
    ("select pg_try_advisory_xact_lock(1)", "postgres"),
    ("select * from pg_stat_activity", "postgres"),
    ("select * from pg_catalog.pg_shadow", "postgres"),
    ("select rolpassword from pg_authid", "postgres"),
    ("select * from PG_SETTINGS", "postgres"),
    ("with recursive t(n) as (select 1 union all select n + 1 from t) select count(*) from t", None),
    ("select * from (select 1) x where exists (select 1 from pg_shadow)", "postgres"),
])
def test_leaky_or_unbounded_selects_refused(sql, dialect):
    with pytest.raises(GuardrailError):
        check_read_only_sql(sql, dialect)


@pytest.mark.parametrize("sql", [
    "select count(*) from orders where created_at > now() - interval '1 day'",
    "with a as (select id from orders), b as (select id from a) select count(*) from b",
    "select o.id, c.name from orders o join customers c on c.id = o.customer_id limit 10",
    "select * from information_schema.columns where table_name = 'orders'",
])
def test_ordinary_diagnostic_queries_still_allowed(sql):
    assert check_read_only_sql(sql) == sql
