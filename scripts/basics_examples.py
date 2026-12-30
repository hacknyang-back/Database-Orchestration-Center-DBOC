"""The SQL of the course "DB 기초": every statement a lesson shows, in the order it is run. scripts/basics_sql.py runs them; nothing here is a result.

One example = E(number, database, *steps). It always starts from the practice data as the files of dboc/static/basics/sql/ make it.
A step is a statement, or S(statement, ...) with
    err=1048        this error is expected (any other outcome stops the run)
    rows=8          this many lines are expected
    who="B"         a second session (the first one is "A"); user="…" signs that session in as somebody else
    waits=True      the statement must be seen waiting for a lock before the next step runs
    vary=("rows",)  columns whose values differ from run to run: stored, shown as "달라질 수 있음", not compared
Q(command)          a shell command (backup and restore), run as it is written
The numbers of a unit have no gaps. Unit F is not a lesson: what the lessons of a later step will say, already checked."""


def S(sql, **kw):
    return {"sql": sql, **kw}


def Q(command, **kw):
    return {"sh": command, **kw}


def E(number, db, *steps, needs=()):
    return {"id": number, "unit": number.split("-")[0], "db": db, "needs": needs, "steps": [S(s) if isinstance(s, str) else s for s in steps]}


JOINED = """SELECT s.student_id, s.student_name, s.email,
       c.course_id, c.course_name,
       i.instructor_id, i.instructor_name
FROM   enrollments AS e
JOIN   students    AS s ON s.student_id    = e.student_id
JOIN   courses     AS c ON c.course_id     = e.course_id
JOIN   instructors AS i ON i.instructor_id = c.instructor_id"""

SHEET = """SELECT s.student_id, s.student_name, s.email,
       GROUP_CONCAT(c.course_id       ORDER BY c.course_id SEPARATOR ', ') AS course_ids,
       GROUP_CONCAT(c.course_name     ORDER BY c.course_id SEPARATOR ', ') AS course_names,
       GROUP_CONCAT(i.instructor_id   ORDER BY c.course_id SEPARATOR ', ') AS instructor_ids,
       GROUP_CONCAT(i.instructor_name ORDER BY c.course_id SEPARATOR ', ') AS instructor_names
FROM   enrollments AS e
JOIN   students    AS s ON s.student_id    = e.student_id
JOIN   courses     AS c ON c.course_id     = e.course_id
JOIN   instructors AS i ON i.instructor_id = c.instructor_id
GROUP  BY s.student_id, s.student_name, s.email"""


def join(kind, order, on="\nON     e.dept_id = d.dept_id"):
    return f"SELECT e.emp_id, e.emp_name, d.dept_id, d.dept_name\nFROM   employees AS e\n{kind} JOIN departments AS d{on}\nORDER  BY {order};"


T01 = [
    E("T01-01", "academy", S("SELECT *\nFROM   students\nORDER  BY student_id;", rows=3)),
    E("T01-02", "academy", S("SELECT CURRENT_USER();", rows=1)),
]

T03 = [
    E("T03-01", "company", S("SELECT emp_id, emp_name, dept_id, email\nFROM   employees\nWHERE  emp_id >= 6\nORDER  BY emp_id;", rows=5)),
    E("T03-02", "company", S("SELECT dept_id, dept_name, location\nFROM   departments\nORDER  BY dept_id;", rows=6)),
    # a table without a key takes the same line twice
    E("T03-03", "academy", "CREATE TEMPORARY TABLE visits (\n  student_id INT, place VARCHAR(20)\n);",
      "INSERT INTO visits\nVALUES (101, '도서관'), (101, '도서관');", S("SELECT * FROM visits\nORDER  BY student_id;", rows=2), S("SELECT DISTINCT * FROM visits\nORDER  BY student_id;", rows=1)),
]

T04 = [
    E("T04-01", "academy", S("SELECT *\nFROM   students\nORDER  BY student_id;", rows=3)),
    # each rule of the tables, broken once
    E("T04-02", "academy", S("INSERT INTO students\nVALUES (101, '한도윤', 'do@example.com');", err=1062)),
    E("T04-03", "academy", S("INSERT INTO students\nVALUES (NULL, '한도윤', 'do@example.com');", err=1048)),
    E("T04-04", "academy", S("INSERT INTO enrollments\nVALUES (102, 999);", err=1452)),
    E("T04-05", "academy", S("DELETE FROM courses\nWHERE  course_id = 301;", err=1451)),
    E("T04-06", "academy", S("INSERT INTO courses\nVALUES ('삼백사', 'Security', 202);", err=1366)),
    E("T04-07", "company", S("UPDATE employees SET salary = 0\nWHERE  emp_id = 1;", err=4025)),
    # a foreign key that may be empty
    E("T04-08", "company", "INSERT INTO employees\n  (emp_id, emp_name, dept_id, salary, hire_date)\nVALUES (11, '고나린', NULL, 3300000, '2026-12-28');",
      S("SELECT emp_id, emp_name, dept_id\nFROM   employees\nWHERE  dept_id IS NULL\nORDER  BY emp_id;", rows=3)),
]

T05 = [
    E("T05-01", "academy", S("SELECT * FROM students ORDER BY student_id;", rows=3)),
    E("T05-02", "academy", S("SELECT * FROM enrollments ORDER BY student_id, course_id;", rows=4)),
    E("T05-03", "academy", S("SELECT * FROM courses ORDER BY course_id;", rows=3)),
    E("T05-04", "academy", S("SELECT * FROM instructors ORDER BY instructor_id;", rows=2)),
    # what the drawing must say: the foreign keys as the server knows them
    E("T05-05", "academy", S("SELECT TABLE_NAME, COLUMN_NAME,\n       REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME\nFROM   information_schema.KEY_COLUMN_USAGE\n"
                             "WHERE  TABLE_SCHEMA = 'hacknyang_academy_lab'\n  AND  REFERENCED_TABLE_NAME IS NOT NULL\nORDER  BY TABLE_NAME, COLUMN_NAME;", rows=3)),
    E("T05-06", "company", S("SELECT customer_id, customer_name\nFROM   customers\nWHERE  customer_id IN (1, 2, 7)\nORDER  BY customer_id;", rows=3)),
    E("T05-07", "company", S("SELECT order_id, customer_id, amount\nFROM   orders\nWHERE  customer_id IN (1, 2, 7)\nORDER  BY customer_id, order_id;", rows=6)),
    # 1:1 is a foreign key that may not repeat
    E("T05-08", "company", "CREATE TABLE employee_details (\n  detail_id INT PRIMARY KEY,\n  emp_id    INT NOT NULL UNIQUE,\n  phone     VARCHAR(20),\n  FOREIGN KEY (emp_id) REFERENCES employees (emp_id)\n);",
      "INSERT INTO employee_details\nVALUES (1, 6, '02-0000-0006');", S("INSERT INTO employee_details\nVALUES (2, 6, '02-0000-0007');", err=1062)),
]

T06 = [
    E("T06-01", "academy", S("SELECT * FROM class_sheet ORDER BY student_id;", rows=3)),
    E("T06-02", "academy", S("SELECT * FROM class_flat ORDER BY student_id, course_id;", rows=4)),
    # one table: each of the three anomalies / the same work in four tables
    E("T06-03", "academy", S("INSERT INTO class_flat\nVALUES (NULL, NULL, NULL, 304, 'Security', 202, '정강사');", err=1048)),
    E("T06-04", "academy", "INSERT INTO courses VALUES (304, 'Security', 202);", S("SELECT * FROM courses ORDER BY course_id;", rows=4)),
    E("T06-05", "academy", "UPDATE class_flat SET instructor_name = '최수석'\nWHERE  course_id = 301;",
      S("SELECT course_id, instructor_id, instructor_name\nFROM   class_flat\nORDER  BY student_id, course_id;", rows=4)),
    E("T06-06", "academy", "UPDATE instructors SET instructor_name = '최수석'\nWHERE  instructor_id = 201;",
      S("SELECT * FROM instructors ORDER BY instructor_id;", rows=2)),
    E("T06-07", "academy", "DELETE FROM class_flat\nWHERE  student_id = 103 AND course_id = 303;",
      S("SELECT DISTINCT course_id, course_name, instructor_name\nFROM   class_flat\nORDER  BY course_id;", rows=2)),
    E("T06-08", "academy", "DELETE FROM enrollments\nWHERE  student_id = 103 AND course_id = 303;", S("SELECT * FROM courses ORDER BY course_id;", rows=3)),
    # 2NF: three tables cut out of class_flat
    E("T06-09", "academy", S("SELECT DISTINCT student_id, student_name, email\nFROM   class_flat ORDER BY student_id;", rows=3)),
    E("T06-10", "academy", S("SELECT DISTINCT course_id, course_name, instructor_id, instructor_name\nFROM   class_flat ORDER BY course_id;", rows=3)),
    E("T06-11", "academy", S("SELECT student_id, course_id\nFROM   class_flat ORDER BY student_id, course_id;", rows=4)),
    # 3NF: courses is cut once more
    E("T06-12", "academy", S("SELECT DISTINCT course_id, course_name, instructor_id\nFROM   class_flat ORDER BY course_id;", rows=3)),
    E("T06-13", "academy", S("SELECT DISTINCT instructor_id, instructor_name\nFROM   class_flat ORDER BY instructor_id;", rows=2)),
    E("T06-14", "academy", S(JOINED + "\nORDER  BY s.student_id, c.course_id;", rows=4)),
    E("T06-15", "academy", "CREATE TEMPORARY TABLE joined AS\n" + JOINED + ";",
      S("SELECT * FROM class_flat\nEXCEPT\nSELECT * FROM joined;", rows=0), S("SELECT * FROM joined\nEXCEPT\nSELECT * FROM class_flat;", rows=0)),
    E("T06-16", "academy", "CREATE TEMPORARY TABLE rebuilt AS\n" + SHEET + ";", S("SELECT * FROM rebuilt ORDER BY student_id;", rows=3),
      S("SELECT * FROM class_sheet EXCEPT SELECT * FROM rebuilt;", rows=0), S("SELECT * FROM rebuilt EXCEPT SELECT * FROM class_sheet;", rows=0)),
]

S05 = [
    E("S05-01", "company", S("SELECT emp_id, emp_name, dept_id\nFROM   employees\nORDER  BY emp_id;", rows=10)),
    E("S05-02", "company", S("SELECT dept_id, dept_name\nFROM   departments\nORDER  BY dept_id;", rows=6)),
    E("S05-03", "company", S(join("INNER", "e.emp_id"), rows=8)),
    E("S05-04", "company", S(join("LEFT", "e.emp_id"), rows=10)),
    E("S05-05", "company", S(join("RIGHT", "d.dept_id, e.emp_id"), rows=9)),
    E("S05-06", "company", S(join("CROSS", "e.emp_id, d.dept_id", on=""), rows=60)),
    E("S05-07", "company", S(join("LEFT", "e.emp_id", on="\nON     e.dept_id = d.dept_id\n  AND  d.dept_name = '보안'"), rows=10)),
    E("S05-08", "company", S(join("LEFT", "e.emp_id", on="\nON     e.dept_id = d.dept_id\nWHERE  d.dept_name = '보안'"), rows=2)),
    E("S05-09", "company", S("SELECT c.customer_id, c.customer_name, o.order_id, o.amount\nFROM   customers AS c\nLEFT JOIN orders AS o\nON     c.customer_id = o.customer_id\n"
                             "WHERE  c.customer_id IN (1, 7)\nORDER  BY c.customer_id, o.order_id;", rows=5)),
    E("S05-10", "company", S("SELECT COUNT(*)\nFROM   employees\nFULL OUTER JOIN departments\nON     employees.dept_id\n       = departments.dept_id;", err=1064)),
    E("S05-11", "company", S("SELECT COUNT(*)\nFROM   employees\nFULL JOIN departments;", rows=1)),
    E("S05-12", "company", S("SELECT COUNT(*)\nFROM   employees\nFULL JOIN departments\nON     employees.dept_id\n       = departments.dept_id;", err=1054)),
    E("S05-13", "company", S("SELECT c.customer_id, c.customer_name\nFROM   customers AS c\nLEFT JOIN orders AS o\nON     c.customer_id = o.customer_id\n"
                             "WHERE  o.order_id IS NULL\nORDER  BY c.customer_id;", rows=2)),
    E("S05-14", "company", S("SELECT d.dept_id, d.dept_name,\n       COUNT(e.emp_id) AS emp_count\nFROM   departments AS d\nLEFT JOIN employees AS e\n"
                             "ON     e.dept_id = d.dept_id\nGROUP  BY d.dept_id, d.dept_name\nORDER  BY d.dept_id;", rows=6)),
    E("S05-15", "company", S("SELECT e.emp_id, e.emp_name, m.emp_name AS manager_name\nFROM   employees AS e\nLEFT JOIN employees AS m\n"
                             "ON     e.manager_id = m.emp_id\nORDER  BY e.emp_id;", rows=10)),
    E("S05-16", "company", S("SELECT e.emp_name, d.dept_name\nFROM   employees AS e\nLEFT JOIN departments AS d ON e.dept_id = d.dept_id\nUNION ALL\n"
                             "SELECT e.emp_name, d.dept_name\nFROM   employees AS e\nRIGHT JOIN departments AS d ON e.dept_id = d.dept_id\nWHERE  e.emp_id IS NULL\n"
                             "ORDER  BY dept_name, emp_name;", rows=11)),
    E("S05-17", "company", S("SELECT e.emp_name, d.dept_name\nFROM   employees AS e\nLEFT JOIN departments AS d ON e.dept_id = d.dept_id\nUNION\n"
                             "SELECT e.emp_name, d.dept_name\nFROM   employees AS e\nRIGHT JOIN departments AS d ON e.dept_id = d.dept_id\n"
                             "ORDER  BY dept_name, emp_name;", rows=10)),
    E("S05-18", "company", S("SELECT customer_id, customer_name\nFROM   customers\nWHERE  customer_id IN (1, 7)\nORDER  BY customer_id;", rows=2)),
    E("S05-19", "company", S("SELECT order_id, customer_id, amount\nFROM   orders\nWHERE  customer_id IN (1, 7)\nORDER  BY customer_id, order_id;", rows=4)),
]

SUMS = "CHECKSUM TABLE departments, employees, customers, orders;"
F = [
    E("F-01", "company", "SELECT @@sql_mode;", S("SELECT dept_id, emp_name, COUNT(*)\nFROM   employees\nGROUP  BY dept_id\nORDER  BY dept_id;", rows=6)),
    E("F-02", "company", "SELECT @@transaction_isolation, @@innodb_snapshot_isolation;"),
    # two sessions, the same line: REPEATABLE READ (the default), then READ COMMITTED
    E("F-03", "company", S("START TRANSACTION;", who="A"), S("SELECT salary FROM employees WHERE emp_id = 5;", who="A"),
      S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="B"), S("SELECT salary FROM employees WHERE emp_id = 5;", who="A"),
      S("UPDATE employees SET salary = salary + 50000 WHERE emp_id = 5;", who="A", err=1020), S("ROLLBACK;", who="A"),
      S("SELECT salary FROM employees WHERE emp_id = 5;", who="A")),
    E("F-04", "company", S("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED;", who="A"), S("START TRANSACTION;", who="A"),
      S("SELECT salary FROM employees WHERE emp_id = 5;", who="A"), S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="B"),
      S("SELECT salary FROM employees WHERE emp_id = 5;", who="A"), S("UPDATE employees SET salary = salary + 50000 WHERE emp_id = 5;", who="A"), S("COMMIT;", who="A"),
      S("SELECT salary FROM employees WHERE emp_id = 5;", who="A")),
    E("F-05", "company", S("START TRANSACTION;", who="A"), S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="A"),
      S("SET SESSION innodb_lock_wait_timeout = 2;", who="B"), S("SELECT salary FROM employees WHERE emp_id = 5;", who="B"),
      S("UPDATE employees SET salary = 4400000 WHERE emp_id = 5;", who="B", waits=True, err=1205), S("COMMIT;", who="A", after="B"),
      S("SELECT salary FROM employees WHERE emp_id = 5;", who="B")),
    E("F-06", "company", S("START TRANSACTION;", who="A"), S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="A"),
      S("UPDATE employees SET salary = 4400000 WHERE emp_id = 5;", who="B", waits=True), S("COMMIT;", who="A"), S("SELECT salary FROM employees WHERE emp_id = 5;", who="B")),
    E("F-07", "company", "START TRANSACTION;", "UPDATE employees SET salary = 1 WHERE emp_id = 5;", "CREATE TABLE memo (id INT PRIMARY KEY);", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;"),
    E("F-08", "company", "CREATE TABLE memo (id INT PRIMARY KEY);", "START TRANSACTION;", "UPDATE employees SET salary = 1 WHERE emp_id = 5;", "ALTER TABLE memo ADD note TEXT;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;", "START TRANSACTION;", "UPDATE employees SET salary = 2 WHERE emp_id = 5;", "TRUNCATE TABLE memo;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;", "START TRANSACTION;", "UPDATE employees SET salary = 3 WHERE emp_id = 5;", "DROP TABLE memo;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;"),
    E("F-09", "company", S("INSERT INTO departments VALUES (10, '새 부서', NULL);", err=1062), S("INSERT INTO departments VALUES (70, '보안', NULL);", err=1062),
      S("INSERT INTO departments VALUES (70, NULL, NULL);", err=1048), S("UPDATE employees SET dept_id = 99 WHERE emp_id = 1;", err=1452),
      S("DELETE FROM departments WHERE dept_id = 10;", err=1451), S("UPDATE employees SET salary = 0 WHERE emp_id = 1;", err=4025),
      S("UPDATE departments SET location = REPEAT('가', 31) WHERE dept_id = 10;", err=1406)),
    E("F-10", "company", "CREATE USER 'lab_reader'@'localhost' IDENTIFIED BY 'only-in-this-lab';", "GRANT SELECT ON hacknyang_company_lab.* TO 'lab_reader'@'localhost';",
      S("SELECT COUNT(*) FROM orders;", who="B", user="lab_reader"), S("DELETE FROM orders WHERE order_id = 1001;", who="B", user="lab_reader", err=1142),
      "DROP USER 'lab_reader'@'localhost';"),
    E("F-11", "company", S("EXPLAIN SELECT * FROM index_lab WHERE city = 'c1';", vary=("rows",)), "CREATE INDEX ix_city ON index_lab (city);",
      S("EXPLAIN SELECT * FROM index_lab WHERE city = 'c1';", vary=("rows",)), S("EXPLAIN SELECT * FROM index_lab WHERE city <> 'c1';", vary=("rows",)),
      "CREATE INDEX ix_date_amount ON index_lab (order_date, amount);", S("EXPLAIN SELECT * FROM index_lab WHERE order_date = '2026-05-01' AND amount > 100000;", vary=("rows",)),
      S("EXPLAIN SELECT * FROM index_lab WHERE amount = 1000;", vary=("rows",)), needs=("index",)),
    E("F-12", "company", S("SELECT dept_name FROM departments\nWHERE  dept_id NOT IN (SELECT dept_id FROM employees);", rows=0),
      S("SELECT dept_name FROM departments\nWHERE  dept_id NOT IN (SELECT dept_id FROM employees WHERE dept_id IS NOT NULL);", rows=1)),
    E("F-13", "company", "SELECT @@collation_database, 'k' = 'K';"),
    E("F-14", "company", SUMS, Q("mariadb-dump --single-transaction hacknyang_company_lab > backup.sql"), "DELETE FROM orders;", "SELECT COUNT(*) FROM orders;",
      Q("mariadb hacknyang_company_lab < backup.sql"), "SELECT COUNT(*) FROM orders;", SUMS),
    # the tables cut out of class_flat in T06 are the four tables of the practice data
    E("F-15", "academy", S("(SELECT DISTINCT student_id, student_name, email FROM class_flat EXCEPT SELECT * FROM students)\nUNION ALL\n"
                           "(SELECT * FROM students EXCEPT SELECT student_id, student_name, email FROM class_flat);", rows=0),
      S("(SELECT course_id, course_name, instructor_id FROM class_flat EXCEPT SELECT * FROM courses)\nUNION ALL\n"
        "(SELECT * FROM courses EXCEPT SELECT course_id, course_name, instructor_id FROM class_flat);", rows=0),
      S("(SELECT instructor_id, instructor_name FROM class_flat EXCEPT SELECT * FROM instructors)\nUNION ALL\n"
        "(SELECT * FROM instructors EXCEPT SELECT instructor_id, instructor_name FROM class_flat);", rows=0),
      S("(SELECT student_id, course_id FROM class_flat EXCEPT SELECT * FROM enrollments)\nUNION ALL\n"
        "(SELECT * FROM enrollments EXCEPT SELECT student_id, course_id FROM class_flat);", rows=0)),
    # said in words in S05: COUNT(*) counts the line filled with NULL, COUNT(DISTINCT) counts customers, RIGHT is LEFT with the tables the other way round
    E("F-16", "company", S("SELECT COUNT(*), COUNT(e.emp_id)\nFROM   departments AS d\nLEFT JOIN employees AS e ON e.dept_id = d.dept_id\nWHERE  d.dept_id = 60;", rows=1),
      S("SELECT COUNT(*), COUNT(DISTINCT c.customer_id)\nFROM   customers AS c\nLEFT JOIN orders AS o ON c.customer_id = o.customer_id\nWHERE  c.customer_id IN (1, 7);", rows=1),
      S("SELECT e.emp_id, d.dept_id FROM employees AS e RIGHT JOIN departments AS d ON e.dept_id = d.dept_id\nEXCEPT ALL\n"
        "SELECT e.emp_id, d.dept_id FROM departments AS d LEFT JOIN employees AS e ON e.dept_id = d.dept_id;", rows=0)),
]

EXAMPLES = T01 + T03 + T04 + T05 + T06 + S05 + F
