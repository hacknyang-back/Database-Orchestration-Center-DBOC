# hacknyang-design-system (HADS) v1.0.0

HackNyang Admin Center 제품군(LAC, FAC Aegis, DAC …)이 같이 쓰는 **가벼운 디자인 시스템**입니다. 프레임워크·빌드 도구·CDN 이 없고,
CSS 4개와 작은 JS 2개로 이루어져 있습니다. 첫 검증 제품은 **LAC v1.1** 이며, 이 폴더의 파일은 LAC 가 실제로 실행하는
`lac/static/hn/` 에서 `scripts/build_design_package.py` 로 **생성**한 것입니다(손으로 고치지 마세요 — 고치려면 LAC 쪽 원본을 고치고 다시 생성).

> 이 패키지는 로컬 파일/문서입니다. 별도 GitHub 저장소로 만들거나 공개하지 않았습니다(승인 전 금지).
> Juice 시안에서 출발했지만 Juice 호출·크레딧 없이 그대로 재사용됩니다.

## 구성

```
VERSION                    1.0.0 (SemVer; 토큰 이름을 바꾸면 MAJOR)
css/hn-tokens.css          중립 토큰 (--hn-*): 바탕·글자·테두리·그림자·글꼴·간격·상태색, 라이트/다크, 브랜드 슬롯
css/brands/_template.css   제품 브랜드 파일 템플릿 (공식 색이 없으면 중립 잉크색 그대로)
css/brands/lac.css         예시: LAC 의 에메랄드 포인트색 (다른 제품은 쓰지 마세요)
css/hn-components.css      .hn-* 컴포넌트: 셸·사이드바·상단바·카드·버튼·표·탭·배지·칩·파일 탐색기 레이아웃·히어로
css/hn-gauge.css           원형 사용률 게이지 (76px, 상태색 + 큰 중앙 숫자)
css/hn-fonts.css           @font-face (../fonts/ 상대 경로)
js/hn-gauge.js             ES 모듈: usageState/sustained(상태 판단 규칙) + gauge() (의존성 없음)
js/hn-theme.js             일반 스크립트: 라이트/다크 전환, 저장, 접근성 라벨 (의존성 없음, file:// 가능)
examples/*.html            대시보드·파일 탐색기 예시 (브라우저로 바로 열기, 가짜 샘플 데이터, 중립 브랜드)
SHA256SUMS                 생성 파일 해시
INTEGRATION.md             다른 프로젝트/Ubuntu 노드로 옮기는 절차, 충돌 피하기
LICENSES.md                라이선스와 외부 자산 기록
fonts/README.md            글꼴 파일 위치 (tarball 에는 woff2 가 들어 있음)
```

## 공통 / 제품별 분리 (Brand split)

| 공통 (이 패키지) | 제품별 (각 제품이 따로 소유) |
|---|---|
| 토큰, 밝기·표면·테두리·그림자, 타이포·간격 | 제품명, **정식 마스코트** 이미지 |
| 카드·버튼·표·탭·사이드바·상단바 | **브랜드 포인트색** (`brands/<product>.css` 한 파일) |
| 상태 배지·칩·게이지, 라이트/다크, 접근성 규칙 | 제품 전용 화면·메뉴·API·실제 데이터 |

* 브랜드색은 `--hn-brand*` 슬롯에만 들어갑니다. **정상/주의/위험(`--hn-ok/-warn/-err`)은 모든 제품에서 같고** 브랜드색으로 바꾸지 않습니다.
* 마스코트 이미지는 이 패키지에 없습니다(LAC 의 Prompt 는 LAC 의 공식 자산). FAC·DAC 의 색과 마스코트를 **추정하거나 생성하지 마세요** — 소유자가 정해 주기 전에는 `_template.css` 의 중립값과 빈 자리 표시자를 씁니다.

## 최소 사용 (정적 HTML)

```html
<html lang="ko" data-theme="light">
<link rel="stylesheet" href="css/hn-fonts.css">
<link rel="stylesheet" href="css/hn-tokens.css">
<link rel="stylesheet" href="css/brands/my-product.css">   <!-- _template.css 를 복사해 공식 값만 채운 것 -->
<link rel="stylesheet" href="css/hn-components.css">
<link rel="stylesheet" href="css/hn-gauge.css">             <!-- 게이지를 쓸 때만 -->
<body class="hn"> … </body>
<script src="js/hn-theme.js"></script><script>HNTheme.init({ labels: { dark: '다크 모드로 전환', light: '라이트 모드로 전환' } });</script>
```

**순서가 중요합니다**: 글꼴 → 토큰 → 브랜드 → 컴포넌트(→ 제품 CSS).

## 라이트 / 다크

`<html data-theme="light|dark">` 하나로 전환됩니다. `hn-theme.js` 는 선택을 `localStorage`(키 `hn.theme`, 변경 가능)에 저장하고, 처음 방문에는 OS 설정을 따릅니다.
전환 버튼은 `data-hn-theme-toggle` 속성만 붙이면 되고, 아이콘 규칙은 **라이트=달 / 다크=해**(누르면 바뀔 모드), 툴팁과 `aria-label` 은 같은 문구입니다.
이미 자기 전환 버튼이 있는 제품(LAC)은 같은 속성만 맞추면 됩니다. 전환 후 `hn:theme` 이벤트가 발생하니 캔버스 차트는 그때 다시 그립니다.

## 사용률 상태 규칙 (게이지·상태 점검 공통)

* `정상` < 75 % ≤ `주의` < 90 % ≤ `위험` (사용한 비율 기준; 디스크는 **사용 비율**, 여유 공간은 글자로 따로 표시).
* CPU 는 순간값이 아니라 **최근 30초(2초 간격 15개) 평균**으로 판단하고, 링은 현재 값만큼 채웁니다 — 짧은 급등이 장애처럼 보이지 않습니다.
* 링 채움 길이 = 실제 백분율. 중앙 숫자 = 실제 값. 상태는 색 + **글자(정상/주의/위험)** + `role="meter"`/`aria-valuetext` 로 함께 전달합니다.
* 링크 최대 대역폭을 모르는 지표(네트워크 처리량)는 **백분율을 만들어 내지 않습니다.**

## 검증 상태

LAC 에서 확인한 것: 1366×768 / 1440×900 / 1920×1080, 한국어·영어, 라이트·다크 렌더링, 경계값(74.99/75/89.99/90/100/NaN), 게이지 값과 `/api/dashboard` 일치.
이 패키지만으로 다른 제품에서 확인한 것은 **아직 없습니다**(다른 제품에 적용한 적 없음) — `INTEGRATION.md` 의 점검표로 적용 후 확인하세요.
