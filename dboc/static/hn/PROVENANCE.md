# HackNyang Admin Design System (HADS) 1.0.0 — DBOC Maestro 사본 기록

| 항목 | 값 |
| --- | --- |
| 원본 저장소 | https://github.com/hacknyang-back/linux-administration-center |
| 태그 / 커밋 | `v1.1.0` / `ea3142e6a76040295734220ea3c3cff74679000ff57aab7d37ca007d82cdfbb7` |
| 패키지 경로 | `packages/hacknyang-design-system` (VERSION `1.0.0`, 원본 `SHA256SUMS` 대조 통과) |
| 글꼴 경로 | `lac/static/vendor/fonts/` (패키지 `fonts/README.md`가 안내하는 위치) |
| 가져온 날 | 2026-12-15 |

## 변경 없이 복사한 파일

`css/hn-tokens.css`, `css/hn-components.css`, `css/hn-fonts.css`, `css/brands/_template.css`, `js/hn-theme.js`,
`VERSION`, `README.md`, `INTEGRATION.md`, `LICENSES.md`, `fonts/*.woff2`, `fonts/LICENSE.*.txt`,
`LICENSE`(LAC 저장소의 Apache-2.0 전문), `NOTICE.LAC`(LAC 저장소의 `NOTICE`).
해시는 이 폴더의 `SHA256SUMS`에 있고, `tests/test_ui_assets.py`가 변경 여부를 검사합니다. 패키지 파일을 고치지 않습니다 —
수정이 필요하면 LAC 원본에서 고친 새 버전을 새 폴더에 받아 `diff -r`로 확인한 뒤 교체합니다.

## DBOC가 추가한 파일

| 파일 | 내용 |
| --- | --- |
| `css/brands/dboc.css` | `_template.css`에서 만든 DBOC 브랜드 파일. 공식 제품 카드 이미지의 파랑(Maestro blue)과 `--dboc-*` 제품 토큰 |
| `PROVENANCE.md`, `SHA256SUMS` | 이 기록과 해시 |

사용하지 않는 파일(`hn-gauge.css/js`, `brands/lac.css`, `examples/`)은 복사하지 않았습니다. LAC 브랜드색은 다른 제품에 쓰지 않습니다.

## 마스코트·브랜드 자산

DBOC Maestro의 공식 이미지는 `static/brand/hacknyang-dboc-maestro.webp`(1774×887, 사용자 제공 원본) 하나입니다.
파일을 수정·재생성·잘라 저장하지 않고, 레일·로그인의 작은 로고는 CSS 창(`.m-ava`)으로 고양이 부분만 보여 줍니다.

## 라이선스

* HADS CSS·JS: Apache-2.0 (`LICENSE`, `NOTICE.LAC`)
* Pretendard Variable: SIL OFL 1.1, Reserved Font Name "Pretendard" — `fonts/LICENSE.Pretendard.txt`
* JetBrains Mono: SIL OFL 1.1 — `fonts/LICENSE.JetBrainsMono.txt`

글꼴은 수정하지 않고 웹 UI와 함께 번들 배포만 합니다(단독 판매 없음). 외부 CDN·웹폰트 서비스는 쓰지 않습니다. 법률 자문이 아닙니다.
