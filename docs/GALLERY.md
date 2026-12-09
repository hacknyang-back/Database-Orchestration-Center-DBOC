# Maestro 실행 화면

[README](../README.md) · [설치](INSTALL.md) · [3노드 Quick Start](QUICKSTART.md)

로그인·제품 소개·노드 등록·Explorer 화면은 Ubuntu 22.04의 새 HTTPS Controller를 Firefox에서 촬영했습니다. 운영 대시보드와 클러스터·ProxySQL·모니터링·백업·작업 화면은 Phase 검증 중 실제 VM을 관리하던 Controller의 Firefox 캡처입니다. 공개용 WebP에는 내부 IP와 사용자·데이터 식별값을 가리고, 운영 로그·백업 파일은 포함하지 않았습니다.

## 첫 접속

| 로그인 | 제품 소개 |
| --- | --- |
| ![초기 관리자를 만든 뒤의 Maestro 로그인 화면](screenshots/login.webp) | ![Maestro 제품 소개와 공식 제품 카드](screenshots/about.webp) |

![새 Controller의 서버 등록 폼과 SSH 자격 증명 관리](screenshots/inventory.webp)

## 실노드 운영 화면

![중앙 운영 대시보드의 Primary 및 Replica 상태](screenshots/dashboard.webp)

![Primary에서 두 Replica로 이어지는 GTID 복제 흐름](screenshots/replication.webp)

![정상 Galera Primary Component와 Synced 3노드](screenshots/galera.webp)

![ProxySQL 두 인스턴스의 앱 경로 및 쓰기·읽기 백엔드](screenshots/proxysql.webp)

![Replica 지연과 CPU·메모리 모니터링 그래프](screenshots/monitoring.webp)

![백업 생성과 예약 백업 설정](screenshots/backup.webp)

![범위 지정 복원 계획의 영향 안내](screenshots/restore.webp)

![변경 작업의 이력 및 상태](screenshots/jobs.webp)

## Architecture Explorer

아키텍처 목록과 운영 정책 화면은 브라우저 학습 모드입니다. Galera + HAProxy + VIP는 학습 전용이며, 실제 Galera 운영 화면은 위의 실노드 캡처에 있습니다.

![11개 아키텍처를 탐색하는 Explorer](screenshots/explorer.webp)

![Galera 시뮬레이션 다이어그램](screenshots/galera-lab.webp)

![Galera + HAProxy + VIP의 라우팅 정책 비교 화면](screenshots/routing-policy.webp)

![Galera 학습 실험에서 노드를 조작하고 상태를 확인하는 화면](screenshots/failure-simulation.webp)
