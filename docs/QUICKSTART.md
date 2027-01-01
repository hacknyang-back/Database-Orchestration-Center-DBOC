# SSH 노드 등록과 3노드 구축

[Controller 설치](INSTALL.md) · [지원·검증 범위](RELEASE.md) · [화면 갤러리](GALLERY.md)

이 실습은 Controller 1대와 Ubuntu 22.04 LTS amd64 DB 노드 3대에서 시작합니다. 예시 등록 이름은 `db-01`, `db-02`, `db-03`입니다. VM과 사설 네트워크, 각 노드의 초기 SSH 인증을 준비합니다. 이후 MariaDB 설치·설정은 DBOC의 웹 작업으로 실행합니다.

### DB 기초만 가르칠 때

노드를 등록하지 않고 **학습·설계 → DB 기초**를 엽니다. [주문 사례와 오프라인 실습지](evidence/20270102/CLASS.md)를 사용하세요. 아래 절차는 노드 변경까지 승인된 별도 실습망용입니다. 관측값만 비교할 때는 기존의 인증된 서버 상세 화면에서 고정과 재관찰만 사용합니다.

## 1. 노드와 네트워크 준비

- 신규 구축에는 MariaDB·MySQL과 기존 데이터가 없는 노드를 사용합니다. 고유한 호스트 이름, machine-id, SSH 호스트 키와 고정 IP를 준비하고 시간을 동기화합니다. 노드마다 2 vCPU·2 GiB RAM·`/var/lib` 10 GiB 이상으로 시작하면 Preflight의 권장 자원 항목을 충족합니다. 백업·Galera 보존 사본·실제 데이터에 필요한 공간은 따로 계산합니다.
- 각 노드에서 `sudo apt-get update && sudo apt-get install -y openssh-server curl psmisc`와 `sudo systemctl enable --now ssh`를 실행합니다. Controller에서 노드의 SSH 포트까지 연결 가능한지 확인합니다. 노드는 Ubuntu·MariaDB 공식 패키지 저장소에 HTTPS로 연결할 수 있어야 합니다.
- 실습 네트워크에서 통신 원본을 제한합니다. MariaDB를 설치하기 전에 접근 경로를 정해 두세요.

| 통신 | 필요한 범위 |
| --- | --- |
| 관리 워크스테이션 → Controller SSH 및 HTTPS | SSH 터널 기본. 관리망 직접 연결 시 관리자만 HTTPS TCP 8004 |
| Controller → DB 노드 | SSH TCP 22 또는 지정 포트와 MariaDB TCP 3306 |
| Replica → Primary | MariaDB TCP 3306. 역할 교대·재합류 후보 간 양방향 도달성 |
| Galera 노드 상호 간 | TCP 4567, 4568, 4444 및 해당 구성의 TCP 3306. 멀티캐스트 구성이면 UDP 4567도 설계에 반영 |
| 앱 → ProxySQL | TCP 6033, 앱 원본만 |
| Controller·피어 ProxySQL → ProxySQL 관리 | TCP 6032, 관리·동기화에 필요한 원본만 |
| ProxySQL → MariaDB | TCP 3306, DB 노드 주소 한정 |

Galera 전환 Preflight는 노드의 UFW가 활성 상태이면 계획을 차단합니다. 방화벽을 유지해야 하는 환경에서는 복제 구성을 사용하세요. Galera 실습은 외부 방화벽이나 격리된 가상 네트워크에서 허용 원본을 제한한 전용 노드에서 진행합니다.

## 2. SSH 계정, 공개키 및 서버 지문

DBOC 웹에 관리자로 로그인하고 **서버 → SSH 자격 증명 → 새 키 만들기 (ed25519)**에서 이름을 입력합니다. 표시된 **공개키 한 줄**을 복사합니다. 개인키는 Controller의 마스터 키로 암호화해 저장됩니다. 이미 관리 중인 전용 키가 있다면 관리자가 가져올 수 있습니다.

각 DB 노드의 신뢰된 VM 콘솔에서 아래를 실행합니다. 이름이 이미 사용 중이라면 기존 계정의 역할과 권한을 먼저 확인하세요.

```bash
id dboc-ops >/dev/null 2>&1 || sudo adduser --disabled-password --gecos '' dboc-ops
sudo -u dboc-ops -H bash -c '
  set -e
  umask 077
  install -d -m 0700 ~/.ssh
  read -rp "DBOC 웹에서 복사한 공개키 한 줄: " PUB
  touch ~/.ssh/authorized_keys
  chmod 0600 ~/.ssh/authorized_keys
  grep -Fxq -- "$PUB" ~/.ssh/authorized_keys || printf "%s\n" "$PUB" >> ~/.ssh/authorized_keys
'
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

SSH 계정은 Controller 원본 IP에서 온 키 인증만 허용하도록 SSH와 네트워크 정책을 구성합니다. 기존 관리자 접속을 확인한 상태에서 설정을 변경하세요. DBOC는 현재 패키지·설정·서비스를 원격 루트 셸로 관리합니다. 운영에 검증된 최소 권한 sudoers 프로필이 없으므로 승인된 전용 노드·계정·관리망과 키 보관 정책으로 이 권한을 격리해야 합니다.

**전용 실습 VM에서만** `sudo visudo -f /etc/sudoers.d/dboc-ops`로 아래 항목을 넣을 수 있습니다. 이 권한은 해당 계정에 원격 root와 동등한 권한을 부여합니다.

```sudoers
dboc-ops ALL=(root) NOPASSWD: ALL
```

```bash
sudo visudo -cf /etc/sudoers.d/dboc-ops
sudo -u dboc-ops sudo -n true
```

두 검사가 성공해야 합니다. 실습을 끝내면 실제 관리 작업에 필요한 기간과 범위를 재검토하고 계정·키를 회수합니다.

## 3. DBOC 서버 등록과 Preflight

1. **서버 → 서버 등록**에서 등록 이름, DB 노드의 사설 IPv4 주소, SSH 포트, `dboc-ops` 및 자격 증명을 선택합니다. 세 노드 모두 등록합니다.
2. 각 서버 상세에서 **지문 조회**를 누릅니다. 화면의 키 종류와 SHA256 지문을 VM 콘솔에서 확인한 값과 비교하고 일치할 때만 **이 지문 신뢰**를 누릅니다. 다른 키 종류가 선택되면 콘솔에서 해당 SSH 호스트 공개키의 지문을 확인합니다. 교체 사유와 새 지문을 확인하기 전에는 기존 신뢰를 갱신하지 않습니다.
3. **SSH 테스트**에서 로그인 계정과 `sudo -n 가능`을 확인합니다. 이어 **Preflight 실행**을 누르고 작업이 끝나면 상세 화면에서 차단 0건을 확인합니다. 호스트 식별·시간·여유 공간 경고를 검토합니다.
4. 이전 DB가 감지되면 기존 노드를 유지하고 **기존 DB 가져오기**로 관찰 전용 등록을 검토합니다. 신규 구축을 위해 기존 데이터를 지우거나 감지 항목을 우회하지 않습니다.

| 실패 | 조치 |
| --- | --- |
| 지문 조회 시간 초과 | 대상 IP·SSH 포트, 노드 `systemctl status ssh`, Controller 원본 방화벽 확인 |
| SSH 인증 실패 | 등록 사용자, 공개키와 `authorized_keys` 소유자·권한 확인 |
| 비대화형 sudo 차단 | 실습용 권한 정책과 `sudo -n true` 확인. 운영 노드에 전체 sudo를 임의로 추가하지 않음 |
| Preflight 차단 | 작업 로그에서 저장소 접근·디스크·기존 DB·포트를 확인하고 해결 후 재실행 |

## 4. Standalone과 Replication

1. **구축 → Standalone**에서 `db-01`, MariaDB 11.8, 포트 3306, 원하는 클러스터 이름을 선택합니다.
2. **계획 만들기**를 누릅니다. 작업 상세에서 대상·저장소·설정·계정·서비스 변경 계획을 읽고 승인합니다. 완료 후 클러스터 화면에서 MariaDB 활성, SQL 관측 성공 및 한 대의 서비스를 확인합니다.
3. 복제 구성이 필요하면 Replica를 추가합니다. DBOC가 설치 후 Primary 스냅샷을 시딩하고 GTID 복제를 시작합니다.
   - **첫 Replica(`db-02`)는 아직 화면에서 추가할 수 없습니다.** 아래처럼 API로 계획을 만든 뒤 **작업** 화면에서 내용을 읽고 승인합니다. `CLUSTER`는 클러스터 화면의 안내에 나온 번호, `HOST`는 `db-02` 상세 화면 주소 끝의 번호입니다. 관리자나 운영자 계정이 필요합니다. 이 API로 첫 Replica를 추가한 실노드 기록은 아직 없습니다([확인할 것](TO_VERIFY.md)).
   - 두 번째(`db-03`)부터는 **클러스터 → Replica 추가**에서 선택하고 계획을 승인합니다.

```bash
# Controller에서 실행합니다. 비밀번호는 화면과 명령 기록에 남지 않습니다.
# 인증서(공개 정보)를 읽을 수 있게 복사합니다. 소스 체크아웃으로 실행 중이면 var/tls/cert.pem입니다.
sudo install -m 0644 /var/lib/dboc/tls/cert.pem /tmp/dboc-cert.pem
CERT=/tmp/dboc-cert.pem URL=https://localhost:8004 DBOC_USER=admin CLUSTER=1 HOST=2 python3 - <<'EOF'
import getpass, http.cookiejar, json, os, ssl, urllib.request
env = os.environ
web = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=env["CERT"])),
                                  urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def post(path, body):
    req = urllib.request.Request(env["URL"] + path, json.dumps(body).encode(), {"Content-Type": "application/json", "X-DBOC": "1"})
    try:
        return json.load(web.open(req, timeout=120))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"거절됨 ({e.code}): {e.read().decode()}")
post("/api/login", {"username": env["DBOC_USER"], "password": getpass.getpass("DBOC 비밀번호: ")})
job = post(f"/api/clusters/{env['CLUSTER']}/replicas", {"host_id": int(env["HOST"])})
print(f"계획을 만들었습니다. 작업 #{job['id']}을 화면에서 확인하고 승인하세요.")
EOF
```

4. **복제·일관성 점검**을 실행합니다. Primary 1·Replica 2, Replica마다 IO/SQL 실행 상태, GTID·지연과 체크섬 결과를 확인합니다. 추가로 노드의 신뢰된 콘솔에서 Replica에 다음 읽기 전용 명령을 실행할 수 있습니다.

```bash
sudo mariadb -e 'SHOW REPLICA STATUS\G'
```

`Slave_IO_Running`과 `Slave_SQL_Running`이 `Yes`여야 합니다. `Seconds_Behind_Master`가 `NULL`이면 측정 가능한 0초로 간주하지 않습니다. Replica에 직접 쓰지 않습니다.

계획된 역할 변경은 **Switchover**로 시행합니다. 장애 시 DBOC의 안내형 **Failover**는 교차 확인과 운영자 승인 후 실행합니다. 승격 결과를 확인하지 못한 작업이 남아 있거나 Primary가 멈췄다는 근거가 없으면 계획을 거절하고, 작업 화면과 클러스터 화면에 다음 행동을 보여 줍니다. 비동기 복제의 미반영 트랜잭션은 유실될 수 있습니다. 구 Primary의 쓰기 경로와 격리 상태를 확인한 뒤 **재합류**를 사용합니다. GTID 이력이 갈라진 노드는 원인과 데이터를 검토해야 합니다.

## 5. Galera로 전환

1. 위 3노드 Replication이 모두 정상이고 복제가 따라잡은 상태에서 진행합니다. 앱 쓰기를 멈출 작업 창과 각 노드의 보존 사본 공간을 확보합니다. Primary를 기준 원본으로 사용하고 다른 두 노드는 상태 전송으로 채웁니다.
2. 관리자로 **클러스터 → Galera로 전환 → 사전 점검·계획**을 선택합니다. 패키지·포트·디스크·테이블 엔진·복제 상태와 보존 계획을 확인합니다. 작업에서 요구하는 원본 호스트 이름을 입력해 승인합니다.
3. 작업 성공 후 Galera 패널에서 3노드 `Primary` Component, `Synced`, `ready` 상태를 확인하고 **Galera 점검**을 실행합니다. 노드 콘솔에서도 다음을 확인할 수 있습니다.

```bash
sudo mariadb -e "SHOW GLOBAL STATUS WHERE Variable_name IN ('wsrep_cluster_status','wsrep_cluster_size','wsrep_local_state_comment','wsrep_ready');"
```

기대값은 `Primary`, `3`, `Synced`, `ON`입니다. 노드 재접속 시 증분 전송(IST) 또는 전체 전송(SST)이 필요할 수 있습니다. 쿼럼 상실 시 운영 화면의 **복구** 계획에서 전체 구성원 관측과 후보 위치를 검토합니다. 다른 Primary Component가 살아 있을 가능성이 있다면 강제 Bootstrap하지 않습니다. **Replication 되돌리기**는 전환 전 사본을 복원하므로 Galera에서 이후에 쓴 데이터는 되돌린 복제 클러스터에 포함되지 않습니다. 승인 전 데이터 이관 계획이 필요합니다. [MariaDB Galera 쿼럼과 복구](https://mariadb.com/docs/galera-cluster/high-availability/understanding-quorum-monitoring-and-recovery)

## 6. ProxySQL과 운영 확인

이미 구축한 Replication 또는 Galera 클러스터에서 **접속 계층**으로 이동합니다. 관리망에 준비된 대상 노드 1~2대와 클러스터를 선택해 계획을 만들고 승인합니다. 앱 사용자를 추가하고 승인된 앱이 TCP 6033으로 연결하도록 설정합니다. **라우팅 점검**으로 Writer와 Reader 상태를 확인하고, 승인된 실습 환경에서 **트래픽 시험**으로 측정합니다. Galera 전환이나 Replication 되돌리기 뒤에는 접속 계층 재구성 계획을 실행합니다.

ProxySQL 두 대의 설정은 동기화할 수 있습니다. 앱은 두 주소 재연결 또는 별도 검증된 접속 계층이 필요합니다. Keepalived VIP는 미구현입니다. DBOC의 읽기 분산은 MariaDB GTID 기반 인과 읽기를 자동 구성하지 않습니다. 직전 쓰기 가시성이 필요한 요청은 쓰기 노드 라우팅 등 앱 정책으로 처리하세요. [ProxySQL Cluster](https://proxysql.com/documentation/proxysql-cluster) · [MariaDB causal reads](https://www.proxysql.com/documentation/mariadb-causal-reads)

마지막으로 **모니터**, **백업**, **작업**에서 수집된 상태, 백업과 복원 검증, 승인·결과를 확인합니다. 실패한 변경 작업은 실패한 단계와 이미 적용된 변경을 검토한 뒤 재시도합니다. 운영 서비스의 중지·전환·복원은 영향 범위와 백업을 확인하고 승인합니다.

서버를 목록에서 빼려면 [서버·클러스터·접속 계층 등록 해제](INSTALL.md#5-서버클러스터접속-계층-등록-해제)를 보세요. 원격 서버는 바꾸지 않고 DBOC의 메타데이터만 지우며, 순서(접속 계층 → 클러스터 → 서버)와 영향 범위 확인이 필요합니다.
