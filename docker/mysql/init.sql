-- Seed for the MySQL and MariaDB test servers (RFC-0003). Runs once as root, in database "app".
-- It mirrors docker/postgres/init.sql: the edge cases the HTML parser must handle, plus the
-- MySQL specifics (MyISAM table, trigger, procedure with two result sets). All values are
-- fixed, so that recorded fixtures do not change between recordings.
-- It must work on the oldest server in .github/test-matrix.json.

SET NAMES utf8mb4;

CREATE USER 'reader'@'%' IDENTIFIED BY 'reader-test-pw';
CREATE USER 'writer'@'%' IDENTIFIED BY 'writer-test-pw';

CREATE DATABASE other;

USE app;

CREATE TABLE customers (
    id int AUTO_INCREMENT PRIMARY KEY,
    name varchar(100) NOT NULL,
    email varchar(200)
) ENGINE=InnoDB COMMENT 'Customers of the shop';

CREATE TABLE orders (
    id bigint AUTO_INCREMENT PRIMARY KEY,
    customer_id int,
    status varchar(20) NOT NULL DEFAULT 'new',
    note text COMMENT 'Free text',
    amount decimal(30, 10),
    created_at datetime,
    data json,
    tags set('x', 'y', 'z'),
    payload blob,
    code char(3),
    KEY orders_status_idx (status),
    KEY orders_customer_status_idx (customer_id, status(5)),
    CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id) REFERENCES customers (id)
) ENGINE=InnoDB;

CREATE TABLE big (
    id int PRIMARY KEY,
    label varchar(20)
) ENGINE=InnoDB;

-- The equivalent of audit.log in PostgreSQL (MySQL has no schemas).
CREATE TABLE log (
    id int AUTO_INCREMENT PRIMARY KEY,
    message text
) ENGINE=InnoDB;

-- Non-transactional: a ROLLBACK does not undo changes (ADR-0016).
CREATE TABLE mylog (
    id int AUTO_INCREMENT PRIMARY KEY,
    message text
) ENGINE=MyISAM;

-- InnoDB table with a trigger (ADR-0016: triggers can change tables that are not checked).
CREATE TABLE audited (
    id int PRIMARY KEY,
    value int
) ENGINE=InnoDB;

CREATE VIEW open_orders AS SELECT * FROM orders WHERE status <> 'closed';

INSERT INTO customers (name, email) VALUES
    ('Alice', 'alice@example.com'),
    ('Bob', NULL),
    ('Příliš žluťoučký kůň 🐎', 'https://example.com/profile');

INSERT INTO orders (customer_id, status, note, amount, created_at, data, tags, payload, code) VALUES
    (1, 'new', NULL, 12345678901234567890.0123456789, '2026-11-25 10:00:00', '{"a": 1, "b": [1, 2]}', 'x,y', X'deadbeef', 'ABC'),
    (1, 'paid', '', 0.5, '2026-11-25 11:30:00', 'null', '', 'abc', NULL),
    (2, 'closed', 'line 1\nline 2\n\ttabbed', -1, NULL, NULL, NULL, NULL, 'X'),
    (3, 'new', '<i>NULL</i> & <b>bold</b> "quoted"', NULL, NULL, '"text"', NULL, NULL, NULL);

INSERT INTO big (id, label)
SELECT n, CONCAT('row ', n) FROM (
    SELECT a.d * 1000 + b.d * 100 + c.d * 10 + e.d + 1 AS n
    FROM (SELECT 0 AS d UNION ALL SELECT 1) a
    CROSS JOIN (SELECT 0 AS d UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4
                UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) b
    CROSS JOIN (SELECT 0 AS d UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4
                UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) c
    CROSS JOIN (SELECT 0 AS d UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4
                UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) e
) numbers WHERE n <= 1500;

INSERT INTO log (message) VALUES ('created');
INSERT INTO audited (id, value) VALUES (1, 0);

DELIMITER //

-- Functions that write: the read-only session guard must stop them (ADR-0005).
CREATE FUNCTION archive_orders() RETURNS int MODIFIES SQL DATA
BEGIN
    INSERT INTO log (message) VALUES ('archived');
    RETURN LAST_INSERT_ID();
END//

CREATE FUNCTION archive_myisam() RETURNS int MODIFIES SQL DATA
BEGIN
    INSERT INTO mylog (message) VALUES ('archived');
    RETURN LAST_INSERT_ID();
END//

CREATE PROCEDURE two_results()
BEGIN
    SELECT 1 AS first;
    SELECT 2 AS second;
END//

CREATE TRIGGER audited_changed AFTER UPDATE ON audited FOR EACH ROW
BEGIN
    INSERT INTO mylog (message) VALUES (CONCAT('audited ', NEW.id));
END//

DELIMITER ;

GRANT SELECT, EXECUTE ON app.* TO 'reader'@'%';
GRANT SELECT ON other.* TO 'reader'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE, EXECUTE ON app.* TO 'writer'@'%';
GRANT SELECT ON other.* TO 'writer'@'%';

-- Fixed statistics, so that estimated row counts do not depend on timing.
ANALYZE TABLE customers, orders, big, log, mylog, audited;

-- Marker for the healthcheck: the seed is complete.
CREATE DATABASE seed_status;
CREATE TABLE seed_status.done (id int);
