# 지금 상태

- 갱신: 2026-12-27
- 하는 일: v1.4.0-maestro 발행. 장애가 겹쳐도 두 곳에 쓰지 않게 규칙을 적고, 깨 보고, 고침
- 된 것: 규칙 12개(docs/RULES.md), 약점 아홉 가지 수정(SF-39~47), 모델 시험(tests/role_model.py), 진짜 MariaDB 장면(scripts/real_nodes.py), 속도 재기(scripts/bench.py), 1.3.2에서 올리기와 되돌리기 확인
- 확인하지 않은 것: 여러 VM의 실제 DB 노드, 진짜 systemd(설치, 재부팅, 강제 종료), Galera, ProxySQL이 앱의 연결을 옮기는 것, 브라우저에서 눈으로 보기
- 다시 할 보안 검사: DAST, Malware, Network, Behavior (기록은 RETEST REQUIRED)
- 발행 전에 돌릴 긴 판: `python -m tests.role_model --minutes 50 --workers 4 --seed 새_숫자 --out broken/`
- 다음: 실습 클러스터에서 docs/TO_VERIFY.md 0절과 2절 확인 (docs/ROADMAP.md)
- 막힌 곳: 없음. 실제 노드가 켜져 있어야 다음 일을 할 수 있음
