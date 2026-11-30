"""Internal SQL helpers; never interpolate untrusted values into statements."""

from sqlalchemy import Connection, RowMapping, text


def row(conn: Connection, sql: str, **params: object) -> RowMapping | None:
    return conn.execute(text(sql), params).mappings().one_or_none()


def execute(conn: Connection, sql: str, **params: object) -> None:
    conn.execute(text(sql), params)
