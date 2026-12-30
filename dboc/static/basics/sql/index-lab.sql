-- HackNyang DB 기초: 인덱스 연습 표 (SQL 09에서만)
--
-- 하는 일      hacknyang_company_lab 안에 index_lab 표를 만들고 지어낸 자료 10만 줄을 넣습니다.
-- 먼저 할 일   company.sql을 먼저 돌립니다. 데이터베이스가 없으면 아무것도 하지 않고 멈춥니다.
-- 이미 있으면  index_lab 표가 있으면 아무것도 바꾸지 않고 멈춥니다.
--              지우는 일은 company-reset.sql이 합니다. (연습 데이터베이스 전체가 지워집니다)
-- 하지 않는 일 다른 데이터베이스와 계정은 건드리지 않습니다.
-- 주의         연습용 MariaDB에서만 쓰세요. 일하는 서버(운영 DB)에서는 돌리지 마세요.
--
-- seq_1_to_100000은 1부터 100000까지를 돌려주는 MariaDB의 Sequence 엔진입니다. 표를 따로 만들지 않아도 됩니다.
-- 값은 번호로 계산하므로 언제 만들어도 같습니다.
-- 이미 있는지는 두 번 봅니다. 먼저 짧은 문장이 오류로 알리고, 만드는 문장도 없을 때만 만듭니다.
-- 그래서 오류 뒤에도 계속 가는 source로 돌려도 아무것도 바뀌지 않습니다.

SET NAMES utf8mb4;

DELIMITER //
IF NOT EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_company_lab') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hacknyang_company_lab이 없습니다. company.sql을 먼저 돌리세요.';
END IF //
IF EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = 'hacknyang_company_lab' AND TABLE_NAME = 'index_lab') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'index_lab 표가 이미 있습니다. 아무것도 바꾸지 않았습니다.';
END IF //

IF EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_company_lab')
   AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = 'hacknyang_company_lab' AND TABLE_NAME = 'index_lab') THEN
  CREATE TABLE hacknyang_company_lab.index_lab (
    id          INT            NOT NULL,
    city        VARCHAR(10)    NOT NULL,
    order_date  DATE           NOT NULL,
    amount      DECIMAL(12,0)  NOT NULL,
    PRIMARY KEY (id)
  ) ENGINE=InnoDB;

  INSERT INTO hacknyang_company_lab.index_lab (id, city, order_date, amount)
  SELECT seq,
         CONCAT('c', 1 + seq * 7 % 100),
         '2026-01-01' + INTERVAL (seq * 13 % 365) DAY,
         1000 + seq * 37 % 900000
  FROM   hacknyang_company_lab.seq_1_to_100000;

  SELECT '만들었습니다: hacknyang_company_lab.index_lab' AS result, COUNT(*) AS row_count
  FROM   hacknyang_company_lab.index_lab;
END IF //
DELIMITER ;
