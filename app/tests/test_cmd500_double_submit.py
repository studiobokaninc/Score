"""cmd_500: 『エラー』と出た提出は Calendar に登録しない。出し直しても二重にならぬ。
実 Calendar は使わず、偽の Calendar(fake_calendar.py)を相手にする。"""
import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.calendar_client import CalendarClient
from app.auth import create_score_token
from app.main import app
from app.tests.fake_calendar import FakeCalendar

STAFF = "staff@studio.invalid"


def _task(tid, shot_id):
    return {"id": tid, "project_id": 1, "shot_id": shot_id, "type": "FX", "status": "wip"}


@pytest.fixture
def cal(monkeypatch):
    fake = FakeCalendar()
    fake.tasks = {5: _task(5, 5), 2: _task(2, None)}
    fake.replies["/api/shots/5"] = {"id": 5, "project_id": 1, "shot_code": "c005", "seq_code": "s01"}
    monkeypatch.setenv("JWT_SECRET", "test-secret-cmd500-0123456789abcdef")
    monkeypatch.setenv("CALENDAR_API_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_BASE_URL", fake.url)
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_EMAIL", "svc@studio.invalid")
    monkeypatch.setenv("SCORE_CALENDAR_ADMIN_PASSWORD", "svc-password")
    yield fake
    fake.close()


def _director(fake):
    fake.replies["/api/projects/1/roles"] = {"project_id": 1, "roles": {"director": 7, "pm": 7}}


def _upload(task_id=5, shot_id=5, stype=None, mentions=None):
    c = TestClient(app)
    c.cookies.set("score_token", create_score_token(STAFF))
    data = {k: str(v) for k, v in (("task_id", task_id), ("shot_id", shot_id),
                                   ("submission_type", stype), ("mentions", mentions)) if v is not None}
    return c.post("/api/bff/assets", data=data, files={"file": ("v001.png", b"png", "image/png")})


@pytest.mark.parametrize("stype", ["qc", "review"])
@pytest.mark.parametrize("task_id,shot_id", [(5, 5), (2, 0), (2, None)])
def test_no_director_no_mention_registers_nothing(cal, stype, task_id, shot_id):
    r = _upload(task_id, shot_id, stype)
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "Director 未設定" in detail and "まだ登録していません" in detail and "mention" in detail
    assert cal.uploads == []
    assert cal.writes() == 0          # 作業の状態(qc)も変えない


@pytest.mark.parametrize("mention", ["7", "boss@studio.invalid"])
def test_retry_with_mention_registers_once(cal, mention):
    assert _upload(stype="qc").status_code == 400
    assert _upload(stype="qc", mentions=mention).status_code == 200
    assert len(cal.uploads) == 1


def test_director_set_is_unchanged(cal):
    _director(cal)
    r = _upload(stype="qc")
    assert r.status_code == 200 and r.json()["id"] == 1
    assert len(cal.uploads) == 1
    assert cal.calls[("PUT", "/api/tasks/5")] == 1


def test_plain_upload_without_director_is_unchanged(cal):
    assert _upload().status_code == 200
    assert _upload(2, 0).status_code == 200
    assert len(cal.uploads) == 2


UNKNOWN = "登録できたか分かりません"


@pytest.mark.parametrize("code,unknown", [(500, True), (502, True), (422, False), (403, False)])
def test_calendar_error_on_send_says_whether_registered_is_known(cal, code, unknown):
    cal.status["/api/assets"] = code
    r = _upload()
    assert r.status_code == 502
    assert "Calendar /api/assets エラー" in r.json()["detail"]
    assert (UNKNOWN in r.json()["detail"]) is unknown


@pytest.mark.parametrize("exc,unknown", [(httpx.ReadTimeout, True), (httpx.RemoteProtocolError, True),
                                         (httpx.ConnectError, False), (httpx.ConnectTimeout, False)])
def test_no_reply_on_send(cal, monkeypatch, exc, unknown):
    def _fail(self, *a, **k):
        raise exc("x")

    monkeypatch.setattr(CalendarClient, "post_asset", _fail)
    r = _upload()
    assert r.status_code == 502
    assert (UNKNOWN in r.json()["detail"]) is unknown
