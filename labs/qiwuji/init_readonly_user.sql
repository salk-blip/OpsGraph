-- Dedicated disposable lab account. MySQL prints a random password on first creation only.
CREATE USER IF NOT EXISTS 'opsgraph_ro'@'%' IDENTIFIED BY RANDOM PASSWORD;
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'opsgraph_ro'@'%';
GRANT PROCESS ON *.* TO 'opsgraph_ro'@'%';
GRANT SELECT ON performance_schema.* TO 'opsgraph_ro'@'%';
GRANT SELECT ON qiwuji.* TO 'opsgraph_ro'@'%';
-- MySQL derives information_schema visibility from the grants above.
SHOW GRANTS FOR 'opsgraph_ro'@'%';
