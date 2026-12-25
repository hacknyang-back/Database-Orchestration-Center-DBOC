# 검증 이력 (1~5차, 보안 검증 1.1, 안전성 개선 1.2, 보안 보완 1.2.1~1.2.3, 디자인과 백업·복원 1.3.0, 배포와 빠진 테이블 1.3.1)

[README](../README.md) · [보안 검증 보고서](SECURITY_AND_TRUST.md) · [설치](INSTALL.md) · [화면 갤러리](GALLERY.md)

이 문서는 개발 중 남긴 차수별 내부 보고서에서 **실제로 실행한 검증**만 옮긴 공개 요약입니다. 내부 주소, 계정 이름, 비밀정보, 원본 작업 로그는 싣지 않습니다. 원본 보고서와 로그는 공개 저장소 밖 내부 기록에 있습니다.

검증 등급은 세 가지로 구분합니다.

| 등급 | 뜻 |
| --- | --- |
| 실노드 검증됨 | 실습망 Ubuntu 22.04 VM 3대(MariaDB 11.8.10, ProxySQL 3.0.13)에서 DBOC Job Engine으로 실행하고 결과를 확인함 |
| L0 테스트만 | 단위·API 테스트(pytest). 실제 DB·SSH와 무관 |
| 미검증 | 실행하지 않음. 계획만 있음 |

실노드 검증은 1~5차(2026-12-07 ~ 2026-12-09)에 했습니다. **1.1.0-maestro 릴리스 준비 단계(2026-12-15)에서는 DB 노드가 꺼져 있어 실노드 검증을 다시 하지 않았습니다.** 1.1에서 바뀐 코드(로그인 시도 제한, 입력 검증, 자격 증명 이름 중복 처리, 수집기 예외 처리, Explorer 안내 문구)는 L0 테스트와 격리 인스턴스로만 확인했습니다.

## 1차 — Controller와 Standalone (실노드 검증됨, 2026-12-07)

| 항목 | 결과 |
| --- | --- |
| MariaDB 11.8 원격 설치 (14단계 배포 작업) | 성공 31초. 재적용은 '변경 없음'으로 멱등 |
| SSH 호스트 키 | DBOC 지문 = 노드 호스트 키 지문. 신뢰 전 연결 거부, 위조 키를 고정하면 `hostkey_mismatch`로 차단 |
| 서비스 시작·중지·재시작 | 멱등, 재시작은 승인 필요(대상 서버 이름 입력), PID 변경 확인 |
| 수집기 | 의도한 중지는 '유지보수', DBOC 밖 중지는 연속 실패 뒤 '장애', 복구 후 '운영' |
| SQL 콘솔 | 읽기 모드에서 DDL·`INTO OUTFILE`·다중 문장·실행형 주석 거부 |
| 기존 DB 보호 | 다른 배포의 MariaDB에 배포 시도 → 409. Import는 관찰 전용(서비스 PID·설정 파일 SHA-256 전후 동일) |
| 인증·CSRF | 최초 관리자 재생성 409, `X-DBOC` 헤더 없는 쓰기 403, 비밀번호 변경 후 기존 세션 401 |
| 데이터 보존 | 시험 데이터 테이블 CHECKSUM이 모든 시험 전후 동일 |
| 회귀 스크립트 | 20 / 20 |

발견·수정: 계정 생성 문장의 비밀번호 binlog 평문 기록(SF-01), 작업 로그의 비밀번호 해시(SF-02), 비밀번호 변경 입력 평문 표시(SF-03) 외 기능 결함 10여 건. 보안 관련 3건은 [보안 검증 보고서](SECURITY_AND_TRUST.md)의 발견·수정 이력에 있습니다.

## 2차 — GTID Replication (실노드 검증됨, 2026-12-07 ~ 12-08)

| 항목 | 결과 |
| --- | --- |
| Primary 1 + Replica 2 (GTID, TLS 복제) | 구성 성공. 지연은 하트비트(2초 해상도)·SBM·GTID 뒤처짐을 합치지 않고 따로 표시 |
| 데이터 일관성 점검 | 같은 GTID 도달 후 CHECKSUM, 모든 점검 일치 |
| Replica 직접 쓰기(errant GTID) 위험 | SQL 콘솔이 모델과 실시간 확인으로 이중 차단 |
| Switchover | 3회 성공, 데이터 손실 0 |
| 안내형 Failover → 격리 → 재합류 | 실제 Primary 중지 상태에서 성공. 확인된(ack) 쓰기 618건 손실 0. 자동 Failover는 없음(L1) |
| 장애 주입 (Replica·Primary `kill -9`, 정상 중지) | 실습 안전 지정 서버에서만 허용. 확인된 쓰기 손실 0 |
| 논리 백업 → 격리 복원 검증 → 범위 지정 복원 | 성공. 복원 검증은 임시 격리 인스턴스(네트워크·binlog 끔)에서, 운영 인스턴스 변경 없음 |

## 3차 — Galera Cluster (실노드 검증됨, 2026-12-08)

| 항목 | 결과 |
| --- | --- |
| Replication 3노드 → Galera 3노드 전환 | 성공, SST 2회, 전환 전 데이터 CHECKSUM 그대로 |
| 동시 쓰기 충돌 | 한쪽 COMMIT 1213, 최종 값 전 노드 동일 |
| 1대 정상·비정상 종료 | 남은 2대 Primary Component 유지, 재합류 IST, 손실 0 |
| 2대 비정상 종료 → 쿼럼 상실 | 남은 1대 non-Primary(1047), 쓰기 0건 수락 → 복구 후 손실 0 |
| 전체 정상·비정상 종료 | safe_to_bootstrap 또는 `--wsrep-recover`로 가장 앞선 노드 하나만 Bootstrap, 손실 0 |
| 위험 작업 거부 | Primary 생존 중 복구, 비정상 시 강제 SST, Galera에 Switchover 등 모두 409 |
| Galera → Replication 되돌리기 | 성공, 복제·TLS·GTID 정상, CHECKSUM 일치 |
| 네트워크 분할(iptables) | **미검증** (사용자 결정으로 제외) |

## 4차 — ProxySQL 접속 계층 (실노드 검증됨, 2026-12-08 ~ 12-09)

| 항목 | 결과 |
| --- | --- |
| ProxySQL 3.0.13 구축 (공식 저장소·서명 키 고정, Replica 노드 2대에 1대씩) | 9단계 성공, ProxySQL Cluster 동기화 |
| 쓰기·읽기 분리, 트랜잭션·잠금 읽기·힌트 writer 고정 | 프로브가 실제 실행 노드로 확인 |
| 지연 Replica 제외 | SQL 스레드 정지 2.5초 후 SHUNNED, 재개 후 ONLINE |
| 부하 중 Switchover | 쓰기 중단 4.3초, 확인된 쓰기 855건 손실 0 |
| 부하 중 Primary 장애 → 안내형 Failover | ProxySQL은 승격하지 않고 추종, 확인된 쓰기 1,010건 손실 0, 격리 노드 OFFLINE_HARD |
| Proxy 1대 전체 종료 | 앱이 다른 Proxy 주소로 0.2초 만에 재연결, 확인된 쓰기 893건 손실 0 |
| Galera 연동 (단일 writer + 대기 writer) | writer 장애 시 5.9초, 확인된 쓰기 1,433건 손실 0 |
| 앱 사용자 추가·제거 | 해시만 저장, 권한 밖 접근 1142, 잘못된 비밀번호 1045 |
| 예약 백업·보관·자동 복원 검증 | 스케줄러가 직접 실행·검증, 정책이 만든 백업만 정리 |
| VIP(Keepalived), HAProxy, 6032 TLS·방화벽 제한 | **구현하지 않음** (범위 밖) |

## 5차 — 기술 감수와 Maestro 통합 (2026-12-09)

| 항목 | 결과 | 등급 |
| --- | --- | --- |
| 1차 회귀 스크립트 | 20 / 20, 시험 데이터 CHECKSUM 그대로 | 실노드 검증됨 |
| Galera 전환·점검·되돌리기 + 접속 계층 재구성 | 성공 | 실노드 검증됨 |
| 비밀 비노출 대조 | 알려진 관리자 비밀번호·개인키 문자열이 저장소·로그·SQLite에 0건, 세 노드 최근 binlog에 평문 `IDENTIFIED BY` 0건 | 실노드 검증됨 |
| 브라우저 화면 (Firefox 헤드리스) | 일반 UI 51/51, Explorer 66/66, 브랜드·정책 39/39, 접속 계층 29/29, Galera 패널 11/11 | 실노드 검증됨(브라우저) |
| Architecture Explorer 11개 구성의 설명 문장 | 공식 문서와 대조해 기술 오류·오해 소지 문장 수정 | 문서 대조 |

**Explorer 한계**: 5차 감수는 설명 문장과 정책 비교를 공식 문서와 대조했습니다. 애니메이션의 단계 순서와 데이터 전달 경로(GTID·binlog·relay log·IO/SQL 스레드·지연, 반동기, Galera 인증·쿼럼·복구, ProxySQL 라우팅)를 공식 동작과 전수 대조하는 감수는 **후속 단계로 미뤘습니다**. 화면의 시뮬레이션 안내에도 같은 내용을 표시합니다. 모든 교육 애니메이션이 검증됐다는 뜻이 아닙니다.

## 1.1.0 준비 — 화면·설치·보안 검증 (2026-12-15)

| 항목 | 결과 | 등급 |
| --- | --- | --- |
| HADS 디자인 적용 후 화면 회귀 | 라이트·다크 × 1440/1024/390px, 넘침·콘솔 오류·쓰기 호출 없음 | 격리 인스턴스(브라우저) |
| 화면 이동 경합(늦게 끝난 화면) | 10 / 10, 수정 전 코드에서 같은 검사 실패 | 격리 인스턴스(브라우저) |
| 설치 스크립트 | 격리 컨테이너에서 가드 → 설치 → 서비스 → HTTPS → 최초 관리자 → 재시작 → 업그레이드 → 중지 29 / 29, 심은 Python 모듈 0건 로드 | 격리 컨테이너 |
| 공통 10개 분야 보안 검사 | [보안 검증 보고서](SECURITY_AND_TRUST.md)와 [증거 요약](evidence/20261215/) | 합성 데이터 격리 환경 |
| 실노드 회귀 | **이번 단계에서 실행하지 않음** (DB 노드 꺼짐) | 미검증 |

격리 인스턴스는 운영 Controller와 데이터·키·포트를 공유하지 않는 별도 프로세스입니다. 화면 회귀는 Controller DB 사본에서 수집기를 끈 상태로, 보안 검사는 빈 데이터 폴더와 합성 데이터(문서용 주소 192.0.2.0/24)로 했습니다.

## 1.1.0 — 등록 해제와 계정 복구 (2026-12-16)

서버·클러스터·접속 계층 등록 해제와 관리자 비밀번호 복구 도구를 1.1.0에 포함하기 위해 한 검증입니다. 모든 실행은 운영 Controller가 아니라 **검증된 백업의 사본**이나 임시 데이터 폴더의 격리 인스턴스에서 했고, 운영 Controller의 서버·클러스터·ProxySQL 등록, 마스터 키, SSH 자격 증명, 작업 이력은 변경하지 않았습니다(작업 전후 기준선 비교: 감사 로그·이벤트 증가분만 다름). DB 노드는 켜거나 변경하지 않았습니다.

| 항목 | 결과 | 등급 |
| --- | --- | --- |
| 단위·API 테스트 (`pytest tests`, 최종 코드) | 139 / 139 (등록 해제 35, 계정 복구 9 포함) | L0 테스트만 |
| 등록 해제 화면·이력 (`scripts/unregister_verify.py`) | 41 / 41: 영향 범위, 이름 입력, 막힌 사유, 접속 계층 → 클러스터 → 서버, 취소, 이력 보존, 재등록 시 관리 모드 미복원 | 격리 인스턴스(브라우저) |
| 정적 분석 (Bandit·Semgrep) | 새 코드에서 실제 결함 0(Bandit B608 4건 오탐, Semgrep 변화 없음) | 격리 환경 |
| 의존성·비밀·악성코드 | pip-audit 0건, Gitleaks 5건 모두 오탐(공개 지문·합성 문자열), ClamAV 4,450개 감염 0 | 격리 환경 |
| 동적 검사 (ZAP, 등록 해제 포함 `60ba270`) | 서버 오류 500 0건·예외 0건, 새 경로 퍼징 응답은 404·405·422뿐, 로그인 SQL 주입 경보 2건은 기존 오탐(SF-16) | 합성 데이터 격리 환경 |
| 네트워크·행위 | 밖으로 나간 연결은 일부러 실행한 합성 서버 SSH뿐, 등록 해제는 원격에 접속하지 않음 | 격리 환경 |
| 자동 보안 검토로 찾아 고친 문제 | SF-17~SF-21: 클러스터 해제 500, 서버 삭제 확인 없음, 클러스터 없는 백업 복원 500, 번호 재사용 위험, 재시도의 역할 검사 우회 | 단위 테스트·격리 인스턴스 |
| 실노드 검증 | **하지 않음**(DB 노드 꺼짐, 운영 데이터 보호). 등록 해제의 성공 경로는 DAST가 도달하지 못했고 단위 테스트와 화면 검증으로 확인 | 미검증 |

세부 내용은 [보안 검증 보고서](SECURITY_AND_TRUST.md)와 [증거 요약](evidence/20261215/)에 있습니다.

## 1.2.0 — 번지지 않기, 갈라지지 않기 (2026-12-22 ~ 2026-12-23)

실제 DB 서버에 연결하지 않고 대역 노드(`tests/fakes.py`, 문서용 주소 192.0.2.0/24)로 확인했습니다. Controller의 판단만 증명하며 MariaDB·ProxySQL의 실제 동작은 증명하지 않습니다.

| 바뀐 동작 | 시험 (`tests/test_outages.py`) | 등급 |
| --- | --- | --- |
| 응답 없는 DB 하나가 다른 예약 백업을 막지 않음. 차례를 유지하고 7분마다 다시 시도하며 장애마다 이벤트 1건 | `test_one_unreachable_database…`, `test_an_unreachable_database_is_not_planned_again…`, `test_a_database_that_is_off_every_night…`, `test_an_unexpected_error_in_one_policy…` | 모의 검증 |
| 응답 없는 DB에 계획을 만들면 500 대신 502와 이유 | `test_planning_against_a_dead_database…` | 모의 검증 |
| 데이터 파일이 잠겨 거래를 시작하지 못해도 Controller가 멈추지 않음. 비밀번호 복구의 비교에서 측정값 표 제외 | `test_a_failed_begin…`, `test_the_password_reset…` | 모의 검증 |
| 저장 공간이 가득 차도 Replica 적용을 재개하고 반쪽 사본을 지운 뒤 실패로 끝남. 공간이 모자라면 계획에서 거부 | `test_a_full_disk…`, `test_a_failed_log_write…`, `test_a_backup_that_cannot_fit…`, `test_a_result_that_cannot_be_stored…` | 모의 검증 |
| 수집기는 SSH 연결을 최대 4개만 사용(전체 8개) | `test_the_collector_never_takes_every_ssh_slot` | 모의 검증 |

### 역할 전환이 중간에 멈춰도 Controller가 두 번째 쓰기 노드를 열지 않기

교대와 Failover가 보내는 문장마다 여덟 가지 고장(거절, 적용됐지만 응답 없음, 늦게 적용, 끊김, 적용 뒤 끊김, 취소, Controller 재시작, 적용 뒤 재시작)을 하나씩 일으켰습니다. 합격 기준은 쓰기 노드가 하나이거나, 0이면 이유와 다음 행동이 작업 기록과 클러스터 화면에 있고, DBOC가 기록한 Primary가 실제와 같으며, 안내대로 하면 정상으로 돌아오는 것입니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 위 여덟 고장의 모든 칸이 기준을 만족 | `tests/test_role_faults.py` 19개 | 모의 검증 |
| 교대는 쓰기를 멈추기 전에 옛 Primary의 설정 파일을 읽기 전용으로 바꿈. 어느 단계에서 옛 Primary가 스스로 다시 시작하거나 꺼졌다 켜져도 쓰기 노드가 둘이 되지 않음. 고치기 전 코드에서는 실패 | `tests/test_role_faults.py`, `tests/test_role_jobs.py` | 모의 검증 |
| Primary를 시작한 뒤에도 쓰기를 받지 않으면 작업이 실패로 끝남. 시작하는 동안 다른 서버가 Primary로 바뀌었으면 열지 않고 실패로 끝남 | `tests/test_role_jobs.py` | 모의 검증 |
| 옛 Primary의 설정 파일을 바꾸지 못하면 아무것도 승격하지 않음. 교대가 멈추면 쓰기를 먼저 다시 열고 그 줄을 지움 | `tests/test_role_jobs.py` | 모의 검증 |
| 승격 명령의 응답이 없으면 후보를 닫고 확인한 뒤에만 옛 Primary를 다시 엶. 확인하지 못하면 닫아 두고 이유와 다음 행동을 적음 | `tests/test_role_jobs.py` | 모의 검증 |
| 쓰기를 멈춘 뒤의 취소는 쓰기를 되돌리고, 승격 뒤의 취소는 기록을 맞출 때까지 미룸. Controller가 재시작하면 멈춘 작업마다 경고와 다음 행동 1건 | `tests/test_role_jobs.py` | 모의 검증 |
| 응답 없는 셋째 서버는 계획에 경고로 보이고, 교대는 그 서버를 건너뜀 | `tests/test_role_jobs.py` | 모의 검증 |
| 작업 화면의 실패 상자에 지금 상태와 다음 행동 표시. 재시도가 '완료된 단계를 건너뛴다'는 틀린 문구 삭제 | `tests/test_ui_assets.py`, 브라우저 | 모의 검증 |

### 승격 결과를 모르는 동안 다른 작업이 두 번째 쓰기 노드를 열지 않기

독립 검토와, 작업·고장·재시작을 무작위로 이어 붙인 탐색에서 나온 결함을 고쳤습니다.

| 바뀐 동작 | 시험 (`tests/test_unknown_promotion.py`) | 등급 |
| --- | --- | --- |
| 승격 결과가 확인되지 않은 후보가 있으면 다른 서버로의 Failover, 그 전에 만든 교대·복원·재시작 계획을 거절. 후보가 멈춘 것을 확인했거나 운영자가 경고를 보고 직접 지정한 때만 계속하고, 멈춤은 실행할 때 다시 확인 | `test_failover_does_not_pick…`, `test_a_first_candidate…`, `test_naming_another…`, `test_a_plan_made_before_it…`, `test_a_server_set_aside…`, `test_retrying_an_automatic_choice…` | 모의 검증 |
| 나중 작업이 실패해도 옛 Primary를 다시 열거나 앞선 안내를 가리지 않음 | `test_a_second_failover…`, `test_a_later_job…`, `test_the_restart_plan…`, `test_starting_the_old_primary…` | 모의 검증 |
| 후보가 받은 쓰기가 있으면 그 후보를 Primary로 유지 | `test_the_replan_after…`, `test_a_failover_candidate_that_took_writes…` | 모의 검증 |
| Failover에는 Controller의 접속 실패 말고 다른 근거가 필요함: 그 서버가 MariaDB 정지를 알리거나, Replica가 Primary에 연결을 시도하다 네트워크 오류로 실패. 다른 서버를 따라가거나 복제가 멈춘 Replica는 근거로 세지 않음 | `test_replicas_that_follow_somebody_else…`, `test_a_candidate_left_without_a_channel…`, `test_a_replica_whose_replication_is_stopped…`, `test_a_primary_that_its_own_server…`, `test_only_a_link_that_fails…` | 모의 검증 |
| Primary가 Controller나 Replica의 접속을 거절하면(1040, 1045) 실행 중으로 보고 Failover를 거절. 그 서버를 중지하거나 끄면 계속할 수 있음 | `test_a_primary_that_answers…`, `test_an_answer_to_one_replica…`, `test_a_primary_that_refuses_connections…`, `test_a_primary_that_is_back_but_full…` | 모의 검증 |
| 장애 난 서버에 연결되지 않아 정지를 직접 확인하지 못했거나, 후보의 복제가 끊겨 있으면 계획에 경고. 계획 때 확인한 정지가 실행 때 확인되지 않으면 중단 | `test_the_plan_says_when_nobody_could_look…`, `test_the_plan_says_that_a_candidate…`, `test_an_approval_that_rested…` | 모의 검증 |
| 격리한 서버가 쓰기 가능으로 돌아와 있으면 다음 Failover를 거절. 승격 직전에 다른 서버, 옛 Primary, 후보의 순서로 한 번 더 확인하고 바로 승격 | `test_a_failover_does_not_open_a_writer…`, `test_an_isolated_server_that…`, `test_a_failed_primary_that_comes_back…`, `test_a_primary_that_is_back_for_its_replicas…`, `test_nothing_slow_happens…` | 모의 검증 |
| 관측으로 정리된 승격은 작업 기록에 남겨, 나중에 서버가 다시 꺼져도 끝난 질문과 안내가 되살아나지 않음 | `test_a_candidate_seen_following…`, `test_the_advice_of_a_settled…`, `test_advice_that_was_followed…` | 모의 검증 |
| 옛 Primary와 후보가 모두 쓰기를 받았으면 DBOC가 고르지 않고, 운영자가 고른 쪽만 Primary로 기록 | `test_the_operator_can_keep…`, `test_keeping_the_old_primary…`, `test_an_abandoned_candidate…`, `test_a_retry_does_not_repeat…` | 모의 검증 |
| 옛 Primary를 계속 쓰기로 하고 다시 시작하면 먼저 후보의 설정 파일을 읽기 전용으로 바꿈. 바꾸지 못했으면 다음 역할 전환에서 그 후보를 격리로 기록 | `test_going_on_with_the_old_primary…`, `test_a_candidate_whose_file_could_not_be_closed…` | 모의 검증 |
| 다른 서버가 쓰기를 받고 있으면 Primary의 시작·재시작을 계획과 실행에서 거절. 정한 뒤에 후보가 쓰기 가능으로 다시 관측되면 어느 쪽을 쓸지 다시 물음 | `test_a_candidate_that_answers_as_a_writer_again…`, `test_a_writer_that_shows_up_after_the_approval…`, `test_an_ordinary_primary_is_restarted…`, `test_a_reading_taken_while…` | 모의 검증 |
| 승격 결과를 모르는 후보가 접속을 거절하면(1040 등) 실행 중으로 봄. 그동안 Primary 시작과 다른 서버의 승격을 거절 | `test_a_candidate_that_refuses_connections…`, `test_no_other_server_is_promoted…`, `test_a_failover_is_refused_at_once…` | 모의 검증 |
| 정리되지 않은 후보를 두고 다른 서버로 교대하면 계획에 경고하고, 그 후보의 설정 파일도 읽기 전용으로 바꿈. 후보에만 남은 쓰기는 경보에 표시 | `test_a_switchover_away_from_an_open_question…` | 모의 검증 |
| 설정 파일을 쓰지 못하면(디스크 가득 참, 읽기 전용) 성공으로 적지 않고 오류로 처리. 후보의 파일은 새 Primary에 연결하기 전에 먼저 바꾸고, SQL에 연결되지 않아도 바꿈 | `test_a_file_that_could_not_be_written…`, `test_a_failover_says_when_the_old_primary_could_not_be_closed`, `test_a_new_primary_whose_file…`, `test_a_candidate_that_does_not_follow…` | 모의 검증 |
| 재합류는 설정 파일보다 먼저 그 서버의 쓰기를 막음. 파일을 쓰지 못해 실패해도 돌아온 옛 Primary가 쓰기 가능으로 남지 않음 | `test_a_rejoin_closes_the_returned_server…` | 모의 검증 |
| Replica가 연결되어 있다고 확인된 때만 'Failover 금지'로 안내. 옛 Primary가 돌아오지 않는 경우의 순서를 안내에 추가 | `test_a_switchover_whose_old_primary_never_returns…`, `test_a_refused_promotion…`, `test_the_replicas_that_are_linked…` | 모의 검증 |
| 다른 Replica를 따라가는 Replica의 연결은 Primary가 살아 있다는 근거로 세지 않음. 모르는 이름을 따라가면 Primary로 봄 | `test_a_link_to_another_replica…` | 모의 검증 |
| 실패를 정리하던 Controller가 재시작해도 새 Primary 기록 뒤에 남은 일(재구성, 재합류)을 잃지 않음. 다른 작업의 안내가 이 안내를 바꾸지 않음 | `test_what_is_left_survives…`, `test_the_advice_of_another_job…`, `test_an_isolated_server_is_not_given…`, `test_a_failover_stopped_by_a_link…`, `test_a_kept_candidate_can_still_become…`, `test_taking_the_candidate_after_all…` | 모의 검증 |
| 옛 Primary를 계속 쓰기로 한 뒤에는 후보의 재합류가 끝날 때까지 남은 순서를 클러스터 화면에 표시. 설정 파일이 쓰기 가능으로 되어 있거나 읽히지 않는 Replica는 승인 없이 시작하지 않음 | `test_the_rest_of_the_order…`, `test_a_replica_whose_file…`, `test_an_ordinary_replica…` | 모의 검증 |
| 1.1.0이 남긴 끝나지 않은 역할 전환도 업그레이드 뒤 같은 규칙으로 다룸 | `test_a_job_of_the_released_version…`, `test_an_old_failure_of_the_released_version…`, `test_a_retry_of_a_job_from_the_released_version…` | 모의 검증 |
| 승격 직전과 적재 직전에 쓰기 중지를 다시 확인. 이미 닫혀 있던 Primary를 실패 처리가 열지 않음 | `test_a_primary_that_restarted…`, `test_a_primary_that_is_already_closed…`, `test_an_old_primary_that_restarts…` | 모의 검증 |
| 복원 검증까지 끝난 뒤의 실패는 사본으로 되돌리라고 안내하지 않고 쓰기만 다시 열게 함 | `test_a_finished_restore…`, `test_a_lost_reply_at_the_very_end…`, `test_a_replica_that_cannot_be_checked…` | 모의 검증 |
| 서버가 돌아오지 않거나 설정 파일이 쓰기를 막을 때의 다음 행동을 안내하고, 안내대로 하면 쓰기 노드 하나로 돌아옴. 안내는 하지 말아야 할 일부터 한 줄에 한 경우씩 표시 | `test_there_is_a_way_on…`, `test_after_a_failover…`, `test_after_a_switchover…`, `test_the_advice_starts…`, `test_reopening_a_primary…`, `test_a_closed_primary…`, `test_a_recorded_promotion…` | 모의 검증 |

### 격리한 옛 Primary를 접속 계층에서 계속 막기

| 바뀐 동작 | 시험 (`tests/test_role_jobs.py`) | 등급 |
| --- | --- | --- |
| Failover는 승격 전에 ProxySQL에서 옛 Primary를 `OFFLINE_HARD`로 막음. ProxySQL에 닿지 않아도 Failover는 계속되고, 승격하지 못하면 되돌림 | `test_a_failover_shuts_the_old_primary_out…`, `test_an_unreachable_proxy…`, `test_a_failover_that_does_not_promote…` | 모의 검증 |
| 격리는 그 서버 자신의 재합류만 해제. 다른 서버의 재합류, 교대, 접속 계층 재구성 뒤에도 유지 | `test_rejoining_another_server…`, `test_a_planned_switchover_works…`, `test_a_reconfiguration_keeps…` | 모의 검증 |
| 드레인한 후보로의 교대를 계획에서 거절. ProxySQL MEMORY에 없는 서버의 상태는 바꾸지 않음 | `test_a_drained_candidate…`, `test_a_status_change_is_not_loaded…` | 모의 검증 |
| 옛 Primary의 서버가 살아 있으면 Failover 계획에 붉은 경고 | `test_a_failover_plan_warns…` | 모의 검증 |

### 승인한 계획이 실행 순간에도 맞는지 확인하기

| 바뀐 동작 | 시험 (`tests/test_stale_plans.py`) | 등급 |
| --- | --- | --- |
| 계획 뒤 Primary나 역할이 바뀌면 승인을 거절하고, 잠금을 기다리는 동안 바뀌면 첫 단계 전에 멈춤. 원격 변경 0건 (복원, 드레인, 접속 계층 재구성, 서비스 재시작, 재합류, 교대, Galera 전환, Replica 추가) | `test_a_plan_made_before_a_role_change…`, `test_a_job_that_waited…` | 모의 검증 (Galera 전환과 Replica 추가의 계획 단계는 대역) |
| 끝난 구축의 재시도를 API에서도 거절. 끝나지 않은 구축은 이어서 실행 | `test_an_unfinished_deployment…`, `test_an_old_failed_job…`, `test_a_deployment_that_succeeded…` | 모의 검증 |

성공한 단독 구축을 API로 다시 적용하거나, 그 방법으로 비밀번호를 교체하던 기능은 없어졌습니다.

### 복원의 되돌릴 지점

| 바뀐 동작 | 시험 (`tests/test_restore.py`) | 등급 |
| --- | --- | --- |
| 복원 직전 사본은 IO·SQL이 모두 동작하고 Primary를 따라잡은 Replica에서 만들고, 없으면 Primary에서 만듦 | `test_the_copy_is_not_taken…` | 모의 검증 |
| 멈췄거나 응답 없는 Replica는 건너뛰고, 복원 뒤에도 멈춘 채라고 계획과 기록에 적음 | `test_the_copy_is_not_taken_from_a_replica_that_stopped`, `test_an_unreachable_replica…` | 모의 검증 |
| 적재가 실패한 뒤 안내대로 하면 원래 행이 돌아옴 | `test_a_failed_load_can_be_undone…` | 모의 검증 |
| 복원 검증은 격리됐거나 연결되지 않는 서버를 피해서 실행 | `test_a_backup_is_verified_on_a_server…` | 모의 검증 |
| Galera 클러스터의 복원을 계획에서 거절 | `test_a_galera_restore_is_refused…` | 모의 검증 |
| 비교할 체크섬이 없는 백업은 '복원 검증됨' 대신 '적재만 확인'으로 표시 | `test_a_backup_without_checksums…` | 모의 검증 |

바뀐 화면(작업, Failover 계획, 복원 계획과 승인 거절, 백업, 클러스터)은 대역 노드에 연결한 실제 앱을 Chromium 헤드리스로 열어 확인했습니다.

### SQL 콘솔과 화면이 모르는 것을 모른다고 말하기

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 쓰기의 응답을 받지 못하면 '실패' 대신 '결과를 모름, 적용됐을 수 있음'으로 표시하고 감사 기록에도 남김 | `tests/test_sql_console.py` | 모의 검증, 브라우저 |
| 서버가 오류를 돌려준 쓰기(예: DROP TABLE a, b 중 하나가 없음)를 '실행하지 않음'으로 적지 않음 | `tests/test_sql_console.py`, 브라우저 | 모의 검증, 브라우저 |
| 콘솔 문장은 따로 둔 스레드에서 한 계정에 두 개까지 실행. 읽기는 1,000행이나 8MiB에서 연결을 끊고 멈춤(끝없는 결과를 보내는 대역 서버로 확인) | `tests/test_sql_console.py` | 모의 검증 |
| 결과를 받는 도중 연결이 끊긴 읽기는 오류로, 쓰기는 '결과를 모름'으로 적음. 프로시저는 마지막 결과까지 기다려 뒤늦은 오류도 적음. 한 행이 너무 크면 다 읽기 전에 거절(실제 드라이버와 대역 서버로 확인) | `tests/test_sql_console.py` | 모의 검증 |
| 비밀번호가 들어갈 수 있는 문장은 감사 로그에서 문자열과 오류 문구를 가리고 계정 이름은 남김. 서버가 받아들이지 않았거나 응답이 없던 문장은 첫 단어만 남김 | `tests/test_sql_console.py` | 모의 검증 |
| 문장 하나인지, 읽기인지 쓰기인지 MariaDB의 주석·따옴표 규칙대로 판별 | `tests/test_sql_console.py` | 모의 검증 |
| 자바스크립트가 정확히 담지 못하는 큰 정수를 그대로 표시 | `tests/test_sql_console.py`, 브라우저 | 모의 검증, 브라우저 |
| '쓰기 가능 노드 1대' 규칙은 서버가 알린 `read_only`로 판단. 0대나 2대는 차단, 최근 값이 없으면 미측정. 가져온 클러스터의 0대는 정보로만 표시 | `tests/test_screen_facts.py` | 모의 검증 |
| 열어 둔 클러스터 화면이 역할, 구성원, 경보, 규칙을 새로 읽고 역할이 바뀌면 다시 그림. 입력 중이면 지우지 않고 '역할이 바뀌었습니다'로 알리며 단추를 막음. 화면마다 타이머는 하나 | 브라우저 | 모의 검증, 브라우저 |
| Controller가 응답하지 않으면 머리글에 마지막 갱신 시각과 함께 표시. 응답하지 않는 서버의 타일과 서버 화면, 접속 계층 판정, 복제 흐름, 쿼럼은 오래된 값이면 그렇게 적음 | `tests/test_screen_facts.py`, 브라우저 | 모의 검증, 브라우저 |
| 첫 Replica는 API로만 추가된다고 안내 | `tests/test_ui_assets.py`, 빈 Controller에 예시 실행 | 단위 테스트 |

브라우저 확인은 대역 노드에 연결한 실제 앱을 Chromium 헤드리스로 열어 했습니다. 같은 확인이 고치기 전 코드에서는 실패했습니다.

### 전체 시험과 탐색

- 전체 시험 573 / 573 통과 (1.1.0의 139개 + 새 434개).
- 무작위 탐색: 작업, 고장, 재시작을 이어 붙인 순서 약 4,000개(만든 쪽과 검토자의 서로 다른 도구 둘)에서, 이미 적은 한계 밖으로 DBOC의 작업이 두 번째 쓰기 노드를 연 경우 0건. 같은 도구가 고치기 전 코드에서는 결함을 찾아냈습니다. 쓰기 노드가 둘인 채로 끝난 순서는 [알려진 한계](TO_VERIFY.md)의 경우였습니다: 연결하지 못한 채 Failover한 옛 Primary가 돌아오거나, 살아 있는 Primary를 두고 경고가 나온 Failover를 승인함.
- 만든 쪽이 아닌 별도 검토자가 교대 순서와 나머지 변경을 나눠 검토했고, 중요한 지적은 고친 뒤 다시 시험했습니다.
- 실노드 검증은 하지 않았습니다. 확인할 것은 [TO_VERIFY](TO_VERIFY.md)에, 하지 않기로 한 것은 [README의 보류 표](../README.md)에 있습니다.

## 1.2.1 — SQL 콘솔의 약점 두 개 (2026-12-23 ~ 2026-12-24)

실제 DB 노드에는 연결하지 않았습니다. 새 등급 하나를 씁니다. **일회용 로컬 MariaDB**는 시험할 때만 밖으로 나가는 길이 없는 네트워크에 띄우고 지운 MariaDB 11.8.10 한두 대입니다. 서버의 실제 동작을 보여 주지만, 운영 노드의 설정·네트워크·부하는 증명하지 않으므로 **실노드 검증이 아닙니다.** 두 약점의 설명은 [고친 약점에서 배우기](LESSONS.md)에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 감사 로그는 콘솔 문장의 모양과 대상만 남기고 값(문자열, 숫자, 16진수, 주석)을 모두 가림. 성공하지 않은 문장은 동사와 대상만, 해석하지 못한 문장은 원문 없이, 오류는 번호만 | `tests/test_sql_console.py` | 모의 검증 |
| 만들어 낸 문장 약 39,700개를 sql_mode 8가지에서 실행해, 남은 것이 키워드와 대상 이름뿐임을 확인 | 저장소 밖 스크립트 | 일회용 로컬 MariaDB |
| 화면의 알림, 오류로 끝난 쓰기의 기록, Controller 로그에 문장이 나오지 않음 | `tests/test_sql_console.py`, 브라우저 | 모의 검증, 브라우저 |
| 예상하지 못한 오류로 끝난 쓰기도 감사 로그에 남음 | `tests/test_sql_console.py` | 모의 검증 |
| `python -m dboc.audit_check`가 값이 남은 옛 기록의 번호와 종류만 알리고, 기록이 든 파일을 바꾸지 않음 | `tests/test_audit_check.py` | 단위 테스트 |
| 콘솔의 쓰기는 60초, 100,000행, 64MiB를 넘으면 취소. 취소를 무시하는 프로시저, 답하지 않는 서버, 끝없이 이어지는 한 행에서도 스레드가 돌아옴 | `tests/test_sql_console.py` | 모의 검증 |
| 취소를 요청한 뒤에 서버가 성공이라고 답하면 성공이 아니라 '결과를 모름'으로 적음 | `tests/test_sql_console.py` | 모의 검증, 일회용 로컬 MariaDB |
| 취소하기 전에 그 연결 번호가 아직 콘솔의 연결인지 서버에 확인. 다른 클라이언트의 것이면 `KILL`을 보내지 않음 | `tests/test_sql_console.py` | 모의 검증, 일회용 로컬 MariaDB |
| 쓰기 모드의 한도 안내, 취소한 뒤 무엇이 남을 수 있는지, 감사 로그 화면의 안내 | 브라우저(Chromium 헤드리스, 대역 노드) | 브라우저 |

### 고치기 전과 후 (일회용 로컬 MariaDB)

| 쓰기 모드의 문장 | 1.2.0 | 1.2.1 |
| --- | --- | --- |
| 결과를 끝없이 보내는 `CALL` | 45초 뒤에도 스레드를 잡고 있음 | 한도에서 취소 |
| 행이 10¹²개인 `SELECT` | 45초 뒤에도 스레드를 잡고 있음 | 100,000행에서 1.7초, 큰 행은 64MiB에서 1.0초 만에 취소 |
| 결과 없이 오래 도는 `CALL` | 30초 뒤 '결과를 모름' | 한도(시험에서는 6초)에서 6.1초 만에 취소 |
| 취소를 오류처럼 처리하고 계속 도는 프로시저 | 확인하지 않음 | 연결을 끊고 '결과를 모름'(한도 6초일 때 11초) |
| 취소를 오류로 받아 되돌리고 정상으로 끝나는 프로시저 | 확인하지 않음 | '결과를 모름'(한도 2초일 때 2.1초). 바뀐 행 0 |

### 취소한 뒤의 데이터 (일회용 로컬 MariaDB)

| 취소한 쓰기 | 남은 변경 |
| --- | --- |
| InnoDB 테이블의 `UPDATE` | 0행 |
| Aria·MyISAM 테이블의 `UPDATE` | 취소 전까지 바꾼 행이 남음 |
| 문장 두 개짜리 프로시저 | 먼저 끝난 첫 문장의 변경이 남음 |
| 스스로 연 트랜잭션을 커밋하기 전에 취소된 프로시저 | 0행 |
| `CREATE OR REPLACE TABLE … AS SELECT` | 원래 테이블이 없어짐 |
| Replica 한 대를 붙이고 Aria 테이블의 쓰기를 취소 | `binlog_format`이 ROW, MIXED이면 복제가 이어짐. STATEMENT이면 Replica의 SQL 스레드가 1317로 멈춤 |

### 전체 시험, 검토, 보안 재검사

- 전체 시험 724 / 724 통과 (1.2.0의 573개에서 151개 늘어남). '평범한 값은 남긴다'고 적은 1.2.0의 시험 두 개는 더 엄격한 새 규칙으로 바꿨습니다.
- 만든 쪽이 아닌 별도 검토자가 두 번 검토했습니다. 첫 검토에서 중요한 지적 4개(취소된 쓰기를 성공으로 적음, 서버가 다시 시작하면 취소가 다른 연결에 갈 수 있음, 되돌려진다는 안내가 `CREATE OR REPLACE TABLE`에는 틀림, 확인 도구가 일부 기록을 놓침)가 나와 고쳤고, 두 번째 검토에서는 새 결함이 나오지 않았습니다.
- 공통 10개 분야 보안 검사를 모두 다시 실행했습니다. 결과는 [보안 검증 보고서](SECURITY_AND_TRUST.md)에 있습니다.
- 실노드 검증은 하지 않았습니다. 확인할 것은 [TO_VERIFY](TO_VERIFY.md)에 있습니다.

## 1.2.2 — 약점 세 개 (2026-12-24)

1.2.2에 들어간 네 개 가운데 먼저 고친 세 개입니다. 나머지 하나는 [다음 절](#122--db-서버의-인증서-확인-2026-12-25)에 있습니다. 실제 DB 노드에는 연결하지 않았습니다. 일회용 로컬 MariaDB 11.8.10(한 대, 그리고 두 노드 Galera)과, 나쁜 답을 일부러 보내는 가짜 서버로 확인했습니다. 설명은 [고친 약점에서 배우기](LESSONS.md)의 약점 3, 4, 5에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 로그인에 실패해도 입력한 이름이 감사 로그, 데이터 폴더, 서버 로그, 답에 남지 않음. 실제 계정의 이름, 시각, IP는 남음 | `tests/test_security_api.py` | 단위 테스트 |
| 형식이 틀린 요청의 입력값이 답과 서버 로그에 남지 않음 | `tests/test_security_api.py` | 단위 테스트 |
| `python -m dboc.audit_check`가 옛 로그인 실패 기록을 찾고, 깨진 행이나 계정 표가 없는 사본에서도 끝까지 확인 | `tests/test_audit_check.py` | 단위 테스트 |
| 접속 인사, TLS로 바꾸기, 로그인, 열, 행, 오류, 경고의 단계마다 천천히 또는 끝없이 보내는 서버가 정한 한도에서 끝남 | `tests/test_sql_limits.py` | 모의 검증 |
| 다른 사용자의 `DEFINER` 프로시저 취소. 취소가 남의 연결에 가지 않음 | `tests/test_sql_console.py` | 모의 검증, 일회용 로컬 MariaDB |
| 취소하지 못할 수 있는 쓰기는 먼저 묻고, '취소'를 누르면 보내지 않음 | `tests/test_sql_console.py`, 실제 앱과 jsdom(브라우저를 흉내 낸 환경) | 모의 검증, 일회용 로컬 MariaDB |
| Galera 노드에는 서버의 제한 시간을 걸지 않음. 한도를 넘은 `ALTER TABLE` 뒤에도 두 노드의 테이블 정의가 같음 | `tests/test_sql_console.py` | 모의 검증, 일회용 로컬 MariaDB |

### 고치기 전과 후 (가짜 서버)

| 서버의 답 | 1.2.1 | 수정 뒤 |
| --- | --- | --- |
| 한 바이트씩 천천히 | 50초 뒤에도 스레드를 잡고 있음 | 정한 시각에 끝남 |
| 끝없는 접속 인사와 오류 문구 | 3,000MiB를 넘어 시험을 멈춤 | 0.3초 안에 끝남. 최대 87MiB |
| 끝없는 열 | 1,118~1,450MiB | 0.3초 안에 끝남. 최대 87MiB |
| 끝없는 경고 | 529MiB | 0.3초 안에 끝남. 최대 87MiB |

### 다른 사용자의 프로시저 (일회용 로컬 MariaDB, 시험용 한도 2초)

| 접속 계정 | 1.2.1 | 수정 뒤 |
| --- | --- | --- |
| 모든 권한, `PROCESS`만 없는 계정, 역할(role)로 권한을 받은 계정 | 취소되지 않고 서버에서 계속 실행 | 모두 끝남. 서버에 남은 문장 0 |
| `CONNECTION ADMIN`이 없는 계정 | 취소되지 않고 서버에서 계속 실행 | 실행하기 전에 물음. 실행하면 계산하는 프로시저는 서버의 제한 시간으로 끝나고, `SLEEP`으로 쉬며 도는 프로시저는 남음 |

### 평소 사용

12초 걸리는 조회, 99,999행 결과, 20만 행 `CREATE TABLE … AS SELECT`, 50MB 결과는 그대로 끝났습니다. 짧은 행을 아주 많이 읽을 때는 1.2.1보다 느립니다(15만 행에 0.7초에서 0.9초).

### 전체 시험과 검토

- 전체 시험 821 / 821 통과 (1.2.1의 724개에서 97개 늘어남).
- 속도에 따라 결과가 달라지던 1.2.1의 시험 두 개는, 빠른 컴퓨터에서도 같은 것을 시험하도록 한도를 고쳤습니다.
- 코드를 쓰지 않은 검토자가 세 번 나눠 검토했습니다. 수정이 만든 중요한 결함 세 개(Galera의 테이블 정의가 갈라짐, 확인 창 동안 바뀐 서버로 보냄, 드문 교착 상태)와 작은 것들을 찾아 모두 고쳤습니다. 마지막 수정은 검토자가 쓴 재현 도구로 다시 확인했습니다.
- 실노드, 실제 ProxySQL, 실제 브라우저에서는 확인하지 않았습니다. 확인할 것은 [TO_VERIFY 0절](TO_VERIFY.md#0-122부터-131까지의-수정-먼저-확인할-것)에 있습니다.

## 1.2.2 — DB 서버의 인증서 확인 (2026-12-25)

실제 DB 노드에는 연결하지 않았습니다. 실제 소켓과 TLS를 쓰는 가짜 서버, 그리고 한 VM 안에 시험 동안만 띄운 MariaDB 11.8.10 세 대(복제 두 대, TLS가 없는 한 대)와 ProxySQL 3.0.13으로 확인했습니다. 설명은 [고친 약점에서 배우기](LESSONS.md)의 약점 6에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 서버가 요구해도, 확인하지 못한 서버에는 비밀번호가 드러나는 로그인 방식을 쓰지 않음. 로그인 방식 × TLS 유무 × 계정마다 서버가 받은 바이트를 봄 | `tests/test_db_cert.py` | 모의 검증 |
| 고정한 것과 다른 인증서면 계정 이름을 보내기 전에 끊음. SSH로 확인되면 새 지문을 고정하고 이벤트와 감사 로그에 남김 | `tests/test_db_cert.py` | 모의 검증, 일회용 로컬 MariaDB |
| 비밀번호가 든 문장(`CREATE USER`, `SET PASSWORD`, `CHANGE MASTER` 등)도 확인하지 못한 서버에 보내지 않음. 작업은 SSH로 서버 안에서 실행 | `tests/test_db_cert.py` | 모의 검증, 일회용 로컬 MariaDB(콘솔, 소켓 접속) |
| 제품의 모든 SQL 접속이 같은 확인을 거침 | `tests/test_db_cert.py` | 단위 테스트 |
| 인증서가 바뀌고 SSH가 끊긴 서버를 '멈췄다'고 잘못 보고 승격하지 않음 | `tests/test_db_cert.py`, `tests/test_unknown_promotion.py` | 모의 검증 |
| 아직 확인하지 못했고 SSH도 끊긴 Replica가 있어도 교대와 Failover가 끝남 | `tests/test_db_cert.py` | 모의 검증 |

### 일회용 서버에서 본 것

| 상황 | 결과 |
| --- | --- |
| 10분 동안 그대로 둠 | 복제 두 대의 지표가 끊기지 않음(SQL 9초, OS 29초 이내). `SELECT 1`과 `UPDATE`가 끝나고 Replica에 전달됨 |
| DBOC의 작업으로 MariaDB를 다시 시작 | 새 인증서를 SSH로 확인하고 접속이 이어짐. 이벤트에 이전 지문과 새 지문이 남음 |
| SSH를 끊고 MariaDB를 다시 시작 | 접속을 막고 화면과 콘솔에 이유와 할 일이 나옴. SSH가 돌아온 뒤 7초 만에 스스로 풀림 |
| TLS가 없는 서버 | 접속되고 경고가 나옴. 콘솔의 `CREATE USER … IDENTIFIED BY'…'`는 보내지 않고 이유를 보임 |
| `CONNECTION ADMIN`이 없는 계정의 쓰기 | 실행하기 전에 묻고, 그동안 데이터가 그대로임 |
| 백업과 복원 검증 (테이블 62개) | 체크섬 일치 |
| 테이블 105,000개와 145,000개의 백업 | 105,000개는 목록을 읽고 다음 단계로 넘어감(끝까지는 보지 않음). 145,000개는 30초 안에 이유를 적고 실패하고, 멈춰 둔 복제가 다시 이어짐 |
| ProxySQL 3.0.13 | 관리 포트와 접속 포트의 인증서를 읽어 고정하고 관리 포트에 접속됨 |

0-3, 0-4, 0-6, 0-8은 하지 않았습니다([TO_VERIFY 0절](TO_VERIFY.md#0-122부터-131까지의-수정-먼저-확인할-것)).

### 전체 시험, 검토, 보안 재검사

- 전체 시험 915 / 915 통과 (앞 절의 821개에서 94개 늘어남). 옛 코드에 새 시험을 처음 돌렸을 때는 36개 가운데 30개가 실패했습니다.
- 코드를 쓰지 않은 검토자가 한 번 검토했습니다. 로그인 비밀번호가 새거나 가짜 인증서를 받아들이는 길은 찾지 못했습니다. 중요한 결함 두 개(띄어쓰기를 바꾼 문장이 검사를 지나감, SSH가 끊긴 Replica가 있으면 역할 전환이 승격 뒤에 실패)와 작은 것 다섯 개를 모두 고쳤고, 검토자가 쓴 재현 도구로 다시 확인했습니다.
- 공통 보안 검사는 10개 분야 가운데 5개(02, 03, 08, 09, 10)만 다시 실행했고 모두 PASS입니다. 01은 Bandit만 다시 실행했습니다. 나머지는 '재검사 필요'입니다([보안 검증 보고서](SECURITY_AND_TRUST.md)).

## 1.2.3 — 복제 비밀번호와 확인되지 않은 서버 (2026-12-25)

실제 DB 노드에는 연결하지 않았습니다. 한 VM 안에 시험 동안만 띄운 MariaDB 11.8.10과, Primary나 DB 서버인 척하는 시험용 프로그램으로 확인했습니다. 설명은 [고친 약점에서 배우기](LESSONS.md)의 약점 7~9에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 비밀번호를 그대로 보내는 로그인 플러그인을 `dpkg-divert`로 치움. 두 번 실행, 도중에 끊김, 손으로 되돌림, 다른 `plugin_dir`, 고장 난 dpkg를 구별해 적음 | `tests/test_repl_signins.py` | 모의 검증(진짜 `dpkg-divert`), 일회용 로컬 MariaDB |
| 확인되지 않은 서버에 콘솔의 문장을 하나도 보내지 않음. 네 번의 검토에서 나온 문장을 모두 넣어, 서버가 받은 것이 없음을 봄 | `tests/test_db_cert_again.py` | 모의 검증, 일회용 로컬 MariaDB |
| 비밀번호나 그 해시를 정하는 DBOC의 문장은 SSH로 실행 | `tests/test_db_cert.py`, `tests/test_db_cert_again.py` | 모의 검증 |
| 시간이 짧은 접속이 다른 접속을 막지 않음. 확인이 뜻밖의 오류로 끝나면 접속하지 않음 | `tests/test_db_cert_again.py` | 모의 검증 |
| 서버 안에서 실행하는 DB 명령이 모두 그 서버의 소켓만 쓰고, 소켓 너머 DB의 포트가 기록과 다르면 아무것도 보내지 않음 | `tests/test_own_socket.py` | 모의 검증, 일회용 로컬 MariaDB |

### 서버 안에서 실행하는 DB 명령이 간 곳 (MariaDB 11.8.10)

별도 네트워크와 별도 파일 시스템에 서버 두 대와 가짜 서버 하나를 두고, 코드에서 뽑은 명령을 그대로 실행했습니다.

| 서버의 상태 | 고치기 전 | 고친 뒤 |
| --- | --- | --- |
| 설정 파일에 `host=`나 `protocol=tcp`(그룹과 적는 방법 11가지) | 대부분 적힌 주소로 접속함. `mariadb-dump`는 다른 서버의 데이터를 읽음 | 자기 서버의 소켓 |
| 환경 변수 `MYSQL_HOST`, `MARIADB_HOST` | 다른 주소로 접속함. `--no-defaults`를 써도 같음 | 자기 서버의 소켓 |
| root의 비밀번호가 설정 파일에 있음 | 로그인함 | 로그인함 |
| DB가 두 개이고 소켓이 다른 DB로 이어짐 | 다른 DB로 감 | 아무것도 보내지 않고 할 일을 적음 |

### 가짜 Primary로 본 것 (MariaDB 11.8.10)

| 상대가 고른 로그인 방식 | 고치기 전 | 작업을 실행한 뒤 |
| --- | --- | --- |
| `mysql_clear_password`, `dialog`, `sha256_password`, `caching_sha2_password` | 비밀번호가 드러남(TLS를 켜 두어도 같음) | 드러나지 않음. Replica가 플러그인을 찾지 못해 접속을 그만둠(오류 2059) |
| `client_ed25519`, `parsec`, `mysql_old_password` | 드러나지 않음 | 드러나지 않음 |

- 작업은 MariaDB를 다시 시작하지 않았고, 진짜 Primary와의 복제는 이어졌습니다.
- 플러그인을 이미 불러 둔 서버는 파일을 치워도 다시 시작할 때까지 비밀번호를 보냅니다. 작업은 이때 성공이라고 하지 않고 다시 시작하라고 적습니다.
- 패키지를 업데이트하면 새 파일은 `.dboc-off`로 들어가고, 되돌리는 명령으로 원래 이름이 돌아옵니다(별도 폴더의 진짜 dpkg로 확인).

### 전체 시험, 검토, 보안 재검사

- 전체 시험 1036 / 1036 통과(1.2.2는 915개).
- 매번 새 검토자가 코드와 조건만 받아 아홉 번 봤습니다. 앞의 네 번은 모두 콘솔의 문장 판별에서 중요한 결함이 나왔고, 네 번째 뒤에 판별을 없앴습니다. 다섯 번째부터는 콘솔이 아닌 곳(플러그인 폴더, DB 명령의 목적지, 포트 확인)에서 나왔습니다. 릴리스를 막는 것은 모두 고쳤고, 마지막 검토에서는 더 나오지 않았습니다. 작은 지적은 다음 버전에서 다룹니다. 이야기는 [개발 일지](DEVLOG.md)에 있습니다.
- 공통 보안 검사 10개 분야를 모두 다시 실행했습니다. 9개는 PASS, 동적 검사는 HSTS를 보내지 않는 Low 경보를 수용한 ACCEPTED RISK입니다([보안 검증 보고서](SECURITY_AND_TRUST.md)).
- 1.2.2에서 올리기: 1.2.2로 등록한 복제 두 대와 TLS가 없는 한 대의 데이터로 1.2.3을 시작했습니다. 지표와 콘솔이 이어지고, 백업, 복원 검증이 끝났습니다. 이어서 테이블 다섯 개를 고치고 지우고 비운 뒤 백업으로 복원했습니다. 테이블 61개의 체크섬과 뷰, 프로시저, 트리거가 Primary와 Replica 모두에서 백업 전과 같았습니다. 플러그인 폴더가 root의 것이 아닌 환경이라, '복제 비밀번호 보호'는 설계대로 아무것도 옮기지 않고 까닭과 할 일을 적었습니다.
- 실노드, systemd와 sudo가 있는 실제 서버에서의 '복제 비밀번호 보호', Galera와 ProxySQL의 실제 서버, 실제 VM 설치는 하지 않았습니다.

## 1.3.0 — 디자인 네 개, 백업·복원·복제 시작 (2026-12-25)

실제 DB 노드에는 연결하지 않았습니다. 한 VM 안에 시험 동안만 띄운 MariaDB 11.8.10과 실제 브라우저(Chromium)로 확인했습니다. 설명은 [고친 약점에서 배우기](LESSONS.md)의 약점 10, 11에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 일할 프로그램이 같은 옵션으로 포트를 묻고, 답이 통한 TLS 방식을 그대로 씀. 답이 없으면 진행하지 않음 | `tests/test_own_socket.py` | 모의 검증, 일회용 로컬 MariaDB |
| 복원은 쓰기를 멈추기 전에 확인. 확인에서 멈추면 데이터도 쓰기도 그대로 | `tests/test_restore.py` | 모의 검증 |
| 덤프를 SQL로만 읽음. 복원 검증용 임시 서버는 자기 폴더 밖의 파일을 열지 않음 | `tests/test_own_socket.py`, `tests/test_root_and_other_accounts.py` | 단위 테스트, 일회용 로컬 MariaDB |
| 전송이 일찍 끝나면 서버가 남긴 까닭을 전하고, 다 읽지 않은 성공은 실패로 봄 | `tests/test_ssh_upload.py` | 진짜 SSH 연결(같은 프로세스) |
| `grastate.dat`와 임시 서버의 PID 파일을 `mysql` 계정으로 다룸 | `tests/test_root_and_other_accounts.py` | 단위 테스트만. 계정을 바꾸는 명령(`runuser`)은 **NOT RUN** |
| 디자인 네 개, 저장된 밝기, 고른 디자인만 받기 | `tests/test_ui_assets.py` | 단위 테스트, 브라우저 |

### 백업과 복원이 간 DB (MariaDB 11.8.10)

별도 네트워크와 별도 파일 시스템에 서버 세 대를 두고, 코드에서 뽑은 명령을 그대로 실행했습니다. DBOC가 관리하는 것은 A이고 B는 같은 컴퓨터의 다른 DB, C는 TLS가 없는 DB입니다.

| 서버의 상태 | 1.2.3 | 1.3.0 |
| --- | --- | --- |
| 손대지 않은 서버 | A | A |
| `[client]`의 소켓이 B를 가리키고, B의 root는 TLS로만 로그인됨 | 복원이 **B에 써짐**, 백업도 B | 멈추고 까닭을 적음 |
| `[mysqldump]`의 소켓만 B를 가리킴 | **B를 백업함** | 멈추고 까닭을 적음 |
| 비밀번호가 `[client]` 또는 그 프로그램의 자리에 있음 | 됨 | 됨 |
| 관리하는 DB에 TLS가 없음(C) | 백업과 복원이 실패(오류 2026) | 됨 |
| 관리하는 DB의 root가 TLS로만 로그인됨 | 됨 | 됨 |
| `[mysql]`에 `execute=` 또는 `one-database` | 아무것도 넣지 않고 성공으로 끝남 | 멈추고 까닭을 적음 |
| `[mysqldump]`에 `no-data`, `where=` 등 | 데이터 없는 백업을 성공으로 적음 | 멈추고 까닭을 적음 |

서버에 설치된 `mariadb`, `mariadb-dump`가 더 오래된 버전일 때도 같은지, 공식 저장소의 10.6.23, 10.11.20, 11.4.14 프로그램으로 바꿔 같은 39가지 경우를 다시 실행했습니다(DB 서버는 11.8.10). 10.11과 11.4는 결과가 같았습니다. 10.6은 root가 TLS로만 로그인되는 서버에서 스스로 TLS를 쓰지 않아 로그인 오류로 멈추고(1.2.3도 같음), 나머지는 같았습니다.

| 덤프에 넣은 줄 | 1.2.3 | 1.3.0 |
| --- | --- | --- |
| `\! 명령` | root로 실행됨 | 그 줄에서 멈춤 |
| `LOAD DATA LOCAL INFILE` | 서버의 파일이 테이블에 들어감 | 그 줄에서 멈춤 |
| `source 파일` | 파일을 읽으려 함 | 그 줄에서 멈춤 |
| 진짜 덤프(한글 이름, 줄바꿈과 0바이트, 프로시저, 트리거, 이벤트) | 그대로 복원됨 | 그대로 복원됨 |

### 디자인 네 개 (Chromium)

| 확인한 것 | 결과 |
| --- | --- |
| 화면 21개 × 디자인 네 개 × 1440px와 420px, 로그인과 보안 검증 화면은 라이트와 다크 모두 | 옆으로 넘치는 화면 0, 스크립트 오류 0. 1.2.3에서 420px 폭에 넘치던 세 화면(작업, 백업, 이벤트)도 고침 |
| 처음 열기, 1.x에서 고른 밝기 | 클래식으로 열리고 밝기가 이어짐 |
| SQL을 쓰다가 디자인을 네 번 바꾸기 | 쓰던 글과 화면이 그대로임 |
| 받는 파일 | 클래식과 엠버는 추가 파일 없음. 아레나와 한 화면은 자기 모양 파일 두 개만 받음 |
| 휴대폰 폭의 메뉴 | 뒤로 가기, 로고, 메뉴, 로그아웃 어느 것으로도 닫힘 |
| 디자인 파일이나 화면의 틀 파일을 받지 못함 | 디자인 파일이면 쓰던 디자인이 남고, 틀 파일이면 까닭을 적음 |
| 화면을 오래 씀(화면 이동 24번을 세 번, 디자인 바꾸기 네 번) | 요소와 이벤트 처리기의 수가 늘지 않음 |

화면 낭독기와 Firefox, Safari에서는 확인하지 않았습니다.

### 전체 시험, 검토, 보안 재검사

- 전체 시험 1077 / 1077 통과(1.2.3은 1036개).
- 독립 검토: 새 검토자 둘이 한 번씩 봤습니다. DB 명령에서는 드문 설정(`master-data`)일 때 확인 질문이 테이블을 잠시 잠그는 것이, 화면에서는 휴대폰의 메뉴가 닫히지 않는 것과 장애 수가 작은 화면에 보이지 않는 것이 나왔습니다. 이 셋을 포함해 쓰는 데 지장이 있는 것을 고치고 시험을 더한 뒤, 검토자가 쓴 방법으로 다시 확인했습니다. 고친 뒤에 새 검토를 한 번 더 하지는 않았습니다.
- 공통 보안 검사 10개 분야를 모두 다시 실행했습니다. 9개는 PASS, 동적 검사는 HSTS를 보내지 않는 Low 경보를 수용한 ACCEPTED RISK입니다([보안 검증 보고서](SECURITY_AND_TRUST.md)).
- 1.2.3에서 올리기: 1.2.3으로 데이터를 만들고(서버 3대, 복제, 백업) 새 코드로 올려 화면 24개, SQL 콘솔, 백업, 복원 검증을 실행했습니다. 그다음 테이블 다섯 개와 뷰, 프로시저, 트리거를 일부러 망가뜨리고 복원했더니, 테이블 61개의 체크섬과 뷰, 프로시저, 트리거가 Primary와 Replica 모두 백업 전과 같았습니다.
- **하지 않은 것(NOT RUN)**: 실제 DB 노드, systemd 설치와 재부팅, Galera와 ProxySQL의 실제 서버, `mysql` 계정으로 바꿔 실행하는 명령.

## 1.3.1 — 배포의 SQL이 가는 DB, 테이블이 빠진 백업 (2026-12-25)

실제 DB 노드에는 연결하지 않았습니다. 한 VM 안에 시험 동안만 띄운 MariaDB 11.8.10으로 확인했습니다. 설명은 [고친 약점에서 배우기](LESSONS.md)의 약점 12, 13에 있습니다.

| 바뀐 동작 | 시험 | 등급 |
| --- | --- | --- |
| 배포가 SQL을 보내기 전에 소켓 너머 DB의 포트를 묻고, SQL을 보내는 접속의 첫 문장이 `server_id`를 확인. 다르거나 답이 없으면 쓰지 않고 멈춤 | `tests/test_own_socket.py` | 모의 검증, 일회용 로컬 MariaDB |
| 덤프에 든 것을 목록과 비교해, 빠진 것이 있으면 실패로 적고 이름을 알림. 멈춰 둔 복제는 다시 이어짐 | `tests/test_whole_dump.py` | 모의 검증, 일회용 로컬 MariaDB |
| 새 Replica를 빠진 것이 있는 덤프로 채우지 않음 | `tests/test_whole_dump.py` | 단위 테스트, 확인하는 함수만 일회용 로컬 MariaDB |
| 라이선스 파일, NOTICE에 적은 부품이 실제로 있음 | `tests/test_ui_assets.py` | 단위 테스트 |

### 배포의 SQL이 간 곳 (MariaDB 11.8.10)

배포가 설치한 DB는 A이고, B는 같은 컴퓨터의 다른 DB입니다. 배포의 실제 단계(설정 파일, 서비스, 보안 정리, 계정)를 실행했습니다. `systemctl`은 흉내 낸 것입니다.

| 서버의 상태 | 1.3.0 | 1.3.1 |
| --- | --- | --- |
| 손대지 않은 서버, 같은 배포를 다시 실행 | A에 계정이 생김 | 같음 |
| `[mysql]`의 소켓이 B를 가리킴 | **B에** 계정이 생기고 B의 익명 사용자와 빈 `test`가 지워짐. 성공으로 끝남 | 보안 정리 단계에서 멈춤. A와 B 모두 그대로 |
| `[mysql]`의 소켓이 포트 번호가 같은 다른 DB(다른 주소)를 가리킴 | **그 DB에** 써지고 성공으로 끝남 | 보안 정리 단계에서 멈춤. 두 DB 모두 그대로 |
| `[mysql]`의 소켓에 아무 DB도 없음 | 실패 | 확인하지 못했다고 적고 멈춤 |

### 덤프에서 빠진 것 (MariaDB 11.8.10)

| `[mysqldump]`의 줄 | 1.3.0 | 1.3.1 |
| --- | --- | --- |
| 없음(테이블, 뷰, 시퀀스, MERGE, 시스템 버전 테이블, 한글과 역따옴표가 든 이름) | 성공 | 성공 |
| `ignore-table`, `loose-ignore_table` | 성공으로 적음 | 빠진 테이블, 뷰, 시퀀스의 이름을 적고 실패 |
| `ignore-table-data` | 성공으로 적음 | 행이 빠진 테이블의 이름을 적고 실패 |
| `no-create-info`, `where` | 성공으로 적음 | 실패 |
| `as-of`, 서버의 `sql_select_limit` | 옛날 행이나 잘린 행을 성공으로 적음 | 시작하지 않고 실패 |
| 없음. 프로시저와 트리거에 덤프의 표시처럼 보이는 주석이 있음 | 성공 | 성공 |
| 없음. CONNECT, SPIDER, OQGRAPH 이름의 엔진(다른 엔진의 파일에 이름만 바꿔 시험) | 정의만 담고 성공 | 정의만 담고 성공. 로그에 이름을 적음 |

확인에 걸리는 시간은 압축을 푼 크기 400MB인 덤프에서 4.7초였고, 그 가운데 2.5초는 압축을 푸는 시간입니다(각각 한 번 잼). 테이블 30,000개의 목록은 0.7초에 읽었습니다. 테이블 30,000개를 실제로 백업해 보지는 않았습니다.

### 전체 시험, 검토, 보안 재검사

- 전체 시험 1134 / 1134 통과(1.3.0은 1077개).
- 독립 검토: 새 검토자 둘이 한 번씩 봤습니다. 바뀐 곳에서는 프로시저 안의 주석 때문에 멀쩡한 백업이 실패하는 것, 다른 서버의 행을 보여 주는 엔진을 빠진 것으로 세는 것, 포트 번호가 같은 다른 DB로 가는 배포, `as-of`와 `sql_select_limit`가 나왔습니다. 모두 고치고, 검토자가 쓴 재현을 다시 돌려 확인했습니다. 이야기는 [개발 일지](DEVLOG.md)에 있습니다.
- 공통 보안 검사 10개 분야를 모두 다시 실행했습니다. 9개는 PASS, 동적 검사는 HSTS를 보내지 않는 Low 경보를 수용한 ACCEPTED RISK입니다([보안 검증 보고서](SECURITY_AND_TRUST.md)).
- 1.3.0에서 올리기: 1.2.3으로 만든 데이터(서버 3대, 복제, 백업)에 새 코드를 올려 화면 24개, SQL 콘솔, 백업, 복원 검증을 실행했습니다. 테이블 다섯 개와 뷰, 프로시저, 트리거를 일부러 망가뜨리고 복원하니, 테이블 61개의 체크섬이 Primary와 Replica 모두에서 백업 전과 같았습니다. 이어서 서버의 설정에 `ignore-table`을 넣고 백업하니 작업이 실패하며 그 테이블의 이름이 나왔고, 복제는 다시 이어졌고, 줄을 지우니 성공했습니다. 1.3.0으로 만든 데이터에서는 로그인과 목록만 확인했습니다. 데이터베이스의 구조는 1.3.0과 같습니다.
- 섞인 부품: 화면의 아이콘을 공개된 아이콘 34,613개(10가지 모음)와 좌표로 비교해, 해 모양 하나가 Lucide의 것과 같음을 찾아 `NOTICE`에 적었습니다. 좌표가 다른 비슷한 그림은 이 방법으로 찾지 못합니다.
- 발행 문: 임시 원격 저장소에서 기록 없음, 커밋하지 않은 기록, 시험과 점검 없음, 점검 없음, 전체를 본 적 없음, 시험 뒤에 바뀐 코드, 실패한 시험의 일곱 가지가 모두 막혔고, 모두 갖췄을 때만 태그가 올라갔습니다.
- **하지 않은 것(NOT RUN)**: 실제 DB 노드, systemd 설치와 재부팅, Galera와 ProxySQL의 실제 서버, `mysql` 계정으로 바꿔 실행하는 명령.
