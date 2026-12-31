# 지금 상태

- 갱신: 2027-01-01
- 마지막 발행: v1.5.0-maestro. "DB 기초"(이론 7단원, SQL 10단원)를 더함. 기능 동결의 예외는 이 학습 화면뿐이고, 서버를 다루는 기능은 1.4.0과 같음
- 교육 브랜치 `edu/dboc-maestro-academy`에서만 DB 기초를 확장. 운영 기능은 동결. 태그와 발행판은 그대로
- 17단원의 예상·관찰·독립 평가·발표, 7단계 진급과 종합 과제, 강의 시연과 개인 기록 분리. 수업 방법과 시험 명령은 docs/DB_BASICS.md
- 교육 모듈은 dboc/static/basics/ 아래에 있음. questions.js와 exam.js는 평가, observe.js는 실측과 도식 연결, progress.js는 로컬 기록과 진급
- 브라우저 시험은 정적 자료와 합성 응답만 사용. 기존 SQL 실측 결과는 변경하거나 다시 실행하지 않음. 학생 검증과 발표 내용 자동 채점은 하지 않음
- 전체 시험 중 장애 대역의 SQLite 동시 조회와 종료가 충돌해 tests/fakes.py에서 종료도 같은 잠금으로 보호함. 운영 코드는 변경하지 않음
- 단원의 글은 `dboc/static/basics/units/`, 돌린 결과는 `results/`, 그리는 코드는 `basics.js`. 결과를 손으로 적지 않음
- 결과 만들기와 확인: `python scripts/basics_sql.py make|check --mariadb 풀어_둔_11.8_폴더` (requirements.txt의 PyMySQL이 있는 파이썬으로)
- 단원을 고치려면: `scripts/basics_examples.py`에 SQL → `make` → `units/단원.json` → `tests/test_basics.py`. 처음 나오는 SQL 구절은 그 단원의 `reads`에서 설명함
- `tests/basics_facts.json`은 화면에 SQL로 나오지 않는 말의 근거를 돌려 본 결과
- 안 돌린 것(NOT RUN): 도커에서 다듬은 뒤의 받는 파일과 SQL 10의 `docker exec` 명령, 장애를 겹친 모델 시험의 긴 판(서버의 코드가 1.4.0과 같음)
- 전부터 확인하지 않은 것: 여러 VM의 실제 DB 노드, 진짜 systemd(설치, 재부팅, 강제 종료), Galera, ProxySQL이 앱의 연결을 옮기는 것
- 다시 할 보안 검사: DAST, Malware, Network, Behavior (기록은 RETEST REQUIRED)
- 서버의 코드를 바꾼 다음 발행에는 긴 판을 돌릴 것: `python -m tests.role_model --minutes 50 --workers 4 --seed 새_숫자 --out broken/`
- 다음에 할 것: docs/TO_VERIFY.md 0절과 2절(실습 클러스터). "화면에서 직접 쳐 보는 연습"은 로드맵의 다섯 조건으로 따로 설계하고 승인받은 뒤에만
- 막힌 곳: 없음
