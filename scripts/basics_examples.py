"""The SQL of the course "DB 기초": every statement a lesson shows, in the order it is run. scripts/basics_sql.py runs them; nothing here is a result.

One example = E(number, database, *steps). It always starts from the practice data as the files of dboc/static/basics/sql/ make it.
A step is a statement, or S(statement, ...) with
    err=1048        this error is expected (any other outcome stops the run)
    rows=8          this many lines are expected
    who="B"         a second session (the first one is "A"); user="…" signs that session in as somebody else
    waits=True      the statement must be seen waiting for a lock before the next step runs
    vary=("rows",)  columns whose values differ from run to run: stored, shown as "달라질 수 있음", not compared
    loose=True      no ORDER BY on purpose: the order is stored and shown as "순서는 달라질 수 있음", and not compared
    timed=7         run seven times more and keep how long each took: stored, shown as "달라질 수 있음", not compared
E(…, outside=True)  the session starts without a database, as after `mariadb -u root -p`
Q(command)          a shell command (backup and restore), run as it is written
The numbers of a unit have no gaps. Unit F is not a lesson: what the lessons of a later step will say, already checked."""


def S(sql, **kw):
    return {"sql": sql, **kw}


def Q(command, **kw):
    return {"sh": command, **kw}


def E(number, db, *steps, needs=(), outside=False):
    return {"id": number, "unit": number.split("-")[0], "db": db, "needs": needs, "outside": outside, "steps": [S(s) if isinstance(s, str) else s for s in steps]}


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
    E("T04-02", "academy", S("INSERT INTO students\nVALUES\n  (101, '한도윤', 'do@example.com');", err=1062)),
    E("T04-03", "academy", S("INSERT INTO students\nVALUES\n  (NULL, '한도윤', 'do@example.com');", err=1048)),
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
    E("T06-10", "academy", S("SELECT DISTINCT course_id, course_name,\n       instructor_id, instructor_name\nFROM   class_flat ORDER BY course_id;", rows=3)),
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

S01 = [
    E("S01-01", "company", S("SHOW DATABASES;", rows=6), needs=("academy",), outside=True),
    E("S01-02", "company", S("SELECT DATABASE();", rows=1), "USE hacknyang_company_lab;", S("SELECT DATABASE();", rows=1), outside=True),
    E("S01-03", "company", S("SELECT VERSION();", rows=1, vary=("VERSION()",))),
    E("S01-04", "company", S("SHOW TABLES;", rows=4)),
    E("S01-05", "company", S("DESCRIBE employees;", rows=7)),
    E("S01-06", "company", S("SHOW CREATE TABLE employees;", rows=1)),
    E("S01-07", "company", S("SHOW TABLES;", err=1046), outside=True),
    E("S01-08", "company", S("SELECT * FROM Employees;", err=1146)),
    E("S01-09", "company", S("SELEC * FROM employees;", err=1064)),
    E("S01-10", "company", S("SHOW CREATE TABLE orders;", rows=1)),
    E("S01-11", "company", S("DESCRIBE customers;", rows=4)),
]

STAFF = "SELECT emp_id, emp_name, salary\nFROM   employees\n"
S02 = [
    # one statement that grows: columns first, then lines, order and how many
    E("S02-01", "company", S("SELECT *\nFROM   employees\nORDER  BY emp_id;", rows=10)),
    E("S02-02", "company", S(STAFF + "ORDER  BY emp_id;", rows=10)),
    E("S02-03", "company", S(STAFF + "WHERE  salary >= 4200000\nORDER  BY emp_id;", rows=6)),
    E("S02-04", "company", S(STAFF + "WHERE  salary >= 4200000\nORDER  BY salary DESC, emp_id;", rows=6)),
    E("S02-05", "company", S(STAFF + "WHERE  salary >= 4200000\nORDER  BY salary DESC, emp_id\nLIMIT  3;", rows=3)),
    E("S02-06", "company", S("SELECT emp_id, emp_name\nFROM   employees\nWHERE  emp_name LIKE '김%'\nORDER  BY emp_id;", rows=2)),
    E("S02-07", "company", S("SELECT customer_id, city\nFROM   customers\nWHERE  city IN ('서울', '부산')\nORDER  BY customer_id;", rows=4)),
    E("S02-08", "company", S("SELECT order_id, order_date\nFROM   orders\nWHERE  order_date BETWEEN '2026-10-01'\n                      AND '2026-10-31'\nORDER  BY order_id;", rows=3)),
    E("S02-09", "company", S("SELECT DISTINCT status\nFROM   orders\nORDER  BY status;", rows=4)),
    E("S02-10", "company", S("SELECT emp_id,\n       salary * 12 AS yearly_pay\nFROM   employees\nWHERE  emp_id <= 3\nORDER  BY yearly_pay DESC;", rows=3)),
    # the same table without ORDER BY, twice: one column less, another order
    E("S02-11", "company", S("SELECT dept_id, dept_name, location\nFROM   departments;", rows=6, loose=True)),
    E("S02-12", "company", S("SELECT dept_id, dept_name\nFROM   departments;", rows=6, loose=True)),
    E("S02-13", "company", S(STAFF + "ORDER  BY salary, emp_id\nLIMIT  3;", rows=3)),
    E("S02-14", "company", S("SELECT order_id, order_date, status\nFROM   orders\nWHERE  status IN ('접수', '취소')\nORDER  BY order_date DESC, order_id;", rows=3)),
    E("S02-15", "company", S("SELECT @@collation_database,\n       'k' = 'K';", rows=1)),
    E("S02-16", "company", S("SELECT emp_id, emp_name\nFROM   employees\nORDER  BY emp_id\nLIMIT  3 OFFSET 3;", rows=3)),
]

S03 = [
    E("S03-01", "company", S("SELECT customer_id, customer_name, city, email\nFROM   customers\nORDER  BY customer_id;", rows=8)),
    E("S03-02", "company", S("SELECT 0 IS NULL, '' IS NULL, NULL IS NULL;", rows=1)),
    # true, false, unknown: 1, 0, NULL
    E("S03-03", "company", S("SELECT customer_id, city,\n       city = '서울'     AS is_seoul,\n       NOT city = '서울' AS not_seoul\nFROM   customers\nORDER  BY customer_id;", rows=8)),
    E("S03-04", "company", S("SELECT TRUE AND NULL, FALSE AND NULL,\n       TRUE OR NULL,  FALSE OR NULL;", rows=1)),
    E("S03-05", "company", S("SELECT customer_id, city, email\nFROM   customers\nWHERE  city = '서울'\n   OR  city = '부산'\n  AND  email IS NOT NULL\nORDER  BY customer_id;", rows=4)),
    E("S03-06", "company", S("SELECT customer_id, city, email\nFROM   customers\nWHERE  (city = '서울'\n   OR   city = '부산')\n  AND  email IS NOT NULL\nORDER  BY customer_id;", rows=3)),
    E("S03-07", "company", S("SELECT customer_id,\n       COALESCE(city, '모름')\n         AS city_shown\nFROM   customers\nWHERE  customer_id IN (4, 5)\nORDER  BY customer_id;", rows=2)),
    E("S03-08", "company", S("SELECT customer_id, city\nFROM   customers\nWHERE  city = NULL;", rows=0)),
    E("S03-09", "company", S("SELECT customer_id, city\nFROM   customers\nWHERE  city IS NULL\nORDER  BY customer_id;", rows=1)),
    E("S03-10", "company", S("SELECT customer_id, city\nFROM   customers\nWHERE  NOT city = '서울'\nORDER  BY customer_id;", rows=5)),
    E("S03-11", "company", S("SELECT customer_id, city\nFROM   customers\nWHERE  NOT city = '서울'\n   OR  city IS NULL\nORDER  BY customer_id;", rows=6)),
    E("S03-12", "company", S("SELECT emp_id, emp_name,\n       COALESCE(email, '없음') AS email_shown\nFROM   employees\nWHERE  dept_id IS NULL\nORDER  BY emp_id;", rows=2)),
    E("S03-13", "company", S("SELECT dept_id, location\nFROM   departments\nORDER  BY location, dept_id;", rows=6)),
]

KEPT = "FROM   orders\nWHERE  status <> '취소'\nGROUP  BY customer_id\n"
LINES = "SELECT customer_id,\n       GROUP_CONCAT(order_id ORDER BY order_id\n                    SEPARATOR ', ') AS order_ids,\n       COUNT(*)    AS order_count,\n       SUM(amount) AS total\n"
SUMMED = "SELECT customer_id,\n       COUNT(*)    AS order_count,\n       SUM(amount) AS total\n"
S04 = [
    E("S04-01", "company", S("SELECT COUNT(*), COUNT(note),\n       COUNT(DISTINCT customer_id)\nFROM   orders;", rows=1)),
    E("S04-02", "company", S("SELECT SUM(amount), AVG(amount),\n       MIN(amount), MAX(amount)\nFROM   orders;", rows=1)),
    # what is left after each step of the statement S04-09
    E("S04-03", "company", S("SELECT order_id, customer_id, amount, status\nFROM   orders\nORDER  BY order_id;", rows=12)),
    E("S04-04", "company", S("SELECT order_id, customer_id, amount, status\nFROM   orders\nWHERE  status <> '취소'\nORDER  BY order_id;", rows=11)),
    E("S04-05", "company", S(LINES + KEPT + "ORDER  BY customer_id;", rows=5)),
    E("S04-06", "company", S(LINES + KEPT + "HAVING COUNT(*) >= 2\nORDER  BY customer_id;", rows=4)),
    E("S04-07", "company", S(SUMMED + KEPT + "HAVING COUNT(*) >= 2\nORDER  BY customer_id;", rows=4)),
    E("S04-08", "company", S(SUMMED + KEPT + "HAVING COUNT(*) >= 2\nORDER  BY total DESC;", rows=4)),
    E("S04-09", "company", S(SUMMED + KEPT + "HAVING COUNT(*) >= 2\nORDER  BY total DESC\nLIMIT  3;", rows=3)),
    # a condition on the lines, a condition on the groups
    E("S04-10", "company", S("SELECT customer_id, COUNT(*), SUM(amount)\nFROM   orders\nWHERE  amount >= 1000000\nGROUP  BY customer_id\nORDER  BY customer_id;", rows=3)),
    E("S04-11", "company", S("SELECT customer_id, COUNT(*), SUM(amount)\nFROM   orders\nGROUP  BY customer_id\nHAVING SUM(amount) >= 1000000\nORDER  BY customer_id;", rows=3)),
    E("S04-12", "company", S("SELECT dept_id, emp_name, COUNT(*)\nFROM   employees\nGROUP  BY dept_id\nORDER  BY dept_id;", rows=6, vary=("emp_name",))),
    E("S04-13", "company", "SET SESSION sql_mode =\n  CONCAT(@@sql_mode, ',ONLY_FULL_GROUP_BY');", S("SELECT dept_id, emp_name, COUNT(*)\nFROM   employees\nGROUP  BY dept_id\nORDER  BY dept_id;", err=1055)),
    E("S04-14", "company", S("SELECT city, COUNT(*)\nFROM   customers\nGROUP  BY city\nORDER  BY COUNT(*) DESC, city;", rows=6)),
    E("S04-15", "company", S("SELECT dept_id, COUNT(*), AVG(salary)\nFROM   employees\nWHERE  dept_id IS NOT NULL\nGROUP  BY dept_id\nHAVING COUNT(*) >= 2\nORDER  BY dept_id;", rows=2)),
    E("S04-16", "company", "CREATE TEMPORARY TABLE scores (\n  name VARCHAR(10), score INT\n);", "INSERT INTO scores\nVALUES ('가', 80), ('나', NULL), ('다', 100);",
      S("SELECT COUNT(*), COUNT(score), SUM(score),\n       AVG(score),\n       AVG(COALESCE(score, 0))\nFROM   scores;", rows=1)),
    E("S04-17", "company", S("SELECT COUNT(*), SUM(amount)\nFROM   orders\nWHERE  status = '환불';", rows=1)),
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
S06 = [
    # the inner statement alone, then the whole one: a value, a list, a question asked for each line
    E("S06-01", "company", S("SELECT AVG(salary)\nFROM   employees;", rows=1)),
    E("S06-02", "company", S("SELECT emp_id, emp_name, salary\nFROM   employees\nWHERE  salary > (SELECT AVG(salary)\n                 FROM   employees)\nORDER  BY emp_id;", rows=4)),
    E("S06-03", "company", S("SELECT customer_id\nFROM   orders\nWHERE  amount >= 1000000\nORDER  BY order_id;", rows=4)),
    E("S06-04", "company", S("SELECT customer_id, customer_name\nFROM   customers\nWHERE  customer_id IN (SELECT customer_id\n                       FROM   orders\n                       WHERE  amount >= 1000000)\nORDER  BY customer_id;", rows=3)),
    E("S06-05", "company", S("SELECT c.customer_id,\n       EXISTS (SELECT 1\n               FROM   orders AS o\n               WHERE  o.customer_id = c.customer_id)\n         AS has_order\nFROM   customers AS c\nORDER  BY c.customer_id;", rows=8)),
    E("S06-06", "company", S("SELECT c.customer_id, c.customer_name\nFROM   customers AS c\nWHERE  EXISTS (SELECT 1\n               FROM   orders AS o\n               WHERE  o.customer_id = c.customer_id)\nORDER  BY c.customer_id;", rows=6)),
    E("S06-07", "company", S("SELECT c.customer_id, c.customer_name\nFROM   customers AS c\nWHERE  NOT EXISTS (SELECT 1\n                   FROM   orders AS o\n                   WHERE  o.customer_id = c.customer_id)\nORDER  BY c.customer_id;", rows=2)),
    E("S06-08", "company", S("WITH totals AS (\n  SELECT customer_id, SUM(amount) AS total\n  FROM   orders\n  WHERE  status <> '취소'\n  GROUP  BY customer_id\n)\nSELECT c.customer_name, t.total\nFROM   totals AS t\n"
                             "JOIN   customers AS c ON c.customer_id = t.customer_id\nWHERE  t.total >= 1000000\nORDER  BY t.total DESC;", rows=3)),
    E("S06-09", "company", S("SELECT location AS city\nFROM   departments\nWHERE  location IS NOT NULL\nUNION\nSELECT city\nFROM   customers\nWHERE  city IS NOT NULL\nORDER  BY city;", rows=5)),
    E("S06-10", "company", S("SELECT location AS city\nFROM   departments\nWHERE  location IS NOT NULL\nUNION ALL\nSELECT city\nFROM   customers\nWHERE  city IS NOT NULL\nORDER  BY city;", rows=12)),
    E("S06-11", "company", S("SELECT emp_id, emp_name\nFROM   employees\nWHERE  dept_id = (SELECT dept_id\n                  FROM   departments\n                  WHERE  location = '서울');", err=1242)),
    E("S06-12", "company", S("SELECT emp_id, emp_name\nFROM   employees\nWHERE  dept_id IN (SELECT dept_id\n                   FROM   departments\n                   WHERE  location = '서울')\nORDER  BY emp_id;", rows=5)),
    E("S06-13", "company", S("SELECT emp_id, emp_name, salary\nFROM   employees\nWHERE  salary = (SELECT MAX(salary)\n                 FROM   employees)\nORDER  BY emp_id;", rows=1)),
    E("S06-14", "company", S("SELECT d.dept_id, d.dept_name\nFROM   departments AS d\nWHERE  NOT EXISTS (SELECT 1\n                   FROM   employees AS e\n                   WHERE  e.dept_id = d.dept_id)\nORDER  BY d.dept_id;", rows=1)),
    E("S06-15", "company", S("SELECT dept_id, dept_name\nFROM   departments\nWHERE  dept_id NOT IN (SELECT dept_id\n                       FROM   employees);", rows=0)),
    E("S06-16", "company", S("SELECT dept_id, dept_name\nFROM   departments\nWHERE  dept_id NOT IN (SELECT dept_id\n                       FROM   employees\n                       WHERE  dept_id IS NOT NULL);", rows=1)),
    E("S06-17", "company", S("SELECT c.customer_id, c.customer_name\nFROM   customers AS c\nJOIN   orders AS o ON o.customer_id = c.customer_id\nWHERE  o.amount >= 1000000\nORDER  BY c.customer_id;", rows=4)),
]

FIVE = "SELECT salary FROM employees WHERE emp_id = 5;"
BOSS = S("SELECT emp_name, salary FROM employees WHERE emp_id = 1;", rows=1)
SWAP = ("START TRANSACTION;", "UPDATE orders SET status = '취소' WHERE order_id = 1011;", "INSERT INTO orders\n  (order_id, customer_id, order_date, amount)\nVALUES (1013, 1, '2026-12-28', 1800000);")
SWAPPED = "SELECT order_id, amount, status FROM orders\nWHERE  order_id IN (1011, 1013) ORDER BY order_id;"


def two(level, *steps):
    """Two sessions on the line of employee 5: ("A", statement, {options})."""
    first = [S(f"SET SESSION TRANSACTION ISOLATION LEVEL {level};", who="A")] if level else []
    return first + [S(q, who=w, **(o[0] if o else {})) for w, q, *o in steps]


UP = "UPDATE employees SET salary = {} WHERE emp_id = 5;"

S07 = [
    E("S07-01", "company", "INSERT INTO orders\n  (order_id, customer_id,\n   order_date, amount)\nVALUES (1013, 7, '2026-12-28', 500000);",
      S("SELECT customer_id, status, note\nFROM   orders WHERE order_id = 1013;", rows=1)),
    E("S07-02", "company", "UPDATE orders\nSET    status = '배송'\nWHERE  order_id = 1012;", S("SELECT order_id, status\nFROM   orders WHERE order_id = 1012;", rows=1)),
    E("S07-03", "company", "DELETE FROM orders\nWHERE  order_id = 1005;", S("SELECT COUNT(*)\nFROM   orders;", rows=1)),
    # an order is taken back and another one put in its place: both or neither
    E("S07-04", "company", *SWAP, "COMMIT;", S(SWAPPED, rows=2)),
    E("S07-05", "company", *SWAP, "ROLLBACK;", S(SWAPPED, rows=1)),
    E("S07-06", "company", "START TRANSACTION;", UP.format(5000000), "CREATE TABLE memo (id INT);", "ROLLBACK;", S(FIVE, rows=1)),
    # two sessions, the same line
    E("S07-07", "company", *two(None, ("A", "START TRANSACTION;"), ("A", UP.format(4300000)), ("B", FIVE), ("B", UP.format(4400000), {"waits": True}), ("A", "COMMIT;"), ("B", FIVE))),
    E("S07-08", "company", *two("REPEATABLE READ", ("A", "START TRANSACTION;"), ("A", FIVE), ("B", UP.format(4300000)), ("A", FIVE), ("A", UP.format("salary + 50000").replace(" WHERE", "\nWHERE "), {"err": 1020}), ("A", FIVE))),
    E("S07-09", "company", *two("READ COMMITTED", ("A", "START TRANSACTION;"), ("A", FIVE), ("B", UP.format(4300000)), ("A", FIVE), ("A", UP.format("salary + 50000").replace(" WHERE", "\nWHERE ")), ("A", "COMMIT;"), ("A", FIVE))),
    # WHERE forgotten: for good, and with a way back
    E("S07-10", "company", "UPDATE employees SET salary = 4300000;", "ROLLBACK;", BOSS),
    E("S07-11", "company", "START TRANSACTION;", "UPDATE employees SET salary = 4300000;", "ROLLBACK;", BOSS),
    E("S07-12", "company", "UPDATE employees\nSET    dept_id = 10\nWHERE  emp_id = 8;", S("SELECT emp_id, emp_name, dept_id\nFROM   employees\nWHERE  emp_id = 8;", rows=1)),
    E("S07-13", "company", "START TRANSACTION;", "DELETE FROM orders\nWHERE  status = '취소';", S("SELECT COUNT(*)\nFROM   orders;", rows=1), "ROLLBACK;", S("SELECT COUNT(*)\nFROM   orders;", rows=1)),
    E("S07-14", "company", S("SELECT @@autocommit, @@transaction_isolation;", rows=1)),
    E("S07-15", "company", *two(None, ("A", "START TRANSACTION;"), ("A", UP.format(4300000)), ("B", "SET SESSION innodb_lock_wait_timeout = 2;"), ("B", UP.format(4400000), {"waits": True, "err": 1205}), ("A", "COMMIT;", {"after": "B"}), ("B", FIVE))),
]

PRODUCTS = """CREATE TABLE products (
  product_id    INT           AUTO_INCREMENT PRIMARY KEY,
  product_name  VARCHAR(20)   NOT NULL UNIQUE,
  price         DECIMAL(10,2) NOT NULL CHECK (price >= 0),
  status        VARCHAR(10)   NOT NULL DEFAULT '판매',
  made_on       DATE,
  created_at    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP
);"""
# parents before children: the four tables of T06, made by hand
MINE = ("CREATE TABLE my_students (\n  student_id    INT          PRIMARY KEY,\n  student_name  VARCHAR(30)  NOT NULL,\n  email         VARCHAR(100) NOT NULL UNIQUE\n);",
        "CREATE TABLE my_instructors (\n  instructor_id    INT          PRIMARY KEY,\n  instructor_name  VARCHAR(30)  NOT NULL\n);",
        "CREATE TABLE my_courses (\n  course_id      INT          PRIMARY KEY,\n  course_name    VARCHAR(50)  NOT NULL,\n  instructor_id  INT          NOT NULL,\n"
        "  FOREIGN KEY (instructor_id)\n    REFERENCES my_instructors (instructor_id)\n);",
        "CREATE TABLE my_enrollments (\n  student_id  INT,\n  course_id   INT,\n  PRIMARY KEY (student_id, course_id),\n  FOREIGN KEY (student_id) REFERENCES my_students (student_id),\n"
        "  FOREIGN KEY (course_id)  REFERENCES my_courses (course_id)\n);")
TEAMS = ("CREATE TABLE teams (\n  team_id    INT PRIMARY KEY,\n  team_name  VARCHAR(20) NOT NULL\n);", "CREATE TABLE members (\n  member_id  INT PRIMARY KEY,\n  team_id    INT\n);",
         "INSERT INTO teams\nVALUES (1, '가'), (2, '나');", "INSERT INTO members\nVALUES (11, 1), (12, 1), (21, 2);")


def rule(word, change, err=None):
    look = () if err else (S("SELECT member_id, team_id FROM members\nORDER  BY member_id;"),)
    return (*TEAMS, f"ALTER TABLE members\n  ADD FOREIGN KEY (team_id) REFERENCES teams (team_id)\n  ON DELETE {word} ON UPDATE {word};", S(change, err=err) if err else change, *look)


GONE, MOVED = "DELETE FROM teams WHERE team_id = 1;", "UPDATE teams SET team_id = 9 WHERE team_id = 1;"

S08 = [
    E("S08-01", "company", PRODUCTS, "INSERT INTO products (product_name, price)\nVALUES ('키보드', 45000), ('마우스', 19900.5);",
      S("SELECT product_id, product_name, price, status, made_on\nFROM   products\nORDER  BY product_id;", rows=2)),
    E("S08-02", "company", "ALTER TABLE departments\n  ADD COLUMN phone VARCHAR(20);", S("DESCRIBE departments;", rows=4)),
    E("S08-03", "company", "CREATE TABLE memo (id INT PRIMARY KEY);", "DROP TABLE memo;", S("DROP TABLE departments;", err=1451)),
    E("S08-04", "academy", *MINE),
    E("S08-05", "academy", *MINE, "INSERT INTO my_students    SELECT * FROM students;", "INSERT INTO my_instructors SELECT * FROM instructors;", "INSERT INTO my_courses     SELECT * FROM courses;",
      "INSERT INTO my_enrollments SELECT * FROM enrollments;",
      S("SELECT s.student_name, c.course_name, i.instructor_name\nFROM   my_enrollments AS e\nJOIN   my_students    AS s ON s.student_id    = e.student_id\nJOIN   my_courses     AS c ON c.course_id     = e.course_id\n"
        "JOIN   my_instructors AS i ON i.instructor_id = c.instructor_id\nORDER  BY e.student_id, e.course_id;", rows=4)),
    # a value that does not fit is turned away by the type itself, before any other rule
    E("S08-06", "company", PRODUCTS, S("INSERT INTO products (product_name, price)\nVALUES ('키보드', '비쌈');", err=1366), S("INSERT INTO products (product_name, price)\nVALUES ('아주 긴 이름이라서 스무 글자를 넘는 키보드', 45000);", err=1406)),
    E("S08-07", "company", PRODUCTS, S("INSERT INTO products (product_name, price, made_on)\nVALUES ('키보드', 45000, '2026-02-30');", err=1292), S("INSERT INTO products (product_name, price)\nVALUES ('키보드', 100000000);", err=1264)),
    E("S08-08", "company", *rule("RESTRICT", GONE, 1451)),
    E("S08-09", "company", *rule("RESTRICT", MOVED, 1451)),
    E("S08-10", "company", *rule("CASCADE", GONE)),
    E("S08-11", "company", *rule("CASCADE", MOVED)),
    E("S08-12", "company", *rule("SET NULL", GONE)),
    E("S08-13", "company", *rule("SET NULL", MOVED)),
    E("S08-14", "company", "CREATE TEMPORARY TABLE pay (\n  a DOUBLE,\n  b DECIMAL(10,2)\n);", "INSERT INTO pay\nVALUES (0.1, 0.1), (0.2, 0.2);", S("SELECT SUM(a), SUM(b),\n       SUM(a) = 0.3, SUM(b) = 0.3\nFROM   pay;", rows=1)),
    E("S08-15", "company", "CREATE TEMPORARY TABLE visits (\n  small INT,\n  big   BIGINT\n);", "INSERT INTO visits (big)\nVALUES (2147483648);", S("INSERT INTO visits (small)\nVALUES (2147483648);", err=1264)),
    E("S08-16", "company", "CREATE TABLE notices (\n  notice_id  INT AUTO_INCREMENT PRIMARY KEY,\n  title      VARCHAR(100) NOT NULL,\n  body       TEXT,\n  posted_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP\n);",
      S("DESCRIBE notices;", rows=4)),
    E("S08-17", "company", "ALTER TABLE employees\n  ADD COLUMN work_type VARCHAR(10) NOT NULL DEFAULT '정규';", S("SELECT emp_id, emp_name, work_type\nFROM   employees\nWHERE  emp_id <= 3\nORDER  BY emp_id;", rows=3)),
    E("S08-18", "academy", S(MINE[2], err=1005)),
    E("S08-19", "company", PRODUCTS, "INSERT INTO products (product_name, price)\nVALUES ('키보드', 45000), ('마우스', 19900);", "DELETE FROM products WHERE product_id = 2;", "INSERT INTO products (product_name, price)\nVALUES ('모니터', 210000);",
      S("SELECT product_id, product_name\nFROM   products\nORDER  BY product_id;", rows=2)),
    E("S08-20", "company", "SET SESSION time_zone = '+09:00';", "CREATE TEMPORARY TABLE times (\n  a DATETIME,\n  b TIMESTAMP\n);", "INSERT INTO times\nVALUES ('2026-12-28 09:00:00', '2026-12-28 09:00:00');", "SET SESSION time_zone = '+00:00';",
      S("SELECT a, b\nFROM   times;", rows=1)),
]

def plan(sql, **kw):
    return S("EXPLAIN\n" + sql, vary=("rows",), **kw)


CITY = "SELECT COUNT(*), SUM(amount)\nFROM   index_lab\nWHERE  city = 'c1';"
BIG = {"needs": ("index",)}
SIZE = S("SELECT TABLE_NAME, DATA_LENGTH, INDEX_LENGTH\nFROM   information_schema.TABLES\nWHERE  TABLE_NAME = 'index_lab';", rows=1, vary=("DATA_LENGTH", "INDEX_LENGTH"))
S09 = [
    # what the drawing of the two trees is made of
    E("S09-01", "company", S("SELECT emp_id, emp_name, dept_id\nFROM   employees\nORDER  BY emp_id;", rows=10)),
    E("S09-02", "company", plan(CITY, rows=1), S(CITY, rows=1, timed=7), **BIG),
    E("S09-03", "company", "CREATE INDEX ix_city\nON index_lab (city);", plan(CITY, rows=1), S(CITY, rows=1, timed=7), **BIG),
    E("S09-04", "company", "CREATE INDEX ix_date_amount\nON index_lab (order_date, amount);", plan("SELECT *\nFROM   index_lab\nWHERE  order_date = '2026-05-01'\n  AND  amount > 500000;", rows=1), **BIG),
    E("S09-05", "company", "CREATE INDEX ix_date_amount\nON index_lab (order_date, amount);", plan("SELECT *\nFROM   index_lab\nWHERE  amount = 1000;", rows=1), **BIG),
    E("S09-06", "company", "CREATE INDEX ix_city\nON index_lab (city);", S("SHOW INDEX FROM index_lab;", rows=2, vary=("Cardinality",)), **BIG),
    E("S09-07", "company", "CREATE INDEX ix_city\nON index_lab (city);", "DROP INDEX ix_city\nON index_lab;", plan(CITY, rows=1), **BIG),
    E("S09-08", "company", "ANALYZE TABLE index_lab;", SIZE, "CREATE INDEX ix_city\nON index_lab (city);", "CREATE INDEX ix_date_amount\nON index_lab (order_date, amount);", "ANALYZE TABLE index_lab;", SIZE, **BIG),
    # an index that is there and is not used
    E("S09-09", "company", "CREATE INDEX ix_city\nON index_lab (city);", plan("SELECT *\nFROM   index_lab\nWHERE  city <> 'c1';", rows=1), **BIG),
    E("S09-10", "company", "CREATE INDEX ix_city\nON index_lab (city);", plan("SELECT *\nFROM   index_lab\nWHERE  city LIKE '%10';", rows=1), **BIG),
    E("S09-11", "company", "CREATE INDEX ix_city\nON index_lab (city);", plan("SELECT *\nFROM   index_lab\nWHERE  city LIKE 'c10%';", rows=1), **BIG),
    E("S09-12", "company", "CREATE INDEX ix_date\nON index_lab (order_date);", plan("SELECT *\nFROM   index_lab\nWHERE  order_date = '2026-05-01';", rows=1), **BIG),
    E("S09-13", "company", plan("SELECT *\nFROM   index_lab\nWHERE  id = 500;", rows=1), **BIG),
    E("S09-14", "company", S("SELECT emp_id, emp_name\nFROM   employees\nWHERE  dept_id = 20\nORDER  BY emp_id;", rows=2, timed=7),
      S("SELECT emp_id, emp_name\nFROM   employees IGNORE INDEX (fk_emp_dept)\nWHERE  dept_id = 20\nORDER  BY emp_id;", rows=2, timed=7)),
    E("S09-15", "company", plan("SELECT dept_id, dept_name\nFROM   departments;", rows=1)),
]

def account(name, *grants):
    return (f"CREATE USER '{name}'@'localhost'\nIDENTIFIED BY 'only-in-this-lab';", *(f"GRANT {g}\nTO '{name}'@'localhost';" for g in grants))


READER = account("lab_reader", "SELECT\nON hacknyang_company_lab.*")
APP = {"who": "B", "user": "lab_app"}
COUNT = "SELECT COUNT(*) FROM orders;"
S10 = [
    E("S10-01", "company", *READER, "SHOW GRANTS FOR 'lab_reader'@'localhost';"),
    E("S10-02", "company", *READER, S(COUNT, who="B", user="lab_reader", rows=1), S("DELETE FROM orders\nWHERE  order_id = 1001;", who="B", user="lab_reader", err=1142)),
    E("S10-03", "company", *READER, "REVOKE SELECT\nON hacknyang_company_lab.*\nFROM 'lab_reader'@'localhost';", "SHOW GRANTS FOR 'lab_reader'@'localhost';", "DROP USER 'lab_reader'@'localhost';"),
    E("S10-04", "company", "PREPARE find_emp FROM\n'SELECT emp_id, emp_name\n FROM   employees\n WHERE  emp_name = ?\n ORDER  BY emp_id';",
      S("EXECUTE find_emp USING '김서준';", rows=2), S("EXECUTE find_emp USING 'O''Brien';", rows=0)),
    # the backup, the accident, the way back
    E("S10-05", "company", SUMS, Q("mariadb-dump --single-transaction \\\n  hacknyang_company_lab > backup.sql"), "DELETE FROM orders;", S(COUNT, rows=1),
      Q("mariadb hacknyang_company_lab < backup.sql"), S(COUNT, rows=1), SUMS),
    E("S10-06", "company", *account("lab_app", "ALL PRIVILEGES\nON hacknyang_company_lab.*"), S("DELETE FROM orders;", **APP), S(COUNT, rows=1, **APP)),
    E("S10-07", "company", *account("lab_app", "SELECT, INSERT, UPDATE\nON hacknyang_company_lab.*"), S("DELETE FROM orders;", err=1142, **APP), S(COUNT, rows=1, **APP)),
    E("S10-08", "company", *account("lab_hr", "SELECT\nON hacknyang_company_lab.employees"), S("SELECT COUNT(*) FROM employees;", who="B", user="lab_hr", rows=1),
      S(COUNT, who="B", user="lab_hr", err=1142), "DROP USER 'lab_hr'@'localhost';"),
    # a backup is tried by restoring it beside the original
    E("S10-09", "company", Q("mariadb-dump --single-transaction \\\n  hacknyang_company_lab > backup.sql"), "CREATE DATABASE hacknyang_restore_check;", Q("mariadb hacknyang_restore_check < backup.sql"),
      "CHECKSUM TABLE\n  hacknyang_company_lab.orders,\n  hacknyang_restore_check.orders;", "DROP DATABASE hacknyang_restore_check;"),
]

F = [
    E("F-01", "company", "SELECT @@sql_mode;", S("SELECT dept_id, emp_name, COUNT(*)\nFROM   employees\nGROUP  BY dept_id\nORDER  BY dept_id;", rows=6)),
    E("F-02", "company", "SELECT @@transaction_isolation, @@innodb_snapshot_isolation;"),
    # said in words in S07: error 1020 takes the whole transaction back, error 1205 only its own statement
    E("F-03", "company", S("START TRANSACTION;", who="A"), S("SELECT salary FROM employees WHERE emp_id = 5;", who="A"), S("UPDATE employees SET salary = 1 WHERE emp_id = 6;", who="A"),
      S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="B"), S("UPDATE employees SET salary = salary + 50000 WHERE emp_id = 5;", who="A", err=1020),
      S("SELECT salary FROM employees WHERE emp_id = 6;", who="A")),
    E("F-04", "company", S("START TRANSACTION;", who="A"), S("UPDATE employees SET salary = 4300000 WHERE emp_id = 5;", who="A"), S("SET SESSION innodb_lock_wait_timeout = 1;", who="B"),
      S("START TRANSACTION;", who="B"), S("UPDATE employees SET salary = 7 WHERE emp_id = 6;", who="B"), S("UPDATE employees SET salary = 4400000 WHERE emp_id = 5;", who="B", waits=True, err=1205),
      S("COMMIT;", who="B"), S("SELECT salary FROM employees WHERE emp_id = 6;", who="B")),
    # the two SELECTs of a UNION need the same number of columns; an UPDATE that changes nothing touches the line all the same
    E("F-05", "company", S("SELECT 1 UNION SELECT 1, 2;", err=1222)),
    E("F-08", "company", "CREATE TABLE memo (id INT PRIMARY KEY);", "START TRANSACTION;", "UPDATE employees SET salary = 1 WHERE emp_id = 5;", "ALTER TABLE memo ADD note TEXT;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;", "START TRANSACTION;", "UPDATE employees SET salary = 2 WHERE emp_id = 5;", "TRUNCATE TABLE memo;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;", "START TRANSACTION;", "UPDATE employees SET salary = 3 WHERE emp_id = 5;", "DROP TABLE memo;", "ROLLBACK;",
      "SELECT salary FROM employees WHERE emp_id = 5;"),
    E("F-09", "company", S("INSERT INTO departments VALUES (10, '새 부서', NULL);", err=1062), S("INSERT INTO departments VALUES (70, '보안', NULL);", err=1062),
      S("INSERT INTO departments VALUES (70, NULL, NULL);", err=1048), S("UPDATE employees SET dept_id = 99 WHERE emp_id = 1;", err=1452),
      S("DELETE FROM departments WHERE dept_id = 10;", err=1451), S("UPDATE employees SET salary = 0 WHERE emp_id = 1;", err=4025),
      S("UPDATE departments SET location = REPEAT('가', 31) WHERE dept_id = 10;", err=1406)),
    E("F-13", "company", "SELECT @@collation_database, 'k' = 'K';"),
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

EXAMPLES = T01 + T03 + T04 + T05 + T06 + S01 + S02 + S03 + S04 + S05 + S06 + S07 + S08 + S09 + S10 + F
