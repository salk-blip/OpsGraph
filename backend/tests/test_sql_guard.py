from unittest.mock import patch

import pytest

from app.config import Settings
from app.mcp_server.tools.mysql_ro import inspect_mysql_readonly, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT * FROM performance_schema.t WHERE a LIKE '%x%' OR id=1",
    "SELECT * FROM performance_schema.t WHERE a LIKE %x%",
    "SELECT * FROM performance_schema.t WHERE a IS NULL AND b=1; DROP TABLE t",
    "DROP TABLE t", "DELETE FROM t", "UPDATE t SET x=1", "INSERT INTO t VALUES(1)",
    "KILL 1", "SHOW PROCESSLIST; DELETE FROM t", "EXPLAIN UPDATE t SET x=1",
    "SELECT * FROM app.users", "SELECT * FROM performance_schema.t, app.users",
    "SELECT * FROM information_schema.tables INTO OUTFILE 'x'",
    "SELECT * FROM performance_schema.t /*! UNION SELECT * FROM app.users */",
])
def test_block(sql):
    with patch("pymysql.connect") as connect, pytest.raises(ValueError):
        inspect_mysql_readonly(sql, Settings(target_mode="live"))
    connect.assert_not_called()


@pytest.mark.parametrize("sql", [
    "EXPLAIN SELECT * FROM orders WHERE id=1", "SHOW PROCESSLIST",
    "SELECT * FROM performance_schema.threads WHERE name LIKE '%sql%' AND id>3 "
    "AND state IS NOT NULL AND owner IS NULL",
    "show full processlist", "SHOW ENGINE INNODB STATUS",
    "SELECT count(*) FROM information_schema.tables",
    "SELECT * FROM performance_schema.threads LIMIT 10",
])
def test_allow(sql):
    assert validate_sql(sql + ";") == sql


def test_read_only_transaction():
    with patch("pymysql.connect") as connect:
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        inspect_mysql_readonly("SHOW PROCESSLIST", Settings(target_mode="live", mysql_user="reader"))
        assert [c.args[0] for c in cursor.execute.call_args_list] == [
            "START TRANSACTION READ ONLY", "SHOW PROCESSLIST"
        ]
