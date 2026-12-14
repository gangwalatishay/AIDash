"""PostgreSQL connector: lists tables and views the user can read, and copies one of them.

Safety: the session is read-only (``default_transaction_read_only``) with a statement timeout; tables and columns are
chosen from the catalog and quoted as identifiers, so no user-written SQL is ever executed. Incremental pulls read
rows whose cursor column is greater than the last value seen.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from app.config import get_settings
from app.connectors.base import ConfigField, Connector, ConnectorError, CsvSink, check_host

SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")


class Postgres(Connector):
    key = "postgres"
    label = "PostgreSQL"
    category = "database"
    description = ("Copy a table or view from a PostgreSQL database (ERP, inventory, accounting or warehouse databases). "
                   "Uses a read-only session; use a database user that can only read the tables you need.")
    supports_incremental = True
    fields = [
        ConfigField("host", "Host"),
        ConfigField("port", "Port", "number", default=5432),
        ConfigField("database", "Database"),
        ConfigField("user", "User"),
        ConfigField("password", "Password", "password", required=False, secret=True),
        ConfigField("sslmode", "SSL", "select", options=["require", "verify-full", "prefer", "disable"], default="require"),
        ConfigField("schema", "Schema", required=False, help="Limit the list to one schema, e.g. public"),
    ]

    def validate(self, config: dict[str, Any], secrets: dict[str, Any]) -> None:
        super().validate(config, secrets)
        try:
            port = int(config.get("port") or 5432)
        except (TypeError, ValueError) as e:
            raise ConnectorError("Port must be a number.") from e
        if not 1 <= port <= 65535:
            raise ConnectorError("Port must be between 1 and 65535.")
        if config.get("sslmode") == "disable" and not get_settings().connectors_allow_private:
            raise ConnectorError("Unencrypted connections are not allowed; choose an SSL mode.")

    def _connect(self, config: dict[str, Any], secrets: dict[str, Any]) -> psycopg.Connection:
        self.validate(config, secrets)
        check_host(str(config["host"]))
        timeout_ms = int(get_settings().connector_timeout_s * 1000)
        try:
            return psycopg.connect(
                host=str(config["host"]), port=int(config.get("port") or 5432), dbname=str(config["database"]),
                user=str(config["user"]), password=str(secrets.get("password") or ""),
                sslmode=str(config.get("sslmode") or "require"), connect_timeout=10, application_name="aidash-connector",
                options=f"-c default_transaction_read_only=on -c statement_timeout={timeout_ms}")
        except psycopg.OperationalError as e:
            msg = str(e).lower()
            if "password" in msg or "authentication" in msg:
                raise ConnectorError("The database refused the user name or password.") from e
            if "does not exist" in msg:
                raise ConnectorError("The database does not exist or the user can't access it.") from e
            raise ConnectorError("Couldn't connect to the database (check host, port, SSL and firewall).") from e

    def streams(self, config: dict[str, Any], secrets: dict[str, Any]) -> list[dict[str, Any]]:
        schema = str(config.get("schema") or "")
        with self._connect(config, secrets) as conn, conn.cursor() as cur:
            cur.execute(
                """select t.table_schema, t.table_name, t.table_type,
                          array_agg(c.column_name::text order by c.ordinal_position)
                   from information_schema.tables t
                   join information_schema.columns c on c.table_schema = t.table_schema and c.table_name = t.table_name
                   where t.table_schema <> all(%s) and (%s = '' or t.table_schema = %s)
                     and has_table_privilege(quote_ident(t.table_schema) || '.' || quote_ident(t.table_name), 'select')
                   group by 1, 2, 3 order by 1, 2 limit 500""",
                (list(SYSTEM_SCHEMAS), schema, schema))
            return [{"name": f"{s}.{t}", "label": f"{s}.{t}" + (" (view)" if ty == "VIEW" else ""),
                     "sample_fields": list(cols)[:30], "columns": list(cols)} for s, t, ty, cols in cur.fetchall()]

    def _resolve(self, conn: psycopg.Connection, stream: str) -> tuple[str, str, list[str]]:
        schema, _, table = stream.partition(".")
        with conn.cursor() as cur:
            cur.execute("""select column_name::text from information_schema.columns
                           where table_schema = %s and table_name = %s order by ordinal_position""", (schema, table))
            cols = [r[0] for r in cur.fetchall()]
        if not table or not cols or schema in SYSTEM_SCHEMAS:
            raise ConnectorError(f"Table '{stream}' was not found or can't be read.")
        return schema, table, cols

    def extract(self, config: dict[str, Any], secrets: dict[str, Any], stream: str, dest: str,
                cursor: Any = None) -> dict[str, Any]:
        cursor_col = str(config.get("cursor_column") or "")
        sink = CsvSink(dest)
        new_cursor = cursor
        try:
            with self._connect(config, secrets) as conn:
                schema, table, cols = self._resolve(conn, stream)
                if cursor_col and cursor_col not in cols:
                    raise ConnectorError(f"Column '{cursor_col}' is not in {stream}.")
                q = sql.SQL("select * from {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
                params: list[Any] = []
                if cursor_col:
                    if cursor is not None:
                        q += sql.SQL(" where {} > %s").format(sql.Identifier(cursor_col))
                        params.append(cursor)
                    q += sql.SQL(" order by {}").format(sql.Identifier(cursor_col))
                with conn.cursor(name="aidash_extract") as cur:  # server-side cursor: streams, low memory
                    cur.itersize = 5000
                    cur.execute(q, params)
                    names = [d.name for d in cur.description or []]
                    ci = names.index(cursor_col) if cursor_col else -1
                    for row in cur:
                        sink.add(dict(zip(names, row, strict=True)))
                        if ci >= 0 and row[ci] is not None:
                            new_cursor = row[ci]
        except psycopg.Error as e:
            raise ConnectorError(f"The database returned an error: {type(e).__name__}.") from e
        finally:
            sink.close()
        if new_cursor is not None and not isinstance(new_cursor, (int, float, str)):
            new_cursor = new_cursor.isoformat() if hasattr(new_cursor, "isoformat") else str(new_cursor)
        return {"rows": sink.rows, "columns": sink.columns, "cursor": new_cursor}
