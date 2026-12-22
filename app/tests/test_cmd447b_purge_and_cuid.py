"""cmd_447 subtask_447b: 退勤・ログイン口で保存を捨てさせる目印(bc_purge)と、案件ページ等 3 画面の利用者 id(data-my-cuid)の試験。

実 DB・実 .env・実 Calendar には触れない(Calendar は MagicMock・宛先は到達不能の 127.0.0.1:9 のまま)。
"""
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.main import app

CUID = "4242"
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test_secret_key_32bytes_minimum!")
    monkeypatch.setenv("CALENDAR_MOCK", "1")


@pytest.fixture()
def client():
    app.dependency_overrides[get_actor_id] = lambda: CUID
    with TestClient(app, follow_redirects=False) as c:
        yield c
    app.dependency_overrides.clear()


def _purge_cookie(resp):
    found = [x for x in resp.headers.get_list("set-cookie") if x.lower().startswith("bc_purge=")]
    assert found, "bc_purge が付いていない"
    return found[0].lower()


def _cal():
    cal = MagicMock()
    cal.get_me.return_value = MagicMock(user_id=int(CUID), name="Sato", email="sato@studio.jp")
    cal.get_my_projects.return_value = []
    cal.get_shots.return_value = []
    cal.get_tasks_by_project.return_value = []
    cal.get_meeting.return_value = {}
    return cal


class TestPurgeMarker:
    def test_goodbye_sets_purge_marker_and_clears_token(self, client):
        with patch("app.routers.pages_misc.get_calendar_client", return_value=_cal()):
            r = client.get("/goodbye")
        assert r.status_code == 200
        p = _purge_cookie(r)
        assert "bc_purge=1" in p and "samesite=lax" in p and "path=/" in p
        assert "httponly" not in p          # JS が読むので HttpOnly は付けぬ
        assert any(x.lower().startswith("score_token=") for x in r.headers.get_list("set-cookie"))

    def test_real_login_endpoint_sets_purge_marker(self, client, seeded_user_email):
        with patch("app.routers.auth_login.get_calendar_client") as f, \
             patch("app.routers.pages_routine._has_submitted_routine_today", return_value=False), \
             patch("app.routers.pages_routine._has_prev_day_exit_submitted", return_value=True):
            inst = MagicMock()
            inst.resolve_email_to_user_id.return_value = 1
            f.return_value = inst
            r = client.post("/api/auth/login", data={"username": seeded_user_email, "password": "any"})
        assert r.status_code == 303
        assert any(x.lower().startswith("score_token=") for x in r.headers.get_list("set-cookie"))
        p = _purge_cookie(r)
        assert "bc_purge=1" in p and "httponly" not in p


class TestBodyHasMyCuidOnThreeScreens:
    def test_project_detail(self, client, monkeypatch):
        import app.adapters.calendar_client as cc
        monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "検証案件")
        monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
        for n in ("get_shots", "get_my_tasks", "get_users", "get_tasks_by_project"):
            monkeypatch.setattr(cc.CalendarClient, n, lambda self, *a, **kw: [])
        monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
        r = client.get("/project_detail/80")
        assert r.status_code == 200
        assert f'data-my-cuid="{CUID}"' in r.text

    def test_meeting_detail(self, client):
        with patch("app.routers.pages_misc.get_calendar_client", return_value=_cal()):
            r = client.get("/meetings/5")
        assert r.status_code == 200
        assert f'data-my-cuid="{CUID}"' in r.text

    def test_director_retake_input(self, client):
        with patch("app.routers.pages_director.get_calendar_client", return_value=_cal()):
            r = client.get("/director_retake_input")
        assert r.status_code == 200
        assert f'data-my-cuid="{CUID}"' in r.text

    @pytest.mark.parametrize("name", ["project_detail.html", "meeting_detail.html", "director_retake_input.html"])
    def test_template_body_guarded_and_escaped(self, name):
        src = (TEMPLATES / name).read_text(encoding="utf-8")
        assert '{% if my_cuid %}data-my-cuid="{{ my_cuid|e }}"{% endif %}' in src
        assert src.count("data-my-cuid") == 1
