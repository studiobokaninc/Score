"""cmd_425: 自分が発信した発言(返信・QC依頼・リテイク発令等)で、発信者本人に未読の赤丸を付けぬ。
赤丸は『ブラウザの既読印 < スレッドの updated_at』で数える。発信で updated_at が進むため、
Score が発信直後の updated_at を発信者ごとに控え(self_read_upto)、既読下限として配る。
他の参加者の未読(updated_at が控えより新しい=他者の後続発言)は今のまま残す。
★Calendar は一切呼ばぬ(偽クライアント・httpx 送信口は全て ConnectError)。"""
import os
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.main import app

_SECRET = "test_secret_key_32bytes_minimum!"
ME = 42
THREAD = 96319865


def _auth():
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"Authorization": "Bearer " + jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")}


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setattr("app.helpers.self_post_marks._MARKS_PATH", tmp_path / "marks.json")

    def _boom(*a, **k):
        raise httpx.ConnectError("blocked by test (no Calendar network)")
    for n in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, n, _boom)


class FakeCal:
    def __init__(self, list_exc=None, resp_extra=None):
        self.clock = 0
        self.updated_at = "2026-12-17T10:00:00"
        self.posts = []
        self.list_exc = list_exc
        self.resp_extra = resp_extra or {}

    def _tick(self):
        self.clock += 1
        self.updated_at = f"2026-12-17T10:00:{self.clock:02d}"

    def post_dm(self, thread_id, body_text, actor_user_id=None):
        self._tick()
        self.posts.append((thread_id, body_text, actor_user_id))
        return {"ok": True, **self.resp_extra}

    def other_posts(self):  # 他の参加者の後続発言
        self._tick()

    def get_my_dm_threads(self, actor_user_id=None):
        if self.list_exc:
            raise self.list_exc
        return [{"thread_id": THREAD, "participants": [ME, 7, 8], "last_message": "hello",
                 "updated_at": self.updated_at}]


@pytest.fixture
def cli(monkeypatch):
    holder = {"c": FakeCal()}
    monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: holder["c"])
    app.dependency_overrides[get_actor_id] = lambda: str(ME)
    with TestClient(app) as c:
        c.h = holder
        yield c
    app.dependency_overrides.clear()


def _meta(c):
    r = c.get("/api/bff/dm/threads_meta", headers=_auth())
    assert r.status_code == 200
    return r.json()["threads"][0]


def _is_unread(t):
    """_sidemenu.html / messages.html と同じ判定(ブラウザの既読印は空=一度も開いていない)。"""
    last_read = max("", t.get("self_read_upto") or "")
    return last_read < (t.get("updated_at") or "")


def test_before_post_thread_with_new_message_is_unread(cli):
    cli.h["c"].other_posts()
    assert _is_unread(_meta(cli))


def test_self_dm_post_does_not_make_own_unread(cli):
    cli.h["c"].other_posts()
    r = cli.post("/api/bff/dm", json={"thread_id": THREAD, "body": "返信"}, headers=_auth())
    assert r.status_code == 200
    t = _meta(cli)
    assert t["self_read_upto"] == t["updated_at"]
    assert not _is_unread(t)


def test_later_post_by_someone_else_is_still_unread(cli):
    cli.post("/api/bff/dm", json={"thread_id": THREAD, "body": "返信"}, headers=_auth())
    cli.h["c"].other_posts()
    t = _meta(cli)
    assert t["self_read_upto"] < t["updated_at"]
    assert _is_unread(t)


def test_notify_thread_helper_marks_self(monkeypatch):
    """QC依頼・リテイク発令・ステータス手動変更の共通口 _notify_thread も控えを進める。"""
    from app.routers import bff_write
    c = FakeCal()
    monkeypatch.setattr("app.routers.pages_notif_settings.get_user_prefs", lambda _u: {"channels": {"push": False, "sse": False}})
    monkeypatch.setattr(bff_write, "get_or_create_task_thread", lambda *a, **k: THREAD, raising=False)
    monkeypatch.setattr("app.helpers.task_threads.get_or_create_task_thread", lambda *a, **k: THREAD)
    c.post_dm_thread = lambda **k: {"thread_id": THREAD}
    tid, _p, _s = bff_write._notify_thread(c, str(ME), [ME, 7], ME, None, "🔁 Retake 発令", "t", "b", "/x", "tag")
    assert tid == THREAD and len(c.posts) == 1
    from app.helpers.self_post_marks import get_self_read_upto
    assert get_self_read_upto(str(ME)) == {str(THREAD): c.updated_at}


def test_marks_are_per_actor(monkeypatch):
    from app.helpers.self_post_marks import post_dm_as_self, get_self_read_upto
    c = FakeCal()
    post_dm_as_self(c, THREAD, "x", "42")
    assert get_self_read_upto("42") and get_self_read_upto("7") == {}


def test_list_failure_falls_back_to_response_time_and_never_breaks_send():
    from app.helpers.self_post_marks import post_dm_as_self, get_self_read_upto
    c = FakeCal(list_exc=RuntimeError("calendar down"), resp_extra={"created_at": "2026-12-17T10:00:09"})
    assert post_dm_as_self(c, THREAD, "x", "42")["ok"] is True
    assert get_self_read_upto("42") == {str(THREAD): "2026-12-17T10:00:09"}
    c2 = FakeCal(list_exc=RuntimeError("calendar down"))
    assert post_dm_as_self(c2, THREAD, "x", "43")["ok"] is True   # 時刻が取れねば控えず・送信は成功
    assert get_self_read_upto("43") == {}


def test_marks_never_go_backwards():
    from app.helpers.self_post_marks import record_self_post, get_self_read_upto
    record_self_post(THREAD, "42", "2026-12-17T10:00:09")
    record_self_post(THREAD, "42", "2026-12-17T10:00:03")
    assert get_self_read_upto("42")[str(THREAD)] == "2026-12-17T10:00:09"


def test_marks_file_write_failure_does_not_break_send(monkeypatch, tmp_path):
    from app.helpers import self_post_marks as m
    monkeypatch.setattr(m, "_MARKS_PATH", tmp_path / "nodir" / "x" / "marks.json")
    monkeypatch.setattr(m, "_write", lambda d: (_ for _ in ()).throw(OSError("ro")))
    assert m.post_dm_as_self(FakeCal(), THREAD, "x", "42")["ok"] is True


def test_notification_center_skips_thread_only_advanced_by_self(cli, monkeypatch):
    from app.routers import pages_notifications as pn
    c = cli.h["c"]
    c.get_me = lambda actor_user_id=None: {"id": ME, "name": "me"}
    c.get_my_notifications = lambda actor_user_id=None: []
    c.get_messages = lambda actor_user_id=None: []
    monkeypatch.setattr(pn, "get_calendar_client", lambda: c)
    c.other_posts()
    r = cli.get("/notification_center", headers=_auth())
    assert r.status_code == 200 and f"thread_{THREAD}" in r.text
    cli.post("/api/bff/dm", json={"thread_id": THREAD, "body": "返信"}, headers=_auth())
    r = cli.get("/notification_center", headers=_auth())
    assert r.status_code == 200 and f"thread_{THREAD}" not in r.text
