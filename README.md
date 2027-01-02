# HackNyang DBOC · Maestro · 마에스트로

**MariaDB 주문이 보이지 않을 때 조회 조건과 복제 지연을 구분합니다.**

[다운로드 v1.6.0-maestro](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases/tag/v1.6.0-maestro)　·　Ubuntu 22.04　·　[English](README.en.md)

**빠른 시작**　설치 안내에 따라 컨트롤러를 준비하고 scripts/run-dboc.sh check로 확인한 뒤 start로 실행합니다.

17단원의 첫 시연에서 주문 R13을 따라가세요. 트랜잭션과 복제 적용 시점을 비교한 뒤 재주문 여부를 설명합니다.

<p align="center"><img src="docs/evidence/20270102/replica.png" width="620" alt="HackNyang DBOC · Maestro · 마에스트로 — MariaDB 주문이 보이지 않을 때 조회 조건과 복제 지연을 구분합니다."></p>

<details>
<summary><strong>설치 파일과 SHA-256</strong></summary>

#### [v1.6.0-maestro](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases/tag/v1.6.0-maestro) · 2027-01-01 UTC

- [HackNyang-DBOC-1.6.0-maestro.tar.gz](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases/download/v1.6.0-maestro/HackNyang-DBOC-1.6.0-maestro.tar.gz)  
  SHA-256 `8acf49abef09a6f3fac7f6a933d60308ea2560c47e8e24c4240171b135db0b80`

[HackNyang-DBOC-1.6.0-maestro.tar.gz.sha256](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases/download/v1.6.0-maestro/HackNyang-DBOC-1.6.0-maestro.tar.gz.sha256)

실행 전 받은 파일의 SHA-256을 위 값과 대조하세요.

</details>

<details>
<summary><strong>검증 결과와 한계 · 개발 기록</strong></summary>

공개본의 진도 보존과 과정 수료를 재확인했습니다. 예열 후 S05 p95가 117.7→78.4ms로 줄었지만 새 프로필의 첫 단원은 느려졌습니다.

[설치·사용](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/blob/731727298fc38c6d85b31a11b0ffff322a05baa8/docs/INSTALL.md) · [검증](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/blob/731727298fc38c6d85b31a11b0ffff322a05baa8/docs/VERIFICATION.md) · [개발 기록](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/blob/731727298fc38c6d85b31a11b0ffff322a05baa8/CHANGELOG.md) · [계획·남은 검증](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/blob/731727298fc38c6d85b31a11b0ffff322a05baa8/docs/ROADMAP.md)

</details>

---

> **상세 사용법과 개발 기록**

# HackNyang DBOC — Maestro (마에스트로)

<div align="center">
  <p><strong>Database Operations Controller</strong><br>DB 중앙통제 · 오케스트레이션</p>
  <img src="dboc/static/brand/dboc-maestro-banner.webp" width="920" alt="HackNyang DBOC Maestro 공식 제품 이미지. DB 아키텍처 학습·설계, 중앙통제·오케스트레이션, 장애 대응·복구·운영 검증.">
  <p>여러 Linux 서버의 MariaDB를 웹 Controller 하나에서 구축하고, 복제부터 장애 대응까지 계획·승인·기록이 남는 작업으로 운영합니다.</p>
  <p>
    <a href="docs/INSTALL.md"><img alt="Controller Ubuntu 22.04 LTS" src="https://img.shields.io/badge/Controller-Ubuntu_22.04_LTS-E95420?style=flat-square"></a>
    <a href="#지원-범위"><img alt="MariaDB 11.8 LTS" src="https://img.shields.io/badge/MariaDB-11.8_LTS-003545?style=flat-square"></a>
    <a href="#지원-범위"><img alt="ProxySQL 3.0" src="https://img.shields.io/badge/ProxySQL-3.0-3766AD?style=flat-square"></a>
    <a href="docs/QUICKSTART.md"><img alt="Agentless SSH" src="https://img.shields.io/badge/Agentless-SSH-5B52CB?style=flat-square"></a>
    <a href="docs/SECURITY_AND_TRUST.md"><img alt="Security Assurance: 6 of 10 areas run for 1.4.0, 4 need a retest" src="https://img.shields.io/badge/Security_Assurance-6%2F10_run_for_1.4.0-B26A00?style=flat-square"></a>
  </p>
  <p><a href="#빠른-시작"><strong>빠른 시작</strong></a> · <a href="docs/INSTALL.md"><strong>설치</strong></a> · <a href="docs/QUICKSTART.md"><strong>3노드 구축</strong></a> · <a href="docs/GALLERY.md"><strong>화면 갤러리</strong></a> · <a href="docs/SECURITY_AND_TRUST.md"><strong>보안 검증</strong></a> · <a href="docs/VERIFICATION.md"><strong>검증 이력</strong></a> · <a href="docs/LESSONS.md"><strong>고친 약점에서 배우기</strong></a> · <a href="docs/RULES.md"><strong>지키는 규칙</strong></a> · <a href="docs/DB_BASICS.md"><strong>DB 기초</strong></a> · <a href="docs/ROADMAP.md"><strong>로드맵</strong></a> · <a href="docs/DEVLOG.md"><strong>개발 일지</strong></a></p>
</div>

Maestro는 별도로 준비한 Ubuntu 서버를 SSH로 등록하고, **Preflight → 변경 계획 → 승인 → 실행 → 검증** 순서로 MariaDB Standalone, GTID Replication, Galera Cluster, ProxySQL 접속 계층을 구성합니다. 노드에는 에이전트를 설치하지 않습니다. Architecture Explorer에서는 실제 DB를 건드리기 전에 11개 아키텍처의 구성과 장애 대응을 브라우저 시뮬레이션으로 비교할 수 있습니다.

## 주문이 보이지 않을 때

**1.6.0-maestro**의 첫 수업입니다. 고객이 완료 화면을 봤는데 목록은 비었습니다. 다시 주문하기 전에 무엇을 확인해야 할까요?

**학습·설계 → DB 기초 → 강의 시연으로 → 첫 5분 · 주문 R13 → 한 장면 실습**에서 시작합니다. →로 한 단계를 관찰하고 R로 해설을 연 뒤 Esc로 돌아오세요. 학생용 A4 실습지와 강사 시연표는 목차에서 각각 받습니다. DB 노드 없이 저장한 실험을 볼 수 있습니다. 실습용 SQL은 별도 터미널에서만 실행합니다.

[5·50·90분 수업안과 터미널 실험](docs/evidence/20270102/CLASS.md) · [단원별 근거와 수료](docs/DB_BASICS.md) · [설치](docs/INSTALL.md) · [실측과 재현](docs/evidence/20270102/RESULTS.md) · [검증과 한계](docs/VERIFICATION.md) · [화면 예시](docs/GALLERY.md)

![주문 R13 수신과 적용의 차이를 확인하는 실측 재생](docs/evidence/20270102/replica.png)

서버의 기존 수집값은 시연을 끝내고 **서버 → 대상 선택 → 실습 전후 관측 비교**에서 볼 수 있습니다. 진도와 독립 평가 기록은 익명으로 해당 브라우저에 남습니다. 공식 자격 인증이나 온라인 SQL 실행기는 제공하지 않습니다.

17단원에서 독립 평가를 통과하고 종합 프로젝트와 발표를 마치면 수료 휘장을 받습니다. [개인 학습과 진급](docs/DB_BASICS.md#개인-학습과-진급)에서 재도전과 기록 관리 방법을 확인하세요.

### 이전 버전

**1.5.0-maestro**에서 데이터베이스를 처음 배우는 사람을 위한 [DB 기초](docs/DB_BASICS.md)(이론 7단원, SQL 10단원)를 더했고, 서버를 다루는 기능은 1.4.0과 같습니다. 1.4.0은 DB 서버가 죽고, 멈추고, 되살아나고, 명령이 겹쳐도 두 곳에 쓰지 않게 [지킬 규칙](docs/RULES.md)을 적고, 장애를 겹쳐 넣어 깨 본 다음 나온 약점 아홉 가지를 고쳤습니다. 한 VM 안의 버리는 MariaDB 세 대로 확인했습니다. 1.3.2는 그림만 바꾼 판입니다. 1.3.1은 배포의 SQL이 다른 DB로 가지 않게 하고, 테이블이 빠진 백업을 성공으로 적지 않게 한 작은 버전이며, 라이선스를 Apache-2.0으로 정했습니다. 1.3.0부터 화면의 디자인을 네 개 가운데 고를 수 있고, 백업·복원·복제 시작은 맞는 DB인지 실제로 일할 방법 그대로 먼저 확인합니다([바뀐 것](CHANGELOG.md)). 1~5차 개발에서 실습 VM 3대로 실노드 검증을 했고, 1.1에서는 공통 10개 분야 보안 검사를 격리 환경에서 실행했습니다. 1.2는 새 기능 없이 역할 전환·백업·복원·화면의 안전성을 고친 버전이며, **바뀐 부분은 대역 노드로만 확인했고 실노드에서는 아직 확인하지 않았습니다**([확인할 것과 한계](docs/TO_VERIFY.md)). 1.2.1은 SQL 콘솔의 약점 두 개를 고쳤고 10개 분야 보안 검사를 모두 다시 실행했습니다. 1.2.2는 약점 네 개를 더 고쳤고, 이제 DB 서버의 인증서를 확인하고 접속합니다. 1.2.3은 Replica가 가짜 Primary에 복제 비밀번호를 보내지 않게 하고, 확인되지 않은 서버에는 SQL 콘솔의 문장을 보내지 않으며, 서버 안에서 실행하는 DB 명령이 다른 서버로 가지 않게 합니다. 10개 분야 보안 검사는 1.3.0으로 모두 다시 실행했습니다([고친 약점에서 배우기](docs/LESSONS.md), [변경 이력](CHANGELOG.md)). 기능은 5차 이후 동결 상태이며 오류·안전성 수정만 합니다.

## 무엇이 다른가

- **변경은 모두 작업(Job)으로.** 원격 변경은 계획을 먼저 보여 주고, 위험한 작업은 대상 서버 이름을 입력해야 승인됩니다. 단계별 로그와 감사 기록이 남고, 실패하면 어느 단계에서 왜 멈췄는지 보입니다.
- **잃기 쉬운 것을 먼저 지킵니다.** SSH 호스트 키를 고정하고 불일치하면 차단합니다. DBOC가 만든 MariaDB 계정 비밀번호는 binlog·작업 로그에 평문으로 남지 않습니다. 배포 표식이 없는 MariaDB(다른 배포)는 건드리지 않고, 기존 DB는 관찰 전용으로 가져옵니다.
- **모르는 값은 '미측정'.** 수집에 실패한 지표를 0이나 추정값으로 채우지 않습니다. 복제 지연은 하트비트·SBM·GTID 뒤처짐을 합치지 않고 따로 보여 줍니다.
- **자동 Failover 없음(L1).** 장애 시 감지·격리·승격 계획을 운영자가 확인하고 승인합니다. 격리된 옛 Primary는 일반 시작이 아니라 재합류 작업으로만 돌아옵니다.
- **학습과 운영을 한 도구에서.** 표와 키, JOIN부터 시작하는 DB 기초를 마치면 복제와 장애 조치의 시뮬레이션으로 이어집니다. Explorer·Academy로 구성을 비교·설계하고, 같은 화면에서 실제 클러스터 화면으로 넘어갑니다. 시뮬레이션은 쓰기 API를 호출하지 않습니다.
- **검증 기록을 공개합니다.** 무엇을 실제로 검사했고 무엇을 고쳤는지 [Security & Trust 기록](docs/SECURITY_AND_TRUST.md) 하나를 웹 화면, 로그인 전 공개 페이지(`/trust`), 문서가 함께 씁니다. 실행하지 않은 검사는 PASS로 적지 않습니다.

## 핵심 기능

| 영역 | 기능 | 검증 |
| --- | --- | --- |
| 서버 등록 | 전용 SSH 키 생성·가져오기, 호스트 키 지문 고정, SSH 테스트, Preflight(OS·패키지·포트·시간·식별자) | 실노드 |
| Standalone | MariaDB 11.8 공식 저장소(서명 키 고정) 설치·설정, 시작·중지·재시작, 기존 DB 관찰 전용 Import | 실노드 |
| Replication | Replica 추가(GTID, TLS 복제), 일관성 점검(CHECKSUM), Switchover, 운영자 승인 Failover, 격리·재합류 | 실노드 |
| Galera | 3노드 Replication → Galera 전환, 멤버십·쿼럼 관측, 쿼럼 복구(가장 앞선 노드 하나만), IST/SST 재동기화, Replication으로 되돌리기 | 실노드 |
| ProxySQL | 접속 계층 1~2대(ProxySQL Cluster 동기화), 읽기·쓰기 분리, 지연 Replica 제외, 역할 변경 추종, 드레인, 앱 사용자 추가·제거, 라우팅 점검 | 실노드 |
| 모니터링 | SQL 10초·OS 30초 수집, 복제 지연 신호 분리, 이벤트 타임라인, 경보(화면) | 실노드 |
| 백업 | 논리 백업, 격리 인스턴스 복원 검증, 범위 지정 복원, 예약 정책(보관 개수·자동 검증) | 실노드 |
| 계정 복구 | 로컬 터미널의 `python -m dboc.recovery reset-password`로 잊은 관리자 비밀번호를 재설정(기존 계정·데이터 유지, 변경 전 백업, 해시·세션·감사 1건만 변경) | L0·격리 사본 |
| 등록 해제 | 접속 계층 → 클러스터 → 서버 순서로 Controller의 등록 정보만 제거(원격 서버·MariaDB·ProxySQL은 변경하지 않음), 영향 범위 확인과 이름 입력, 작업·감사·백업 기록 보존, 다시 등록해도 관리 모드는 복원되지 않음 | 격리 인스턴스(브라우저)·L0 |
| 도구 | SQL 콘솔(읽기 모드 기본, Replica 직접 쓰기 차단), 작업 이력·재시도, 감사 로그, 사용자 역할 4종 | 실노드·L0 |
| 학습 | DB 기초(이론 7단원, SQL 10단원, 받아서 따라 치는 연습 자료), Architecture Explorer 11개 구성, 비교·설계·Academy, 근거표(원리·운영 정책·환경 의존 구분) | 브라우저 |
| 보안 기록 | 제품 소개 › Security & Trust, 로그인 전 `/trust` | 브라우저 |

## 화면

**1.3 화면.** 화면 오른쪽 위의 **화면 모드**에서 고릅니다. 브라우저마다 저장되고, 처음에는 클래식으로 열립니다. 한 VM 안에 띄운 합성 서버 3대를 관찰하는 화면입니다.

<table>
<tr>
<td width="50%" valign="top"><strong>클래식</strong><br><img src="docs/screenshots/v1.3/classic-light.webp" alt="클래식 디자인의 개요. 이름이 보이는 메뉴와 서버 카드"></td>
<td width="50%" valign="top"><strong>엠버</strong><br><img src="docs/screenshots/v1.3/ember-light.webp" alt="엠버 디자인의 개요. 아이콘 메뉴와 큰 숫자"></td>
</tr>
<tr>
<td width="50%" valign="top"><strong>아레나 (다크)</strong><br><img src="docs/screenshots/v1.3/arena-dark.webp" alt="아레나 디자인의 개요. 모서리를 자른 카드와 기울인 글자"></td>
<td width="50%" valign="top"><strong>한 화면</strong><br><img src="docs/screenshots/v1.3/dense-light.webp" alt="한 화면 디자인의 개요. 여백을 줄여 한 화면에 모두 보임"></td>
</tr>
</table>

아래와 위의 화면 사진은 찍은 뒤에 마스코트 자리만 새 그림으로 바꿨습니다(1.3.2).

**1.1 화면 (합성 데이터).** 실제 노드 없이 문서용 주소(192.0.2.0/24)의 합성 서버 3대로 띄운 Controller입니다. 노드에 연결하지 않았으므로 지표는 모두 '미측정'으로 보입니다.

<table>
<tr>
<td width="50%" valign="top"><strong>로그인</strong><br><img src="docs/screenshots/v1.1/login-light.webp" alt="라이트 테마 로그인 화면. 왼쪽 제품 소개, 오른쪽 로그인 폼"></td>
<td width="50%" valign="top"><strong>개요</strong><br><img src="docs/screenshots/v1.1/overview-light.webp" alt="합성 서버 3대와 접속 계층 1개가 등록된 개요. 관측값은 미측정"></td>
</tr>
<tr>
<td width="50%" valign="top"><strong>보안 검증 공개 요약 (/trust)</strong><br><img src="docs/screenshots/v1.1/trust-public-light.webp" alt="로그인 없이 보는 보안 검증 현황. 10개 분야 중 9개 PASS, DAST ACCEPTED RISK"></td>
<td width="50%" valign="top"><strong>Architecture Explorer (교육용 시뮬레이션)</strong><br><img src="docs/screenshots/v1.1/explorer-galera-dark.webp" alt="다크 테마의 Galera 3노드 구성 시뮬레이션"></td>
</tr>
</table>

**1.0.1 실노드 화면.** 실습 VM 3대(MariaDB 11.8.10, ProxySQL 3.0.13)를 운영하던 2026-12-09의 캡처로, 1.0.1과 함께 공개한 이미지입니다. 실습망의 사설 주소(인터넷에서 접근할 수 없음)와 시험 DB 이름이 그대로 보이고, 화면 디자인은 1.0.1 기준입니다.

<table>
<tr>
<td width="50%" valign="top"><strong>Primary / Replica</strong><br><img src="docs/screenshots/replication.webp" alt="Primary에서 두 Replica로 이어지는 복제 경로와 Replica별 지연·GTID·TLS 상태"></td>
<td width="50%" valign="top"><strong>Galera Cluster</strong><br><img src="docs/screenshots/galera.webp" alt="Primary Component에 합류한 Synced 노드 세 대"></td>
</tr>
<tr>
<td width="50%" valign="top"><strong>ProxySQL 접속 계층</strong><br><img src="docs/screenshots/proxysql.webp" alt="두 ProxySQL 인스턴스의 애플리케이션 접속 경로와 Writer·Reader 백엔드"></td>
<td width="50%" valign="top"><strong>복제·서버 모니터링</strong><br><img src="docs/screenshots/monitoring.webp" alt="Replica 복제 지연과 SQL·OS 지표"></td>
</tr>
</table>

[전체 화면 갤러리와 촬영 범위](docs/GALLERY.md)

## 시스템 아키텍처

```mermaid
flowchart LR
  Admin["관리자 브라우저"]
  App["애플리케이션"]
  subgraph Controller["Ubuntu Controller"]
    Web["HTTPS UI · FastAPI · CSRF·CSP"]
    Engine["Job Engine · 수집기 · 스케줄러"]
    State["SQLite 운영 메타데이터"]
    Key["별도 마스터 키 (Fernet)"]
    Explorer["Architecture Explorer (브라우저)"]
    Web --> Engine
    Web --> Explorer
    Engine --> State
    Key --> Engine
  end
  subgraph Nodes["사설 관리·DB 네트워크"]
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
  Admin -->|"HTTPS · 기본은 SSH 터널"| Web
  Engine -->|"SSH 22 · 고정 명령 템플릿"| N1
  Engine -->|"SQL 3306 · 관측·검증"| N2
  Engine -->|"SSH · SQL"| N3
  Engine -.->|"관리 6032"| Proxy
  App -->|"데이터 6033"| Proxy
```

- **Controller**: FastAPI 서버 하나가 웹 UI(빌드 없는 SPA), REST API, Job Engine, 수집기(SQL 10초·OS 30초), 예약 백업 스케줄러를 실행합니다. 상태는 SQLite에, SSH 개인키·DB 비밀번호는 별도 파일의 마스터 키로 암호화해 저장합니다. 기본 바인딩은 `127.0.0.1:8004`(HTTPS, 자체 서명 인증서)이고 SSH 포워딩으로 접속합니다.
- **SSH**: asyncssh로 접속하며 호스트 키 검증을 끄지 않습니다. 원격 명령은 고정 템플릿과 인용(`shlex.quote`)으로 만들고, 비밀은 명령줄이 아니라 표준 입력으로 보냅니다. 노드 계정에는 sudo 권한이 필요합니다.
- **MariaDB**: 공식 저장소 11.8 LTS를 노드에 직접 설치합니다(Docker 미사용). DBOC 관리 계정은 Controller에서 계산한 해시로 `sql_log_bin=0` 세션에서 만듭니다. 배포 표식 `/etc/dboc/deployment.json`이 없는 MariaDB는 변경하지 않습니다.
- **ProxySQL**: 3.0.x를 DB 노드에 1~2대 함께 배치하고 ProxySQL Cluster로 설정을 맞춥니다. DBOC는 자기 규칙(rule_id 100–299)만 소유합니다. VIP가 없으므로 앱이 두 Proxy 주소를 직접 사용합니다.

## 개발 단계별 성과

| 단계 | 성과 | 검증 |
| --- | --- | --- |
| 1차 · Controller·Standalone | Job Engine, 호스트 키 고정, Preflight, MariaDB 원격 설치(14단계), 서비스 관리, 수집기, SQL 콘솔, 관찰 전용 Import | 실노드 회귀 20/20 |
| 2차 · Replication | GTID 복제, 일관성 점검, Switchover 3회, Failover·격리·재합류, 장애 주입, 백업·복원 검증 | 확인된 쓰기 손실 0 |
| 3차 · Galera | 전환, 충돌·단일·다중·전체 장애와 복구, 강제 SST, 되돌리기 | 손실 0, 위험 작업 거부 409 |
| 4차 · ProxySQL | 접속 계층 구축, 라우팅, 부하 중 Switchover(중단 4.3초)·Failover·Proxy 장애(0.2초 재연결), Galera 연동, 예약 백업 | 확인된 쓰기 손실 0 |
| 5차 · 감수·Maestro | 11개 아키텍처 설명 문장 공식 문서 대조, 운영 정책 비교, Maestro 브랜딩 | 실노드·브라우저 회귀 |
| 1.1 · 디자인·보안 | 새 디자인의 화면, 공개 보안 요약, 공통 10개 분야 보안 검사와 수정, 설치 시 pip·setuptools 교체 | 격리 환경 |
| 1.2 · 안전성 | 역할 전환 중 고장, 결과를 모르는 승격, 계획 재확인, 예약 백업·복원, SQL 콘솔, 오래된 화면 값 | 대역 노드 |
| 1.2.1 · 보안 보완 | 감사 로그에서 SQL 값 모두 가리기, 끝나지 않는 콘솔 쓰기 취소, 옛 기록 확인 도구 ([고친 약점에서 배우기](docs/LESSONS.md)) | 대역 서버, 일회용 로컬 MariaDB |
| 1.2.2 · 보안 보완 | DB 서버의 인증서 확인, 로그인 이름 칸에 넣은 비밀번호, 느리거나 끝없는 서버의 답, 다른 사용자의 프로시저 취소 ([고친 약점에서 배우기](docs/LESSONS.md)) | 가짜 서버, 일회용 로컬 MariaDB |
| 1.2.3 · 보안 보완 | 복제 비밀번호 보호, 확인되지 않은 서버에는 콘솔의 SQL을 보내지 않음, 서버 안에서 실행하는 DB 명령의 목적지 고정, 인증서 확인의 결함 수정 ([고친 약점에서 배우기](docs/LESSONS.md)) | 가짜 서버, 일회용 로컬 MariaDB |
| 1.3.0 · 디자인·백업과 복원 | 디자인 네 개(클래식, 엠버, 아레나, 한 화면), 백업·복원·복제 시작이 맞는 DB인지 같은 길로 확인, TLS가 없는 서버의 백업과 복원, 덤프를 SQL로만 읽기 ([개발 일지](docs/DEVLOG.md)) | 일회용 로컬 MariaDB, 브라우저 |
| 1.3.1 · 약점 두 개·라이선스 | 배포의 SQL이 가는 DB를 쓰기 전에 확인, 백업에서 빠진 테이블을 찾아 실패로 적고 이름을 알려 줌, Apache-2.0 ([고친 약점에서 배우기](docs/LESSONS.md)) | 일회용 로컬 MariaDB |
| 1.3.2 · 그림 | Maestro의 그림을 홈페이지 카드의 둥근 고양이로 ([출처](docs/brand/PROVENANCE.md)) | 브라우저, 합성 화면 |
| 1.4.0 · 장애를 겹친 시험 | [지키는 규칙](docs/RULES.md) 12개, 두 번째 쓰기 서버를 여는 길 막기, 멈춘 옛 Primary를 끝낸 뒤 승격, 비교하지 못한 백업은 "검증됨"이 아님, SQL 수집 61~64% 단축 ([고친 약점에서 배우기](docs/LESSONS.md)) | 모의 검증, 일회용 로컬 MariaDB |
| 1.5.0 · DB 기초 | 이론 7단원과 SQL 10단원. 결과는 모두 미리 돌린 것 ([어떻게 만들고 확인했나](docs/DB_BASICS.md)) | 일회용 로컬 MariaDB, 브라우저 |

세부 수치와 등급은 [검증 이력](docs/VERIFICATION.md)에 있습니다.

## 검증 결과

| 구분 | 결과 | 등급 |
| --- | --- | --- |
| 단위·API·대역 노드 시험 (`pytest tests`) | 1357 / 1357 (1.5.0) | 단위 테스트, 모의 검증 |
| DB 기초의 SQL (1.5.0) | 424개를 돌려 저장한 결과와 어긋난 것 0. 그 가운데 39개는 오류가 나야 맞는 것 | 일회용 로컬 MariaDB 11.8.10 |
| 장애를 겹친 모델 시험 (1.4.0) | 20분 동안 이야기 31,591개에서 규칙이 깨진 것 0. 그 전에 깨진 것은 모두 고침 | 모의 검증 |
| 얼어붙었다 녹은 옛 Primary (1.4.0) | 1.3.2는 새 Primary와 함께 쓰기를 받음(4.5초 재는 동안 180건 갈라짐). 고친 뒤 0초, 0건 | 일회용 로컬 MariaDB 11.8.10 |
| 배포의 SQL이 가는 DB (1.3.1) | `[mysql]`이 다른 DB의 소켓을 가리키는 서버에서, 고치기 전에는 다른 DB에 계정이 생김. 고친 뒤에는 쓰기 전에 멈추고 두 DB 모두 그대로 | 일회용 로컬 MariaDB 11.8.10 |
| 백업에서 빠진 것 찾기 (1.3.1) | 설정으로 테이블, 뷰, 시퀀스, 행을 빠뜨린 덤프를 모두 찾아 이름을 알려 줌. 손대지 않은 서버의 덤프는 전처럼 성공 | 일회용 로컬 MariaDB 11.8.10 |
| 백업·복원·복제 시작이 가는 DB (1.3.0) | 설정이 서로 다른 서버 세 대에서 고치기 전과 후를 비교. 고친 뒤에는 다른 DB에 쓰거나 다른 DB를 백업한 것 0, TLS가 없는 서버도 성공 | 일회용 로컬 MariaDB 11.8.10 |
| 디자인 네 개 (1.3.0) | 화면 21개를 디자인마다 넓은 창과 420px로 열어 넘침과 오류 0. 네 디자인을 밝게, 어둡게 찍어 눈으로 확인 | 브라우저, 합성 서버 |
| 복제 비밀번호 보호 (1.2.3) | 고치기 전에는 가짜 Primary가 `dboc_repl`의 비밀번호를 그대로 받음. 작업을 실행한 뒤에는 네 가지 방식 모두 받지 못하고 복제는 이어짐 | 일회용 로컬 MariaDB 11.8.10 |
| 서버 안에서 실행하는 DB 명령의 목적지 (1.2.3) | 설정 파일과 환경 변수 18가지에서 명령 12개를 216번 실행해, 자기 서버의 소켓이 아닌 곳으로 간 것 0 | 일회용 로컬 MariaDB 11.8.10 |
| 인증서 확인과 평소 사용 (1.2.2) | 복제 두 대를 10분 지켜보는 동안 지표가 끊기지 않음. 다시 시작, SSH 끊김, 백업과 복원 검증이 설계대로 끝남 | 일회용 로컬 MariaDB 11.8.10 |
| SQL 콘솔의 취소와 감사 로그 (1.2.1) | 1.2.0에서 끝나지 않던 쓰기가 한도 안에서 끝남. 문장 약 39,700개에서 값이 남은 기록 0 | 일회용 로컬 MariaDB 11.8.10 |
| 1.2.1에서 바뀐 화면 | 8 / 8 (대역 노드에 연결한 앱) | 모의 검증 |
| 1.2.0에서 바뀐 화면 | 24 / 24 (대역 노드에 연결한 앱) | 모의 검증 |
| 브라우저 화면 회귀 (1.1) | 등록 해제 41/41, 디자인(라이트·다크 × 1440/1024/390) 145/145, 정책 46/46, Explorer 64/64, 화면 이동 경합 10/10, 공개 요약 38/38, 접속 계층 34/35 | 격리 인스턴스 |
| 설치 스크립트 (1.1, 이후 바뀌지 않음) | 일회용 Ubuntu 22.04 컨테이너에서 29 / 29 | 격리 컨테이너 |
| 실노드 회귀 | 20 / 20 (2026-12-09, 5차) | 실노드 검증됨 |
| 1.1 이후 변경분의 실노드 검증 | 하지 않음 | 미검증 |

접속 계층 1건은 관측기가 없는 격리 인스턴스라 '미측정'으로 나온 결과입니다. 일회용 로컬 MariaDB는 시험 동안만 띄운 서버라 실노드 검증이 아닙니다. 기본 UI 흐름 검사는 실제 SSH 시험 단계에서 멈춥니다(노드 필요).

## 보안 검증 (Security & Trust)

HackNyang Suite 공통 Security Assurance 기준의 10개 분야 가운데 6개를 1.4.0 코드로 다시 실행했습니다. 1.5.0은 학습 화면만 더했고, 정적 분석과 의존성, 비밀정보 검사만 다시 돌려 고칠 것이 없었습니다. DAST, Malware, Network, Behavior는 1.3.1의 결과이고 **다시 검사해야 합니다**. 동적 검사는 외부 경로가 없는 별도 네트워크에서 합성 데이터로 했습니다. 전체 기록은 [보안 검증 보고서](docs/SECURITY_AND_TRUST.md), 도구 출력 요약은 [1.4.0 증거](docs/evidence/20261227-1.4.0/)와 [1.3.1 증거](docs/evidence/20261225-1.3.1/)에 있습니다.

| 분야 | 1.4.0 결과 | 도구 |
| --- | --- | --- |
| 01 SAST | PASS | Bandit 1.9.4, Semgrep 1.190.0 |
| 02 SCA | PASS | pip-audit 2.10.1 |
| 03 Secret Scanning | PASS | Gitleaks 8.30.1 |
| 04 DAST | **RETEST REQUIRED** (1.3.1: ACCEPTED RISK) | OWASP ZAP 2.17.1 |
| 05 Malware Scanning | **RETEST REQUIRED** (1.3.1: PASS) | ClamAV 1.5.5 |
| 06 Network Analysis | **RETEST REQUIRED** (1.3.1: PASS) | 패킷 캡처, strace, Playwright |
| 07 Behavior Analysis | **RETEST REQUIRED** (1.3.1: PASS) | strace 5.16 |
| 08 Integrity Check | PASS | sha256sum, GnuPG |
| 09 Input Validation | PASS | pytest, ZAP |
| 10 Access Control | PASS | pytest (API·역할 행렬) |

- **찾아서 고친 문제 (1.1)**: 로그인 시도 제한 없음, 없는 계정의 응답 시간 차이, API 입력 검증 누락, 운영자의 장애 주입 허용 지정, 가상환경의 오래된 pip·setuptools, 같은 이름 SSH 키의 500 오류와 고아 비밀, CSP 지시어 누락, 복제 수집 중단, 로그인 제한의 동시 요청 경합 (SF-07~SF-15). 모두 고쳤습니다.
- **찾아서 고친 문제 (1.2)**: 콘솔의 느리거나 큰 조회가 작업을 늦춤, 감사 로그에 남는 비밀번호와 값, 끝나지 않는 콘솔 쓰기 (SF-22~SF-25). SF-24와 SF-25는 [고친 약점에서 배우기](docs/LESSONS.md)에 풀어 썼습니다.
- **찾아서 고친 문제 (1.2.2)**: 이름 칸에 잘못 넣은 비밀번호가 감사 로그에 남음, 천천히 또는 끝없이 답하는 DB 서버, 취소되지 않던 다른 사용자의 프로시저, DB 서버의 인증서를 확인하지 않고 비밀번호를 그대로 보낼 수 있음 (SF-26~SF-29). 설명은 [고친 약점에서 배우기](docs/LESSONS.md)의 약점 3~6에 있습니다.
- **찾아서 고친 문제 (1.2.3)**: Replica가 가짜 Primary에 복제 비밀번호를 보냄, 확인되지 않은 서버로 가던 비밀번호가 든 콘솔 문장, 다시 시작한 정상 서버를 잠시 막을 수 있던 인증서 확인, 서버의 설정 파일에 따라 다른 서버로 갈 수 있던 DB 명령 (SF-30~SF-33). 설명은 [고친 약점에서 배우기](docs/LESSONS.md)의 약점 7~9에 있습니다.
- **찾아서 고친 문제 (1.3.0)**: 드문 설정에서 복원이 다른 DB에 쓰거나 다른 DB를 백업할 수 있음, 덤프에 든 명령이 복원하는 서버에서 실행될 수 있음, root가 다른 계정의 파일을 그대로 따라감 (SF-34~SF-36). [고친 약점에서 배우기](docs/LESSONS.md)의 약점 10, 11에 풀어 썼습니다.
- **찾아서 고친 문제 (1.3.1)**: 드문 설정에서 배포의 SQL이 같은 서버의 다른 DB로 갈 수 있음, 서버의 설정 때문에 테이블이나 행이 빠진 백업을 성공으로 적음 (SF-37, SF-38). [고친 약점에서 배우기](docs/LESSONS.md)의 약점 12, 13에 풀어 썼습니다.
- **찾아서 고친 문제 (1.4.0)**: 두 번째 쓰기 서버를 열거나 놓침, 오래된 승인, 비교하지 못한 백업의 "검증됨", 지운 앱 사용자의 남은 연결, 역할이 빌리던 권한, 로그의 비밀번호 해시, 함께 도는 DBOC 두 개, ProxySQL의 실제 라우팅 (SF-39~SF-47). [고친 약점에서 배우기](docs/LESSONS.md)의 약점 14~22에 풀어 썼습니다.
- **1.3.1에서 DAST가 ACCEPTED RISK인 이유**: HSTS 헤더를 보내지 않는 Low 경보를 수용했습니다. 기본 접속이 SSH 포워딩으로 연 localhost라, HSTS를 주면 같은 브라우저의 다른 localhost 포트까지 HTTPS가 강제됩니다. 수용한 위험은 통과가 아닙니다.
- **남은 위험**: 자체 서명 인증서, 실습용 NOPASSWD sudo, ProxySQL 6032 LAN 노출, 백업 단일 위치, mysql_native_password(SHA1 형식), 메모리 기반 로그인 제한, 1.1과 1.2 변경분 실노드 미검증, 되돌릴 수 없는 등록 해제, 복구 CLI의 권한 모델 등 15개(R1~R15).
- **하지 않은 것**: 실제 DB 노드 대상 보안 검사, 수동 침투 테스트, 외부 감사, 코드 서명.

## 빠른 시작

Controller는 Ubuntu 22.04 LTS amd64 한 대입니다. DB 노드에서 보이는 Controller의 고정 IPv4 주소를 준비하세요.

### 1. 받기

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates python3 python3-venv curl
git clone https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC.git dboc-maestro
cd dboc-maestro
# 공개 태그로 고정할 때만 다음 줄을 실행합니다.
# git switch --detach v1.6.0-maestro
```

### 2-A. 소스 체크아웃에서 실행 (개발·실습)

```bash
python3 -m venv .venv
.venv/bin/python -m pip install "$(grep -m1 '^pip==' requirements.txt)"   # Ubuntu 기본 pip 22.0.2를 먼저 교체
.venv/bin/python -m pip install -r requirements.txt
read -rp 'DB 노드에서 보이는 Controller IPv4: ' CONTROLLER_IP
./scripts/run-dboc.sh config "$CONTROLLER_IP"   # ~/.config/dboc/run.env (0600)에 저장
./scripts/run-dboc.sh check                      # 가상환경·경로·키·포트 점검 (아무것도 시작하지 않음)
./scripts/run-dboc.sh start                      # 백그라운드 실행. 포그라운드는 인자 없이 ./scripts/run-dboc.sh
```

`scripts/run-dboc.sh`는 로그인한 사용자로 이 체크아웃의 Controller를 실행합니다.

| 명령 | 동작 |
| --- | --- |
| (없음) | 포그라운드 실행, Ctrl+C로 종료 |
| `start` | 백그라운드 실행 (로그 `var/dboc.log`, PID `var/dboc.pid`) |
| `stop [--force]`, `restart [--force]` | 중지·재시작. 진행 중인 작업이 있으면 `--force` 없이는 거부 |
| `status` | 프로세스, 리스너, 경로, HTTPS 응답 |
| `check` | 가상환경, 경로, 데이터·키 짝, 포트만 점검 |
| `config [IPv4]` | DB 노드에서 보이는 Controller 주소 저장. 루프백은 거부 |

설정 우선순위는 환경 변수 > `~/.config/dboc/run.env` > 기본값입니다. 데이터는 `<체크아웃>/var`, 마스터 키는 `~/.config/dboc/master.key`(분리 보관)이며, 데이터는 있는데 키가 없으면 새 키를 만들지 않고 시작을 거부합니다. 스크립트는 데이터·키·인증서를 지우거나 옮기지 않습니다.

### 2-B. systemd 서비스로 설치 (새 Ubuntu Controller)

```bash
sudo bash scripts/install-controller.sh <Controller-IPv4>
sudo systemctl status dboc.service --no-pager
```

설치 스크립트는 체크아웃에 소스 실행 데이터(`var/dboc.sqlite3`)가 있거나 포트 8004가 사용 중이면 아무것도 바꾸기 전에 멈춥니다. 그다음 APT로 필요한 패키지를 설치하고 다음을 만듭니다: 로그인할 수 없는 `dboc` 시스템 계정, `/opt/dboc/releases/<새 릴리스>`(코드·가상환경, pip를 고정 버전으로 먼저 교체), `/etc/dboc/controller.env`(root 전용), `/var/lib/dboc`(SQLite·TLS), `/var/lib/dboc-key`(마스터 키), `dboc.service`(샌드박스 옵션 포함). 끝나면 HTTPS 응답과 인증서 지문을 보여 줍니다. 다시 실행하면 설정·데이터·키를 그대로 두고 새 릴리스로 교체합니다. 두 방식은 데이터·키 경로가 달라 서로의 데이터를 읽거나 옮기지 않으며, 같은 클러스터를 두 Controller가 관리하면 안 됩니다. 실제 VM에서의 systemd 설치·재부팅은 아직 검증하지 않았습니다(격리 컨테이너 검증만).

### 3. 웹에서 시작

1. 관리자 PC에서 `ssh -N -L 8004:127.0.0.1:8004 <사용자>@<Controller>`로 포워딩하고 `https://localhost:8004`를 엽니다. 인증서 지문은 Controller 콘솔에서 확인합니다.
2. **초기 설정**에서 관리자 계정을 만듭니다(비밀번호 10자 이상).
3. **서버**에서 SSH 키를 만들고 공개키를 DB 노드 3대에 설치한 뒤, 콘솔에서 확인한 지문으로 호스트 키를 신뢰하고 SSH 테스트·Preflight를 실행합니다.
4. **구축**에서 첫 노드를 Standalone으로 계획·승인하고 Replica를 두 번 추가합니다. **첫 Replica는 아직 화면에서 추가할 수 없어** API로 계획을 만들고([절차](docs/QUICKSTART.md#4-standalone과-replication)) 작업 화면에서 승인합니다. 두 번째부터는 **클러스터 → Replica 추가**를 씁니다. Galera가 필요하면 3노드 Replication에서 **Galera로 전환**을 실행합니다.
5. **복제·일관성 점검** 또는 **Galera 점검**으로 확인하고, 필요하면 **접속 계층**에서 ProxySQL을 계획합니다.

상세 절차: [Controller 설치와 운영](docs/INSTALL.md) · [SSH 노드 등록과 3노드 구축](docs/QUICKSTART.md)

## 지원 범위

| 구성 | Maestro에서 할 수 있는 작업 | 검증 |
| --- | --- | --- |
| Standalone | MariaDB 11.8 설치·설정, 시작·중지·재시작. 기존 DB는 관찰 전용 Import | 1차 실노드 |
| Primary + Replica | GTID 복제·일관성 점검, Switchover, 운영자 승인 Failover·재합류 | 2차 실노드 |
| Galera 3노드 | 3노드 Replication에서 전환, 멤버십·쿼럼 관측, 복구·재동기화·되돌리기 | 3·4·5차 실노드 |
| Replication / Galera + ProxySQL | 1~2개 인스턴스, 읽기/쓰기 라우팅, Replica 지연 대응, 역할 변경 추종, 라우팅 점검 | 4·5차 실노드, ProxySQL 3.0.13 |
| 모니터링·백업 | SQL·OS 지표, 작업 이력, 논리 백업, 정책 보관, 복원 검증과 범위 지정 복원 | 1~4차 실노드 |
| Architecture Explorer · Academy | 11개 아키텍처의 비교·설계, 단계별 장애 재생, 자유 실험, 근거표 | 브라우저 |
| Semi-Sync, 지연 Replica, 양방향 복제, VIP/Keepalived, HAProxy | Explorer 학습·시뮬레이션만 | 자동 구축 미지원 |

### 장애 대응과 운영 제약

- **Replication.** 계획된 교대는 Switchover를 씁니다. 장애 시에는 감지·격리·승격 계획을 운영자가 승인합니다. 비동기 복제는 장애 시 미반영 트랜잭션을 잃을 수 있습니다.
- **Galera.** 복구는 모든 구성원을 관측할 수 있고 Primary Component가 없을 때만, 가장 앞선 노드 하나에서 합니다. 빈 노드에서 바로 시작하는 Galera 프리셋, 네트워크 분할 실노드 시험, Galera 전송·SST 암호화 자동 구성은 범위 밖입니다.
- **ProxySQL.** Cluster 기능은 설정을 동기화합니다. 앱이 두 Proxy 주소 전환과 재연결을 처리해야 합니다(VIP 없음). MariaDB GTID 기반 인과 읽기(binlog reader)는 자동 구성하지 않습니다. [ProxySQL Cluster](https://proxysql.com/documentation/proxysql-cluster) · [인과 읽기](https://www.proxysql.com/documentation/mariadb-causal-reads)
- **운영 보호.** 관리 포트와 DB 통신을 사설망으로 제한하고, TLS 개인키·마스터 키를 보호하세요. 시험에서 관찰한 장애·복구 시간은 실습 환경의 실측이며 SLA 근거가 아닙니다.

## 로드맵

5차 이후 기능 동결 상태이고, 1.1부터는 안전성과 보안을 고치고 있습니다. 다음 차례, 끝난 것, 계획, 보류는 [로드맵](docs/ROADMAP.md)에, 개발하면서 겪은 일과 배운 것은 [개발 일지](docs/DEVLOG.md)에 있습니다.

## 알려진 한계

- Controller와 DB 노드는 Ubuntu 22.04 amd64, MariaDB 11.8 LTS, ProxySQL 3.0.x에서 검증했습니다. 다른 배포판·버전은 확인하지 않았습니다.
- DB 노드 계정에는 sudo가 필요합니다. 실습 환경의 NOPASSWD 전체 sudo는 운영 보안 모델이 아닙니다.
- DB 서버의 인증서는 SSH로 읽어 고정합니다. TLS가 없는 서버와 SSH로 아직 확인하지 못한 서버는 지표 수집과 작업은 하지만 그 서버가 맞는지 확인할 수 없어 화면에 경고가 나오고, SQL 콘솔은 쓸 수 없습니다. SSH 호스트 키를 처음 등록할 때 지문을 직접 대조해야 이 확인도 의미가 있습니다.
- HTTPS는 자체 서명 인증서입니다. 여러 사람이 쓰는 환경에서는 기관 인증서로 바꾸세요.
- 논리 백업은 Controller 디스크 한 곳에 보관합니다. Controller 데이터 폴더와 마스터 키가 함께 있어야 비밀을 복호화할 수 있으므로 둘 다 따로 백업하세요.
- 옛 Primary의 서버에 연결하지 못하거나 그 서버의 디스크에 쓸 수 없는 채로 Failover하면 설정 파일을 바꾸지 못하므로, 그 서버는 돌아올 때 쓰기 가능으로 시작할 수 있습니다. 접속 계층(ProxySQL)에서는 막아 두고 클러스터 화면에 경보를 띄웁니다. 직접 접속하는 앱은 따로 막으세요. Controller와 모든 Replica에서 네트워크가 끊긴 Primary는 꺼진 서버와 구별할 수 없으므로, 계획의 경고대로 그 서버가 꺼졌는지 확인한 뒤 승인하세요. 승격 결과를 확인하지 못한 후보를 두고 옛 Primary를 계속 쓰기로 했다면, 그 후보를 재합류하기 전에는 켜지 마세요. 쓰기 가능으로 돌아오면 DBOC가 어느 쪽을 쓸지 다시 묻습니다. 쓰기 노드가 둘이 될 수 있는 남은 경우는 [확인할 것과 한계](docs/TO_VERIFY.md)에 모두 적었습니다.
- 옛 Primary의 설정 파일을 쓸 수 없으면(디스크 가득 참, 읽기 전용) 교대는 아무것도 승격하지 않고 실패로 끝납니다. 디스크를 고치거나, 서버를 멈춘 뒤 Failover를 쓰세요. 새 Primary가 될 서버의 설정 파일을 쓸 수 없으면 승격 뒤에 실패로 끝날 수 있습니다. 새 Primary는 쓰기를 받고 기록도 맞으니 작업 화면에 나오는 남은 일을 하세요.
- Galera 클러스터는 백업과 복원 검증만 됩니다. 한 구성원의 쓰기를 멈춰도 다른 구성원이 쓰기를 받으므로 복원은 계획에서 거절합니다.
- 등록 해제는 되돌릴 수 없습니다. 삭제된 DB 계정·ProxySQL 비밀의 사본은 해제 전 Controller 백업에서만 복원할 수 있고, 다시 등록해도 관리 모드는 자동으로 복원되지 않습니다. 해제한 대상을 가리키던 끝난 작업은 다시 실행할 수 없습니다. 자세한 내용은 [설치 및 운영 §5](docs/INSTALL.md#5-서버클러스터접속-계층-등록-해제)입니다.
- Explorer는 교육용 시뮬레이션입니다. 노드 이름과 값은 예시이고, 애니메이션의 전수 감수는 보류 상태입니다.

## 문서

| 문서 | 내용 |
| --- | --- |
| [Controller 설치와 운영](docs/INSTALL.md) | 두 실행 방식, 설정, HTTPS·초기 계정, 백업·업그레이드·제거 |
| [SSH 노드 등록과 3노드 구축](docs/QUICKSTART.md) | SSH 계정·키·지문, Preflight, Replication·Galera, ProxySQL |
| [화면 갤러리](docs/GALLERY.md) | 1.3의 디자인 네 개, 1.1 합성 데이터 캡처, 1.0.1 실노드 캡처 |
| [검증 이력](docs/VERIFICATION.md) | 1~5차 실노드 검증과 1.1 검증 요약 |
| [보안 검증 보고서](docs/SECURITY_AND_TRUST.md) | 공통 10개 분야, DBOC 특화 검증, 발견·수정 이력, 남은 위험 |
| [확인할 것과 한계](docs/TO_VERIFY.md) | 실노드에서 아직 확인하지 못한 것, 쓰기 노드가 둘이 될 수 있는 남은 경우, 알려진 한계 |
| [증거 요약](docs/evidence/) | 보안 도구 출력의 공개 요약 |
| [변경 이력](CHANGELOG.md) | 버전별로 바뀐 것의 짧은 목록 |
| [로드맵](docs/ROADMAP.md) | 다음 차례, 끝난 것, 계획, 보류 |
| [개발 일지](docs/DEVLOG.md) | 언제 무엇을 만들고 고쳤는지, 검토에서 무엇이 나왔고 왜 방법을 바꿨는지 |
| [고친 약점에서 배우기](docs/LESSONS.md) | 고친 약점마다 찾은 방법, 원인, 고친 방법 |
| [발행 기록](memory/LOG.md) | 버전마다 정한 것, 덴 것, 시험과 점검의 결과. 빠지면 버전 태그가 올라가지 않음 |
| [릴리스 기록](docs/RELEASE.md) | 버전별 변경, 검증 등급, 검증 코드와 릴리스의 관계 |

레퍼런스: [MariaDB GTID](https://mariadb.com/docs/server/ha-and-performance/standard-replication/gtid) · [Galera 쿼럼 및 복구](https://mariadb.com/docs/galera-cluster/high-availability/understanding-quorum-monitoring-and-recovery) · [ProxySQL Cluster](https://proxysql.com/documentation/proxysql-cluster)

릴리스 파일의 SHA-256은 저장소 루트 `SHA256SUMS`에 있습니다(`sha256sum -c SHA256SUMS`). 발행 직전에 시험과 점검의 결과가 적히는 `memory/LOG.md`만 이 목록에 없습니다.

### 라이선스

코드와 문서는 [Apache License 2.0](LICENSE)입니다. 고쳐 쓰거나 나눠 줄 때는 `LICENSE`와 `NOTICE`를 함께 두고, 고친 파일에는 고쳤다고 적어 주세요. 1.3.0까지의 릴리스에는 라이선스가 정해져 있지 않았습니다.

- HackNyang과 DBOC Maestro라는 이름, 고양이 그림은 이 라이선스에 들어가지 않습니다. 쓸 수 있는 범위는 [BRAND.md](BRAND.md)에 있습니다.
- 함께 들어 있는 다른 사람의 부품(글꼴, 아이콘, 패키지 서명 키)과 설치할 때 받는 Python 패키지의 라이선스는 [NOTICE](NOTICE)에 있습니다.
