"""cmd_493: admin ログインの使い回し / Calendar が応えぬ時の 503 / 通知の繋ぎ直し。
実 Calendar は使わず、偽の Calendar(fake_calendar.py)を相手にする。"""
import base64
import json
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.calendar_client import (
    CALENDAR_UNAVAILABLE_MESSAGE,
    CalendarClient,
    CalendarUnavailable,
    admin_token_store,
)
from app.auth import create_score_token
from app.deps import get_actor_role
from app.main import app
from app.tests.fake_calendar import FakeCalendar

BOSS, STAFF = "boss@studio.invalid", "staff@studio.invalid"
HTML = {"accept": "text/html"}


@pytest.fixture
def cal(monkeypatch):
    fake = FakeCalendar()
    monkeypatch.setenv("JWT_SECRET", "test-secret-cmd493-0123456789abcdef")
    monkeypatch.setenv("CALENDAR_API_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_EMAIL", "svc@studio.invalid")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_PASSWORD", "svc-password")
    yield fake
    fake.close()


def _client(email=STAFF):
    c = TestClient(app)
    c.cookies.set("score_token", create_score_token(email))
    return c


# ── (1) ログインの使い回し ───────────────────────────────

def test_screens_share_one_login(cal):
    c = _client()
    for url in ("/dashboard", "/project_detail/1", "/shot/1", "/task/1"):
        assert c.get(url, headers=HTML).status_code == 200, url
    assert cal.logins == 1


def test_concurrent_requests_login_once(cal):
    cal.delay["/api/auth/token"] = 0.5
    with ThreadPoolExecutor(20) as pool:
        tokens = list(pool.map(lambda _: CalendarClient()._get_admin_token(), range(20)))
    assert len(set(tokens)) == 1 and cal.logins == 1


def test_cache_is_separated_by_credential(cal, monkeypatch):
    first = CalendarClient()._get_admin_token()
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_PASSWORD", "other-password")
    second = CalendarClient()._get_admin_token()
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_EMAIL", "other@studio.invalid")
    third = CalendarClient()._get_admin_token()
    assert len({first, second, third}) == 3 and cal.logins == 3
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_EMAIL", "svc@studio.invalid")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_PASSWORD", "svc-password")
    assert CalendarClient()._get_admin_token() == first and cal.logins == 3


def test_roles_do_not_mix_between_users(cal):
    cal.delay["/api/me"] = 0.05
    ids = ["7", "8"] * 10
    with ThreadPoolExecutor(10) as pool:
        roles = list(pool.map(get_actor_role, ids))
    assert roles == ["admin", "user"] * 10
    assert cal.logins == 1


def test_401_relogin_once_then_success(cal):
    client = CalendarClient()
    assert client.get_me("8").role == "user"
    cal.valid_tokens.clear()                      # 控えが失効
    assert client.get_me("8").role == "user"
    assert cal.logins == 2 and cal.calls[("GET", "/api/me")] == 3


def test_401_is_retried_only_once(cal):
    cal.reject_all = True
    with pytest.raises(Exception):
        CalendarClient().get_me("8")
    assert cal.logins == 2 and cal.calls[("GET", "/api/me")] == 2


def test_concurrent_401_relogin_once(cal):
    CalendarClient()._get_admin_token()
    cal.valid_tokens.clear()
    cal.delay["/api/me"] = 0.3
    cal.delay["/api/auth/token"] = 0.3
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(lambda _: CalendarClient().get_me("8"), range(10)))
    assert cal.logins == 2


def _jwt(exp):
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


def test_expired_or_previous_day_token_is_renewed():
    now = datetime.now(timezone(timedelta(hours=9)))
    fresh = admin_token_store._fresh
    assert fresh(_jwt(time.time() + 3600), now)
    assert not fresh(_jwt(time.time() - 1), now)
    assert not fresh("opaque", now - timedelta(days=1, hours=1))


# ── (2) Calendar が応えぬ時 ──────────────────────────────

def _assert_unavailable(client):
    page = client.get("/dashboard", headers=HTML)
    assert page.status_code == 503 and CALENDAR_UNAVAILABLE_MESSAGE in page.text
    assert page.headers["content-type"].startswith("text/html")
    api = client.get("/api/bff/users")
    assert api.status_code == 503 and api.json() == {"detail": CALENDAR_UNAVAILABLE_MESSAGE}
    assert "User not found" not in page.text + api.text


def test_connection_refused_then_recovery(cal, monkeypatch):
    c = _client()
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")
    _assert_unavailable(c)
    monkeypatch.setenv("CALENDAR_API_BASE_URL", cal.url)
    assert c.get("/dashboard", headers=HTML).status_code == 200


def test_5xx_then_recovery(cal):
    c = _client()
    cal.mode = "error500"
    _assert_unavailable(c)
    cal.mode = "ok"
    assert c.get("/dashboard", headers=HTML).status_code == 200


def test_no_response_then_recovery(cal):
    c = _client()
    CalendarClient()._get_admin_token()
    cal.delay["/api/users"] = 6                    # 時限 5 秒を超える
    r = c.get("/api/bff/users")
    assert r.status_code == 503 and r.json()["detail"] == CALENDAR_UNAVAILABLE_MESSAGE
    cal.delay.clear()
    assert c.get("/api/bff/users").status_code == 200


def test_slow_but_answering_passes(cal):
    cal.delay["/api/auth/token"] = 1.0
    cal.delay["/api/users"] = 1.0
    assert _client().get("/api/bff/users").status_code == 200


def test_login_hang_is_shared_by_waiters(cal):
    cal.delay["/api/auth/token"] = 11              # ログインの時限 10 秒を超える
    errors = []

    def run():
        try:
            CalendarClient()._get_admin_token()
        except Exception as e:
            errors.append(type(e).__name__)

    threads = [threading.Thread(target=run) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == ["ReadTimeout"] * 5 and cal.logins == 1


def test_write_is_not_let_through_when_unverifiable(cal):
    c = _client(BOSS)
    cal.mode = "error500"
    r = c.post("/api/bff/troubles", json={"description": "x", "mentions": [8]})
    assert r.status_code == 503 and cal.writes() == 0


def test_unregistered_user_is_unchanged(cal):
    c = _client("nobody@studio.invalid")
    r = c.get("/api/bff/users")
    assert r.status_code == 403 and r.json()["detail"] == "User not found in Calendar"
    assert c.get("/dashboard", headers=HTML).status_code == 403


def test_login_form(cal):
    c = TestClient(app)

    def post(user):
        r = c.post("/api/auth/login", data={"username": user, "password": "pw"}, follow_redirects=False)
        return r.headers["location"]

    assert post("nobody@studio.invalid") == "/login?error=user_not_found"
    cal.mode = "error500"
    assert post(STAFF) == "/login?error=calendar_unreachable"
    page = c.get("/login?error=calendar_unreachable")
    assert "Calendar が応答していません" in page.text


def test_resolve_raises_instead_of_none_when_down(cal):
    cal.mode = "error500"
    with pytest.raises(CalendarUnavailable):
        CalendarClient().resolve_email_to_user_id(STAFF)


def test_tokens_are_not_printed(cal, capsys):
    client = CalendarClient()
    client.get_me("8")
    cal.valid_tokens.clear()
    client.get_me("8")
    cal.reject_all = True
    with pytest.raises(Exception) as ei:
        client.get_me("8")
    out = capsys.readouterr()
    assert "secret-token" not in out.out + out.err + str(ei.value)


# ── (3) 通知の繋ぎ直し ──────────────────────────────────

def test_sse_reconnect_backoff():
    node = shutil.which("node")
    assert node, "node が要る"
    here = Path(__file__).parent
    r = subprocess.run(
        [node, str(here / "notif_backoff_harness.js"), str(here.parent / "static" / "notif-client.js")],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    # ばらつき無し(random=1)は上限値、random=0 は 2 割短い
    assert out["max"] == [5000, 10000, 20000, 40000, 60000, 60000]
    assert out["min"] == [4000, 8000, 16000, 32000, 48000, 48000]
    assert out["after_hello"] == 5000
    assert out["pending_timers"] == 1
