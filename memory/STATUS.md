# 지금 상태

- 갱신: 2026-12-30
- 하는 일: "DB 기초" 교육 과정(v1.5.0-maestro로 낼 것). 브랜치 `feat/db-basics`. 기능 동결의 예외는 이 학습 화면뿐이고, 서버를 다루는 기능은 바꾸지 않음
- 세 단계: 1 본보기(이론 06, SQL 05) → 2 이론 나머지 여섯 → 3 SQL 나머지 아홉, 점검, 발행. **2단계까지 끝났고, 주인이 보고 답하기를 기다림**
- 된 것: 목차, 실습 준비 화면, 이론 01~07과 SQL 05, 받는 파일 6개(안내서 포함), SQL을 진짜 MariaDB에서 돌려 결과 파일을 만들고 견주는 명령, 시험(tests/test_basics.py)
- 결과 만들기와 확인: `python scripts/basics_sql.py make|check --mariadb 풀어_둔_11.8_폴더` (requirements.txt의 PyMySQL이 있는 파이썬으로)
- 단원을 더하려면: `scripts/basics_examples.py`에 SQL → `make` → `dboc/static/basics/units/단원.json` → `index.json`의 `ready`. 처음 나오는 SQL 구절은 그 단원의 `reads`에서 설명함
- 손으로 결과를 적지 않음. `tests/basics_facts.json`은 아직 화면에 없는 사실(3단계에서 쓸 것)을 돌려 본 결과
- 안 돌린 것(NOT RUN): 실습 준비 화면의 도커 명령
- 전부터 확인하지 않은 것: 여러 VM의 실제 DB 노드, 진짜 systemd(설치, 재부팅, 강제 종료), Galera, ProxySQL이 앱의 연결을 옮기는 것
- 다시 할 보안 검사: DAST, Malware, Network, Behavior (기록은 RETEST REQUIRED)
- 발행 전에 돌릴 긴 판: `python -m tests.role_model --minutes 50 --workers 4 --seed 새_숫자 --out broken/`
- 3단계에서: SHA256SUMS, 버전, README, CHANGELOG, 로드맵("화면에서 직접 쳐 보는 연습"), LOG, 발행 문. 그 뒤 docs/TO_VERIFY.md 0절과 2절
- 막힌 곳: 없음
