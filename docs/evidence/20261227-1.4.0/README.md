# 증거 요약 (2026-12-27, 1.4.0)

[보안 검증 보고서](../../SECURITY_AND_TRUST.md) · [검증 이력](../../VERIFICATION.md) · [지키는 규칙](../../RULES.md) · [1.3.1 증거](../20261225-1.3.1/)

| 파일 | 내용 | 다시 하는 명령 |
| --- | --- | --- |
| `recheck.json` | 보안 도구의 개수와 판정, 전체 시험, 모델 사냥, 올리기. 다시 하지 않은 것은 `not_run_again` | |
| `real-nodes.json` | 진짜 MariaDB 세 대로 한 장면 열 개, 1.3.2와 1.4.0 | `python scripts/real_nodes.py --mariadb 폴더 [--code 옛_버전] --out result.json` |
| `speed.json` | 가짜 서버 5, 20, 50대. 두 버전을 번갈아 다섯 번 | `python scripts/bench.py run --code 1.3.2=폴더 --code 1.4.0=. --servers 5,20,50 --rounds 5 --idle 30 --json out.json` |
| `speed-20-again.json` | 20대만 여덟 번. 앞에서 나빠 보인 개요 화면을 다시 잰 것 | 같은 명령에 `--servers 20 --rounds 8 --idle 1` |

속도는 커밋 1b48728에서 쟀습니다. 그 뒤에 바뀐 제품 코드는 `VERSION`과 재합류의 안내 문구 두 줄뿐입니다. 그래서 두 파일의 `versions`에 새 코드도 `1.3.2-maestro`로 적혀 있습니다. `real-nodes.json`의 주소는 장면마다 만들었다 지운 네트워크의 것입니다.
