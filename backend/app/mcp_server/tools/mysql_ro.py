import re

import pymysql

from app.config import Settings

FLAGS = re.I | re.ASCII
SHOW = re.compile(r"SHOW\s+(?:(?:FULL\s+)?PROCESSLIST|ENGINE\s+INNODB\s+STATUS)", FLAGS)
FORBIDDEN = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|KILL|SET|"
    r"INTO|OUTFILE|DUMPFILE|UNION|JOIN|LOCK|FOR|PROCEDURE|CALL|REPLACE|EXECUTE|"
    r"INTERSECT|EXCEPT|TABLE|ANALYZE)\b|--|/\*|[^a-z0-9_().*,\s=<>!%'-]", FLAGS
)
# Single table, simple projections and optional filters. No arbitrary functions.
CONDITION = (
    r"\w+(?:\s*(?:=|<>|!=|>=?|<=?)\s*(?:\d+|'[\w .-]*')"
    r"|\s+LIKE\s+'[\w .%-]*'|\s+IS\s+(?:NOT\s+)?NULL)"
)
QUERY = re.compile(
    r"(?P<plan>EXPLAIN\s+)?SELECT\s+"
    r"(?:\*|count\(\*\)|\w+(?:\s*,\s*\w+)*)\s+FROM\s+"
    r"(?:(?P<schema>\w+)\.)?\w+"
    rf"(?:\s+WHERE\s+{CONDITION}(?:\s+AND\s+{CONDITION})*)?"
    r"(?:\s+ORDER\s+BY\s+\w+(?:\s+(?:ASC|DESC))?)?"
    r"(?:\s+LIMIT\s+\d+)?", FLAGS
)


def validate_sql(sql: str) -> str:
    query = sql.strip().removesuffix(";").rstrip()
    if SHOW.fullmatch(query):
        return query
    match = QUERY.fullmatch(query)
    if match and not FORBIDDEN.search(query):
        if match["plan"] or (match["schema"] or "").lower() in {
            "performance_schema", "information_schema"
        }:
            return query
    raise ValueError("SQL outside diagnostic whitelist")


def inspect_mysql_readonly(sql: str, settings: Settings) -> list[dict]:
    query = validate_sql(sql)
    if settings.target_mode != "live" or settings.mysql_user.lower() == "root":
        raise ValueError("Requires live mode and a dedicated read-only account")
    with pymysql.connect(
        host=settings.mysql_host, port=settings.mysql_port, user=settings.mysql_user,
        password=settings.mysql_password.get_secret_value(), connect_timeout=5,
        read_timeout=5, cursorclass=pymysql.cursors.DictCursor,
    ) as db, db.cursor() as cursor:
        cursor.execute("START TRANSACTION READ ONLY")
        cursor.execute(query)
        return list(cursor.fetchall())
