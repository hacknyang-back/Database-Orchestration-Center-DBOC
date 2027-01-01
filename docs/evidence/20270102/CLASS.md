# 주문 한 건을 따라가는 Maestro 수업

[시작](../../../README.md) · [17단원과 평가](../../DB_BASICS.md) · [검증 기록](../../VERIFICATION.md) · [장비별 재시험](../../TO_VERIFY.md)

[실측과 시험 방법](RESULTS.md)에서 최초 진입 시간과 검증 범위를 볼 수 있습니다. 공유하기 전에 수업에서 쓸 단원을 한 번 열고 목차로 돌아오세요.

## 처음 5분

**고객이 완료 화면을 봤는데 목록에 주문이 없습니다. 다시 주문해도 될까요?**

Controller에서 로그인한 뒤 **학습·설계 → DB 기초 → 강의 시연으로 → 첫 5분 · 주문 R13 → 한 장면 실습**을 엽니다. 탭 저장을 거부하거나 공간이 부족해 전환을 보류한 경우 공유를 중단합니다. **강의 시연** 문구가 있고 운영 메뉴와 계정이 숨겨진 다음에 브라우저 탭만 공유하세요. 개인 학습으로 돌아가거나 운영 화면을 열기 전에 화면 공유를 끕니다. 학생 자료는 목차의 **학생 A4 실습지 받기**, 강사용 정답은 시연 목차의 **강사 시연표 받기**로 따로 저장합니다. 두 HTML 모두 내려받은 뒤 로컬 브라우저에서 열고 A4로 인쇄합니다. 자가평가 답과 교재 해설은 브라우저에서 볼 수 있습니다. 시험 보안이나 자격 인증을 제공하지 않습니다.

1. 0~1분에 같은 요청 키로 확인할 사실을 하나 적습니다. 장면의 직접 입력은 장면을 바꾸거나 닫을 때 지워집니다. 이름이나 실제 주문번호를 적지 않습니다.
2. 1~3분에 →로 한 번만 관찰합니다. R13, 응답, Primary와 앱 조회 서버, 조회 조건을 짚습니다. 어느 가설을 배제할 수 있는지 선택하고 R로 해설을 공개합니다.
3. 3~4분에 조건을 바꿉니다. ←는 이전 상태, R은 해설 토글, Esc는 원래 단원입니다. 입력 중에는 방향키가 글자를 움직입니다. 버튼으로 초점을 옮기고 조작하세요.
4. 4~5분에 **응답 유실** 장면으로 넘어가 결론을 30초 동안 말합니다. 재주문 전에 동일 요청 키가 확정됐는지, 중복을 막는 범위와 재시도 계약이 무엇인지 확인합니다. 확인할 수 없으면 보류합니다.

## 터미널 준비

실습 파일은 공식 Ubuntu용 MariaDB 11.8 패키지의 서명과 SHA-256을 확인하고 별도 경로에 풀어 사용합니다. DB를 서비스로 설치하지 않습니다. 같은 버전의 server, server-core, client, client-core, common, libmariadb3와 필요한 libaio1, liburing2를 준비합니다. 저장소 루트와 [가상환경](../../INSTALL.md)에서 일반 사용자로 실행하세요. 빈 결과 경로만 허용합니다.

```bash
source .venv/bin/activate
test -x "$MARIADB_11_8_DIR/usr/sbin/mariadbd"
work=$(mktemp -d)
python scripts/basics_sql.py check --mariadb "$MARIADB_11_8_DIR"
python scripts/order_lab.py --mariadb "$MARIADB_11_8_DIR" --replication --out "$work/order.json"
```

첫 명령 묶음은 기존 실습을 매번 초기화하고, 두 번째 실험은 새 일회용 프로세스를 만듭니다. 루프백 전용 네트워크를 만들 수 없는 Linux에서는 마지막 줄의 `--replication`을 빼고 실행합니다. 이때는 복제 장면에 **확인 불가**가 나옵니다. 관리자 권한을 추가하지 마세요. Ctrl+C로 중단하면 해당 실험의 프로세스와 임시 데이터가 정리됩니다. 이전 파일을 덮지 말고 새 작업 폴더에서 재시작합니다.

**터미널 실험과 비교**를 펼쳐 방금 만든 JSON을 엽니다. 한 파일에 담긴 실습 전후만 비교합니다. 회차·별칭·세션·KST 시각·시작 후 경과를 확인하세요. 파일은 저장된 실측이며 서명된 증명서는 아닙니다. 출처가 불명확하면 열지 마세요. 교재 회차로 복귀해도 과거 기록입니다. 현재 상태는 시연을 끝내고 **서버 → 해당 서버 → 실습 전후 관측 비교**에서만 봅니다. 신뢰한 대상과 수집된 server_id, 도메인, 시각을 확인하고 **실습 전 고정**을 누릅니다. 허가된 전용 실습기의 터미널에서만 실습하고 새 SQL 수집 이후 **다시 관찰**합니다. 수집값의 동시 변화는 인과의 증명이 아닙니다. 기준이 모호하거나 접속·권한에 문제가 있으면 대상과 시점을 확인하고 재고정합니다. 다른 서버나 JSON과 자동 연결되지 않습니다.

## 50분 수업과 90분 확장

아래 SQL은 전용 일회용 실습기의 터미널 두 개에서만 사용합니다. `order_lab.py`로 재생 자료를 얻는 경우 스크립트가 직접 같은 종류의 실험을 실행합니다. 수동 실습과 자동 실험은 서로 다른 회차입니다. 연결이 없을 때는 해당 단원의 **한 장면 실습**에서 교재 회차를 쓰고 학생에게 출처를 말하게 합니다.

| 분 | 강사 질문과 동작 | 확인할 값 · 흔한 오답 · 다음 확인 |
| --- | --- | --- |
| 0~5 | S10 주문 R13에서 위 시연 | 목록 0건으로 재시도 금지. 응답과 확정을 나눕니다. |
| 5~10 | T05 학생과 수강에서 101 선택, 동명이인과 중복 신청으로 이동 | 3명과 관계 4건. 이름이 같아도 다른 키입니다. 같은 두 키가 다시 오는지 봅니다. |
| 10~25 | S05 고객과 주문에서 B와 C를 선택하고 아래 JOIN을 실행 | B에는 취소만, C는 원본 없음. COUNT(*)도 0이라는 오답은 NULL 확장 행으로 확인합니다. |
| 25~40 | S07 두 세션에서 아래 A와 B를 번갈아 실행. A를 풀기 전에 관측 | B의 일반 읽기는 100. 같은 행 갱신 대기는 교착의 증명이 아닙니다. 권한이 없으면 시간 지연만 기록합니다. |
| 40~45 | S08 같은 장면에서 COMMIT과 ROLLBACK, 스냅숏과 1205 비교 | 기존 읽기와 새 읽기, 이전 변경이 유지됐는지 확인합니다. 대기 종료와 트랜잭션 종료를 구분합니다. |
| 45~50 | S09 인덱스에서 c1과 c2를 전후로 비교하고 30초 설명 | 먼저 건수와 합계, 다음 key·추정 rows·실측 r_rows·예열 시간. ANALYZE는 실행합니다. 허가된 실습 SELECT만 씁니다. |
| 50~60 | S10 수신과 적용에서 R13을 어디서 읽었는지 질문. 복제 실습기의 `SHOW REPLICA STATUS\G` | 같은 도메인과 계보부터 대조. 수신 7과 적용 6, 박동 순번 1, 앱 읽기 0건을 구별합니다. 0초로 일치를 추정하지 않습니다. |
| 60~70 | 역할과 경로에서 중단 지점을 고른 뒤 기존 Explorer 교대·쿼럼·라우팅 열기 | MEMORY만 바뀌면 RUNTIME과 새 연결을 확인합니다. 구 연결을 따로 봅니다. 응답 불가와 차단은 다릅니다. |
| 70~85 | 복원 범위에서 아래 8단계 검산, R13이 돌아오는 시점 예측 | 생성·해시·적재·전체 비교·앱 조회는 별개입니다. binlog 구간 없이 13건을 약속하지 않습니다. |
| 85~90 | 종합 발표 뒤 선택 구두 평가 | 결론, 근거 두 가지, 배제한 가설, 모르는 점, 다음 행동을 각각 혼자 설명했는지 평가합니다. |

### 고객과 주문

새 세션에서 실습용 DB를 선택하고 아래 임시 표를 만듭니다. 끝나면 연결을 닫습니다. 마지막 SELECT의 AND만 WHERE로 바꿔 반복합니다.

```sql
CREATE TEMPORARY TABLE people (id CHAR(1) PRIMARY KEY);
INSERT INTO people VALUES ('A'),('B'),('C');
CREATE TEMPORARY TABLE ticket (k INT PRIMARY KEY,id CHAR(1),paid INT,amount DECIMAL(8,2));
INSERT INTO ticket VALUES (1,'A',1,100),(2,'A',0,50),(3,'B',0,70);
SELECT p.id, COUNT(t.k), COUNT(*), SUM(t.amount)
FROM people p LEFT JOIN ticket t ON p.id=t.id AND t.paid=1
GROUP BY p.id ORDER BY p.id;
```

ON에 조건을 넣으면 A는 1·1·100.00, B와 C는 각각 0·1·NULL입니다. WHERE에서는 A만 남습니다. 결과를 클릭해 빠진 주문의 상태를 확인합니다. 화면은 SQL의 의미를 설명하는 단계도입니다. 실제 접근 방식은 EXPLAIN으로 확인합니다.

### 두 세션

A에서 새 전용 스키마를 만듭니다. 이름이 이미 있으면 **중단**하고 소유한 새 실습기에서 시작하세요. B는 같은 실습기에 접속합니다. 두 창에서 `SELECT CONNECTION_ID(),@@server_id,@@tx_isolation,@@autocommit;`으로 대상을 적습니다.

```sql
-- A
CREATE DATABASE maestro_pair;
USE maestro_pair;
CREATE TABLE wallet(id INT PRIMARY KEY,v INT) ENGINE=InnoDB;
INSERT INTO wallet VALUES (1,100),(2,100);
START TRANSACTION;
UPDATE wallet SET v=200 WHERE id=1;
-- B
USE maestro_pair;
SET SESSION innodb_lock_wait_timeout=30;
START TRANSACTION;
UPDATE wallet SET v=v+1 WHERE id=2;
SELECT v FROM wallet WHERE id=1;
UPDATE wallet SET v=v+1 WHERE id=1;
-- A에서 두 ID를 대조한 뒤 COMMIT 또는 ROLLBACK 한 가지만 선택
SELECT waiting_pid,blocking_pid FROM sys.innodb_lock_waits;
```

대기 관계를 못 읽으면 차단자를 추정하지 않습니다. 제한 시간 전에 A에서 `COMMIT;` 또는 `ROLLBACK;`합니다. B에서 1020이면 `ROLLBACK;` 후 새 트랜잭션에서 실습용 +1 한 문장만 다시 검산합니다. B에서 `COMMIT;` 후 양쪽에서 `SELECT * FROM wallet ORDER BY id;`로 확인합니다. 첫 행은 각각 201 또는 101입니다. 다른 회차를 시작할 때 두 창 모두 `ROLLBACK;` 후 이 실험이 직접 만든 행만 100으로 초기화합니다. 1205가 나면 B에서 `SELECT @@innodb_rollback_on_timeout,@@in_transaction;`과 2번 행을 먼저 봅니다. 양쪽을 롤백하고 사용한 전용 인스턴스를 폐기합니다. 다른 사람의 세션을 종료하지 않습니다.

### 백업 시점의 경계

[실험 코드](../../../scripts/order_lab.py)는 합성 회사 자료에 빈 표 하나를 더하고, 백업·추가 확정·파일 해시 재대조·빈 대상 적재·전체 비교·별도 읽기 계정 조회·목표 위치 복원·반례 검산을 수행합니다. 실험 동안 쓰는 주체는 하나입니다. 12건 합계 13,740,000에서 R13을 더하면 13,740,042입니다. 같은 파일 안에서 시작 위치와 확정 직후 끝 위치를 확인하고 그 구간만 별도 인스턴스에 적용합니다. 운영 환경의 로그 순환, 동시 쓰기나 장애 복구를 일반화하지 마세요. 시간은 적재 시작 이후 누적 시간입니다. RPO·RTO 목표와 앱 트래픽 재개 시간은 실습자가 따로 정하고 측정합니다.

## 설계 참고

- [DBeaver의 미확정 트랜잭션](https://dbeaver.com/docs/dbeaver/Pending-Transactions/)은 활성 세션에 열린 작업을 모읍니다. 두 연결의 확정 경계를 나란히 놓고 대기 판정에는 [MariaDB 대기 관계](https://mariadb.com/docs/server/reference/system-tables/sys-schema/sys-schema-views/innodb_lock_waits-and-xinnodb_lock_waits-sys-schema-views)를 따로 요구했습니다. [스냅숏 격리](https://mariadb.com/docs/server/server-usage/storage-engines/innodb/innodb-system-variables) 설정에 따른 쓰기 충돌도 구분합니다.
- [PMM Query Analytics](https://docs.percona.com/percona-monitoring-and-management/3/use/qan/index.html)의 집계에서 세부 근거로 이동하는 방식을 고객별 원본 행 찾기에 적용했습니다. 집계만으로 특정 요청의 성공을 판정하지 않습니다. [EXPLAIN](https://mariadb.com/docs/server/reference/sql-statements/administrative-sql-statements/analyze-and-explain-statements/explain)과 [ANALYZE](https://mariadb.com/docs/server/reference/sql-statements/administrative-sql-statements/analyze-and-explain-statements/analyze-statement)의 수치를 분리했습니다.
- [복제 상태](https://mariadb.com/docs/server/reference/sql-statements/administrative-sql-statements/show/show-replica-status), [Galera 지표](https://mariadb.com/docs/galera-cluster/high-availability/monitoring-mariadb-galera-cluster)와 [쿼럼](https://mariadb.com/docs/galera-cluster/high-availability/understanding-quorum-monitoring-and-recovery), [ProxySQL 계층](https://proxysql.com/documentation/main-runtime/multi-layer-configuration/)을 대조했습니다. 단일 지표만으로 앱 접근을 판정하지 않습니다. [시점 복구](https://mariadb.com/docs/server/server-usage/backup-and-restore/mariadb-backup/point-in-time-recovery-pitr-mariadb-backup)는 시작 위치와 목표가 핵심입니다. 여기서 검산한 백업은 논리 덤프입니다.
