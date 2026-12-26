# 🧾 토오즈(TOEZ) 급여명세서 (Flask + SQLite)

수원 행궁동 카페 **토오즈(TOEZ)** 근무자·사장님이 휴대폰으로 쓰는 급여명세서 웹앱입니다.

- **근무자 화면 `/`**: 이름 + 4자리 PIN 로그인 → 날짜(요일 자동)·30분 단위 출퇴근 입력(**휴게시간 없음**) → 제출 → 사장님 승인 → **최종 승인된 달**에만 내 급여명세서 열람
- **사장님 화면 `/owner`**: `OWNER_PIN` 로그인 → 승인/반려 · 직원별 첫 시급/시급 수정 · `2.2% 공제` / `4대보험(약 9.4%)` 택 1 · 4시간 초과 근무 **주휴수당 체크** · 월별 급여명세서(인쇄/복사) · 월 최종 승인
- **공휴일 없음** — 365일 모두 같은 근무일로 계산
- **2027년 최저임금 참고 시급 10,700원** (고용노동부 고시 제2026-60호, 2027.01.01~12.31) · 기본 월 `2027-01`

## 권한 분리 (핵심)

| 구분 | 인증 | 볼 수 있는 것 |
| --- | --- | --- |
| 근무자 `/` | 이름 + 4자리 개인 PIN (서버에 해시 저장) | **내** 근무 기록, **내** 최종 승인된 명세서 |
| 사장님 `/owner` | `OWNER_PIN` 환경변수 | 전 직원 근무·시급·공제·명세서·최종 승인 |

- 모든 `/api/owner/*` 경로는 서버에서 사장님 세션을 확인하고 아니면 `401` 을 돌려줍니다. (로그인 `/api/owner/login` 만 예외)
- 모든 `/api/worker/*` 경로는 서버에서 근무자 세션을 확인하고, 세션의 본인 `worker_id` 로만 조회·제출합니다. 다른 근무자의 이름·근무·급여·명세서는 어떤 응답에도 없습니다.
- 근무자 응답에는 `weekly_pay`(주휴수당 플래그)·시급·급여 정보가 **전혀** 없습니다.
- 사장님이 PIN을 초기화하면 기존 로그인 세션도 즉시 끊깁니다.

## 계산 규칙

- `근무시간 = 퇴근 - 출근` (30분 단위, `06:00`~`24:00`, 퇴근 > 출근, 휴게시간 공제 없음)
- `기본급 = 근무시간 × 시급` (원 단위 반올림)
- `주휴수당 = 근무시간 × 20% × 시급` — 승인된 근무 중 **4시간 초과**만 사장님이 체크 가능 (원 단위 반올림)
  - 참고: 법정 주휴수당은 주 15시간 이상 개근 기준입니다. 이 앱은 사장님 체크 기준으로 계산합니다.
- 공제 (월별, 직원별 택 1): `2.2% 원천징수` 또는 `4대보험(약 9.4%)` → 10원 단위 반올림
- 시급은 직원별로 사장님이 입력합니다. 시급이 비어 있으면 `첫 시급 입력 필요` 로 표시되고 급여는 0원 처리됩니다.
- 최종 승인(월 단위) 전에는 근무자에게 명세서가 `404 not_finalized` 로 숨겨집니다.

## 폴더 구조

```
app.py                 Flask 서버 (페이지 + JSON API + SQLite + 계산)
requirements.txt       Flask / gunicorn / tzdata
Procfile · Dockerfile · render.yaml · .dockerignore · .gitignore
templates/
  worker.html          /        근무자 화면
  owner.html           /owner   사장님 화면
static/
  style.css            공통 스타일 (라이트/다크 · 인쇄용 CSS)
  common.js            escape · API 래퍼 · 급여명세서 문서/텍스트 렌더
  worker.js            근무자 화면 로직
  owner.js             사장님 화면 로직
  fonts/PretendardVariable.woff2
data/                  SQLite 파일 위치 (기본 data/toez_payroll.db · 자동 생성)
```

## 로컬에서 켜 보기

```bash
cd toez-payroll-webapp
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
OWNER_PIN=4826 python app.py
```

- 근무자 화면: http://localhost:5000/ (처음이면 이름 + 새 4자리 PIN으로 자동 등록)
- 사장님 화면: http://localhost:5000/owner (PIN `4826`)
- 헬스 체크: http://localhost:5000/healthz → `{"ok": true}`

### 체험용 예시 데이터 (선택)

```bash
SEED_DEMO=1 OWNER_PIN=4826 python app.py     # 빈 DB일 때만 채워짐
```

- 민지 (PIN `1234`, 시급 10,700원, 2.2% 공제) · 서준 (PIN `5678`, 시급 미입력)
- 2027-01 승인 5건 + 대기 2건. **미리보기/체험 전용** — 실제 배포에서는 `SEED_DEMO` 를 쓰지 마세요.

## 환경변수

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `OWNER_PIN` | `0000` | 사장님 화면 PIN. **비워 두면 0000 + 경고 배너.** 배포 전 꼭 지정 |
| `SECRET_KEY` | (자동 생성·DB 저장) | 세션 쿠키 서명 키 |
| `DB_PATH` | `data/toez_payroll.db` | SQLite 파일 경로 (Render 영구 디스크면 `/var/data/toez_payroll.db`) |
| `COOKIE_SECURE` | Render면 자동 `1` | HTTPS 전용 쿠키 강제 여부 |
| `SESSION_DAYS` | `7` | 세션 쿠키 유효기간(일). 사장님 세션은 12시간 |
| `PORT` | `5000` | `python app.py` 로 띄울 때의 포트 |
| `SEED_DEMO` | (없음) | `1` 이면 빈 DB에 체험용 민지·서준 데이터를 채움 |

## API 요약

| 메서드 | 경로 | 누가 | 설명 |
| --- | --- | --- | --- |
| GET | `/healthz` | 공개 | `{"ok": true}` |
| POST | `/api/worker/login` | 공개 | `{name, pin}` → 첫 로그인이면 자동 등록, 이후 PIN 검증 |
| POST | `/api/worker/logout` | 근무자 | 로그아웃 |
| GET | `/api/worker/me` | 근무자 | 내 이름 |
| POST | `/api/worker/shifts` | 근무자 | `{date, start, end}` → 내 근무 기록 제출(대기) |
| GET | `/api/worker/shifts?month=YYYY-MM` | 근무자 | 내 근무 목록 + 명세서 공개 여부(금액은 미공개 시 null) |
| GET | `/api/worker/payslip?month=YYYY-MM` | 근무자 | **최종 승인된 달**의 내 명세서만 (아니면 404) |
| POST | `/api/owner/login` · `/logout` | 공개/사장님 | `{pin}` → 사장님 세션 |
| GET | `/api/owner/me` | 사장님 | 로그인 확인 + 기본 PIN 경고 여부 |
| GET | `/api/owner/state?month=YYYY-MM` | 사장님 | 요약·대기·승인·직원 목록·최종 승인 상태 |
| GET | `/api/owner/payslip/<worker_id>?month=` | 사장님 | 직원 월별 급여명세서(미확정이면 미리보기) |
| POST | `/api/owner/workers` | 사장님 | `{name, wage?}` 직원 등록 |
| POST | `/api/owner/workers/<id>/wage` | 사장님 | `{wage}` 시급 저장 (1,000원 이상) |
| POST | `/api/owner/workers/<id>/reset-pin` | 사장님 | PIN 초기화 (기존 세션도 끊김) |
| POST | `/api/owner/workers/<id>/deduction` | 사장님 | `{month, type: none\|22\|4ins}` (택 1) |
| POST | `/api/owner/shifts/<id>/decide` | 사장님 | `{action: approve\|reject}` |
| POST | `/api/owner/shifts/<id>/weekly` | 사장님 | `{weekly_pay: bool}` — 승인 + 4시간 초과만 |
| DELETE | `/api/owner/shifts/<id>` | 사장님 | 근무 기록 삭제 |
| POST | `/api/owner/final` | 사장님 | `{month, approve: bool}` 월 최종 승인/취소 |

## 보안

- 비밀번호 해시: `werkzeug.security.generate_password_hash` (scrypt) · 사장님 PIN은 `hmac.compare_digest`
- 로그인 실패 5회 → 60초 잠금 (사장님: IP 기준, 근무자: 이름 기준)
- 모든 SQL 은 파라미터 바인딩 / 화면은 `textContent`·escape 헬퍼로 XSS 방지
- 보안 헤더: CSP(`script-src 'self'`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`
- 세션 쿠키: `HttpOnly`, `SameSite=Lax`, HTTPS면 `Secure`
- 변경 요청은 JSON 본문만 받음

## 배포

`render.yaml`(Blueprint) 또는 `Procfile`·`Dockerfile` 이 그대로 들어 있습니다.
처음 배포하는 분은 함께 제공되는 **`toez-payroll-guide.md`** 를 따라 하세요. (Render 무료 배포 5단계, `OWNER_PIN` 설정, 영구 디스크 경고, 첫 직원 온보딩)
