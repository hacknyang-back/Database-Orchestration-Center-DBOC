# Maestro 그림의 출처

## 원본

| 파일 | 내용 | SHA-256 |
| --- | --- | --- |
| `maestro-card.webp` | HackNyang 홈페이지의 Maestro 카드 그림, 300×300. <https://hacknyang-back.github.io/img/face/maestro.webp>에서 2026-12-26에 받음 | `0ca1658ec2d0086dfcdec0f955cbd0603c9e72f3fff08cb22a39803e88933421` |
| `banner-base.webp` | 1.3.1까지 쓰던 제품 카드(1774×887)에서 옛 마스코트가 있던 남색 면만 같은 색으로 메운 것(가로 155~524, 세로 36~305) | `e2c3636277454894b2c775e8af72a0aeef15485bd540d738bca9fade8548b1d8` |

## 만든 파일

`python3 scripts/brand_crop.py`로 만듭니다(Pillow 12로 만듦). 테두리 색은 `#1e90ff`, 잉크 색은 `#3b2519`로 홈페이지의 Maestro 카드와 같습니다. 그림은 새로 그리거나 고치지 않았습니다.

| 파일 | 쓰는 곳 | SHA-256 |
| --- | --- | --- |
| `dboc/static/brand/maestro-176.png` | 메뉴, 로그인 폼, 제품 소개, `/trust` | `a0675597f809d3d7e529ce9fd96ab83163fbedbdc850f2ed4103c53deb059904` |
| `dboc/static/brand/maestro-tab.png` | 브라우저 탭. 얼굴 쪽으로 가까이(원본의 59,0~263,204) | `18b415510e7d3ca7cbcbd79dca6e25da797ab55501e3cb92e2c847b3d89d3b2b` |
| `dboc/static/brand/dboc-maestro-banner.webp` | 로그인 화면의 제품 카드, README | `e9a668d3a5104d7d031f969e379e4f9b2d9908a046cccd787c2098f40b8a394b` |

## 화면 캡처

`docs/screenshots/`의 사진은 1.3.2에서 새로 찍지 않았습니다. 전에 찍은 사진에서 마스코트가 있던 자리만 새 그림으로 바꿨습니다. 화면에 적힌 판 번호와 수치는 찍을 때의 것입니다.

이름과 그림의 사용 범위는 [BRAND.md](../../BRAND.md)에 있습니다.
