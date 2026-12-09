# Maestro 화면 갤러리

[제품 소개](../README.md) · [Controller 설치](INSTALL.md) · [3노드 구축](QUICKSTART.md)

[중앙 운영](#중앙-운영) · [Replication과 Galera](#replication과-galera) · [ProxySQL과 운영 이력](#proxysql과-운영-이력) · [모니터링과 데이터 보호](#모니터링과-데이터-보호) · [Architecture Explorer](#architecture-explorer) · [첫 접속](#첫-접속)

모든 이미지는 실제 Maestro 웹 UI를 Firefox에서 캡처했습니다. 운영 장면은 Phase 검증 당시 실습 VM의 기록이며, Architecture Explorer와 첫 접속 장면은 별도 Controller에서 촬영했습니다. 실습용 사설 IP와 테스트 DB 이름은 화면에 유지했습니다. 이미지를 클릭하면 확대할 수 있습니다.

## 중앙 운영

**운영 개요** · Primary와 Replica의 상태, 리소스 사용률, 최근 이벤트를 확인합니다.

[![실습 DB 노드 세 대가 운영 중인 대시보드](screenshots/dashboard.webp)](screenshots/dashboard.webp)

**서버 인벤토리** · 노드 주소, Ubuntu·MariaDB 버전, SSH 상태를 한 화면에서 확인합니다.

[![Ubuntu 실습 노드 세 대의 인벤토리와 SSH 상태](screenshots/inventory.webp)](screenshots/inventory.webp)

## Replication과 Galera

**GTID Replication** · Primary 1대, Replica 2대의 복제 방향과 IO·SQL 스레드, 적용 지연, GTID를 확인합니다.

[![실제 복제 경로와 GTID 적용 상태](screenshots/replication.webp)](screenshots/replication.webp)

[복제 일관성 점검 결과와 Primary 변경 이력 확대](screenshots/replication-check.webp)

**Galera 정상 구성** · 세 노드가 같은 Primary Component에 합류하고 모두 Synced인 상태입니다.

[![Galera 노드 세 대가 정상 동작하는 멤버십 화면](screenshots/galera.webp)](screenshots/galera.webp)

<table>
<tr>
<td width="50%" valign="top"><strong>일부 노드 이탈</strong><br>멤버 2대가 Primary Component를 유지합니다.<br><a href="screenshots/galera-degraded.webp"><img src="screenshots/galera-degraded.webp" alt="Galera 구성원 한 대가 이탈했을 때의 실노드 상태"></a></td>
<td width="50%" valign="top"><strong>쿼럼 상실</strong><br>남은 노드가 non-Primary로 관측됩니다.<br><a href="screenshots/galera-quorum-lost.webp"><img src="screenshots/galera-quorum-lost.webp" alt="Galera 쿼럼 상실과 non-Primary 실노드 상태"></a></td>
</tr>
</table>

## ProxySQL과 운영 이력

**ProxySQL 접속 계층** · 애플리케이션이 두 Proxy 주소를 사용할 때, 각 Proxy에서 Writer·Reader로 이어지는 경로와 백엔드 상태를 봅니다.

[![ProxySQL 접속 경로와 노드별 백엔드 상태](screenshots/proxysql.webp)](screenshots/proxysql.webp)

<table>
<tr>
<td width="50%" valign="top"><strong>운영 이벤트</strong><br>백엔드 상태와 라우팅 변화<br><a href="screenshots/events.webp"><img src="screenshots/events.webp" alt="ProxySQL 백엔드 전환 이벤트 타임라인"></a></td>
<td width="50%" valign="top"><strong>작업 이력</strong><br>Preflight, 라우팅·복제 점검, 운영 변경 결과<br><a href="screenshots/jobs.webp"><img src="screenshots/jobs.webp" alt="실제 운영 작업의 대상과 처리 상태"></a></td>
</tr>
</table>

## 모니터링과 데이터 보호

**Replica 모니터링** · 하트비트 지연, Seconds_Behind_Master, GTID 차이와 CPU·메모리·QPS를 확인합니다.

[![Replica 복제 지연, CPU, 메모리와 SQL 지표 그래프](screenshots/monitoring.webp)](screenshots/monitoring.webp)

**백업·복원** · 원본 노드 선택, 예약·보관 정책, 백업별 복원 검증과 적용 범위를 확인합니다.

[![논리 백업 생성과 예약 백업·보관 정책 화면](screenshots/backup.webp)](screenshots/backup.webp)

[![테스트 DB 백업의 복원 검증 결과와 복원 계획을 만들기 전 데이터 영향 안내](screenshots/restore.webp)](screenshots/restore.webp)

## Architecture Explorer

**아키텍처 카탈로그** · 구성별 다이어그램을 훑고 실제 구축 지원 여부를 확인합니다.

[![Architecture Explorer의 아키텍처 카드 목록](screenshots/explorer.webp)](screenshots/explorer-catalog.webp)

<table>
<tr>
<td width="50%" valign="top"><strong>비교</strong><br>워크로드, 읽기·쓰기 흐름, 장애 대응을 나란히 비교합니다.<br><a href="screenshots/compare.webp"><img src="screenshots/compare.webp" alt="여러 MariaDB 아키텍처를 나란히 비교하는 화면"></a></td>
<td width="50%" valign="top"><strong>설계</strong><br>선택한 요구사항을 각 아키텍처가 어떻게 충족하는지 확인합니다.<br><a href="screenshots/design.webp"><img src="screenshots/design.webp" alt="요구사항과 구성별 충족 여부가 표시된 설계 화면"></a></td>
</tr>
</table>

**라우팅 정책 비교** · Galera + HAProxy + VIP를 예로 전체 노드 분산, Active/Backup, 단일 Writer, 읽기·쓰기 분리 정책을 비교합니다. 이 토폴로지는 학습용입니다.

[![Galera와 HAProxy의 네 가지 라우팅 정책 비교표](screenshots/routing-policy.webp)](screenshots/routing-policy.webp)

### 장애와 복귀 실험

**Galera 쿼럼** · 브라우저에서 구성원 둘을 내리면 Primary Component를 잃습니다. 한 구성원을 복귀시킨 뒤 요청 결과가 달라지는 과정을 두 장면에서 확인할 수 있습니다.

[![교육용 Galera 시뮬레이션의 쿼럼 상실 상태](screenshots/failure-simulation.webp)](screenshots/failure-simulation.webp)

[![교육용 Galera 시뮬레이션의 구성원 복귀 후 쿼럼 회복 상태](screenshots/recovery-simulation.webp)](screenshots/recovery-simulation.webp)

[Galera 시나리오 플레이어 전체 화면](screenshots/galera-lab.webp)

## 첫 접속

<table>
<tr>
<td width="50%" valign="top"><strong>로그인</strong><br><a href="screenshots/login.webp"><img src="screenshots/login.webp" alt="공식 Maestro 카드와 빈 로그인 폼"></a></td>
<td width="50%" valign="top"><strong>제품 소개</strong><br><a href="screenshots/about.webp"><img src="screenshots/about.webp" alt="Maestro 제품 카드와 앱의 제품 소개"></a></td>
</tr>
</table>

[새 Controller의 서버 등록 폼](screenshots/inventory-form.webp)
