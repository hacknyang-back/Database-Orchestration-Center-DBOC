# HackNyang DBOC — Maestro (마에스트로)

<div align="center">
  <p><strong>Database Operations Controller</strong><br>
  DB 중앙통제 · 오케스트레이션</p>
  <img src="dboc/static/brand/hacknyang-dboc-maestro.webp" width="920" alt="HackNyang DBOC Maestro 공식 제품 이미지. DB 아키텍처 학습·설계, 중앙통제·오케스트레이션, 장애 대응·복구·운영 검증.">
  <p>
    <a href="docs/INSTALL.md"><img alt="Controller Ubuntu 22.04 LTS" src="https://img.shields.io/badge/Controller-Ubuntu_22.04_LTS-E95420"></a>
    <a href="#지원-범위"><img alt="MariaDB 11.8 LTS" src="https://img.shields.io/badge/MariaDB-11.8_LTS-003545"></a>
    <a href="docs/QUICKSTART.md"><img alt="Agentless SSH" src="https://img.shields.io/badge/Agentless-SSH-3766AD"></a>
  </p>
</div>

Maestro는 여러 Linux DB 노드의 구축과 운영을 하나의 웹 Controller에서 관리합니다. 별도로 준비한 서버를 SSH로 등록하고, **Preflight → 변경 계획 → 승인 → 실행 → 검증** 순서로 MariaDB를 구성합니다. Architecture Explorer에서는 DB를 변경하기 전에 구성과 장애 대응을 시뮬레이션할 수 있습니다.

**[설치](docs/INSTALL.md)** · **[3노드 Quick Start](docs/QUICKSTART.md)** · **[화면 갤러리](docs/GALLERY.md)** · **[검증 결과](docs/RELEASE.md)**

## 실행 화면

![실노드의 Primary, Replica 상태와 최근 이벤트를 표시하는 Maestro 개요 화면. 실습 네트워크 주소와 운영 식별값을 가림.](docs/screenshots/dashboard.webp)

<table>
<tr>
<td width="50%"><strong>Primary / Replica</strong><br><img src="docs/screenshots/replication.webp" alt="복제 흐름과 Replica별 지연·GTID·연결 상태"></td>
<td width="50%"><strong>Galera Cluster</strong><br><img src="docs/screenshots/galera.webp" alt="Galera Primary Component와 세 노드의 Synced 상태"></td>
</tr>
</table>

대시보드와 클러스터 화면은 실노드 브라우저 검증 당시의 캡처입니다. 최신 로그인, 제품 소개, 등록 화면과 Explorer는 릴리스 점검용 Controller에서 촬영했습니다. [전체 화면과 촬영 범위](docs/GALLERY.md)

## 시스템 아키텍처

```mermaid
flowchart LR
  Admin["관리자 브라우저"]
  App["애플리케이션"]
  subgraph Controller["Ubuntu Controller"]
    Web["HTTPS UI · FastAPI"]
    Engine["Job Engine · 수집 · 스케줄러"]
    State["SQLite 운영 메타데이터"]
    Key["별도 마스터 키"]
    Explorer["Architecture Explorer"]
    Web --> Engine
    Web --> Explorer
    Engine --> State
    Key --> Engine
  end
  subgraph Nodes["격리된 관리·DB 네트워크"]
    N1["DB-01 · MariaDB"]
    N2["DB-02 · MariaDB"]
    N3["DB-03 · MariaDB"]
    Proxy["선택 · ProxySQL 1~2대"]
    N1 --- N2
    N1 --- N3
    Proxy --> N1
    Proxy --> N2
    Proxy --> N3
  end
  Admin -->|"HTTPS · 기본 SSH 터널"| Web
  Engine -->|"SSH 배포 · SQL 관측"| N1
  Engine -->|"SSH 배포 · SQL 관측"| N2
  Engine -->|"SSH 배포 · SQL 관측"| N3
  Engine -.->|"관리 · TCP 6032"| Proxy
  App -->|"데이터 · TCP 6033"| Proxy
```

Controller가 SSH로 각 노드의 네이티브 패키지와 systemd 서비스를 관리합니다. MariaDB는 Linux VM에 직접 설치하며, 기본 데이터 포트는 TCP 3306입니다. ProxySQL을 구성하지 않은 앱은 토폴로지에 맞는 MariaDB 주소로 연결합니다. Explorer의 시뮬레이션은 브라우저에서 실행됩니다.

## 설치와 Quick Start

1. Ubuntu 22.04 LTS amd64 Controller에서 [소스를 내려받아 가상환경에 설치](docs/INSTALL.md)합니다. 직접 실행 방식은 깨끗한 가상환경과 빈 상태에서 검증했습니다. systemd 설치 스크립트도 제공하며 별도 호스트에서의 설치·재부팅 검증은 남아 있습니다.
2. SSH 터널을 통해 `https://localhost:8004`에서 첫 관리자 계정을 만들고 로그인합니다.
3. **서버**에서 전용 SSH 키를 생성하고 공개키를 세 DB 노드에 설치합니다. 콘솔에서 확인한 호스트 키 지문으로 신뢰를 고정한 뒤 SSH 테스트와 **Preflight**를 실행합니다.
4. **구축**에서 첫 노드를 Standalone으로 계획하고 승인합니다. **클러스터 → Replica 추가**를 두 번 실행하면 Primary 1대와 Replica 2대가 됩니다. Galera를 선택한 경우 이미 구성한 3노드 Replication에서 **Galera로 전환**을 실행합니다.
5. **복제·일관성 점검** 또는 **Galera 점검**과 모니터에서 상태를 검증합니다. 앱 접속 계층이 필요할 때는 **접속 계층**에서 ProxySQL 계획을 만듭니다.

[복사 가능한 설치 명령](docs/INSTALL.md) · [SSH·방화벽·구축 상세 절차](docs/QUICKSTART.md)

## 지원 범위

| 구성 | Maestro에서 할 수 있는 작업 | 검증 |
| --- | --- | --- |
| Standalone | MariaDB 11.8 설치·설정, 시작·중지·재시작. 기존 DB는 관찰 전용 Import | Phase 1 실노드 |
| Primary + Replica | GTID 복제·일관성 점검, Switchover, 운영자 승인 Failover·재합류 | Phase 2 및 후속 실노드 |
| Galera 3노드 | 3노드 Replication에서 전환, 멤버십·쿼럼 관측, 복구·재동기화·되돌리기 | Phase 3·5 실노드 |
| Replication / Galera + ProxySQL | 1~2개 인스턴스 구성, 읽기/쓰기 라우팅, Replica 지연 대응, 역할 변경 추종 및 라우팅 점검 | Phase 4·5 실노드, 검증 버전 3.0.13 |
| 모니터링·백업 | SQL·OS 지표, 작업 이력, 논리 백업, 정책 기반 보관, 복원 점검과 범위 지정 복원 | Phase 1~4 실노드 범위 |
| Architecture Explorer · Academy | 11개 아키텍처의 비교·설계, 단계별 장애 재생, 자유 실험, 근거표 | 브라우저 검증 |
| Semi-Sync, 지연 Replica, 양방향 복제, VIP/Keepalived, HAProxy | Explorer 학습·시뮬레이션 | 해당 구성의 자동 구축 미지원 |

### 장애 대응과 운영 제약

- **Replication.** 계획된 교대는 Switchover를 사용합니다. 장애 시에는 감지·격리·승격 계획을 운영자가 승인합니다. 비동기 복제는 장애 시 미반영 트랜잭션을 잃을 수 있습니다.
- **Galera.** 복구 전에 쿼럼, 각 노드의 위치와 살아 있는 Primary Component를 확인합니다. 빈 노드에서 바로 시작하는 Galera 프리셋, 실노드 네트워크 분할 검증, Galera 전송·SST 암호화 자동 구성은 현재 범위 밖입니다. 전환 뒤에 쓴 데이터는 전환 전 사본으로 되돌릴 때 별도로 보존해야 합니다.
- **ProxySQL.** Cluster 기능은 설정을 동기화합니다. 두 Proxy 주소가 있어도 앱에서 주소 전환과 재연결을 처리해야 합니다. 별도 Keepalived VIP는 미구현입니다. ProxySQL의 MariaDB GTID 기반 인과 읽기에는 별도 binlog reader가 필요하며 Maestro가 이 구성을 자동으로 설정하지 않습니다. [설정 동기화](https://proxysql.com/documentation/proxysql-cluster) · [인과 읽기](https://www.proxysql.com/documentation/mariadb-causal-reads)
- **운영 보호.** 관리 포트와 DB 통신을 사설망으로 제한하고, 비밀번호·TLS 개인키·마스터 키를 보호합니다. 기존 MariaDB는 Import 경로로 등록합니다. 테스트에서 관찰한 장애·복구 시간은 환경 의존 실측이며 SLA에 사용하지 않습니다.

## 문서와 레퍼런스

| 문서 | 내용 |
| --- | --- |
| [설치 및 운영](docs/INSTALL.md) | 가상환경, systemd, 초기 계정, TLS, 운영과 업그레이드 |
| [3노드 Quick Start](docs/QUICKSTART.md) | SSH 등록, Preflight, Replication 또는 Galera, ProxySQL |
| [실행 화면](docs/GALLERY.md) | 브라우저 캡처와 각 화면의 데이터 출처 |
| [릴리스 검증](docs/RELEASE.md) | 시험 환경, 지원 근거, 배포 범위와 남은 검증 |

- MariaDB의 복제 위치와 장애 복구 원리. [GTID](https://mariadb.com/docs/server/ha-and-performance/standard-replication/gtid) · [Galera 쿼럼 및 복구](https://mariadb.com/docs/galera-cluster/high-availability/understanding-quorum-monitoring-and-recovery)
- ProxySQL 설정 동기화 및 세션 단위 읽기 일관성 전제. [ProxySQL Cluster](https://proxysql.com/documentation/proxysql-cluster) · [MariaDB causal reads](https://www.proxysql.com/documentation/mariadb-causal-reads)

### 라이선스

프로젝트와 Maestro 제품 이미지에 대한 별도 오픈소스 라이선스는 지정되지 않았습니다. 재배포·수정에 관한 권한은 권리자에게 확인하세요. 종속 패키지에는 각 프로젝트의 라이선스가 적용됩니다.
