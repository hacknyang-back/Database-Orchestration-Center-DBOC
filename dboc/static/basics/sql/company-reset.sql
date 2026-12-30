-- HackNyang DB 기초: 회사 연습 자료 지우기
--
-- 지워지는 것  hacknyang_company_lab 데이터베이스 전체.
--              departments, employees, customers, orders와 SQL 09의 인덱스 연습 표,
--              그리고 그 안에 직접 만든 표와 바꾼 자료까지 모두 지워집니다. 되돌릴 수 없습니다.
-- 남는 것      다른 데이터베이스와 계정.
-- 주의         연습용 MariaDB에서만 쓰세요. 일하는 서버(운영 DB)에서는 돌리지 마세요.
--
-- 다시 만들려면 이 파일 다음에 company.sql을 돌립니다.

SET NAMES utf8mb4;
DROP DATABASE IF EXISTS hacknyang_company_lab;
SELECT '지웠습니다: hacknyang_company_lab' AS result;
