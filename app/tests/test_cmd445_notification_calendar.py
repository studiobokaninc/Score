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


# ---- cmd_445b (C1): Calendar 由来の文字を逃がして描く ------------------------------------
XSS_NOTIFS = [
    {"id": 21, "title": "<script>alert(1)</script>題", "body": "<img src=x onerror=alert(2)>本文",
     "read": False, "created_at": "2026-12-21", "link": "javascript:alert(3)"},
    {"id": 22, "title": "http の link", "body": "b", "read": False, "created_at": "2026-12-21", "link": "https://example.invalid/a?x=1&y=2"},
    {"id": 23, "title": "内部の link", "body": "b", "read": False, "created_at": "2026-12-21", "link": "/shot/3"},
    {"id": 24, "title": "危ない link 群", "body": "b", "read": False, "created_at": "2026-12-21", "link": "//evil.invalid/x"},
    {"id": 25, "title": "data link", "body": "b", "read": False, "created_at": "2026-12-21", "link": "data:text/html,<script>1</script>"},
    {"id": 26, "title": "属性破り", "body": "b", "read": False, "created_at": "2026-12-21", "link": '/a" onmouseover="alert(4)'},
    {"id": 27, "title": "非文字列 link", "body": "b", "read": False, "created_at": "2026-12-21", "link": 123},
    {"id": 28, "title": "改行 js", "body": "b", "read": False, "created_at": "2026-12-21", "link": "java\nscript:alert(5)"},
]


def _xss_html(make_client, threads=None):
    return _ctx_groups(make_client(FakeCal(notifs=XSS_NOTIFS, threads=threads))).text


def test_calendar_title_and_body_tags_are_escaped(make_client):
    t = _xss_html(make_client)
    assert "<script>alert(1)</script>" not in t
    assert "<img src=x onerror=alert(2)>" not in t
    assert "&lt;script&gt;alert(1)&lt;/script&gt;題" in t
    assert "&lt;img src=x onerror=alert(2)&gt;本文" in t


def test_javascript_and_other_unsafe_links_are_not_rendered(make_client):
    t = _xss_html(make_client)
    for bad in ("javascript:", "//evil.invalid", "data:text/html", "java\nscript", "123", 'onmouseover="alert(4)'):
        assert f'href="{bad}' not in t, bad
    assert "alert(3)" not in t.replace("&lt;", "")  # 逃がされた題・本文の外には出ぬ
    assert 'onmouseover="alert(4)' not in t
    assert 'href="/a' not in t  # 属性破りの link は空白を含むゆえ今は張られぬ(cmd_445c)


def test_normal_http_and_internal_links_are_rendered(make_client):
    t = _xss_html(make_client)
    assert 'href="https://example.invalid/a?x=1&amp;y=2"' in t
    assert 'href="/shot/3"' in t


def test_dm_body_tags_are_escaped_and_plain_text_unchanged(make_client):
    th = [{"thread_id": 9, "participants": [{"name": "A"}, {"name": "B"}],
           "last_message": "<b>太字</b><script>alert(6)</script>", "updated_at": "2026-12-21T10:00:00"},
          {"thread_id": 10, "participants": [{"name": "A"}, {"name": "B"}],
           "last_message": "ふつうの文です", "updated_at": "2026-12-21T10:00:00"}]
    t = _xss_html(make_client, threads=th)
    assert "<script>alert(6)</script>" not in t and "<b>太字</b>" not in t
    assert "&lt;b&gt;太字&lt;/b&gt;" in t
    assert "ふつうの文です" in t  # タグの無い通常の文は同じ見え方


def test_id_cannot_break_out_of_attributes(make_client):
    n = [{"id": '7" onclick="alert(7)', "title": "t", "body": "b", "read": False, "created_at": "2026-12-21"}]
    t = _ctx_groups(make_client(FakeCal(notifs=n))).text
    assert '" onclick="alert(7)' not in t
    assert "onclick=\"alert(7)" not in t


# ---- cmd_445c (C1b): link の判定は Python 側(_safe_link) -----------------------------------
def _link_html(make_client, link):
    n = [{"id": 50, "title": "リンク試験", "body": "b", "read": False, "created_at": "2026-12-21", "link": link}]
    return _ctx_groups(make_client(FakeCal(notifs=n))).text


@pytest.mark.parametrize("bad", ["/\t/evil.com", "/\n/evil.com", "/\r/evil.com", "/ /x",
                                 "https://a.com/\n", " /shot/3", " https://a.com", "JaVaScRiPt:alert(1)",
                                 "/\\evil.com", "//evil.com", "\x7f/x", ""])
def test_unsafe_link_with_control_chars_is_not_rendered(make_client, bad):
    t = _link_html(make_client, bad)
    assert "詳細 →" not in t, repr(bad)


def test_safe_links_are_rendered(make_client):
    assert 'href="/shot/3"' in _link_html(make_client, "/shot/3")
    assert 'href="https://a.com/?a=1&amp;b=2"' in _link_html(make_client, "https://a.com/?a=1&b=2")


def test_dm_notification_has_no_link_and_safe_link_is_none():
    from app.routers.pages_notifications import _decorate
    out = _decorate([{"id": "thread_1", "title": "t", "created_at": "2026-12-21"}])
    assert out[0]["safe_link"] is None


def test_onclick_id_is_forceescaped_and_when_label_raw_text_escaped(make_client):
    n = [{"id": 61, "title": "t", "body": "b", "read": False, "created_at": "<b>x</b>日付ではない"}]
    t = _ctx_groups(make_client(FakeCal(notifs=n))).text
    assert "<b>x</b>日付ではない" not in t
    assert "&lt;b&gt;x&lt;/b&gt;日付ではない" in t
    n2 = [{"id": 'a"b', "title": "t", "body": "b", "read": False, "created_at": "2026-12-21"}]
    t2 = _ctx_groups(make_client(FakeCal(notifs=n2))).text
    assert 'markNotificationRead("a\\"b")' not in t2  # " が属性を閉じる形(forceescape が無い時の出力)
    assert 'markNotificationRead(&#34;a\\&#34;b&#34;)' in t2
