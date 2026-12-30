-- HackNyang DB 기초: 회사 연습 자료 (SQL 01~10, 이론 03~05의 일부)
--
-- 하는 일      hacknyang_company_lab 데이터베이스를 새로 만들고 표 네 개와 줄을 넣습니다.
-- 하지 않는 일 다른 데이터베이스와 계정은 건드리지 않습니다.
-- 이미 있으면  같은 이름의 데이터베이스가 있으면 아무것도 바꾸지 않고 멈춥니다.
--              처음부터 다시 하려면 company-reset.sql을 먼저 돌립니다. (안의 자료가 모두 지워집니다)
-- 주의         연습용 MariaDB에서만 쓰세요. 일하는 서버(운영 DB)에서는 돌리지 마세요.
--
-- 이름과 값은 모두 지어낸 것입니다. 메일 주소는 예시용 example.com만 씁니다.
-- 이미 있는지는 두 번 봅니다. 먼저 짧은 문장이 오류로 알리고, 만드는 문장도 없을 때만 만듭니다.
-- 그래서 오류 뒤에도 계속 가는 source로 돌려도 아무것도 바뀌지 않습니다.

SET NAMES utf8mb4;

DELIMITER //
IF EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_company_lab') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hacknyang_company_lab이 이미 있습니다. 아무것도 바꾸지 않았습니다.';
END IF //

IF NOT EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_company_lab') THEN
  CREATE DATABASE hacknyang_company_lab CHARACTER SET utf8mb4;

  CREATE TABLE hacknyang_company_lab.departments (
    dept_id    INT          NOT NULL,
    dept_name  VARCHAR(30)  NOT NULL,
    location   VARCHAR(30)  NULL,
    PRIMARY KEY (dept_id),
    UNIQUE KEY uq_dept_name (dept_name)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_company_lab.employees (
    emp_id      INT            NOT NULL,
    emp_name    VARCHAR(30)    NOT NULL,
    dept_id     INT            NULL,
    manager_id  INT            NULL,
    salary      DECIMAL(12,0)  NOT NULL,
    hire_date   DATE           NOT NULL,
    email       VARCHAR(100)   NULL,
    PRIMARY KEY (emp_id),
    UNIQUE KEY uq_emp_email (email),
    CONSTRAINT fk_emp_dept    FOREIGN KEY (dept_id)    REFERENCES hacknyang_company_lab.departments (dept_id),
    CONSTRAINT fk_emp_manager FOREIGN KEY (manager_id) REFERENCES hacknyang_company_lab.employees (emp_id),
    CONSTRAINT ck_emp_salary  CHECK (salary > 0)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_company_lab.customers (
    customer_id    INT           NOT NULL,
    customer_name  VARCHAR(50)   NOT NULL,
    city           VARCHAR(30)   NULL,
    email          VARCHAR(100)  NULL,
    PRIMARY KEY (customer_id)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_company_lab.orders (
    order_id     INT            NOT NULL,
    customer_id  INT            NOT NULL,
    order_date   DATE           NOT NULL,
    amount       DECIMAL(12,0)  NOT NULL,
    status       VARCHAR(10)    NOT NULL DEFAULT '접수',
    note         VARCHAR(100)   NULL,
    PRIMARY KEY (order_id),
    CONSTRAINT fk_order_customer FOREIGN KEY (customer_id) REFERENCES hacknyang_company_lab.customers (customer_id),
    CONSTRAINT ck_order_amount   CHECK (amount >= 0)
  ) ENGINE=InnoDB;

  -- 품질관리(60)에는 직원이 없습니다.
  INSERT INTO hacknyang_company_lab.departments (dept_id, dept_name, location) VALUES
    (10, '인프라',   '서울'),
    (20, '보안',     '서울'),
    (30, '개발',     '대전'),
    (40, '영업',     '부산'),
    (50, '고객지원', '부산'),
    (60, '품질관리', NULL);

  -- 3번과 4번은 이름이 같은 다른 사람입니다. 8번과 10번은 아직 부서가 없습니다.
  INSERT INTO hacknyang_company_lab.employees (emp_id, emp_name, dept_id, manager_id, salary, hire_date, email) VALUES
    ( 1, '한지우', 10,   NULL, 6200000, '2019-03-04', 'jiwoo.han@example.com'),
    ( 2, '오세린', 20,   NULL, 6000000, '2019-08-19', 'serin.oh@example.com'),
    ( 3, '김서준', 10,   1,    4200000, '2021-01-11', 'seojun.kim@example.com'),
    ( 4, '김서준', 10,   1,    3900000, '2023-05-02', 'seojun.kim2@example.com'),
    ( 5, '문가온', 20,   2,    4200000, '2021-09-13', 'gaon.moon@example.com'),
    ( 6, '윤태오', 30,   1,    5100000, '2020-02-17', 'taeo.yoon@example.com'),
    ( 7, '배나은', 40,   NULL, 4500000, '2020-06-08', 'naeun.bae@example.com'),
    ( 8, '서이안', NULL, NULL, 3300000, '2026-11-02', NULL),
    ( 9, '노유찬', 50,   7,    3500000, '2024-04-15', 'yuchan.noh@example.com'),
    (10, '임다온', NULL, NULL, 3300000, '2026-12-01', NULL);

  -- 7번과 8번 고객은 주문이 없습니다.
  INSERT INTO hacknyang_company_lab.customers (customer_id, customer_name, city, email) VALUES
    (1, '푸른별상사', '서울', 'blue@example.com'),
    (2, '달빛식품',   '부산', 'moon@example.com'),
    (3, '구름의원',   '서울', NULL),
    (4, '무지개학원', '대전', 'rainbow@example.com'),
    (5, '바람건설',   NULL,   NULL),
    (6, '이슬서점',   '부산', 'dew@example.com'),
    (7, '노을여행',   '인천', 'sunset@example.com'),
    (8, '안개카페',   '제주', NULL);

  INSERT INTO hacknyang_company_lab.orders (order_id, customer_id, order_date, amount, status, note) VALUES
    (1001, 1, '2026-09-03', 1200000, '완료', NULL),
    (1002, 2, '2026-09-10',  350000, '완료', NULL),
    (1003, 1, '2026-09-21',  800000, '완료', '분할 납품'),
    (1004, 3, '2026-10-05', 2500000, '완료', NULL),
    (1005, 4, '2026-10-12',  600000, '취소', '일정 변경'),
    (1006, 1, '2026-10-20',  450000, '완료', NULL),
    (1007, 5, '2026-11-02', 5200000, '배송', NULL),
    (1008, 2, '2026-11-09',  350000, '완료', NULL),
    (1009, 6, '2026-11-16',   90000, '완료', NULL),
    (1010, 3, '2026-11-30',  700000, '배송', '오전 배송'),
    (1011, 1, '2026-12-07', 1500000, '접수', NULL),
    (1012, 5, '2026-12-14',       0, '접수', '견적 확인 중');

  SELECT '만들었습니다: hacknyang_company_lab' AS result;
END IF //
DELIMITER ;
