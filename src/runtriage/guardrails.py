"""Guardrails every tool call passes through. The model cannot skip this layer."""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp


class GuardrailError(Exception):
    """Raised when a tool call is refused. The message is returned to the model."""


READ_ONLY_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
# Statements that may not appear anywhere in the tree, including inside a CTE or subquery.
# Into is `SELECT ... INTO new_table` (a write in Postgres and SQL Server); Lock is FOR UPDATE / FOR SHARE.
FORBIDDEN = tuple(getattr(exp, name) for name in (
    "Insert", "Update", "Delete", "Drop", "Create", "Alter", "Merge", "Command", "Into", "Lock", "Copy",
    "Pragma", "Set", "Use", "Attach", "Detach", "Grant", "TruncateTable", "Transaction", "Commit", "Rollback",
    "Kill") if hasattr(exp, name))

# A SELECT can still call functions that read files, open connections, sleep or change state.
# This list is a second line of defence, never the only one: the real control is a database
# role that can only read the tables the agent needs (see docs/SECURITY_REVIEW.md).
DENIED_FUNCTIONS = frozenset("""
    read_csv read_csv_auto read_json read_json_auto read_ndjson read_ndjson_auto read_parquet read_text read_blob
    parquet_scan csv_scan json_scan parquet_metadata parquet_schema sniff_csv glob delta_scan iceberg_scan
    query query_table sqlite_scan postgres_scan mysql_scan http_get http_post getenv
    pg_read_file pg_read_binary_file pg_ls_dir pg_ls_logdir pg_ls_waldir pg_ls_tmpdir pg_stat_file
    lo_import lo_export lo_get lo_put lo_create lo_unlink
    pg_sleep pg_sleep_for pg_sleep_until pg_terminate_backend pg_cancel_backend pg_reload_conf
    pg_rotate_logfile pg_switch_wal pg_create_restore_point set_config
    nextval setval dblink dblink_exec dblink_connect dblink_send_query
    load_extension readfile writefile fts3_tokenizer
    sleep benchmark load_file sys_exec sys_eval
    xp_cmdshell xp_dirtree xp_fileexist openrowset opendatasource openquery
    duckdb_secrets duckdb_settings duckdb_extensions current_setting
    query_to_xml query_to_xml_and_xmlschema query_to_json table_to_xml table_to_xml_and_xmlschema
    cursor_to_xml schema_to_xml database_to_xml
""".split())
DENIED_PREFIXES = ("system$", "xp_", "pg_ls_", "dblink", "pg_advisory", "pg_try_advisory")
# Catalog tables and views that hold credentials, other sessions' queries or server settings.
# A SELECT on them is not a write, but it leaks secrets the agent has no reason to read.
DENIED_TABLES = frozenset("""
    pg_shadow pg_authid pg_stat_activity pg_user_mappings pg_user_mapping pg_settings pg_file_settings
    pg_hba_file_rules pg_stat_ssl pg_stat_gssapi
""".split())


def _function_name(node: exp.Func) -> str:
    name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
    return str(name).lower()


def _file_like(name: str) -> bool:
    """DuckDB reads a file or URL named as a table: FROM '/etc/passwd.csv', FROM "s3://b/x.parquet"."""
    return "/" in name or "\\" in name or "://" in name


def check_read_only_sql(sql: str, dialect: str | None = None) -> str:
    """Allow a single SELECT (or set operation of SELECTs). Refuse everything else."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardrailError(f"Could not parse SQL: {e}") from e
    if len(statements) != 1:
        raise GuardrailError("Exactly one SQL statement is allowed.")
    stmt = statements[0]
    if not isinstance(stmt, READ_ONLY_ROOTS):
        raise GuardrailError(f"Only SELECT queries are allowed, got {type(stmt).__name__}.")
    if any(stmt.find_all(*FORBIDDEN)):
        raise GuardrailError("The query contains a write, lock or DDL operation.")
    for func in stmt.find_all(exp.Func):
        name = _function_name(func)
        if name in DENIED_FUNCTIONS or name.startswith(DENIED_PREFIXES):
            raise GuardrailError(f"The function {name}() is not allowed: it reads files, opens connections or changes state.")
    for cte in stmt.find_all(exp.With):
        if cte.args.get("recursive"):
            raise GuardrailError("Recursive CTEs are not allowed: they can run without end. Use a plain SELECT.")
    for table in stmt.find_all(exp.Table):
        if (table.name or "").lower() in DENIED_TABLES:
            raise GuardrailError(f"The table {table.name} holds credentials or server state and may not be read.")
        target = table.this
        if isinstance(target, exp.Literal) or _file_like(table.name or ""):
            raise GuardrailError("Reading a file or URL as a table is not allowed.")
    return sql


@dataclass
class Budget:
    """Limits for one investigation. Checked before every model call and tool call."""

    max_steps: int = 12
    max_tokens: int = 60_000
    max_cost_usd: float = 0.25
    max_rows: int = 50
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    events: list[str] = field(default_factory=list)

    def charge(self, tokens: int = 0, cost_usd: float = 0.0) -> None:
        self.tokens += tokens
        self.cost_usd += cost_usd

    def step(self) -> None:
        """Charge one tool call."""
        if self.steps >= self.max_steps:  # a refused call is not a step taken
            raise GuardrailError(f"Step limit reached ({self.max_steps}). Report what you have.")
        self.steps += 1
        self.check_spend()

    def check_spend(self) -> None:
        if self.tokens > self.max_tokens:
            raise GuardrailError(f"Token budget reached ({self.max_tokens}). Report what you have.")
        if self.cost_usd > self.max_cost_usd:
            raise GuardrailError(f"Cost budget reached (${self.max_cost_usd}). Report what you have.")
