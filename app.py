"""
토오즈(TOEZ) 급여명세서 — Flask + SQLite 단일 서버.

- 근무자 화면  /        : 이름 + 4자리 PIN 로그인 → 근무 기록 제출(30분 단위) → 최종 승인된 내 급여명세서만 열람
- 사장님 화면  /owner   : OWNER_PIN 로그인 → 승인/반려 · 직원별 시급·공제 · 4시간 초과 주휴수당 체크 · 월별 급여명세서 · 최종 승인
- 헬스 체크    /healthz : {"ok": true}

핵심 규칙
- 공휴일 없음: 365일 모두 같은 근무일로 계산한다.
- 2027년 최저임금 참고 시급 10,700원 (고용노동부 고시 제2026-60호, 2027.01.01~12.31).
- 휴게시간 공제 없음. 근무시간 = (퇴근 - 출근), 30분 단위.
- 주휴수당(사장 시트 비고 체크): 4시간을 "초과"한 승인 근무에만, 근무시간 × 20% × 시급 (원 단위 반올림).
- 공제: 2.2% 또는 4대보험(약 9.4%) 중 하나만(택 1), 10원 단위 반올림.
- 최종 승인(월 단위) 전에는 근무자에게 어떤 급여명세서도 보이지 않는다.
"""
from __future__ import annotations

import calendar
import hmac
import math
import mimetypes
import io
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request, send_file, session
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from zoneinfo import ZoneInfo

    KST = ZoneInfo("Asia/Seoul")
except Exception:  # pragma: no cover - tzdata 없는 환경
    KST = timezone(timedelta(hours=9))

mimetypes.add_type("font/woff2", ".woff2")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DB_PATH") or (BASE_DIR / "data" / "toez_payroll.db"))

# 2027년 최저임금 (고용노동부 고시 제2026-60호, 2027.01.01~12.31)
MIN_WAGE_2027 = 10700
DEFAULT_MONTH = "2027-01"
DEFAULT_OWNER_PIN = "0000"

RATE_22 = 0.022
RATE_4INS = 0.094

OWNER_SESSION_SECONDS = 12 * 3600
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 60

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
TIME_RE = re.compile(r"^((0[6-9])|(1\d)|(2[0-3])):(00|30)$")
PIN_RE = re.compile(r"^\d{4}$")
WAGE_MIN, WAGE_MAX = 1000, 1_000_000
NAME_MAX = 20

DOW_KO = ["월", "화", "수", "목", "금", "토", "일"]  # date.weekday(): 월=0

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.json.ensure_ascii = False
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=(
        os.environ.get("COOKIE_SECURE", "1" if os.environ.get("RENDER") else "0") == "1"
    ),
    PERMANENT_SESSION_LIFETIME=timedelta(days=int(os.environ.get("SESSION_DAYS") or 7)),
)


# --------------------------------------------------------------------------
# 공통 유틸
# --------------------------------------------------------------------------
def now_kst() -> datetime:
    return datetime.now(KST).replace(microsecond=0)


def iso_now() -> str:
    return now_kst().isoformat(timespec="seconds")


def owner_pin() -> str:
    """사장님 PIN. 환경변수 OWNER_PIN 이 없을 때만 기본값 0000 (화면에 경고 배너)."""
    return os.environ.get("OWNER_PIN") or DEFAULT_OWNER_PIN


def owner_pin_is_default() -> bool:
    return owner_pin() == DEFAULT_OWNER_PIN


def js_round(x: float) -> int:
    """JavaScript Math.round 와 같은 반올림 (양수 전용, .5는 올림)."""
    return int(math.floor(x + 0.5))


def s(v) -> str:
    return "" if v is None else str(v)


# --------------------------------------------------------------------------
# DB
# --------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    pin_hash   TEXT,
    auth_stamp TEXT    NOT NULL DEFAULT '',
    wage       INTEGER,
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS shifts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    worker_id  INTEGER NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    date       TEXT    NOT NULL,
    start_time TEXT    NOT NULL,
    end_time   TEXT    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    weekly_pay INTEGER NOT NULL DEFAULT 0 CHECK (weekly_pay IN (0, 1)),
    created_at TEXT    NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_shifts_worker_date ON shifts(worker_id, date);
CREATE INDEX IF NOT EXISTS idx_shifts_date ON shifts(date);
CREATE TABLE IF NOT EXISTS deductions (
    month     TEXT    NOT NULL,
    worker_id INTEGER NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    type      TEXT    NOT NULL DEFAULT 'none' CHECK (type IN ('none', '22', '4ins')),
    updated_at TEXT   NOT NULL,
    PRIMARY KEY (month, worker_id)
);
CREATE TABLE IF NOT EXISTS final_approvals (
    month    TEXT PRIMARY KEY,
    final_at TEXT NOT NULL
);
"""


def get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    return conn


@contextmanager
def tx(immediate: bool = True):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def _load_secret_key() -> str:
    env_secret = os.environ.get("SECRET_KEY")
    if env_secret:
        return env_secret
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = get_setting(conn, "secret_key")
        if not existing:
            existing = secrets.token_urlsafe(48)
            set_setting(conn, "secret_key", existing)
        conn.execute("COMMIT")
        return existing
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = get_db()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_SQL)
        conn.execute("BEGIN IMMEDIATE")
        if get_setting(conn, "secret_key") is None and not os.environ.get("SECRET_KEY"):
            set_setting(conn, "secret_key", secrets.token_urlsafe(48))
        conn.execute("COMMIT")
    finally:
        conn.close()


# --------------------------------------------------------------------------
# 입력 검증
# --------------------------------------------------------------------------
def norm_name(raw) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())


def valid_name(name: str) -> bool:
    if not name or len(name) > NAME_MAX:
        return False
    return all(ord(ch) >= 32 and ord(ch) != 127 for ch in name)


def parse_int(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        t = raw.strip()
        if re.fullmatch(r"\d{1,9}", t):
            return int(t)
    return None


def valid_month(m) -> bool:
    return isinstance(m, str) and bool(MONTH_RE.match(m))


def valid_date(d) -> bool:
    if not isinstance(d, str) or not DATE_RE.match(d):
        return False
    try:
        dt = datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        return False
    return dt.strftime("%Y-%m-%d") == d and 2020 <= dt.year <= 2100


def valid_time(t) -> bool:
    if not isinstance(t, str):
        return False
    return t == "24:00" or bool(TIME_RE.match(t))


def to_min(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def dow_of(date: str) -> str:
    return DOW_KO[datetime.strptime(date, "%Y-%m-%d").weekday()]


def month_last_day(month: str) -> int:
    y, m = month.split("-")
    return calendar.monthrange(int(y), int(m))[1]


def fmt_month_ko(month: str) -> str:
    y, m = month.split("-")
    return f"{int(y)}년 {int(m)}월"


def clean_hours(h: float):
    h = round(float(h), 2)
    return int(h) if float(h).is_integer() else h


# --------------------------------------------------------------------------
# 계산 (참조 미니앱과 동일한 산식)
# --------------------------------------------------------------------------
def shift_minutes(start: str, end: str) -> int:
    diff = to_min(end) - to_min(start)
    return max(0, diff)


def shift_hours(start: str, end: str) -> float:
    return shift_minutes(start, end) / 60.0


def calc_row_pay(hours: float, wage: int | None, weekly_pay: bool) -> dict:
    """한 건의 승인 근무 → 기본급·주휴수당. 시급 미입력(0/None)이면 0원."""
    w = int(wage) if wage else 0
    base = js_round(hours * w) if w > 0 else 0
    over4 = hours > 4
    weekly_applied = bool(over4 and weekly_pay and w > 0)
    weekly_hours = hours * 0.2 if weekly_applied else 0.0
    weekly = js_round(weekly_hours * w) if weekly_applied else 0
    return {
        "hours": clean_hours(hours),
        "over4": over4,
        "base": base,
        "weekly_applied": weekly_applied,
        "weekly_hours": clean_hours(weekly_hours) if weekly_applied else 0,
        "weekly": weekly,
        "total": base + weekly,
    }


def calc_deduct(gross: int, dtype: str) -> dict:
    if dtype == "22":
        amt = js_round(gross * RATE_22 / 10) * 10
        return {"type": "22", "label": "2.2% 원천징수", "rate_text": "2.2%", "amount": amt, "net": gross - amt}
    if dtype == "4ins":
        amt = js_round(gross * RATE_4INS / 10) * 10
        return {
            "type": "4ins",
            "label": "4대보험(약 9.4%)",
            "rate_text": "9.4%(근사치)",
            "amount": amt,
            "net": gross - amt,
        }
    return {"type": "none", "label": "공제 없음", "rate_text": "", "amount": 0, "net": gross}


# --------------------------------------------------------------------------
# 세션 / 권한
# --------------------------------------------------------------------------
def api_error(code: str, message: str, status: int = 400, **extra):
    payload = {"ok": False, "error": code, "message": message}
    payload.update(extra)
    return jsonify(payload), status


def api_ok(**data):
    payload = {"ok": True}
    payload.update(data)
    return jsonify(payload)


def body_json() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def client_ip() -> str:
    return request.remote_addr or "unknown"


class FailLimiter:
    """같은 키로 LOGIN_MAX_FAILS 번 연속 실패하면 LOGIN_LOCK_SECONDS 동안 잠근다."""

    def __init__(self, max_fails: int = LOGIN_MAX_FAILS, lock_seconds: int = LOGIN_LOCK_SECONDS):
        self.max_fails = max_fails
        self.lock_seconds = lock_seconds
        self._fails: dict[str, list] = {}
        self._lock = threading.Lock()

    def locked_for(self, key: str) -> int:
        now = time.time()
        with self._lock:
            entry = self._fails.get(key)
            if not entry:
                return 0
            count, until = entry
            if until and until > now:
                return int(math.ceil(until - now))
            if until and until <= now:
                self._fails.pop(key, None)
            return 0

    def fail(self, key: str) -> None:
        now = time.time()
        with self._lock:
            count, until = self._fails.get(key, [0, 0])
            if until and until <= now:
                count, until = 0, 0
            count += 1
            if count >= self.max_fails:
                until = now + self.lock_seconds
                count = 0
            self._fails[key] = [count, until]
            if len(self._fails) > 5000:
                # 아주 오래된 항목 정리 (메모리 보호)
                for k in list(self._fails.keys())[:1000]:
                    self._fails.pop(k, None)

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


LIMITER = FailLimiter()


def require_owner(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get("role") != "owner":
            return api_error("owner_auth_required", "사장님 로그인이 필요해요.", 401)
        logged = float(session.get("owner_at") or 0)
        if time.time() - logged > OWNER_SESSION_SECONDS:
            session.pop("role", None)
            session.pop("owner_at", None)
            return api_error("owner_session_expired", "사장님 로그인 시간이 만료됐어요. 다시 로그인해 주세요.", 401)
        return fn(*args, **kwargs)

    return wrapper


def _worker_from_session(conn: sqlite3.Connection):
    wid = session.get("worker_id")
    if not wid:
        return None
    row = conn.execute("SELECT * FROM workers WHERE id = ?", (wid,)).fetchone()
    if row is None or not row["pin_hash"]:
        return None
    if not hmac.compare_digest(s(row["auth_stamp"]), s(session.get("worker_stamp"))):
        return None
    return row


def require_worker(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        conn = get_db()
        try:
            worker = _worker_from_session(conn)
        finally:
            conn.close()
        if worker is None:
            session.pop("worker_id", None)
            session.pop("worker_stamp", None)
            return api_error("worker_auth_required", "근무자 로그인이 필요해요.", 401)
        g.worker = worker
        return fn(*args, **kwargs)

    return wrapper


# --------------------------------------------------------------------------
# 월별 상태 / 명세서 만들기
# --------------------------------------------------------------------------
def get_final(conn: sqlite3.Connection, month: str):
    row = conn.execute("SELECT final_at FROM final_approvals WHERE month = ?", (month,)).fetchone()
    return row["final_at"] if row else None


def build_state(conn: sqlite3.Connection, month: str) -> dict:
    """사장님 화면용 월 상태. 모든 계산은 서버에서 확정한다."""
    workers = conn.execute("SELECT * FROM workers ORDER BY id").fetchall()
    rows = conn.execute(
        "SELECT s.id, s.worker_id, s.date, s.start_time, s.end_time, s.status, s.weekly_pay, "
        "       s.created_at, w.name AS worker_name, w.wage AS worker_wage "
        "FROM shifts s JOIN workers w ON w.id = s.worker_id "
        "WHERE substr(s.date, 1, 7) = ? "
        "ORDER BY s.date, s.start_time, s.id",
        (month,),
    ).fetchall()

    ded_rows = conn.execute("SELECT worker_id, type FROM deductions WHERE month = ?", (month,)).fetchall()
    ded_map = {r["worker_id"]: r["type"] for r in ded_rows}

    stats: dict[int, dict] = {}
    for w in workers:
        stats[w["id"]] = {
            "id": w["id"],
            "name": w["name"],
            "wage": w["wage"],
            "wage_set": w["wage"] is not None,
            "has_pin": bool(w["pin_hash"]),
            "hours": 0.0,
            "base": 0,
            "weekly": 0,
            "gross": 0,
            "count": 0,
        }

    pending = []
    approved = []
    for r in rows:
        hours = shift_hours(r["start_time"], r["end_time"])
        st = stats.get(r["worker_id"])
        if st is None:
            continue  # FK 로 막혀 있지만 방어
        dow = dow_of(r["date"])
        if r["status"] == "pending":
            pending.append(
                {
                    "id": r["id"],
                    "worker_id": r["worker_id"],
                    "name": r["worker_name"],
                    "date": r["date"],
                    "dow": dow,
                    "start": r["start_time"],
                    "end": r["end_time"],
                    "hours": clean_hours(hours),
                    "over4": hours > 4,
                }
            )
        elif r["status"] == "approved":
            pay = calc_row_pay(hours, r["worker_wage"], bool(r["weekly_pay"]))
            approved.append(
                {
                    "id": r["id"],
                    "worker_id": r["worker_id"],
                    "name": r["worker_name"],
                    "date": r["date"],
                    "dow": dow,
                    "start": r["start_time"],
                    "end": r["end_time"],
                    "hours": pay["hours"],
                    "over4": pay["over4"],
                    "base": pay["base"],
                    "weekly_applied": pay["weekly_applied"],
                    "weekly_flag": bool(r["weekly_pay"]),
                    "weekly": pay["weekly"],
                    "total": pay["total"],
                    "wage_set": r["worker_wage"] is not None,
                }
            )
            st["hours"] += hours
            st["base"] += pay["base"]
            st["weekly"] += pay["weekly"]
            st["gross"] += pay["total"]
            st["count"] += 1

    staff = []
    for wid, st in stats.items():
        ded = calc_deduct(st["gross"], ded_map.get(wid, "none"))
        st["hours"] = clean_hours(st["hours"])
        st["deduct_type"] = ded["type"]
        st["deduct_label"] = ded["label"]
        st["deduct_amount"] = ded["amount"]
        st["net"] = ded["net"]
        staff.append(st)

    staff.sort(key=lambda x: (-x["net"], -x["hours"], x["id"]))

    total_hours = clean_hours(sum(st["hours"] for st in staff))
    total_weekly = sum(st["weekly"] for st in staff)
    total_deduct = sum(st["deduct_amount"] for st in staff)
    total_net = sum(st["net"] for st in staff)
    total_gross = sum(st["gross"] for st in staff)

    final_at = get_final(conn, month)
    return {
        "month": month,
        "month_ko": fmt_month_ko(month),
        "min_wage": MIN_WAGE_2027,
        "final": {"approved": bool(final_at), "final_at": final_at},
        "summary": {
            "net": total_net,
            "gross": total_gross,
            "hours": total_hours,
            "weekly": total_weekly,
            "deduct": total_deduct,
        },
        "pending": pending,
        "approved": approved,
        "staff": staff,
    }


def build_payslip(conn: sqlite3.Connection, worker_row, month: str) -> dict:
    """한 직원의 월별 급여명세서 데이터. 없으면 available=False + reason."""
    name = worker_row["name"]
    wage = worker_row["wage"]
    base_result = {"available": False, "name": name, "month": month, "month_ko": fmt_month_ko(month)}
    rows = conn.execute(
        "SELECT id, date, start_time, end_time, weekly_pay FROM shifts "
        "WHERE worker_id = ? AND status = 'approved' AND substr(date, 1, 7) = ? "
        "ORDER BY date, start_time, id",
        (worker_row["id"], month),
    ).fetchall()
    if not rows:
        return {**base_result, "reason": "no_shifts"}
    if wage is None:
        return {**base_result, "reason": "wage_unset"}

    detail = []
    total_hours = 0.0
    total_base = 0
    total_weekly = 0
    total_weekly_hours = 0.0
    weekly_count = 0
    for r in rows:
        hours = shift_hours(r["start_time"], r["end_time"])
        pay = calc_row_pay(hours, wage, bool(r["weekly_pay"]))
        total_hours += hours
        total_base += pay["base"]
        total_weekly += pay["weekly"]
        if pay["weekly_applied"]:
            weekly_count += 1
            total_weekly_hours += hours * 0.2
        detail.append(
            {
                "id": r["id"],
                "date": r["date"],
                "dow": dow_of(r["date"]),
                "start": r["start_time"],
                "end": r["end_time"],
                "hours": pay["hours"],
                "base": pay["base"],
                "weekly_applied": pay["weekly_applied"],
                "weekly": pay["weekly"],
                "total": pay["total"],
            }
        )

    gross = total_base + total_weekly
    ded_row = conn.execute(
        "SELECT type FROM deductions WHERE month = ? AND worker_id = ?", (month, worker_row["id"])
    ).fetchone()
    ded = calc_deduct(gross, ded_row["type"] if ded_row else "none")

    final_at = get_final(conn, month)
    if final_at:
        status_text = f"최종 승인 ({final_at[:10]})"
    else:
        status_text = "사장님 검토 중"

    last_day = month_last_day(month)
    return {
        "available": True,
        "month": month,
        "month_ko": fmt_month_ko(month),
        "name": name,
        "worker_id": worker_row["id"],
        "wage": wage,
        "finalized": bool(final_at),
        "final_at": final_at,
        "status_text": status_text,
        "period": f"{month}-01 ~ {month}-{last_day:02d}",
        "days": len(detail),
        "total_hours": clean_hours(total_hours),
        "total_base": total_base,
        "total_weekly": total_weekly,
        "total_weekly_hours": clean_hours(total_weekly_hours),
        "weekly_count": weekly_count,
        "gross": gross,
        "deduction": {
            "type": ded["type"],
            "label": ded["label"],
            "rate_text": ded["rate_text"],
            "amount": ded["amount"],
        },
        "net": ded["net"],
        "rows": detail,
        "issuer": "카페 토오즈(TOEZ) 발행",
        "min_wage": MIN_WAGE_2027,
    }


# --------------------------------------------------------------------------
# 페이지
# --------------------------------------------------------------------------
@app.after_request
def add_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; font-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    if request.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/")
def worker_page():
    return render_template("worker.html", min_wage=MIN_WAGE_2027, default_month=DEFAULT_MONTH)


@app.get("/owner")
def owner_page():
    return render_template(
        "owner.html",
        min_wage=MIN_WAGE_2027,
        default_month=DEFAULT_MONTH,
        default_pin_warning=owner_pin_is_default(),
        default_pin=DEFAULT_OWNER_PIN,
    )


@app.get("/healthz")
def healthz():
    try:
        conn = get_db()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return jsonify({"ok": False}), 503
    return jsonify({"ok": True})


# --------------------------------------------------------------------------
# 사장님 인증
# --------------------------------------------------------------------------
@app.post("/api/owner/login")
def owner_login():
    data = body_json()
    pin = s(data.get("pin")).strip()
    if not pin or len(pin) > 64:
        return api_error("invalid_owner_pin", "사장님 PIN을 입력해 주세요.", 400)
    key = "owner:" + client_ip()
    remain = LIMITER.locked_for(key)
    if remain:
        return api_error("too_many_attempts", f"PIN을 여러 번 잘못 입력했어요. {remain}초 후에 다시 시도해 주세요.", 429, retry_after=remain)
    if not hmac.compare_digest(pin.encode("utf-8"), owner_pin().encode("utf-8")):
        LIMITER.fail(key)
        return api_error("wrong_owner_pin", "사장님 PIN이 일치하지 않아요.", 401)
    LIMITER.reset(key)
    session["role"] = "owner"
    session["owner_at"] = time.time()
    session.permanent = True
    return api_ok(default_pin_warning=owner_pin_is_default())


@app.post("/api/owner/logout")
@require_owner
def owner_logout():
    session.pop("role", None)
    session.pop("owner_at", None)
    return api_ok()


@app.get("/api/owner/me")
@require_owner
def owner_me():
    return api_ok(default_pin_warning=owner_pin_is_default(), timeout_seconds=OWNER_SESSION_SECONDS)


# --------------------------------------------------------------------------
# 사장님 API — 모두 @require_owner (로그인 안 하면 401)
# --------------------------------------------------------------------------
@app.get("/api/owner/state")
@require_owner
def owner_state():
    month = request.args.get("month") or DEFAULT_MONTH
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    conn = get_db()
    try:
        state = build_state(conn, month)
    finally:
        conn.close()
    return api_ok(**state)


@app.get("/api/owner/payslip/<int:worker_id>")
@require_owner
def owner_payslip(worker_id: int):
    month = request.args.get("month") or DEFAULT_MONTH
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    conn = get_db()
    try:
        worker = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if worker is None:
            return api_error("worker_not_found", "직원을 찾을 수 없어요.", 404)
        slip = build_payslip(conn, worker, month)
    finally:
        conn.close()
    return api_ok(payslip=slip)


@app.get("/api/owner/export.xlsx")
@require_owner
def owner_export_xlsx():
    month = request.args.get("month") or DEFAULT_MONTH
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    conn = get_db()
    try:
        state = build_state(conn, month)
    finally:
        conn.close()

    wb = Workbook()
    head_fill = PatternFill(fill_type="solid", fgColor="111214")
    head_font = Font(color="FFFFFF", bold=True)
    sub_fill = PatternFill(fill_type="solid", fgColor="F2F3F5")
    bold_font = Font(bold=True)
    center = Alignment(horizontal="center", vertical="center")
    right = Alignment(horizontal="right", vertical="center")
    left = Alignment(horizontal="left", vertical="center")

    # 시트 1: 월별 요약
    ws1 = wb.active
    ws1.title = "월별 요약"
    ws1.append([f"카페 토오즈(TOEZ) {state['month_ko']} 급여 정산 요약"])
    ws1["A1"].font = Font(size=14, bold=True)
    ws1.append([
        "성명", "적용 시급(원)", "근무 일수", "총 근무시간(h)",
        "기본급(원)", "주휴수당(원)", "세전 합계(원)",
        "공제 구분", "공제액(원)", "실수령액(원)", "최종 승인",
    ])
    for col in range(1, 12):
        cell = ws1.cell(row=2, column=col)
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = center

    final_info = state["final"]
    status_txt = f"승인({final_info['final_at'][:10]})" if final_info["approved"] and final_info["final_at"] else "미확정"
    for st in state["staff"]:
        ws1.append([
            st["name"],
            st["wage"] if st["wage"] else 0,
            st["count"],
            st["hours"],
            st["base"],
            st["weekly"],
            st["gross"],
            st["deduct_label"],
            st["deduct_amount"],
            st["net"],
            status_txt,
        ])

    sum_row = ws1.max_row + 1
    ws1.append([
        "합계", "",
        sum(st["count"] for st in state["staff"]),
        state["summary"]["hours"],
        sum(st["base"] for st in state["staff"]),
        state["summary"]["weekly"],
        state["summary"]["gross"],
        "",
        state["summary"]["deduct"],
        state["summary"]["net"],
        "",
    ])
    for col in range(1, 12):
        c = ws1.cell(row=sum_row, column=col)
        c.fill = sub_fill
        c.font = bold_font

    for r in range(3, sum_row + 1):
        for col in (2, 5, 6, 7, 9, 10):
            ws1.cell(row=r, column=col).number_format = "#,##0"
            ws1.cell(row=r, column=col).alignment = right
        ws1.cell(row=r, column=4).number_format = "0.##"
        ws1.cell(row=r, column=3).alignment = center
        ws1.cell(row=r, column=11).alignment = center

    widths1 = [12, 14, 10, 14, 14, 14, 14, 16, 13, 15, 16]
    for i, w in enumerate(widths1, 1):
        ws1.column_dimensions[chr(64 + i)].width = w
    ws1.freeze_panes = "A3"

    # 시트 2: 일자별 상세
    ws2 = wb.create_sheet("일자별 상세")
    ws2.append([
        "성명", "근무일", "요일", "출근", "퇴근",
        "근무시간(h)", "적용 시급(원)", "기본급(원)",
        "주휴 적용", "주휴수당(원)", "합계(원)",
    ])
    for col in range(1, 12):
        cell = ws2.cell(row=1, column=col)
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = center

    wage_map = {st["id"]: (st["wage"] or 0) for st in state["staff"]}
    for r in state["approved"]:
        ws2.append([
            r["name"],
            r["date"],
            r["dow"],
            r["start"],
            r["end"],
            r["hours"],
            wage_map.get(r["worker_id"], 0),
            r["base"],
            "적용" if r["weekly_applied"] else "-",
            r["weekly"],
            r["total"],
        ])

    for row_idx in range(2, ws2.max_row + 1):
        ws2.cell(row=row_idx, column=1).alignment = left
        for col in (2, 3, 4, 5, 9):
            ws2.cell(row=row_idx, column=col).alignment = center
        ws2.cell(row=row_idx, column=6).number_format = "0.##"
        for col in (7, 8, 10, 11):
            ws2.cell(row=row_idx, column=col).number_format = "#,##0"
            ws2.cell(row=row_idx, column=col).alignment = right

    widths2 = [12, 13, 7, 9, 9, 13, 14, 14, 11, 13, 14]
    for i, w in enumerate(widths2, 1):
        ws2.column_dimensions[chr(64 + i)].width = w
    ws2.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"toez_payroll_{month}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _validate_wage_or_error(raw):
    wage = parse_int(raw)
    if wage is None or wage < WAGE_MIN or wage > WAGE_MAX:
        return None
    return wage


@app.post("/api/owner/workers")
@require_owner
def owner_worker_create():
    data = body_json()
    name = norm_name(data.get("name"))
    if not valid_name(name):
        return api_error("invalid_name", f"이름은 1~{NAME_MAX}자로 입력해 주세요.", 400)
    wage = None
    if data.get("wage") not in (None, ""):
        wage = _validate_wage_or_error(data.get("wage"))
        if wage is None:
            return api_error("invalid_wage", f"시급은 {WAGE_MIN:,}원 이상의 숫자로 입력해 주세요.", 400)
    now = iso_now()
    try:
        with tx() as conn:
            exists = conn.execute("SELECT id FROM workers WHERE name = ?", (name,)).fetchone()
            if exists:
                return api_error("duplicate_worker", "이미 등록된 직원 이름이에요. 목록에서 눌러 시급을 입력해 주세요.", 409)
            cur = conn.execute(
                "INSERT INTO workers(name, pin_hash, auth_stamp, wage, created_at, updated_at) VALUES(?, NULL, '', ?, ?, ?)",
                (name, wage, now, now),
            )
            worker_id = cur.lastrowid
    except sqlite3.IntegrityError:
        return api_error("duplicate_worker", "이미 등록된 직원 이름이에요.", 409)
    return api_ok(worker={"id": worker_id, "name": name, "wage": wage})


@app.post("/api/owner/workers/<int:worker_id>/wage")
@require_owner
def owner_worker_wage(worker_id: int):
    data = body_json()
    wage = _validate_wage_or_error(data.get("wage"))
    if wage is None:
        return api_error("invalid_wage", f"시급은 {WAGE_MIN:,}원 이상의 숫자로 입력해 주세요.", 400)
    with tx() as conn:
        row = conn.execute("SELECT id FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if row is None:
            return api_error("worker_not_found", "직원을 찾을 수 없어요.", 404)
        conn.execute("UPDATE workers SET wage = ?, updated_at = ? WHERE id = ?", (wage, iso_now(), worker_id))
    return api_ok(worker_id=worker_id, wage=wage)


@app.post("/api/owner/workers/<int:worker_id>/reset-pin")
@require_owner
def owner_worker_reset_pin(worker_id: int):
    with tx() as conn:
        row = conn.execute("SELECT id, name FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if row is None:
            return api_error("worker_not_found", "직원을 찾을 수 없어요.", 404)
        new_stamp = secrets.token_urlsafe(16)
        conn.execute(
            "UPDATE workers SET pin_hash = NULL, auth_stamp = ?, updated_at = ? WHERE id = ?",
            (new_stamp, iso_now(), worker_id),
        )
    return api_ok(worker_id=worker_id, name=row["name"], message="PIN을 초기화했어요. 직원이 이름과 새 4자리 PIN으로 다시 로그인하면 돼요.")


@app.post("/api/owner/workers/<int:worker_id>/deduction")
@require_owner
def owner_worker_deduction(worker_id: int):
    data = body_json()
    month = data.get("month")
    dtype = data.get("type")
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    if dtype not in ("none", "22", "4ins"):
        return api_error("invalid_deduction", "공제 종류는 none · 22 · 4ins 중 하나여야 해요.", 400)
    with tx() as conn:
        row = conn.execute("SELECT id FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if row is None:
            return api_error("worker_not_found", "직원을 찾을 수 없어요.", 404)
        if dtype == "none":
            conn.execute("DELETE FROM deductions WHERE month = ? AND worker_id = ?", (month, worker_id))
        else:
            conn.execute(
                "INSERT INTO deductions(month, worker_id, type, updated_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(month, worker_id) DO UPDATE SET type = excluded.type, updated_at = excluded.updated_at",
                (month, worker_id, dtype, iso_now()),
            )
    return api_ok(worker_id=worker_id, month=month, type=dtype)


@app.post("/api/owner/shifts/<int:shift_id>/decide")
@require_owner
def owner_shift_decide(shift_id: int):
    data = body_json()
    action = data.get("action")
    if action not in ("approve", "reject"):
        return api_error("invalid_action", "action 은 approve 또는 reject 여야 해요.", 400)
    new_status = "approved" if action == "approve" else "rejected"
    with tx() as conn:
        row = conn.execute("SELECT id, status FROM shifts WHERE id = ?", (shift_id,)).fetchone()
        if row is None:
            return api_error("shift_not_found", "근무 기록을 찾을 수 없어요.", 404)
        if row["status"] != "pending":
            return api_error("not_pending", "이미 처리된 근무 기록이에요.", 409)
        if new_status == "rejected":
            conn.execute(
                "UPDATE shifts SET status = ?, decided_at = ?, weekly_pay = 0 WHERE id = ?",
                (new_status, iso_now(), shift_id),
            )
        else:
            conn.execute(
                "UPDATE shifts SET status = ?, decided_at = ? WHERE id = ?",
                (new_status, iso_now(), shift_id),
            )
    return api_ok(shift_id=shift_id, status=new_status)


@app.post("/api/owner/shifts/<int:shift_id>/weekly")
@require_owner
def owner_shift_weekly(shift_id: int):
    data = body_json()
    want = data.get("weekly_pay")
    if not isinstance(want, bool):
        return api_error("invalid_weekly_pay", "weekly_pay 는 true 또는 false 여야 해요.", 400)
    with tx() as conn:
        row = conn.execute(
            "SELECT id, status, start_time, end_time FROM shifts WHERE id = ?", (shift_id,)
        ).fetchone()
        if row is None:
            return api_error("shift_not_found", "근무 기록을 찾을 수 없어요.", 404)
        if row["status"] != "approved":
            return api_error("not_approved", "승인된 근무만 주휴수당을 체크할 수 있어요.", 409)
        hours = shift_hours(row["start_time"], row["end_time"])
        if hours <= 4:
            return api_error("not_over_4h", "4시간을 초과한 근무만 주휴수당을 체크할 수 있어요.", 400)
        conn.execute("UPDATE shifts SET weekly_pay = ? WHERE id = ?", (1 if want else 0, shift_id))
    return api_ok(shift_id=shift_id, weekly_pay=want)


@app.delete("/api/owner/shifts/<int:shift_id>")
@require_owner
def owner_shift_delete(shift_id: int):
    with tx() as conn:
        cur = conn.execute("DELETE FROM shifts WHERE id = ?", (shift_id,))
        if cur.rowcount == 0:
            return api_error("shift_not_found", "근무 기록을 찾을 수 없어요.", 404)
    return api_ok(shift_id=shift_id, deleted=True)


@app.post("/api/owner/final")
@require_owner
def owner_final():
    data = body_json()
    month = data.get("month")
    approve = data.get("approve")
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    if not isinstance(approve, bool):
        return api_error("invalid_approve", "approve 는 true 또는 false 여야 해요.", 400)
    with tx() as conn:
        if approve:
            at = iso_now()
            conn.execute(
                "INSERT INTO final_approvals(month, final_at) VALUES(?, ?) "
                "ON CONFLICT(month) DO UPDATE SET final_at = excluded.final_at",
                (month, at),
            )
        else:
            conn.execute("DELETE FROM final_approvals WHERE month = ?", (month,))
        final_at = get_final(conn, month)
    return api_ok(month=month, approved=approve, final_at=final_at)


# --------------------------------------------------------------------------
# 근무자 인증
# --------------------------------------------------------------------------
@app.post("/api/worker/login")
def worker_login():
    data = body_json()
    name = norm_name(data.get("name"))
    pin = s(data.get("pin")).strip()
    if not valid_name(name):
        return api_error("invalid_name", f"이름은 1~{NAME_MAX}자로 입력해 주세요.", 400)
    if not PIN_RE.match(pin):
        return api_error("invalid_pin", "PIN은 숫자 4자리로 입력해 주세요.", 400)
    key = "worker:" + name.lower()
    remain = LIMITER.locked_for(key)
    if remain:
        return api_error("too_many_attempts", f"PIN을 여러 번 잘못 입력했어요. {remain}초 후에 다시 시도해 주세요.", 429, retry_after=remain)

    registered = False
    now = iso_now()
    try:
        with tx() as conn:
            row = conn.execute("SELECT * FROM workers WHERE name = ?", (name,)).fetchone()
            if row is None:
                wid = conn.execute(
                    "INSERT INTO workers(name, pin_hash, auth_stamp, wage, created_at, updated_at) VALUES(?, ?, ?, NULL, ?, ?)",
                    (name, generate_password_hash(pin), secrets.token_urlsafe(16), now, now),
                ).lastrowid
                registered = True
            elif not row["pin_hash"]:
                # 사장님이 PIN을 초기화한 뒤 첫 로그인: 새 PIN 등록
                conn.execute(
                    "UPDATE workers SET pin_hash = ?, auth_stamp = ?, updated_at = ? WHERE id = ?",
                    (generate_password_hash(pin), secrets.token_urlsafe(16), now, row["id"]),
                )
                wid = row["id"]
                registered = True
            else:
                if not check_password_hash(row["pin_hash"], pin):
                    LIMITER.fail(key)
                    return api_error("wrong_pin", "이름 또는 PIN이 일치하지 않아요.", 401)
                wid = row["id"]
            stamp = conn.execute("SELECT auth_stamp FROM workers WHERE id = ?", (wid,)).fetchone()["auth_stamp"]
    except sqlite3.IntegrityError:
        return api_error("login_conflict", "잠시 후 다시 시도해 주세요.", 409)

    LIMITER.reset(key)
    session["worker_id"] = wid
    session["worker_stamp"] = stamp
    session.permanent = True
    return api_ok(name=name, registered=registered)


@app.post("/api/worker/logout")
@require_worker
def worker_logout():
    session.pop("worker_id", None)
    session.pop("worker_stamp", None)
    return api_ok()


@app.get("/api/worker/me")
@require_worker
def worker_me():
    return api_ok(name=g.worker["name"], id=g.worker["id"])


# --------------------------------------------------------------------------
# 근무자 API — 모두 @require_worker + 세션의 본인(worker_id)만
# --------------------------------------------------------------------------
@app.post("/api/worker/shifts")
@require_worker
def worker_shift_create():
    data = body_json()
    date = data.get("date")
    start = data.get("start")
    end = data.get("end")
    if not valid_date(date):
        return api_error("invalid_date", "날짜를 올바른 형식(YYYY-MM-DD)으로 선택해 주세요.", 400)
    if not valid_time(start) or start == "24:00":
        return api_error("invalid_start", "출근 시간은 06:00~23:30 사이 30분 단위로 선택해 주세요.", 400)
    if not valid_time(end):
        return api_error("invalid_end", "퇴근 시간은 06:00~24:00 사이 30분 단위로 선택해 주세요.", 400)
    if to_min(end) <= to_min(start):
        return api_error("invalid_range", "퇴근 시간은 출근 시간보다 늦어야 해요.", 400)
    hours = shift_hours(start, end)
    if hours <= 0 or hours > 24:
        return api_error("invalid_range", "근무 시간을 확인해 주세요.", 400)

    wid = g.worker["id"]
    with tx() as conn:
        dup = conn.execute(
            "SELECT id FROM shifts WHERE worker_id = ? AND date = ? AND start_time = ? AND end_time = ? AND status != 'rejected'",
            (wid, date, start, end),
        ).fetchone()
        if dup:
            return api_error("duplicate_shift", "같은 날짜·시간의 근무 기록이 이미 있어요.", 409)
        sid = conn.execute(
            "INSERT INTO shifts(worker_id, date, start_time, end_time, status, weekly_pay, created_at) "
            "VALUES(?, ?, ?, ?, 'pending', 0, ?)",
            (wid, date, start, end, iso_now()),
        ).lastrowid
    return api_ok(
        shift={
            "id": sid,
            "date": date,
            "dow": dow_of(date),
            "start": start,
            "end": end,
            "hours": clean_hours(hours),
            "status": "pending",
        }
    )


@app.get("/api/worker/shifts")
@require_worker
def worker_shifts_list():
    month = request.args.get("month") or DEFAULT_MONTH
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    wid = g.worker["id"]
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, date, start_time, end_time, status FROM shifts "
            "WHERE worker_id = ? AND substr(date, 1, 7) = ? ORDER BY date, start_time, id",
            (wid, month),
        ).fetchall()
        final_at = get_final(conn, month)
        shifts = [
            {
                "id": r["id"],
                "date": r["date"],
                "dow": dow_of(r["date"]),
                "start": r["start_time"],
                "end": r["end_time"],
                "hours": clean_hours(shift_hours(r["start_time"], r["end_time"])),
                "status": r["status"],
            }
            for r in rows
        ]
        # 승인된 근무가 있고 시급이 입력돼 있고 최종 승인된 달이면 명세서가 열린다.
        payslip_ready = False
        payslip_net = None
        if final_at:
            slip = build_payslip(conn, g.worker, month)
            if slip.get("available"):
                payslip_ready = True
                payslip_net = slip["net"]
    finally:
        conn.close()
    return api_ok(
        month=month,
        month_ko=fmt_month_ko(month),
        finalized=bool(final_at),
        shifts=shifts,
        payslip_ready=payslip_ready,
        payslip_net=payslip_net,
    )


@app.get("/api/worker/payslip")
@require_worker
def worker_payslip():
    month = request.args.get("month") or DEFAULT_MONTH
    if not valid_month(month):
        return api_error("invalid_month", "월은 YYYY-MM 형식이어야 해요.", 400)
    conn = get_db()
    try:
        final_at = get_final(conn, month)
        if not final_at:
            # 최종 승인 전에는 근무자에게 명세서를 절대 보여주지 않는다.
            return api_error("not_finalized", "사장님이 최종 승인하면 급여명세서가 여기에 열려요.", 404)
        slip = build_payslip(conn, g.worker, month)
    finally:
        conn.close()
    slip["finalized"] = True
    slip["status_text"] = f"최종 승인 ({final_at[:10]})"
    return api_ok(payslip=slip)


# --------------------------------------------------------------------------
# 데모 시드 (SEED_DEMO=1 일 때만 · 미리보기/체험 전용)
# --------------------------------------------------------------------------
def seed_demo_if_requested() -> None:
    if os.environ.get("SEED_DEMO") != "1":
        return
    conn = get_db()
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM workers").fetchone()["n"]
        if count:
            return
        now = iso_now()
        demo_workers = [
            ("민지", "1234", 10700, "22"),
            ("서준", "5678", None, "none"),
        ]
        ids = {}
        conn.execute("BEGIN IMMEDIATE")
        for name, pin, wage, ded in demo_workers:
            wid = conn.execute(
                "INSERT INTO workers(name, pin_hash, auth_stamp, wage, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?)",
                (name, generate_password_hash(pin), secrets.token_urlsafe(16), wage, now, now),
            ).lastrowid
            ids[name] = wid
            if ded != "none":
                conn.execute(
                    "INSERT INTO deductions(month, worker_id, type, updated_at) VALUES('2027-01', ?, ?, ?)",
                    (wid, ded, now),
                )
        demo_shifts = [
            # name, date, start, end, status, weekly_pay
            ("민지", "2027-01-01", "10:00", "15:00", "approved", 1),
            ("민지", "2027-01-03", "11:00", "14:30", "approved", 0),
            ("민지", "2027-01-05", "09:00", "17:00", "approved", 1),
            ("민지", "2027-01-07", "12:00", "18:00", "approved", 1),
            ("민지", "2027-01-09", "10:00", "15:30", "approved", 0),
            ("민지", "2027-01-10", "11:00", "16:00", "pending", 0),
            ("서준", "2027-01-02", "13:00", "18:00", "approved", 1),
            ("서준", "2027-01-04", "12:00", "17:00", "pending", 0),
        ]
        for name, date, start, end, status, weekly in demo_shifts:
            decided = now if status != "pending" else None
            conn.execute(
                "INSERT INTO shifts(worker_id, date, start_time, end_time, status, weekly_pay, created_at, decided_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (ids[name], date, start, end, status, weekly, now, decided),
            )
        conn.execute("COMMIT")
    finally:
        conn.close()


init_db()
app.secret_key = _load_secret_key()
seed_demo_if_requested()


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or 5000)
    app.run(host="0.0.0.0", port=port, debug=False)
