# 보안 검증 증거 요약 (2026-12-15)

[보안 검증 보고서](../../SECURITY_AND_TRUST.md) · [검증 이력](../../VERIFICATION.md)

Security Assurance 1.1 단계에서 실제로 실행한 도구의 결과를 공개용으로 줄인 파일입니다. 저장소 기준 상대 경로, 규칙 번호, 개수, 판정만 담습니다. 원본 보고서·로그·패킷 캡처는 저장소 밖 내부 기록에 있습니다.

| 파일 | 내용 |
| --- | --- |
| `sast-bandit-before.json`, `sast-bandit-after.json`, `sast-bandit-final.json` | Bandit 결과와 규칙별 판정 |
| `sast-semgrep-before.json`, `sast-semgrep-after.json`, `sast-semgrep-final.json` | Semgrep 결과와 판정 |
| `sast-shellcheck.json` | 설치·실행 스크립트 ShellCheck |
| `sca-pip-audit.json` | 의존성 취약점: requirements, 개발 가상환경, 설치 스크립트가 만든 서비스 가상환경 |
| `secret-gitleaks.json` | Git 이력(개발·공개 저장소)과 작업 트리 |
| `malware-clamav.json` | 개발 트리·가상환경, 설치된 서비스 트리 |
| `dast-zap.json` | ZAP 수정 전·후 경보, 서버 상태 코드, 판정 |
| `network.json`, `network-final.json` | 격리 네트워크에서 기록한 연결과 브라우저 요청(최종 코드 `60ba270` 포함) |
| `behavior.json`, `behavior-final.json` | 프로세스 실행과 파일 쓰기 |
| `tests.json` | 입력 검증·접근 통제 테스트 목록과 결과 |
| `integrity.json` | 디자인 시스템 파일 SHA-256, 패키지 서명 키 지문, 제품 이미지 |
| `SHA256SUMS` | 이 폴더 파일의 SHA-256 |

확인: `cd docs/evidence/20261215 && sha256sum -c SHA256SUMS`
