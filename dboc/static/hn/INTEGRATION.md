# 옮기는 방법 / 충돌 피하기

## 1. 가져오기 (다른 Ubuntu 노드·다른 프로젝트)

```bash
# 원본 노드에서 (LAC 저장소 안)
python3 scripts/build_design_package.py --tarball     # dist/hacknyang-design-system-1.0.0.tar.gz (+ .sha256, 글꼴 포함)
sha256sum dist/hacknyang-design-system-1.0.0.tar.gz   # 값을 .sha256 과 대조
scp dist/hacknyang-design-system-1.0.0.tar.gz* user@other-node:/tmp/

# 대상 노드에서 — 기존 파일을 덮어쓰지 않도록 새 폴더에 풉니다
cd /tmp && sha256sum -c hacknyang-design-system-1.0.0.tar.gz.sha256
mkdir -p ~/work/hn-ds && tar -xzf hacknyang-design-system-1.0.0.tar.gz -C ~/work/hn-ds --strip-components=1
xdg-open ~/work/hn-ds/examples/dashboard.html          # 서버 없이 확인 (file://)
```

대상 프로젝트의 정적 폴더(예: `static/hn/`)로는 **필요한 파일만 복사**합니다: `css/`, 필요하면 `js/`, `fonts/`. `examples/` 는 참고용입니다.
외부 네트워크가 필요 없습니다(CDN 없음). Python·Node 도 필요 없습니다(생성 스크립트는 LAC 쪽에서만 쓰는 도구).

## 2. 점진적 통합 (한 번에 덮어쓰지 않기)

1. **토큰만 먼저**: `hn-tokens.css` + 제품 브랜드 CSS 만 링크합니다. `--hn-*` 이름은 새 이름이라 기존 CSS 와 충돌하지 않습니다. 화면은 그대로입니다.
2. **별칭 연결**: 기존 CSS 의 변수를 `--hn-*` 로 연결합니다 (LAC 가 한 방식).
   ```css
   :root { --bg-card: var(--hn-bg-panel); --text: var(--hn-text); --border: var(--hn-line); --accent: var(--hn-brand); }
   ```
   기존 클래스 이름은 그대로 두고 값만 공통 토큰에서 옵니다 → 라이트/다크가 한 곳에서 바뀝니다.
3. **컴포넌트는 화면 단위로**: 새 화면부터 `hn-components.css` 의 `.hn-*` 클래스를 씁니다. 모든 규칙이 `.hn-` 접두사라 기존 클래스와 겹치지 않습니다. 기존 화면은 필요할 때 하나씩 바꿉니다.
4. **게이지·테마 JS**: 필요한 것만 가져옵니다 (`hn-gauge.js`, `hn-theme.js`). 둘은 서로·제품 코드에 의존하지 않습니다.

## 3. 충돌을 피하는 규칙

* 전역 선택자를 덮어쓰지 않습니다: 토큰은 `:root` 변수만, 컴포넌트는 `.hn-*` 만. 단, 전체 셸(`.hn-shell`)을 쓸 때만 `<body class="hn">` 를 붙입니다.
* 제품 색은 `brands/<product>.css` 한 파일에만. 컴포넌트·게이지 CSS 안에 색 리터럴(#hex)을 쓰지 않습니다(테스트로 지킴).
* 상태색은 브랜드색으로 바꾸지 않습니다.
* 글꼴: `hn-fonts.css` 를 쓰지 않고 자기 `@font-face` 를 선언해도 됩니다(`--hn-font-sans`/`-mono` 이름만 맞추기). 기존 글꼴이 있으면 토큰 값만 바꿔도 됩니다.
* CSP 가 엄격한 제품: 이 패키지는 인라인 스타일/스크립트가 필요 없습니다(`examples/` 의 `<script>` 는 예시용).
* 버전: `VERSION` 을 제품의 의존 기록에 적어 두고, 업데이트는 새 폴더에 풀어 `diff -r` 로 확인한 뒤 복사합니다.

## 4. 새 제품 시작 점검표 (FAC Aegis 등)

1. `css/brands/_template.css` → `brands/<product>.css` 로 복사. **소유자가 정한 공식 색**만 채웁니다(없으면 중립 유지, 임의 색 금지).
2. 공식 마스코트 파일은 제품 쪽에 두고 출처를 제품의 PROVENANCE 문서에 기록합니다(이 패키지에는 넣지 않음).
3. 화면 하나(예: 대시보드)를 `examples/dashboard.html` 을 보며 만듭니다. 실제 데이터를 쓰고 가짜 숫자를 넣지 않습니다.
4. 점검: 라이트/다크, 한국어/영어, 1366×768·1440×900·1920×1080, 110% 확대, 글자 대비(본문 ≥ 4.5:1), 키보드 포커스, 가로 넘침 없음, JS 오류 없음.
5. 사용률 지표는 `hn-gauge.js` 의 규칙(75/90, CPU 30초 평균)을 그대로 쓰고, 제품이 다른 기준을 쓰면 **화면에 기준을 표시하고 문서화**합니다.

## 5. 이 패키지를 고칠 때

원본은 LAC 저장소의 `lac/static/hn/` 입니다. 거기서 고친 뒤 `python3 scripts/build_design_package.py` 로 다시 생성하면 `--check`(그리고 pytest)가 어긋남을 잡아 줍니다.
토큰 이름 변경은 MAJOR, 토큰·컴포넌트 추가는 MINOR, 값/버그 수정은 PATCH 로 `VERSION` 과 `CHANGELOG.md`(LAC) 에 기록합니다.
