# Ubuntu Controller 설치 및 운영

[README](../README.md) · [DB 노드 등록과 3노드 구축](QUICKSTART.md) · [검증 범위](RELEASE.md)

Ubuntu 22.04 LTS amd64에서 Controller 1대를 준비합니다. Controller는 FastAPI, SQLite, 정적 웹 UI를 실행합니다. DB 노드에서 보이는 Controller의 고정 IPv4 주소를 준비하세요. 이 주소는 MariaDB 계정의 접속 원본 제한과 일부 방화벽 규칙에 쓰입니다. 관리자의 브라우저 주소와는 별도로 확인합니다.

| 설치 방식 | 상태 |
| --- | --- |
| Python 가상환경에서 직접 실행 | Ubuntu 22.04.5 amd64, 새 가상환경과 빈 데이터 디렉터리에서 검증 |
| Ubuntu 시스템 서비스 설치 스크립트 | Ubuntu 22.04 amd64용. 관리자 권한이 필요한 APT, systemd, 부팅 후 시작은 별도 VM에서 재현 대기 |

## 1. 소스 받기

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates python3 python3-venv curl
git clone https://github.com/hacknyang-back/Database-Orchestration-Center.git dboc-maestro
cd dboc-maestro
```

태그가 게시된 뒤에는 `git switch --detach v1.0.1-maestro`로 이 버전을 고정할 수 있습니다.

## 2. Controller 실행

### 직접 실행

첫 설치의 검증된 경로입니다. Controller에서 아래 명령을 실행합니다. 마지막 명령은 포그라운드에서 실행되며, 종료는 `Ctrl+C`입니다. 사용자 홈의 두 디렉터리를 백업 대상으로 보관합니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check

read -rp 'DB 노드에서 보이는 Controller IPv4: ' DBOC_CONTROLLER_IP
export DBOC_CONTROLLER_IP
export DBOC_DATA_DIR="$HOME/.local/share/dboc"
export DBOC_MASTER_KEY="$HOME/.config/dboc/master.key"
export DBOC_LISTEN=127.0.0.1 DBOC_PORT=8004
umask 077
exec .venv/bin/python -m dboc.main
```

재시작할 때 같은 환경 변수와 경로를 사용합니다. 사용자 계정의 경로와 시스템 서비스 경로는 서로 다릅니다. 두 설치에서 동일한 MariaDB 클러스터를 동시에 관리하면 안 됩니다.

### systemd로 설치

```bash
read -rp 'DB 노드에서 보이는 Controller IPv4: ' CONTROLLER_IP
sudo bash scripts/install-controller.sh "$CONTROLLER_IP"
sudo systemctl status dboc.service --no-pager
sudo systemctl is-enabled dboc.service
sudo journalctl -u dboc.service -n 50 --no-pager
```

스크립트는 Python·venv 등 시스템 패키지를 설치하고, 전용 `dboc` 서비스 계정과 가상환경을 만들며, UI·서명 키링을 코드와 함께 배치합니다. 서비스가 시작되면 아래 3단계의 HTTPS 점검까지 확인합니다. 같은 설치의 재실행부터는 IP 인자를 생략합니다.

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

Controller 터미널에서 서비스의 인증서와 응답을 확인합니다. 직접 실행 방식은 `--cacert`에 `"$HOME/.local/share/dboc/tls/cert.pem"`을 전달하고 `sudo` 없이 실행합니다.

```bash
sudo curl --fail --silent --show-error \
  --cacert /var/lib/dboc/tls/cert.pem https://localhost:8004/api/setup
```

기대 응답은 초기 설정 전 `{"needs_setup":true}`, 설정 후 `{"needs_setup":false}`입니다. 자체 서명 인증서의 지문은 신뢰할 수 있는 Controller 콘솔에서 `openssl x509 -in <cert.pem 경로> -noout -fingerprint -sha256`으로 확인합니다. 브라우저에는 확인한 인증서만 신뢰하도록 구성하세요. 상시 운영에서는 관리용 DNS 이름을 SAN에 포함한 신뢰된 인증서 체인과 개인키를 `tls/cert.pem`, `tls/key.pem`에 배치합니다. 개인키는 서비스 계정 소유에 `0600` 권한을 유지하고 서비스를 재시작합니다. 인증서 만료일과 재시작 후 접속 주소가 SAN과 일치하는지 확인하세요.

관리망에서 직접 연결하려면 방화벽 또는 VPN에서 관리자 원본만 허용한 뒤 `controller.env`의 `DBOC_LISTEN`을 관리망 인터페이스 IP로 바꿉니다. 인터넷에서 Controller 관리 포트나 ProxySQL 관리 포트를 열지 않습니다. 배포 후 `DBOC_CONTROLLER_IP` 변경은 기존 MariaDB 계정 제한과 방화벽에 영향을 주므로 접근 경로를 먼저 점검합니다.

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

포그라운드 설치는 위 환경 변수를 내보낸 상태에서 `.venv/bin/python scripts/controller_backup.py backup <보호된-디렉터리>`와 `verify <생성된-백업-경로>`를 실행할 수 있습니다. 이 도구는 SQLite 온라인 사본, TLS, 체크섬과 분리된 마스터 키 사본을 만들며 전체 DB 백업 파일과 서비스 설정은 별도로 보관합니다. MariaDB 노드 자체의 데이터 보호는 제품의 **백업·복원** 절차를 사용합니다.

업그레이드는 소스를 원하는 릴리스로 전환한 뒤 `sudo bash scripts/install-controller.sh`를 실행합니다. 기존 설정·데이터·키를 사용하면서 새 가상환경을 만들고 서비스 코드를 교체합니다. 설치 후 HTTPS, 웹 로그인, 인벤토리와 작업 목록을 점검합니다. 서비스 시작 실패 시 저널을 확인하세요. 메타데이터 복원이 필요하면 서비스를 중지한 채 현재 상태를 별도 보존하고, 백업의 데이터와 일치하는 마스터 키 및 권한을 함께 복원합니다. 다른 버전으로 되돌릴 때는 동일 버전에서 확보한 사본을 사용합니다.

서비스를 내릴 때는 `sudo systemctl disable --now dboc.service`를 실행합니다. 이 상태에서도 설정과 데이터를 보존하므로 같은 경로에서 재설치할 수 있습니다. 시스템에서 코드와 유닛을 제거해야 한다면 `/opt/dboc` 및 `/etc/systemd/system/dboc.service`만 제거한 뒤 `sudo systemctl daemon-reload`를 실행합니다. `/etc/dboc`, `/var/lib/dboc`, `/var/lib/dboc-key` 및 DB 노드의 데이터는 백업과 보존 정책에 따라 관리합니다.

| 증상 | 확인 |
| --- | --- |
| APT 또는 pip 실패 | Ubuntu 패키지 저장소와 PyPI에 대한 DNS·HTTPS, 시스템 시간, 디스크 확인 |
| 서비스가 시작되지 않음 | `journalctl -u dboc.service -n 100 --no-pager`, 포트 충돌, 키 권한, TLS 파일 쌍 확인 |
| 브라우저 연결 실패 | Controller에서 HTTPS 응답 확인, SSH 포워딩의 로컬 포트 충돌 및 인증서 SAN 확인 |
| 초기 설정이 이미 끝남 | 기존 계정으로 로그인. 데이터나 마스터 키를 삭제하면 기존 SSH·DB 자격 증명을 잃을 수 있음 |

다음 단계는 [SSH 노드 등록과 3노드 구축](QUICKSTART.md)입니다.
