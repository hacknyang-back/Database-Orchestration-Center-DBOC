# Ubuntu Controller 설치 및 운영

[README](../README.md) · [DB 노드 등록과 3노드 구축](QUICKSTART.md) · [검증 범위](RELEASE.md)

Ubuntu 22.04 LTS amd64에서 Controller 1대를 준비합니다. Controller는 FastAPI, SQLite, 정적 웹 UI를 실행합니다. DB 노드에서 보이는 Controller의 고정 IPv4 주소를 준비하세요. 이 주소는 MariaDB 계정의 접속 원본 제한과 일부 방화벽 규칙에 쓰입니다. 관리자의 브라우저 주소와는 별도로 확인합니다.

| 설치 방식 | 상태 |
| --- | --- |
| 소스 체크아웃 실행 (`scripts/run-dboc.sh`) | Ubuntu 22.04.5 amd64, 새 가상환경과 빈 데이터 디렉터리, 기존 개발 데이터에서 검증 |
| Ubuntu 시스템 서비스 설치 스크립트 | Ubuntu 22.04 amd64용. 사용자 네임스페이스 샌드박스에서 거부 조건·첫 설치·업그레이드·HTTPS 점검을 확인(APT·계정 생성·systemd는 대체 실행). 실제 root의 APT, systemd, 부팅 후 시작은 별도 VM에서 재현 대기 |

## 1. 소스 받기

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates python3 python3-venv curl
git clone https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC.git dboc-maestro
cd dboc-maestro
```

`git switch --detach v1.5.0-maestro`로 이전 정식판을 고정할 수 있습니다. 1.6.0은 공개 태그의 존재와 [릴리스 기록](RELEASE.md)을 확인한 뒤 해당 버전으로 고정하세요. 이전 릴리스 `v1.4.0-maestro`, `v1.3.2-maestro`, `v1.3.1-maestro`, `v1.3.0-maestro`, `v1.2.3-maestro`, `v1.2.2-maestro`, `v1.2.1-maestro`, `v1.2.0-maestro`, `v1.1.0-maestro`, `v1.0.1-maestro` 태그도 그대로 있습니다.

### 배포 파일로 받기

[릴리스 목록](https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases)에서 v1.6.0-maestro가 공개된 것을 확인한 뒤 아래를 실행합니다. 기존 설치와 분리한 새 폴더에서 진행합니다. 첫 검사는 내려받은 압축 파일 전체, 두 번째는 압축을 푼 파일별 검사입니다. 발행 점검 기록인 `memory/LOG.md`와 해시 목록 자체는 첫 검사에만 포함됩니다.

```bash
name=HackNyang-DBOC-1.6.0-maestro
url=https://github.com/hacknyang-back/Database-Orchestration-Center-DBOC/releases/download/v1.6.0-maestro
mkdir "$HOME/$name-files" &&
cd "$HOME/$name-files" &&
curl -fSLO "$url/$name.tar.gz" &&
curl -fSLO "$url/$name.tar.gz.sha256" &&
sha256sum -c "$name.tar.gz.sha256" &&
tar -xzf "$name.tar.gz" &&
cd "$name" &&
sha256sum -c --quiet SHA256SUMS &&
cat VERSION
```

검사에 실패하면 실행을 중단하세요. 두 검사가 성공하고 버전이 `1.6.0-maestro`이면 그 폴더에서 [소스 실행 절차](#소스-체크아웃에서-실행)를 따릅니다. 브라우저 수업만 진행할 때도 기존 운영 설정과 키를 덮어쓰지 않도록 별도 실습 계정이나 전용 경로를 사용하세요.

### 1.6.0 수업과 업데이트

[수업 안내](evidence/20270102/CLASS.md)의 기본 경로는 별도 DB 설치가 필요 없습니다. 노드가 없는 강의 전용 실습도 운영 Controller와 데이터·마스터 키·포트를 공유하지 않습니다. 최초 관리자 설정 뒤 DB 기초에서 시작합니다. 실측을 새로 만들 때만 별도 실습기와 MariaDB 바이너리가 필요합니다.

운영 작업을 끝내고 아래 4절에 따라 상태와 키를 백업한 뒤 이전 소스 경로를 보존하세요. 모든 접속 탭과 브라우저를 닫고 Controller를 중지하세요. 열린 브라우저 연결이 남아 30초 안에 종료되지 않은 시험이 있었습니다. 프로세스 종료와 포트 해제를 확인하기 전에 같은 상태로 두 번째 서버를 띄우지 마세요. 종료 후 새 소스와 전용 가상환경으로 같은 설정을 읽고 TLS 지문·로그인·수집 대상·진도를 확인합니다. 문제가 있으면 중지하고 이전 소스로 복귀합니다. 이 버전은 DB 스키마를 바꾸지 않습니다. 브라우저 진도는 Controller 백업에 포함되지 않습니다. 프로필과 접속 원점(프로토콜·호스트·포트)을 유지하세요. 1.5.0에서는 새 진도가 보이지 않으므로 저장소를 지우지 말고 1.6.0으로 돌아와 확인하세요.

## 2. Controller 실행

### 실행 방식 두 가지

| | 소스 체크아웃 실행 (개발·실습) | systemd 서비스 설치 (새 Ubuntu Controller) |
| --- | --- | --- |
| 명령 | `./scripts/run-dboc.sh` (포그라운드) · `start`/`stop`/`restart`/`status`/`check` | `sudo bash scripts/install-controller.sh <Controller IPv4>` |
| 실행 계정 | 로그인한 사용자 | 전용 시스템 계정 `dboc` (로그인 불가) |
| 코드·가상환경 | 체크아웃과 그 안의 `.venv` (코드 수정이 바로 반영) | `/opt/dboc/releases/*`의 복사본, `/opt/dboc/current` 링크 |
| 설정 | 환경 변수 > `~/.config/dboc/run.env` > 기본값 | `/etc/dboc/controller.env` (root 전용) |
| 데이터 (SQLite·TLS·로그) | `<체크아웃>/var` | `/var/lib/dboc` |
| 마스터 키 | `~/.config/dboc/master.key` | `/var/lib/dboc-key/master.key` |
| 로그 | 포그라운드는 터미널, `start`는 `var/dboc.log` | `journalctl -u dboc.service` |
| 부팅 후 시작 | 없음 | `systemctl enable` |
| 업그레이드 | `git pull` 후 `./scripts/run-dboc.sh restart` | 소스를 바꾼 뒤 설치 스크립트 재실행 (새 릴리스, 설정·데이터·키 유지) |

두 방식은 데이터와 키 경로가 달라 **서로의 데이터를 읽거나 옮기지 않습니다**. 같은 MariaDB 클러스터를 두 Controller가 동시에 관리하면 안 됩니다. 설치 스크립트는 체크아웃에 소스 실행 데이터(`var/dboc.sqlite3`)가 있거나 포트를 다른 프로세스가 쓰고 있으면 아무것도 바꾸지 않고 멈춥니다. 소스 실행 Controller를 정리한 뒤 서비스로 옮기려면 서비스용 Controller에서 노드를 다시 등록하거나, 같은 버전의 데이터와 키를 서비스 경로로 복원하는 절차를 따로 계획합니다.

### 소스 체크아웃에서 실행

가상환경을 만들고 DB 노드에서 보이는 Controller 주소를 한 번 저장합니다. `.venv`가 없으면 스크립트가 터미널에서 만들지 물어봅니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install "$(grep -m1 '^pip==' requirements.txt)"   # Ubuntu 기본 pip 22.0.2를 고정 버전으로 먼저 교체
.venv/bin/python -m pip install -r requirements.txt
read -rp 'DB 노드에서 보이는 Controller IPv4: ' CONTROLLER_IP
./scripts/run-dboc.sh config "$CONTROLLER_IP"     # ~/.config/dboc/run.env (0600)에 저장
./scripts/run-dboc.sh check                       # 가상환경·경로·키·포트 점검, 아무것도 시작하지 않음
./scripts/run-dboc.sh                             # 포그라운드 실행, 종료는 Ctrl+C
```

터미널을 닫아도 계속 실행하려면 `./scripts/run-dboc.sh start`를 사용합니다. 상태는 `status`, 중지는 `stop`, 설정 적용은 `restart`입니다. 진행 중인 작업이 있으면 `stop`과 `restart`는 멈춥니다. 작업이 '중단됨'으로 바뀌는 영향을 이해했을 때만 `--force`를 붙입니다.

| 설정 | 기본값 | 의미 |
| --- | --- | --- |
| `DBOC_CONTROLLER_IP` | 없음 (필수) | DB 노드에서 보이는 Controller 주소. MariaDB 계정의 접속 원본 제한, 방화벽 규칙, 인증서 SAN에 쓰입니다. 루프백은 거부합니다 |
| `DBOC_DATA_DIR` | `<체크아웃>/var` | SQLite, 자체 서명 인증서(`tls/`), 백그라운드 로그, Controller 쪽 백업 |
| `DBOC_MASTER_KEY` | `~/.config/dboc/master.key` | 저장된 SSH·DB 비밀의 암호화 키. 데이터와 분리해 보관하고 함께 백업합니다 |
| `DBOC_LISTEN` / `DBOC_PORT` | `127.0.0.1` / `8004` | HTTPS 바인딩 |

환경 변수가 `run.env`보다 우선합니다. `run.env`는 `KEY=VALUE` 줄만 읽고 셸로 실행하지 않습니다. 데이터는 있는데 마스터 키가 없으면 새 키를 만들지 않고 시작을 거부합니다(새 키로는 기존 비밀을 복호화할 수 없음). 스크립트는 데이터·키·인증서를 지우거나 다른 경로로 초기화하지 않습니다.

### systemd로 설치

```bash
read -rp 'DB 노드에서 보이는 Controller IPv4: ' CONTROLLER_IP
sudo bash scripts/install-controller.sh "$CONTROLLER_IP"
sudo systemctl status dboc.service --no-pager
sudo systemctl is-enabled dboc.service
sudo journalctl -u dboc.service -n 50 --no-pager
```

스크립트는 먼저 소스 실행 데이터와 포트 충돌을 검사한 뒤, Python·venv 등 시스템 패키지를 설치하고, 전용 `dboc` 서비스 계정과 가상환경을 만들며, UI·서명 키링을 코드와 함께 배치합니다. 서비스를 시작한 뒤 서비스 자신의 인증서로 `https://localhost:<포트>/api/setup`을 확인하고, 인증서 SHA-256 지문과 다음 단계(최초 관리자 생성 또는 기존 데이터 로그인)를 출력합니다. 새 릴리스가 시작되지 않으면 이전 릴리스로 되돌립니다. 같은 설치의 재실행부터는 IP 인자를 생략합니다.

| 경로 | 내용 |
| --- | --- |
| `/etc/dboc/controller.env` | 설정, root 전용 |
| `/opt/dboc/current` | 사용 중인 코드·가상환경을 가리키는 링크 |
| `/var/lib/dboc` | SQLite, TLS, Controller에 저장된 DB 백업 |
| `/var/lib/dboc-key` | 별도 보관하는 마스터 키 |
| `journalctl -u dboc.service` | 서비스 로그 |

서비스 제어는 각각 `sudo systemctl stop dboc.service`, `sudo systemctl start dboc.service`, `sudo systemctl restart dboc.service`입니다. 자동 시작 여부는 `systemctl is-enabled dboc.service`로 확인합니다.

## 3. HTTPS 확인과 최초 관리자 만들기

서비스가 처음 기동하면 자체 서명 인증서를 만들고 `127.0.0.1:8004`에서 기다립니다. 관리자 워크스테이션에서 SSH 포워딩을 시작합니다.

```bash
read -rp 'Controller SSH 대상 (사용자@주소): ' CONTROLLER_SSH
ssh -N -o ExitOnForwardFailure=yes -L 8004:127.0.0.1:8004 "$CONTROLLER_SSH"
```

브라우저에서 `https://localhost:8004`를 열고 **초기 설정**에 고유한 관리자 ID와 비밀번호를 입력합니다. 최소 길이는 10자이며 비밀번호 관리자가 생성한 고유한 값을 사용하세요. 계정 생성 후 로그인합니다. 첫 설정 화면은 먼저 접속한 사람이 관리자 계정을 만들 수 있으므로 설정 완료 전까지 로컬 또는 관리자의 SSH 터널에서만 접근합니다.

Controller 터미널에서 서비스의 인증서와 응답을 확인합니다. 소스 체크아웃 실행은 `./scripts/run-dboc.sh status`가 같은 점검을 하며, 직접 확인할 때는 `--cacert`에 `<체크아웃>/var/tls/cert.pem`을 전달하고 `sudo` 없이 실행합니다.

```bash
sudo curl --fail --silent --show-error \
  --cacert /var/lib/dboc/tls/cert.pem https://localhost:8004/api/setup
```

기대 응답은 초기 설정 전 `{"needs_setup":true}`, 설정 후 `{"needs_setup":false}`입니다. 자체 서명 인증서의 지문은 신뢰할 수 있는 Controller 콘솔에서 `openssl x509 -in <cert.pem 경로> -noout -fingerprint -sha256`으로 확인합니다. 브라우저에는 확인한 인증서만 신뢰하도록 구성하세요. 상시 운영에서는 관리용 DNS 이름을 SAN에 포함한 신뢰된 인증서 체인과 개인키를 `tls/cert.pem`, `tls/key.pem`에 배치합니다. 개인키는 서비스 계정 소유에 `0600` 권한을 유지하고 서비스를 재시작합니다. 인증서 만료일과 재시작 후 접속 주소가 SAN과 일치하는지 확인하세요.

관리망에서 직접 연결하려면 방화벽 또는 VPN에서 관리자 원본만 허용한 뒤 `controller.env`의 `DBOC_LISTEN`을 관리망 인터페이스 IP로 바꿉니다. 인터넷에서 Controller 관리 포트나 ProxySQL 관리 포트를 열지 않습니다. 배포 후 `DBOC_CONTROLLER_IP` 변경은 기존 MariaDB 계정 제한과 방화벽에 영향을 주므로 접근 경로를 먼저 점검합니다.

### 관리자 비밀번호를 잊었을 때 (계정 복구)

로그인 화면에서는 복구할 수 없습니다. Controller가 설치된 서버의 **로컬 터미널**(SSH 포함)에서 복구 도구를 실행합니다. 기존 계정과 모든 데이터를 그대로 두고 그 계정의 비밀번호만 새로 정합니다. 도구는 새 비밀번호를 `getpass`로 두 번 입력받으며(화면에 표시되지 않음), 인수·파이프로는 받지 않고 터미널이 없으면 실행을 거부합니다. 비밀번호 원문은 출력·로그·감사 로그·백업 어디에도 남지 않습니다.

```bash
# 소스 체크아웃 (Controller 사용자로, DBOC_DATA_DIR이 기본값이 아니면 --data-dir로 지정)
cd ~/dboc && .venv/bin/python -m dboc.recovery reset-password --data-dir "$HOME/dboc/var"
# systemd 설치
sudo -u dboc env DBOC_DATA_DIR=/var/lib/dboc /opt/dboc/current/.venv/bin/python -I -m dboc.recovery reset-password
```

`--user <이름>`으로 다른 계정도 복구할 수 있습니다(기본 `admin`). 실행 순서: ① SQLite 무결성 검사와 계정 확인 → ② `<데이터 폴더>/recovery/pre-reset-<시각>/`에 일관된 온라인 백업(소유자 전용 0700/0600)과 백업 무결성 검사 → ③ 한 번의 쓰기 트랜잭션에서 그 계정의 `pw_hash`(웹 로그인과 같은 scrypt)만 교체하고, 그 계정의 로그인 세션을 끝내고, 감사 로그 1건(`user.password-reset`)을 추가. 이 트랜잭션 안에서 다른 모든 테이블의 지문이 그대로가 아니면 전체를 취소합니다 → ④ 저장된 해시로 새 비밀번호를 다시 확인. 서버·클러스터·ProxySQL 등록, SSH 자격 증명, 암호화된 비밀, 마스터 키, 작업 이력은 변경하지 않으며 스키마 갱신도 실행하지 않습니다. Controller를 멈추거나 다시 시작할 필요는 없습니다. 반복 실패로 로그인이 잠겼다면(메모리에 있는 시도 제한) 시간이 지나거나 재시작하면 풀립니다. 이 도구는 데이터 폴더에 쓸 수 있는 사람만 실행할 수 있으므로, 그 폴더와 마스터 키의 권한(0700/0600)이 곧 복구 권한입니다.

## 4. 백업, 업그레이드 및 제거

업그레이드 전에 실행 중인 작업을 끝내고 작업 창을 확보합니다. Controller를 중지한 뒤 데이터·설정과 마스터 키를 별도 보호 위치에 보관합니다. 아래는 systemd 설치 예시입니다. 수집된 백업은 소유자 외 접근을 차단하고 암호화한 별도 저장소에도 보관하세요.

```bash
sudo systemctl stop dboc.service
sudo install -d -m 0700 /root/dboc-backup /root/dboc-key-backup
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
sudo tar -C / -czf "/root/dboc-backup/controller-$STAMP.tar.gz" etc/dboc var/lib/dboc
sudo tar -C / -czf "/root/dboc-key-backup/keys-$STAMP.tar.gz" var/lib/dboc-key
sudo tar -tzf "/root/dboc-backup/controller-$STAMP.tar.gz"
sudo tar -tzf "/root/dboc-key-backup/keys-$STAMP.tar.gz"
sudo systemctl start dboc.service
```

소스 체크아웃 실행은 Controller를 `./scripts/run-dboc.sh stop`으로 멈추거나 실행 중인 상태에서, 같은 `DBOC_DATA_DIR`·`DBOC_MASTER_KEY`를 내보낸 뒤 `.venv/bin/python scripts/controller_backup.py backup <보호된-디렉터리>`와 `verify <생성된-백업-경로>`를 실행할 수 있습니다. 이 도구는 SQLite 온라인 사본, TLS, 체크섬과 분리된 마스터 키 사본을 만들며 전체 DB 백업 파일과 서비스 설정은 별도로 보관합니다. MariaDB 노드 자체의 데이터 보호는 제품의 **백업·복원** 절차를 사용합니다.

업그레이드는 소스를 원하는 릴리스로 전환한 뒤 `sudo bash scripts/install-controller.sh`를 실행합니다. 기존 설정·데이터·키를 사용하면서 새 가상환경을 만들고 서비스 코드를 교체합니다. 설치 후 HTTPS, 웹 로그인, 인벤토리와 작업 목록을 점검합니다. 서비스 시작 실패 시 저널을 확인하세요. 메타데이터 복원이 필요하면 서비스를 중지한 채 현재 상태를 별도 보존하고, 백업의 데이터와 일치하는 마스터 키 및 권한을 함께 복원합니다. 다른 버전으로 되돌릴 때는 동일 버전에서 확보한 사본을 사용합니다.

서비스를 내릴 때는 `sudo systemctl disable --now dboc.service`를 실행합니다. 이 상태에서도 설정과 데이터를 보존하므로 같은 경로에서 재설치할 수 있습니다. 시스템에서 코드와 유닛을 제거해야 한다면 `/opt/dboc` 및 `/etc/systemd/system/dboc.service`만 제거한 뒤 `sudo systemctl daemon-reload`를 실행합니다. `/etc/dboc`, `/var/lib/dboc`, `/var/lib/dboc-key` 및 DB 노드의 데이터는 백업과 보존 정책에 따라 관리합니다.

| 증상 | 확인 |
| --- | --- |
| APT 또는 pip 실패 | Ubuntu 패키지 저장소와 PyPI에 대한 DNS·HTTPS, 시스템 시간, 디스크 확인 |
| 서비스가 시작되지 않음 | `journalctl -u dboc.service -n 100 --no-pager`, 포트 충돌, 키 권한, TLS 파일 쌍 확인 |
| DB 접속을 막음: 인증서를 확인하지 못함 | 서버 화면의 'DB 접속 인증서'에 나온 이유 확인. 대부분은 MariaDB가 다시 시작해 인증서가 바뀌었는데 SSH가 안 되는 경우이고, SSH를 고치면 DBOC가 다음 접속 때 스스로 확인함. 다시 시작한 적이 없다면 서버에서 누가 바꿨는지 확인 |
| "이 데이터 폴더를 쓰는 DBOC가 이미 실행 중입니다" | 같은 `DBOC_DATA_DIR`로 DBOC가 하나 더 떠 있습니다. 둘이 함께 쓰면 작업이 두 번 실행될 수 있어 두 번째는 시작하지 않습니다(1.4.0). `./scripts/run-dboc.sh status`나 `systemctl status dboc.service`로 먼저 뜬 것을 찾아 멈추세요. 잠금 파일을 지울 필요는 없습니다. 프로세스가 끝나면 저절로 풀립니다 |
| SQL 콘솔: 확인되지 않은 서버라 보내지 않음 | 서버 화면의 'DB 접속 인증서'에 나온 할 일을 함. TLS가 없으면 MariaDB에서 켜고, SSH로 읽지 못했으면 SSH를 고침. '확인됨'이 되면 콘솔을 그대로 쓸 수 있음. 급하면 그 서버에 SSH로 들어가 실행 |
| 백업·복원·Replica 추가: "덤프에서 빠진 것이 있어 이 사본을 쓰지 않습니다" | 그 서버의 설정 때문에 테이블이나 행이 빠졌습니다. 작업 화면에 나온 이름을 보고, `/root/.my.cnf`와 `/etc/mysql`의 `[client]`, `[mysqldump]`, `[mariadb-dump]`에서 `ignore-table` 같은 줄을 지운 뒤 다시 실행하세요 |
| 배포·백업·복원·Replica 추가: "소켓이 … 확인하지 못해 멈췄습니다" 또는 "포트 …의 DB로 이어집니다" | 아무것도 보내거나 받지 않은 상태임. 작업에 나온 할 일을 함. 어떤 서버가 해당하는지는 [릴리스 기록](RELEASE.md#작업이-멈출-수-있는-서버-130) |
| 화면이 낯섦(디자인을 바꾼 뒤) | 오른쪽 위 **화면 모드**에서 클래식을 고름. 고른 것은 브라우저마다 따로 저장됨 |
| 브라우저 연결 실패 | Controller에서 HTTPS 응답 확인, SSH 포워딩의 로컬 포트 충돌 및 인증서 SAN 확인 |
| 초기 설정이 이미 끝남 | 기존 계정으로 로그인. 데이터나 마스터 키를 삭제하면 기존 SSH·DB 자격 증명을 잃을 수 있음 |

### 감사 로그에 남은 값 확인 (1.2.1까지의 기록)

옛 버전의 감사 로그에는 비밀번호가 남아 있을 수 있는 자리가 두 곳 있습니다.

| 기록 | 남아 있을 수 있는 것 | 지금 버전이 적는 것 |
| --- | --- | --- |
| SQL 콘솔(`sql.…`), 1.2.0까지 | 콘솔에 입력한 값 | 문장의 모양과 대상 |
| 로그인 실패(`auth.login-failed`, `auth.login-throttled`), 1.2.1까지 | 이름 칸에 입력한 글자. 비밀번호를 잘못 넣었다면 그 비밀번호 | 실제 계정의 이름, 아니면 `(없는 계정)` |

감사 로그는 고치거나 지울 수 없게 만들었으므로 DBOC는 옛 기록을 바꾸지 않습니다. 아래 도구로 확인하고, 비밀번호가 보이면 **그 비밀번호를 바꾸세요.**

```bash
# 소스 체크아웃
cd ~/dboc && .venv/bin/python -m dboc.audit_check --data-dir "$HOME/dboc/var"
# systemd 설치
sudo -u dboc env DBOC_DATA_DIR=/var/lib/dboc /opt/dboc/current/.venv/bin/python -I -m dboc.audit_check
```

1. 도구는 데이터베이스 파일을 읽기 전용으로 엽니다. Controller를 멈추지 않아도 됩니다. `-wal` 파일이 함께 있는 사본을 확인하면 SQLite가 옆에 `-shm` 색인 파일을 만들 수 있습니다(기록은 바뀌지 않음). 콘솔 기록은 번호, 시각, 사용자, 대상과 값의 종류를, 로그인 실패는 번호, 시각, IP와 그 뒤 같은 IP에서 처음 로그인한 계정을 출력하고 **값과 입력한 이름은 출력하지 않습니다.**
2. `--show <번호>`는 그 기록의 값이나 입력한 이름을 가리지 않고 출력합니다(보이지 않는 제어 문자만 `\x1b`처럼 바꿔 적음). 비밀번호가 화면에 보일 수 있으니 혼자 있는 터미널에서 실행하세요.
3. 비밀번호가 보이면 그 계정의 비밀번호를 바꿉니다. 기록은 남지만 그 값은 쓸모가 없어집니다. 로그인 실패 기록에는 누구의 비밀번호인지 적혀 있지 않으므로, 함께 나온 계정의 주인에게 먼저 물어보세요.
4. 같은 기록이 Controller 백업과, 데이터 폴더의 `recovery/pre-reset-*`(비밀번호 복구)와 `pre-restore-*`(백업 복원) 사본에도 있습니다. `--db <파일>`로 확인하고, 그 파일들의 접근 권한(소유자만)을 지키세요.

감사 로그 화면은 관리자만 볼 수 있고 최근 200건만 보여 주므로, 전체 확인에는 이 도구를 쓰세요. 콘솔에서 실행한 문장은 MariaDB의 binlog에도 남습니다. 계정과 비밀번호는 콘솔 대신 DBOC 작업으로 바꾸는 것이 안전합니다.

## 5. 서버·클러스터·접속 계층 등록 해제

Controller 목록에서 서버를 빼는 기능입니다. **DBOC의 메타데이터만 지우고** 원격 서버의 MariaDB·ProxySQL·데이터·복제 설정은 바꾸지 않으며 VM도 건드리지 않습니다. 관리자만 실행할 수 있습니다.

**순서는 고정입니다: 접속 계층 → 클러스터 → 서버.** 앞 단계가 남아 있으면 다음 단계는 409로 거부되고, 화면의 패널이 막힌 이유를 알려 줍니다. 진행 중이거나 승인 대기 중인 작업이 하나라도 있으면 세 단계 모두 거부됩니다(계획이 대상의 번호를 들고 있어, 지운 번호를 다른 대상이 받으면 그 대상에 적용될 수 있기 때문입니다). 끝나거나 취소한 뒤 다시 시도하세요.

| 단계 | 화면 | 지워지는 것 |
| --- | --- | --- |
| 1. 접속 계층 | 접속 계층 → 계층 상세 맨 아래 **접속 계층 등록 해제** | 계층·인스턴스 등록, 저장된 ProxySQL 관리·모니터·앱 사용자 비밀(암호화) |
| 2. 클러스터 | 클러스터 → **DBOC에서 등록 해제** | 클러스터·MariaDB 서비스 등록, 복제 링크, 예약 백업 정책, 저장된 DB 관리·모니터·복제 계정 비밀(암호화) |
| 3. 서버 | 서버 → 서버 상세 → **서버 등록 해제** | 서버 등록(호스트 키 고정 포함), 상태 이력, 최근 관측값·지표 |

각 패널은 **영향 범위**(지워지는 것, 그대로 남는 것, 원격 서버, 해제한 뒤 알아둘 점)를 먼저 보여 주고, 대상 이름을 그대로 입력해야 버튼이 켜집니다. 취소하면 아무것도 바뀌지 않습니다.

**그대로 남는 것**: 작업 기록(단계·로그 포함, 서버·클러스터 연결만 비워짐), 감사 로그, 이벤트(타임라인에 `retired:`로 남음), 백업 기록과 Controller의 백업 파일(클러스터·정책 연결만 비워짐, 자동 정리 대상에서 빠짐), SSH 자격 증명.

**알아둘 점**
- 되돌릴 수 없습니다. 삭제된 DB 계정·ProxySQL 비밀의 사본은 해제 전 Controller 백업에서만 복원할 수 있습니다. **해제하기 전에 [백업](#4-백업-업그레이드-및-제거)을 만들고 `controller_backup.py verify`로 확인하세요.**
- 다시 등록해도 **관리 모드가 자동으로 복원되지 않습니다.** 서버는 호스트 키 신뢰·SSH 테스트·Preflight부터 다시 하고, DB는 가져오기(관찰 전용)로만 볼 수 있습니다. 접속 계층은 새로 구축해야 하며 노드의 표식에 적힌 이름과 다른 이름은 거부됩니다.
- 해제한 대상을 가리키던 끝난 작업은 **다시 실행할 수 없습니다**(409). 같은 번호로 새로 등록한 다른 대상에 적용되는 일을 막기 위해서입니다. 새로 계획하세요.
- 클러스터가 해제된 백업은 복원·검증할 수 없습니다(파일은 그대로 있음).
- 원격에는 DBOC 계정(`dboc_admin` 등), 배포 표식, ProxySQL 서비스와 Controller 공개키(`authorized_keys`)가 남습니다. 정리가 필요하면 노드에서 직접 하세요.

API(관리자, `X-DBOC: 1` 필요): `GET /api/{hosts|clusters|proxies}/{id}/forget-impact`(영향 범위, 읽기 전용), `POST /api/{hosts|clusters|proxies}/{id}/forget` 본문 `{"confirm": "<대상 이름>"}`. 막힌 상태는 `409`와 사유 목록을 돌려줍니다. 옛 `DELETE /api/hosts/{id}`는 이름 확인이 없어 제거했습니다.

다음 단계는 [SSH 노드 등록과 3노드 구축](QUICKSTART.md)입니다.
