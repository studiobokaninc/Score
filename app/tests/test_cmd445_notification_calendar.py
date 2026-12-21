"""cmd_445: 通知センターが Calendar の自分宛て通知(get_my_notifications)を取り込む。
合成データのみ。実 Calendar へは繋がぬ(クライアントは偽物へ差替)。"""
import os

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.deps import get_actor_id
from app.routers import pages_notifications as pn


class FakeCal:
    def __init__(self, notifs=None, notif_exc=None, threads=None):
        self._notifs = notifs
        self._notif_exc = notif_exc
        self._threads = threads or []

    def get_me(self, actor_user_id=None):
        return {"id": 1, "name": "me"}

    def get_my_notifications(self, actor_user_id=None):
        if self._notif_exc:
            raise self._notif_exc
        return self._notifs

    def get_messages(self, actor_user_id=None):
        return []

    def get_my_dm_threads(self, actor_user_id=None):
        return self._threads


@pytest.fixture()
def make_client(monkeypatch):
    app = FastAPI()
    app.include_router(pn.router)
    app.dependency_overrides[get_actor_id] = lambda: "1"

    def _make(fake):
        monkeypatch.setattr(pn, "get_calendar_client", lambda: fake)
        return TestClient(app)

    yield _make
    app.dependency_overrides.clear()


def _ctx_groups(client):
    r = client.get("/notification_center")
    assert r.status_code == 200
    return r


NOTIFS = [
    {"id": 11, "title": "QC コメント", "body": "SHOT_001 修正依頼", "read": False, "created_at": "2026-12-21"},
    {"id": 12, "title": "メンション", "body": "@tanaka 確認お願いします", "read": False, "created_at": "2026-12-21"},
    {"id": 13, "title": "お知らせ", "body": "Score v3.1 リリースのお知らせ", "read": False, "created_at": "2026-12-20"},
    {"id": 14, "title": "既読の物", "body": "出ない", "read": True, "created_at": "2026-12-19"},
]


def test_calendar_notifications_are_imported_and_grouped(make_client):
    r = _ctx_groups(make_client(FakeCal(notifs=NOTIFS)))
    t = r.text
    assert 'id="notif-card-11"' in t and 'id="notif-card-12"' in t and 'id="notif-card-13"' in t
    assert 'id="notif-card-14"' not in t  # 既読は出さぬ(従来どおり)
    assert 'id="notif-card-11" data-notif-id="11" data-category="unread"' in t
    assert 'id="notif-card-12" data-notif-id="12" data-category="mention"' in t
    assert 'id="notif-card-13" data-notif-id="13" data-category="notice"' in t
    assert "calendar-notif-error" not in t


def test_dm_thread_notifications_remain(make_client):
    th = [{"thread_id": 5, "participants": [{"name": "A"}, {"name": "B"}], "last_message": "DM 本文",
           "updated_at": "2026-12-21T10:00:00"}]
    t = _ctx_groups(make_client(FakeCal(notifs=NOTIFS, threads=th))).text
    assert 'id="notif-card-thread_5"' in t and 'id="notif-card-11"' in t


def test_dm_only_when_calendar_notifications_empty(make_client):
    th = [{"thread_id": 5, "participants": [{"name": "A"}, {"name": "B"}], "last_message": "DM 本文",
           "updated_at": "2026-12-21T10:00:00"}]
    t = _ctx_groups(make_client(FakeCal(notifs=[], threads=th))).text
    assert 'id="notif-card-thread_5"' in t and "calendar-notif-error" not in t


def test_failure_shows_notice_but_page_opens_and_dm_remains(make_client, caplog):
    th = [{"thread_id": 5, "participants": [{"name": "A"}, {"name": "B"}], "last_message": "DM 本文",
           "updated_at": "2026-12-21T10:00:00"}]
    with caplog.at_level("WARNING"):
        t = _ctx_groups(make_client(FakeCal(notif_exc=RuntimeError("calendar down"), threads=th))).text
    assert "Calendar の通知を取得できませんでした" in t
    assert 'id="notif-card-thread_5"' in t
    assert any("Calendar の自分宛て通知を取得できず" in m for m in caplog.messages)


def test_missing_method_is_reported_not_silent(make_client):
    class NoMethod(FakeCal):
        get_my_notifications = None  # 呼べぬ → 失敗として帯が出る
    t = _ctx_groups(make_client(NoMethod(notifs=[]))).text
    assert "Calendar の通知を取得できませんでした" in t


def test_dict_shaped_response_accepted(make_client):
    t = _ctx_groups(make_client(FakeCal(notifs={"notifications": NOTIFS}))).text
    assert 'id="notif-card-11"' in t


@pytest.mark.parametrize("payload", [None, "x", 5, {}, {"notifications": None}, [None, 3, "s"]])
def test_odd_payloads_do_not_break(make_client, payload):
    r = _ctx_groups(make_client(FakeCal(notifs=payload)))
    assert "calendar-notif-error" not in r.text


def test_fields_missing_do_not_break(make_client):
    sparse = [{"id": 21}, {"id": 22, "title": None, "body": None, "created_at": None},
              {"title": "id 無し", "created_at": 12345}]
    r = _ctx_groups(make_client(FakeCal(notifs=sparse)))
    assert 'id="notif-card-21"' in r.text and 'id="notif-card-22"' in r.text


def test_mock_and_real_names_aligned(monkeypatch):
    from app.adapters.mock_calendar_client import MockCalendarClient
    from app.adapters.calendar_client import CalendarClient
    import inspect
    assert hasattr(CalendarClient, "get_my_notifications") and hasattr(MockCalendarClient, "get_my_notifications")
    assert not hasattr(CalendarClient, "get_notifications")
    # mock の旧名は実と同じ形(list)を返す委譲
    m = MockCalendarClient()
    assert m.get_notifications("30") == m.get_my_notifications("30")
    assert isinstance(m.get_my_notifications("30"), list)
    assert list(inspect.signature(CalendarClient.get_my_notifications).parameters)[:2] == ["self", "actor_user_id"]


def test_router_uses_real_method_name():
    import inspect
    src = inspect.getsource(pn.get_notification_center)
    assert "get_my_notifications" in src and "client.get_notifications" not in src


def test_with_mock_client_end_to_end(monkeypatch):
    monkeypatch.setenv("CALENDAR_MOCK", "1")
    app = FastAPI()
    app.include_router(pn.router)
    app.dependency_overrides[get_actor_id] = lambda: "30"
    with TestClient(app) as c:
        t = c.get("/notification_center").text
    assert 'id="notif-card-1"' in t and 'id="notif-card-2"' in t  # user 30 宛の合成通知 2 件
    assert 'id="notif-card-3"' not in t  # 他人宛は出ぬ(今の権限どおり)
