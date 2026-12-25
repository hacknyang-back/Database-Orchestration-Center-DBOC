# HackNyang Shared Foundation (HSF) 1.3.0: DBOC Maestro 사본 기록

| 항목 | 값 |
| --- | --- |
| 원본 저장소 | https://github.com/hacknyang-back/Shared-Foundation-HSF |
| 태그 / 커밋 | `v1.3.0` / `750bc0de5e115c7e5000efde52b4ac99fc3c22e4` |
| 받은 파일 | `hacknyang-shared-foundation-1.3.0.tar.gz` (릴리스의 `.sha256`과 대조함) |
| 복사한 방법 | 패키지의 `tools/vendor.py … --fonts full --only <아래 dist 파일>` |
| 가져온 날 | 2026-12-25 |

1.0.0부터 1.2.3까지는 이 패키지의 앞선 이름인 HADS 1.0.0(LAC 저장소의 `packages/hacknyang-design-system`)을 썼습니다.

## 변경 없이 복사한 파일

| 파일 | 하는 일 |
| --- | --- |
| `dist/hn-boot.js` | 저장된 디자인과 밝기를 첫 그리기 전에 적용 |
| `dist/hn-foundation.js`, `dist/hn-foundation.css` | 메뉴·상단 바·상태 줄(`HN.createShell`), 디자인 고르기, 공통 부품 |
| `dist/hn-fonts.css`, `fonts/` | Pretendard, JetBrains Mono |
| `dist/skins/arena.css`, `dist/skins/dense.css` | 아레나와 한 화면. 고른 브라우저만 받음 |
| `LICENSE`, `NOTICE`, `fonts/LICENSE.*.txt` | 라이선스 |

파일마다의 해시는 `hn-foundation.lock.json`에 있고 `tests/test_ui_assets.py`가 검사합니다. 이 폴더의 파일은 고치지 않습니다.
고칠 것이 있으면 원본 저장소의 새 릴리스를 받아 바꿉니다. 이 폴더에서 DBOC가 쓴 파일은 이 기록 하나입니다.
React용 묶음, 형 선언, `tokens.json`, 예제는 쓰지 않아서 가져오지 않았습니다.

## DBOC가 따로 둔 파일 (`static/` 아래)

| 파일 | 내용 |
| --- | --- |
| `dboc.brand.css` | 공식 제품 카드 이미지의 파랑(Maestro blue). 공통 브랜드 자리 다섯 개만 채움 |
| `app.css` | DBOC 화면의 스타일과 `--dboc-*` 토큰. 클래식은 이 파일 그대로이고, 엠버의 차이는 끝부분에 있음 |
| `skins/arena.css`, `skins/dense.css` | DBOC 화면을 아레나와 한 화면에 맞추는 규칙. 고른 브라우저만 받음 |

## 마스코트·브랜드 자산

DBOC Maestro의 공식 이미지는 `static/brand/hacknyang-dboc-maestro.webp`(1774×887, 사용자 제공 원본) 하나입니다.
파일을 수정·재생성·잘라 저장하지 않고, 메뉴와 로그인의 작은 로고는 CSS 창(`.m-win`, `.m-ava`)으로 고양이 부분만 보여 줍니다.

## 라이선스

* HSF의 CSS·JS: Apache-2.0 (`LICENSE`, `NOTICE`)
* Pretendard Variable: SIL OFL 1.1, Reserved Font Name "Pretendard" (`fonts/LICENSE.Pretendard.txt`)
* JetBrains Mono: SIL OFL 1.1 (`fonts/LICENSE.JetBrainsMono.txt`)

글꼴은 수정하지 않고 웹 UI와 함께 번들 배포만 합니다(단독 판매 없음). 외부 CDN·웹폰트 서비스는 쓰지 않습니다. 법률 자문이 아닙니다.
