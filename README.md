# HackNyang DBOC — Maestro (마에스트로)

<div align="center">
  <p><strong>Database Operations Controller</strong><br>DB 중앙통제 · 오케스트레이션</p>
  <img src="dboc/static/brand/hacknyang-dboc-maestro.webp" width="920" alt="HackNyang DBOC Maestro 공식 제품 이미지">
  <p>여러 Linux 서버의 MariaDB를 웹에서 구축하고, 복제부터 장애 대응까지 한곳에서 운영하세요.</p>
  <p>
    <a href="docs/INSTALL.md"><img alt="Ubuntu 22.04 LTS" src="https://img.shields.io/badge/Ubuntu-22.04_LTS-E95420?style=flat-square"></a>
    <a href="docs/QUICKSTART.md"><img alt="MariaDB 11.8 LTS" src="https://img.shields.io/badge/MariaDB-11.8_LTS-003545?style=flat-square"></a>
    <a href="docs/QUICKSTART.md"><img alt="Agentless SSH" src="https://img.shields.io/badge/Agentless-SSH-5B52CB?style=flat-square"></a>
  </p>
  <p><a href="docs/INSTALL.md"><strong>설치하기</strong></a> · <a href="docs/QUICKSTART.md"><strong>3노드 Quick Start</strong></a> · <a href="docs/GALLERY.md"><strong>화면 갤러리</strong></a> · <a href="https://github.com/hacknyang-back/Database-Orchestration-Center/releases/latest">릴리스</a></p>
</div>

## 중앙 운영 콘솔

노드 상태, Primary와 Replica의 역할, SQL·OS 지표, 최근 이벤트를 한 화면에서 확인합니다. 실제 변경은 Preflight와 실행 계획을 검토하고 승인한 뒤 진행하며, 결과를 작업 이력에서 확인할 수 있습니다.

[![Maestro 운영 개요. Primary 1대와 Replica 2대의 상태, 지표, 최근 운영 이벤트.](docs/screenshots/dashboard.webp)](docs/GALLERY.md#중앙-운영)

<table>
<tr>
<td width="50%" valign="top"><strong>서버 인벤토리</strong><br>노드 상태와 SSH 연결<br><a href="docs/GALLERY.md#중앙-운영"><img src="docs/screenshots/inventory.webp" alt="실습 DB 노드 세 대와 SSH 상태"></a></td>
<td width="50%" valign="top"><strong>복제·서버 모니터링</strong><br>적용 지연, GTID, CPU·메모리, QPS<br><a href="docs/GALLERY.md#모니터링과-데이터-보호"><img src="docs/screenshots/monitoring.webp" alt="Replica 복제 지연과 SQL·OS 지표"></a></td>
</tr>
</table>

## 클러스터와 접속 계층

Ubuntu 노드에 **Standalone**을 구축한 뒤 **Replica 추가**로 GTID 복제를 구성합니다. 3노드 복제 구성은 **Galera Cluster**로 전환할 수 있습니다. 운영 중에는 복제 일관성, 역할 변경, 재합류와 Galera 멤버십을 점검합니다.

<table>
<tr>
<td width="50%" valign="top"><strong>Primary / Replica</strong><br>복제 경로, IO·SQL 스레드, 지연과 GTID<br><a href="docs/GALLERY.md#replication과-galera"><img src="docs/screenshots/replication.webp" alt="Primary에서 두 Replica로 이어지는 실제 복제 흐름"></a></td>
<td width="50%" valign="top"><strong>Galera Cluster</strong><br>Primary Component, 멤버 상태, 쿼럼<br><a href="docs/GALLERY.md#replication과-galera"><img src="docs/screenshots/galera.webp" alt="Primary Component에 합류한 Synced 노드 세 대"></a></td>
</tr>
</table>

### ProxySQL 라우팅

ProxySQL 접속 계층에서 애플리케이션의 읽기·쓰기 경로와 Replica 상태를 확인합니다. 두 Proxy 인스턴스의 설정 동기화와 앱의 재연결은 각각 구성합니다.

[![두 ProxySQL 인스턴스의 애플리케이션 접속 경로와 Writer·Reader 백엔드.](docs/screenshots/proxysql.webp)](docs/GALLERY.md#proxysql과-운영-이력)

**[실노드 장애·쿼럼 화면](docs/GALLERY.md#replication과-galera)** · **[백업·복원 화면](docs/GALLERY.md#모니터링과-데이터-보호)** · **[배포 지원과 제약](docs/RELEASE.md)**

## Architecture Explorer

11개 아키텍처의 구성, 읽기·쓰기 경로, 운영 정책을 비교합니다. 브라우저 실험에서 장애를 재생하거나 노드를 직접 끄고 켜며 쿼럼과 요청 결과를 살펴볼 수 있습니다. 시뮬레이션은 등록된 서버에 변경을 적용하지 않습니다.

[![Galera 브라우저 실험의 구성원 장애와 쿼럼 상실.](docs/screenshots/failure-simulation.webp)](docs/GALLERY.md#장애와-복귀-실험)

**[아키텍처 목록과 비교](docs/GALLERY.md#architecture-explorer)** · **[장애와 복귀 실험](docs/GALLERY.md#장애와-복귀-실험)**

## 시작하기

| 문서 | 다루는 내용 |
| --- | --- |
| [Controller 설치 및 운영](docs/INSTALL.md) | Ubuntu 22.04, HTTPS, 최초 관리자, 서비스 운영 |
| [3노드 Quick Start](docs/QUICKSTART.md) | SSH 등록, Preflight, Replication·Galera 구축, ProxySQL 연결 |
| [릴리스 검증](docs/RELEASE.md) | 실노드 검증과 학습 범위, 지원 버전, 설치 검증 결과와 제약 |

<details>
<summary>Controller와 DB 노드의 통신 구성</summary>

```mermaid
flowchart LR
  Admin["운영자 브라우저"] -->|"HTTPS · SSH 터널"| UI
  subgraph Controller["Maestro Controller · Ubuntu"]
    UI["웹 UI · API"] --> Jobs["작업 엔진 · 상태 수집"]
    UI --> Explorer["Architecture Explorer"]
    Jobs --> Meta["SQLite 메타데이터 · 별도 마스터 키"]
  end
  subgraph DBNet["DB 네트워크"]
    Proxy["선택 · ProxySQL"]
    DB["MariaDB · Linux DB 노드"]
    Proxy -->|"읽기·쓰기 라우팅"| DB
  end
  Jobs -->|"SSH 관리 · SQL 관측"| DB
  Jobs -.->|"관리 · TCP 6032"| Proxy
  App["애플리케이션"] -->|"TCP 6033"| Proxy
  App -.->|"직접 접속 · TCP 3306"| DB
```

</details>

### 라이선스

프로젝트와 Maestro 제품 이미지에 대한 별도 오픈소스 라이선스는 지정되지 않았습니다. 종속 패키지에는 각 프로젝트의 라이선스가 적용됩니다.
