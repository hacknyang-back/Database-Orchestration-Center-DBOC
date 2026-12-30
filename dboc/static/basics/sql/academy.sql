-- HackNyang DB 기초: 교육기관 연습 자료 (이론 01, 03~06, SQL 08의 일부)
--
-- 하는 일      hacknyang_academy_lab 데이터베이스를 새로 만들고 표와 줄을 넣습니다.
--              students, instructors, courses, enrollments: 나눠 놓은 네 표
--              class_sheet, class_flat: 이론 06에서 쓰는 나누기 전의 표
-- 하지 않는 일 다른 데이터베이스와 계정은 건드리지 않습니다.
-- 이미 있으면  같은 이름의 데이터베이스가 있으면 아무것도 바꾸지 않고 멈춥니다.
--              처음부터 다시 하려면 academy-reset.sql을 먼저 돌립니다. (안의 자료가 모두 지워집니다)
-- 주의         연습용 MariaDB에서만 쓰세요. 일하는 서버(운영 DB)에서는 돌리지 마세요.
--
-- 이름과 값은 모두 지어낸 것입니다. 메일 주소는 예시용 example.com만 씁니다.
-- 이미 있는지는 두 번 봅니다. 먼저 짧은 문장이 오류로 알리고, 만드는 문장도 없을 때만 만듭니다.
-- 그래서 오류 뒤에도 계속 가는 source로 돌려도 아무것도 바뀌지 않습니다.

SET NAMES utf8mb4;

DELIMITER //
IF EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_academy_lab') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hacknyang_academy_lab이 이미 있습니다. 아무것도 바꾸지 않았습니다.';
END IF //

IF NOT EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'hacknyang_academy_lab') THEN
  CREATE DATABASE hacknyang_academy_lab CHARACTER SET utf8mb4;

  CREATE TABLE hacknyang_academy_lab.students (
    student_id    INT           NOT NULL,
    student_name  VARCHAR(30)   NOT NULL,
    email         VARCHAR(100)  NOT NULL,
    PRIMARY KEY (student_id),
    UNIQUE KEY uq_student_email (email)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_academy_lab.instructors (
    instructor_id    INT          NOT NULL,
    instructor_name  VARCHAR(30)  NOT NULL,
    PRIMARY KEY (instructor_id)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_academy_lab.courses (
    course_id      INT          NOT NULL,
    course_name    VARCHAR(50)  NOT NULL,
    instructor_id  INT          NOT NULL,
    PRIMARY KEY (course_id),
    CONSTRAINT fk_course_instructor FOREIGN KEY (instructor_id) REFERENCES hacknyang_academy_lab.instructors (instructor_id)
  ) ENGINE=InnoDB;

  CREATE TABLE hacknyang_academy_lab.enrollments (
    student_id  INT  NOT NULL,
    course_id   INT  NOT NULL,
    PRIMARY KEY (student_id, course_id),
    CONSTRAINT fk_enroll_student FOREIGN KEY (student_id) REFERENCES hacknyang_academy_lab.students (student_id),
    CONSTRAINT fk_enroll_course  FOREIGN KEY (course_id)  REFERENCES hacknyang_academy_lab.courses (course_id)
  ) ENGINE=InnoDB;

  INSERT INTO hacknyang_academy_lab.students (student_id, student_name, email) VALUES
    (101, '김민수', 'minsu@example.com'),
    (102, '이지은', 'jieun@example.com'),
    (103, '박준호', 'junho@example.com');
  INSERT INTO hacknyang_academy_lab.instructors (instructor_id, instructor_name) VALUES
    (201, '최강사'),
    (202, '정강사');
  INSERT INTO hacknyang_academy_lab.courses (course_id, course_name, instructor_id) VALUES
    (301, 'Linux',   201),
    (302, 'Docker',  201),
    (303, 'Network', 202);
  INSERT INTO hacknyang_academy_lab.enrollments (student_id, course_id) VALUES
    (101, 301), (101, 302), (102, 301), (103, 303);

  -- 이론 06의 출발점: 학생 한 명을 한 줄에 적고, 한 칸에 여러 과목을 쉼표로 모아 적었습니다.
  CREATE TABLE hacknyang_academy_lab.class_sheet (
    student_id        INT           NOT NULL,
    student_name      VARCHAR(30)   NOT NULL,
    email             VARCHAR(100)  NOT NULL,
    course_ids        VARCHAR(100)  NOT NULL,
    course_names      VARCHAR(200)  NOT NULL,
    instructor_ids    VARCHAR(100)  NOT NULL,
    instructor_names  VARCHAR(200)  NOT NULL,
    PRIMARY KEY (student_id)
  ) ENGINE=InnoDB;
  INSERT INTO hacknyang_academy_lab.class_sheet VALUES
    (101, '김민수', 'minsu@example.com', '301, 302', 'Linux, Docker', '201, 201', '최강사, 최강사'),
    (102, '이지은', 'jieun@example.com', '301',      'Linux',         '201',      '최강사'),
    (103, '박준호', 'junho@example.com', '303',      'Network',       '202',      '정강사');

  -- 같은 자료를 한 칸에 값 하나씩 적은 표(1NF)입니다. 아직 한 표에 모두 들어 있습니다.
  CREATE TABLE hacknyang_academy_lab.class_flat (
    student_id       INT           NOT NULL,
    student_name     VARCHAR(30)   NOT NULL,
    email            VARCHAR(100)  NOT NULL,
    course_id        INT           NOT NULL,
    course_name      VARCHAR(50)   NOT NULL,
    instructor_id    INT           NOT NULL,
    instructor_name  VARCHAR(30)   NOT NULL,
    PRIMARY KEY (student_id, course_id)
  ) ENGINE=InnoDB;
  INSERT INTO hacknyang_academy_lab.class_flat VALUES
    (101, '김민수', 'minsu@example.com', 301, 'Linux',   201, '최강사'),
    (101, '김민수', 'minsu@example.com', 302, 'Docker',  201, '최강사'),
    (102, '이지은', 'jieun@example.com', 301, 'Linux',   201, '최강사'),
    (103, '박준호', 'junho@example.com', 303, 'Network', 202, '정강사');

  SELECT '만들었습니다: hacknyang_academy_lab' AS result;
END IF //
DELIMITER ;
