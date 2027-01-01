"""cmd_498: 作業を読めぬ時に仮のカット番号 1 で画面を出さない / 作業とカットが食い違う提出は断る。
実 Calendar は使わず、偽の Calendar(fake_calendar.py)を相手にする。"""
import re

import pytest
from fastapi.testclient import TestClient

from app.auth import create_score_token
from app.main import app
from app.tests.fake_calendar import FakeCalendar

STAFF = "staff@studio.invalid"
HTML = {"accept": "text/html"}


def _task(tid, shot_id):
    return {"id": tid, "project_id": 1, "shot_id": shot_id, "type": "FX", "status": "wip"}


@pytest.fixture
def cal(monkeypatch):
    fake = FakeCalendar()
    fake.tasks = {5: _task(5, 5), 2: _task(2, None)}
    monkeypatch.setenv("JWT_SECRET", "test-secret-cmd498-0123456789abcdef")
    monkeypatch.setenv("CALENDAR_API_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_EMAIL", "svc@studio.invalid")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_PASSWORD", "svc-password")
    yield fake
    fake.close()


def _client():
    c = TestClient(app)
    c.cookies.set("score_token", create_score_token(STAFF))
    return c


def _page(task_id):
    return _client().get(f"/task/{task_id}", headers=HTML)


def _page_shot_id(resp):
    return re.search(r"const shotId = (\w+);\s*const projectId", resp.text).group(1)


def _upload(task_id=None, shot_id=None):
    data = {k: str(v) for k, v in (("task_id", task_id), ("shot_id", shot_id)) if v is not None}
    return _client().post("/api/bff/assets", data=data,
                          files={"file": ("v001.png", b"png", "image/png")})


def _assert_no_submit_form(resp):
    assert "/api/bff/assets" not in resp.text
    assert "SHOT_001" not in resp.text


# ── 画面 ───────────────────────────────────────────

@pytest.mark.parametrize("code", [500, 502, 429, 401])
def test_task_page_unreadable_shows_guide_not_cut_1(cal, code):
    cal.status["/api/tasks/5"] = code
    r = _page(5)
    assert r.status_code == 503
    assert "Calendar が応答していません" in r.text and "やり直す" in r.text
    _assert_no_submit_form(r)


def test_task_page_timeout_shows_guide(cal, monkeypatch):
    import httpx
    from app.adapters.calendar_client import CalendarClient

    def _timeout(self, *a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(CalendarClient, "get_task", _timeout)
    r = _page(5)
    assert r.status_code == 503
    _assert_no_submit_form(r)


def test_task_page_missing_task_is_404_guide(cal):
    cal.status["/api/tasks/9"] = 404
    r = _page(9)
    assert r.status_code == 404
    assert "作業が見つかりません" in r.text
    assert "応答していません" not in r.text
    _assert_no_submit_form(r)


def test_task_page_forbidden_is_403_guide(cal):
    cal.status["/api/tasks/5"] = 403
    r = _page(5)
    assert r.status_code == 403
    assert "権限がありません" in r.text
    _assert_no_submit_form(r)


def test_task_page_falls_back_to_my_tasks(cal):
    cal.status["/api/tasks/5"] = 500
    cal.my_tasks = [_task(5, 5)]
    r = _page(5)
    assert r.status_code == 200
    assert _page_shot_id(r) == "5"


def test_task_page_normal_and_cutless_unchanged(cal):
    assert _page_shot_id(_page(5)) == "5"
    assert _page_shot_id(_page(2)) == "0"


# ── 提出 ───────────────────────────────────────────

def test_upload_matching_cut_is_sent(cal):
    assert _upload(5, 5).status_code == 200
    assert len(cal.uploads) == 1
    assert b'name="shot_id"\r\n\r\n5\r\n' in cal.uploads[0]


@pytest.mark.parametrize("task_id,shot_id", [(5, 1), (2, 1)])
def test_upload_mismatched_cut_is_refused(cal, task_id, shot_id):
    r = _upload(task_id, shot_id)
    assert r.status_code == 409
    assert "カットが一致しません" in r.json()["detail"]
    assert cal.uploads == []


def test_upload_cutless_task_unchanged(cal):
    assert _upload(2, 0).status_code == 200
    assert b'name="shot_id"\r\n\r\n0\r\n' in cal.uploads[0]


def test_upload_without_task_unchanged(cal):
    assert _upload(None, 1).status_code == 200
    assert len(cal.uploads) == 1


def test_upload_while_down_is_refused_then_attaches_after_recovery(cal):
    assert _page(5).status_code == 200            # 画面を開いた
    cal.mode = "error500"                         # その後に止まる
    assert _upload(5, 5).status_code == 503
    assert cal.uploads == []
    cal.mode = "ok"
    cal.status["/api/tasks/5"] = 500              # 作業の口だけ戻らぬ
    assert _upload(5, 5).status_code == 503
    assert cal.uploads == []
    cal.status.clear()                            # 戻った
    assert _upload(5, 5).status_code == 200
    assert b'name="shot_id"\r\n\r\n5\r\n' in cal.uploads[0]


def test_upload_for_missing_task_is_refused(cal):
    cal.status["/api/tasks/9"] = 404
    assert _upload(9, 1).status_code == 404
    assert cal.uploads == []
