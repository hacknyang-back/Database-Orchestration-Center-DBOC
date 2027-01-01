# 지금 상태

- 갱신 2027-01-02. 1.6.0-maestro 후보. 정식판은 공개 Release 목록에서 확인한다.
- v1.5.0-maestro → Academy 40478a6f → 감사 45d83580 → 주문 실험 4179ac1 → 수업 c1ecb73 → 경량화 37d426f → 회귀 수정 fbbcfb1.
- DB 기초 17단원, 평가와 진도, 종합 발표를 유지한다. 강의 시작은 docs/evidence/20270102/CLASS.md, 단원별 점검은 docs/DB_BASICS.md.
- 수업 화면은 API와 분리한다. scripts/order_lab.py에서 생성한 JSON을 한 회차씩 검증해 연다. 실습 SQL 실행기를 추가하지 않는다.
- 인증된 서버 상세의 읽기 전후 비교는 dboc/static/observation.js에 있다. 수집값 누락·대상 변경·이전 응답은 보류한다.
- 서버 기능은 1.4.0에서 동결했다. SSH·수집·계획·승인·작업·감사·스키마 변경이 없다.
- SQL 재검산은 scripts/basics_sql.py check. 정답을 새로 만드는 make는 기준 변경이 있을 때만 별도 작업본에서 한다.
- 새 회차와 공개 가능한 증거는 docs/VERIFICATION.md에 모은다. 중단한 장시간 시험은 다음 회차에 합산하지 않는다.
- 보류 항목은 독립 VM 3대, 실제 systemd와 라우팅, Galera, 실물 투사와 학생 평가다. docs/TO_VERIFY.md 0-1부터 확인한다.
- DAST, Malware, Network, Behavior는 RETEST REQUIRED다. 신뢰 기록과 생성 문서를 함께 관리한다.
- 최종 실행 코드는 7d1cd12, 실제 수집 검증은 49c2cd8에서 추가했다. 17단원 2회차, 각 424건과 파일 18개, 수료까지 확인했다.
- 전체 pytest 1,358, Node 30, 정적 레이아웃 288 통과. 일회용 MariaDB 3개로 10장면 재검증, 모형 시드 2701020445의 18,050개 이야기에서 위반 0.
- HTTPS 60분 120회, 새로고침 없는 별도 510회에서의 메모리 증가, 첫 조작 비용, 운영 경계는 docs/evidence/20270102/RESULTS.md에 기록했다.
- 1.6.0 전환 시 브라우저를 먼저 닫고 Controller 종료와 포트 해제를 확인한다. 시연 탭 저장이 거부되면 화면 공유를 보류한다.
