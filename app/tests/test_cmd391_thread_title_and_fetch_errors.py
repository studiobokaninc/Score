"""cmd_391 (2026-11-30・殿御下命) 回帰試験:
  症状1: タスク画面の『💬 …task thread』を押して開くスレッドの表題が『thread 96319865』になる
         → 押した釦の文字と同じ『{ショット略称} {タスク名} task thread』を台帳(task_threads)の表題にする
           (新規作成 + 空/自動生成の旧形式の既存行の自己修復・人が付けた表題と共用threadは不変)。
  症状2: メッセージ取得が『取得失敗 HTTP 500』一色になる
         → Calendar の 401/403/404/5xx・不通・時切れ・JSON 不正を原因別の status と理由(detail)にし、
           サーバーのログへ原因を残す。画面は detail を表示する。成功時は不変。

★本ファイルは Calendar を一切呼ばぬ: 画面試験は httpx の送信口を全て ConnectError にする
  (_no_calendar_network)、BFF 試験は get_calendar_client を差し替える。本番 Calendar へ出る通信は 0。
"""
import html as _html
import os
import re
from pathlib import Path
from unittest.mock import patch

import httpx
import jwt
import pytest
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.main import app

_SECRET = "test_secret_key_32bytes_minimum!"
_APP = Path(__file__).resolve().parent.parent
_SECRET_MARK = "SECRET-BODY-TOKEN-XYZ"  # 応答本文・例外文に仕込み、detail/ログへ漏れぬ事を確かめる


def _auth_headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    tok = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)


@pytest.fixture
def isolated_db(monkeypatch, tmp_path):
    from app.database import Base
    import app.models  # noqa: F401
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr("app.helpers.task_threads.SessionLocal", factory)
    monkeypatch.setattr("app.helpers.task_threads._COLLISION_LOG_PATH", tmp_path / "collision.jsonl")
    return factory


@pytest.fixture
def _no_calendar_network(monkeypatch):
    """httpx の送信口(get/post/put/patch/delete/request)を全て即 ConnectError にする。
    未差替えの Calendar 呼出が本番へ出ず、握り潰されて試験が合格のまま漏れる事も無くす。"""
    def _boom(*a, **k):
        raise httpx.ConnectError("blocked by test (no Calendar network)")
    for name in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, name, _boom)


def _row(factory, task_id):
    from app.models import TaskThread
    db = factory()
    try:
        r = db.query(TaskThread).filter(TaskThread.task_id == str(task_id)).first()
        return None if r is None else (r.thread_id, r.title)
    finally:
        db.close()


def _seed(factory, task_id, thread_id, title):
    from app.models import TaskThread
    db = factory()
    try:
        db.add(TaskThread(task_id=str(task_id), thread_id=str(thread_id), title=title))
        db.commit()
    finally:
        db.close()


# ═══════════ 症状1: ヘルパー単体 ═══════════

class TestTitleHelpers:
    def test_label_is_shot_taskname_task_thread(self):
        from app.helpers.task_threads import build_task_thread_label
        assert build_task_thread_label("c021 [s62_c021]", "冷気 FX") == "c021 [s62_c021] 冷気 FX task thread"

    def test_label_omits_missing_parts_without_inventing(self):
        from app.helpers.task_threads import build_task_thread_label
        assert build_task_thread_label("", "冷気 FX") == "冷気 FX task thread"
        assert build_task_thread_label(None, "冷気 FX") == "冷気 FX task thread"
        assert build_task_thread_label("c021", "") == "c021 task thread"
        assert build_task_thread_label("c021", "   ") == "c021 task thread"
        assert build_task_thread_label("", None) == "task thread"

    def test_label_never_includes_shared_note(self):
        from app.helpers.task_threads import build_task_thread_label
        assert "共用" not in build_task_thread_label("c021", "FX")

    @pytest.mark.parametrize("title,expected", [
        (None, True), ("", True), ("   ", True), ("Thread", True),
        ("task4127-Thread", True), ("Ramps-SEQ01-SHOT_005-Thread", True),
        ("c021 [s62_c021] 冷気 FX task thread", True),
        ("殿が付けた名前", False), ("週次レビュー", False), ("Thread 96319865 の件", False),
    ])
    def test_is_auto_generated_title(self, title, expected):
        from app.helpers.task_threads import is_auto_generated_title
        assert is_auto_generated_title(title) is expected

    def test_refresh_updates_old_form_empty_and_is_idempotent(self, isolated_db):
        from app.helpers.task_threads import refresh_task_thread_title
        _seed(isolated_db, 1, 100, "Score検証-SEQ_PM-c021-FX-Thread")
        _seed(isolated_db, 2, 101, "")
        _seed(isolated_db, 3, 102, None)
        assert refresh_task_thread_title(1, "A task thread") is True
        assert refresh_task_thread_title(2, "B task thread") is True
        assert refresh_task_thread_title(3, "C task thread") is True
        assert refresh_task_thread_title(1, "A task thread") is False  # 冪等
        assert _row(isolated_db, 1) == ("100", "A task thread")
        assert _row(isolated_db, 2) == ("101", "B task thread")
        assert _row(isolated_db, 3) == ("102", "C task thread")

    def test_refresh_keeps_human_title(self, isolated_db):
        from app.helpers.task_threads import refresh_task_thread_title
        _seed(isolated_db, 1, 100, "殿が付けた名前")
        assert refresh_task_thread_title(1, "A task thread") is False
        assert _row(isolated_db, 1) == ("100", "殿が付けた名前")

    def test_refresh_skips_shared_thread_collision_gate(self, isolated_db):
        """衝突の門番: 同じ thread_id を別 task の行も使っている(共用)なら表題を更新しない。"""
        from app.helpers.task_threads import refresh_task_thread_title
        _seed(isolated_db, 1, 100, "X-Thread")
        _seed(isolated_db, 2, 100, "Y-Thread")
        assert refresh_task_thread_title(1, "A task thread") is False
        assert _row(isolated_db, 1) == ("100", "X-Thread")

    def test_refresh_no_row_or_blank_title_is_noop_not_error(self, isolated_db):
        from app.helpers.task_threads import refresh_task_thread_title
        assert refresh_task_thread_title(999, "A task thread") is False
        _seed(isolated_db, 1, 100, "X-Thread")
        assert refresh_task_thread_title(1, "") is False
        assert refresh_task_thread_title(None, "A") is False
        assert _row(isolated_db, 1) == ("100", "X-Thread")

    def test_refresh_db_failure_is_fail_soft(self, monkeypatch, capsys):
        from app.helpers.task_threads import refresh_task_thread_title

        def _boom():
            raise RuntimeError("db down")
        monkeypatch.setattr("app.helpers.task_threads.SessionLocal", _boom)
        assert refresh_task_thread_title(1, "A task thread") is False
        assert "refresh_task_thread_title skip" in capsys.readouterr().err


# ═══════════ 症状1: /task/{id} 画面(釦の文字 = 開いた先の表題) ═══════════

_BTN_RE = re.compile(r'<span class="text-xl">💬</span>\s*<span class="text-sm font-medium">(.*?)</span>', re.S)


@pytest.fixture
def task_client(monkeypatch, isolated_db, _no_calendar_network):
    """/task/{id} を Calendar 抜きで描画できる構成。get_task の返りは task_data で差し替える。"""
    import app.adapters.calendar_client as cc

    state = {"task": {}, "post_dm_calls": 0}

    def _get_task(self, task_id, *a, **kw):
        d = {"id": task_id, "shot_id": 0, "project_id": 80, "type": "FX", "status": "wip"}
        d.update(state["task"])
        return d

    def _post_dm_thread(self, participant_ids, task_id=None, actor_user_id=None):
        state["post_dm_calls"] += 1
        return {"thread_id": 7777}

    monkeypatch.setattr("app.routers.pages_shot.resolve_project_name", lambda pid, uid, **kw: "Score検証")
    monkeypatch.setattr("app.routers.pages_shot.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr("app.routers.bff_write._resolve_notify_participants", lambda *a, **kw: ([42, 43], None))
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "next_version", lambda self, *a, **kw: "v001")
    monkeypatch.setattr(cc.CalendarClient, "get_assets_by_task", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_task", _get_task)
    monkeypatch.setattr(cc.CalendarClient, "post_dm_thread", _post_dm_thread)

    app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(app) as c:
        c.state = state
        yield c
    app.dependency_overrides.clear()


def _button_text(resp) -> str:
    m = _BTN_RE.search(resp.text)
    assert m, "💬 釦が見つからぬ"
    return _html.unescape(m.group(1)).strip()


class TestTaskPageTitle:
    def test_new_thread_title_equals_pressed_button_text(self, task_client, isolated_db):
        """殿の例: 『c021 [s62_c021] 冷気 FX task thread』が釦の文字であり、台帳の表題と同じ。"""
        task_client.state["task"] = {"shotID": "c021 [s62_c021]", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _button_text(resp) == "c021 [s62_c021] 冷気 FX task thread"
        assert _row(isolated_db, 4127) == ("7777", "c021 [s62_c021] 冷気 FX task thread")
        assert task_client.state["post_dm_calls"] == 1

    def test_old_form_title_is_self_healed_on_open(self, task_client, isolated_db):
        _seed(isolated_db, 4127, 7777, "Score検証-SEQ_PM-c021 [s62_c021]-FX-Thread")
        task_client.state["task"] = {"shotID": "c021 [s62_c021]", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _row(isolated_db, 4127) == ("7777", "c021 [s62_c021] 冷気 FX task thread")
        assert task_client.state["post_dm_calls"] == 0  # 既存行は再利用・新規作成せぬ

    @pytest.mark.parametrize("empty", ["", None])
    def test_empty_title_is_self_healed_on_open(self, task_client, isolated_db, empty):
        _seed(isolated_db, 4127, 7777, empty)
        task_client.state["task"] = {"shotID": "c021", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _row(isolated_db, 4127) == ("7777", "c021 冷気 FX task thread")

    def test_human_title_is_never_overwritten(self, task_client, isolated_db):
        _seed(isolated_db, 4127, 7777, "殿が付けた名前")
        task_client.state["task"] = {"shotID": "c021", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _row(isolated_db, 4127) == ("7777", "殿が付けた名前")

    def test_shared_thread_title_not_rewritten(self, task_client, isolated_db):
        _seed(isolated_db, 4127, 7777, "A-Thread")
        _seed(isolated_db, 5000, 7777, "B-Thread")
        task_client.state["task"] = {"shotID": "c021", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _row(isolated_db, 4127) == ("7777", "A-Thread")

    def test_shotless_task_boundary(self, task_client, isolated_db):
        """ショット無し(shot_id=0・shotID無し): 画面の釦は『SHOT_000 …』。表題も同じ文字・例外なし。"""
        task_client.state["task"] = {"shotID": None, "name": "Score修正3日分"}
        resp = task_client.get("/task/3282", headers=_auth_headers())
        assert resp.status_code == 200
        assert _button_text(resp) == "SHOT_000 Score修正3日分 task thread"
        assert _row(isolated_db, 3282) == ("7777", "SHOT_000 Score修正3日分 task thread")

    def test_symbols_japanese_and_long_name_boundary(self, task_client, isolated_db):
        long_name = "長い名前〈テスト〉" * 40 + " [#1] &\"' %s {x}"
        task_client.state["task"] = {"shotID": "c021 [s62_c021]", "name": long_name}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        expected = f"c021 [s62_c021] {long_name} task thread"
        assert _button_text(resp) == expected
        assert _row(isolated_db, 4127) == ("7777", expected)

    def test_task_name_falls_back_to_type_when_name_missing(self, task_client, isolated_db):
        task_client.state["task"] = {"shotID": "c021", "name": None, "type": "Lighting"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        assert _row(isolated_db, 4127) == ("7777", "c021 Lighting task thread")
        assert _button_text(resp) == "c021 Lighting task thread"

    def test_shared_button_note_stays_on_button_only(self, task_client, isolated_db):
        """共用threadの釦には『(他N件のtaskと共用)』が付くが、台帳の表題には含めぬ。"""
        _seed(isolated_db, 5000, 7777, "B-Thread")  # 他taskが同じthreadを既に保持
        task_client.state["task"] = {"shotID": "c021", "name": "冷気 FX"}
        resp = task_client.get("/task/4127", headers=_auth_headers())
        assert resp.status_code == 200
        t = _row(isolated_db, 4127)
        # 門番により 4127 は保存を見送られる(従来仕様)。台帳の他の行の表題にも共用の注記は混ざらぬ。
        assert t is None or "共用" not in (t[1] or "")
        assert "共用" in _button_text(resp) or "共用" in resp.text


class TestDrawerTitleMeta:
    def test_threads_meta_carries_ledger_title(self, isolated_db, monkeypatch, _no_calendar_network):
        _seed(isolated_db, 4127, 7777, "c021 [s62_c021] 冷気 FX task thread")

        class _C:
            def get_my_dm_threads(self, actor_user_id=None):
                return [{"thread_id": 7777, "updated_at": "2026-11-30T10:00:00"},
                        {"thread_id": 8888, "updated_at": ""}]
        monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: _C())
        app.dependency_overrides[get_actor_id] = lambda: "42"
        try:
            with TestClient(app) as c:
                r = c.get("/api/bff/dm/threads_meta", headers=_auth_headers())
        finally:
            app.dependency_overrides.clear()
        assert r.status_code == 200
        by_id = {t["thread_id"]: t for t in r.json()["threads"]}
        assert by_id[7777]["title"] == "c021 [s62_c021] 冷気 FX task thread"
        assert by_id[8888]["title"] == ""

    def test_drawer_uses_title_and_messages_page_shows_detail_static(self):
        js = (_APP / "static" / "notif-client.js").read_text(encoding="utf-8")
        assert "_drawerThreadTitle" in js and "t.title" in js
        assert "_j.detail" in js and "取得失敗 HTTP ' + resp.status + (_why" in js
        page = (_APP / "templates" / "messages.html").read_text(encoding="utf-8")
        assert "_j.detail" in page and "メッセージ取得失敗 HTTP ' + resp.status + (_why" in page


# ═══════════ 症状2: メッセージ取得の失敗を原因別に ═══════════

def _status_err(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://calendar.invalid/api/dm/threads/96319865/messages")
    resp = httpx.Response(code, request=req, text=f"body {_SECRET_MARK}")
    return httpx.HTTPStatusError(f"{code} {_SECRET_MARK}", request=req, response=resp)


class _StubClient:
    def __init__(self, result=None, exc=None):
        self._result, self._exc = result, exc

    def get_dm_thread_messages(self, thread_id, actor_user_id=None):
        if self._exc is not None:
            raise self._exc
        return self._result


@pytest.fixture
def bff(monkeypatch):
    holder = {"client": _StubClient(result=[])}
    monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: holder["client"])
    app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(app) as c:
        c.holder = holder
        yield c
    app.dependency_overrides.clear()


def _get(bff_client, thread_id=96319865):
    return bff_client.get(f"/api/bff/dm/threads/{thread_id}/messages", headers=_auth_headers())


class TestMessagesFetchErrors:
    @pytest.mark.parametrize("exc,status,reason,kind", [
        (_status_err(403), 403, "参加者ではない", "calendar_403"),
        (_status_err(404), 404, "見つかりません", "calendar_404"),
        (_status_err(401), 502, "認証に失敗", "calendar_401"),
        (_status_err(500), 502, "内部エラー", "calendar_500"),
        (_status_err(503), 502, "内部エラー", "calendar_503"),
        (_status_err(504), 504, "時間切れ", "calendar_504"),
        (_status_err(422), 502, "受け付けませんでした", "calendar_422"),
        (httpx.ConnectError(f"refused {_SECRET_MARK}"), 502, "繋がりません", "calendar_unreachable"),
        (httpx.ReadTimeout(f"slow {_SECRET_MARK}"), 504, "時間切れ", "calendar_timeout"),
        (ValueError(f"Expecting value {_SECRET_MARK}"), 502, "JSON", "calendar_bad_json"),
        (RuntimeError(f"boom {_SECRET_MARK}"), 500, "想定外", "internal_error"),
    ], ids=["403", "404", "401", "500", "503", "504", "422", "connect", "timeout", "bad_json", "other"])
    def test_status_reason_and_log(self, bff, capsys, exc, status, reason, kind):
        bff.holder["client"] = _StubClient(exc=exc)
        r = _get(bff)
        assert r.status_code == status
        detail = r.json()["detail"]
        assert reason in detail
        assert isinstance(detail, str)
        assert _SECRET_MARK not in detail  # 応答本文・例外文は画面へ出さぬ
        err = capsys.readouterr().err
        assert "[dm_messages]" in err and "thread=96319865" in err and f"kind={kind}" in err
        assert type(exc).__name__ in err
        assert _SECRET_MARK not in err  # ログにもトークン・本文を出さぬ

    def test_log_carries_calendar_status(self, bff, capsys):
        bff.holder["client"] = _StubClient(exc=_status_err(403))
        _get(bff)
        assert "calendar_status=403" in capsys.readouterr().err

    def test_non_list_payload_is_502_not_a_screen_exception(self, bff, capsys):
        bff.holder["client"] = _StubClient(result={"detail": "x"})
        r = _get(bff)
        assert r.status_code == 502
        assert "想定外" in r.json()["detail"]
        assert "kind=calendar_bad_payload" in capsys.readouterr().err

    def test_success_unchanged(self, bff, capsys):
        msgs = [{"id": 1, "thread_id": 9, "sender_id": 42, "body": "こんにちは", "created_at": "2026-11-30T10:00:00"}]
        bff.holder["client"] = _StubClient(result=msgs)
        r = _get(bff, 9)
        assert r.status_code == 200 and r.json() == msgs
        assert r.headers["X-Actor-User-Id"] == "42"
        assert capsys.readouterr().err == ""  # 成功時はログを出さぬ

    def test_success_empty_and_none_stay_empty_list(self, bff):
        for result in ([], None):
            bff.holder["client"] = _StubClient(result=result)
            r = _get(bff, 9)
            assert r.status_code == 200 and r.json() == []

    def test_client_without_method_still_returns_empty_list(self, bff, monkeypatch):
        monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: object())
        r = _get(bff, 9)
        assert r.status_code == 200 and r.json() == []


# ═══════════ 症状2: アダプタ(401 でトークン再取得・例外の素通し) ═══════════

class _Resp:
    def __init__(self, code, payload=None, bad_json=False):
        self.status_code = code
        self._payload, self._bad = payload, bad_json
        self.request = httpx.Request("GET", "http://calendar.invalid/x")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "err", request=self.request, response=httpx.Response(self.status_code, request=self.request))

    def json(self):
        if self._bad:
            raise ValueError("Expecting value")
        return self._payload


@pytest.fixture
def cal_client(monkeypatch):
    monkeypatch.delenv("CALENDAR_MOCK", raising=False)
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://calendar.invalid")
    from app.adapters.calendar_client import CalendarClient
    c = CalendarClient()
    tokens = iter(["tok-old", "tok-new", "tok-newer"])
    calls = {"token": 0, "req": []}

    def _tok():
        calls["token"] += 1
        return next(tokens)
    monkeypatch.setattr(c, "_get_admin_token", _tok)
    c._calls = calls
    return c


class TestAdapterGetDmThreadMessages:
    def test_401_refetches_token_once_and_succeeds(self, cal_client, monkeypatch):
        seq = iter([_Resp(401), _Resp(200, [{"id": 1}])])
        sent = []

        def _req(method, url, **kw):
            sent.append((method, url, kw["headers"]["Authorization"], kw.get("timeout")))
            return next(seq)
        monkeypatch.setattr(httpx, "request", _req)
        assert cal_client.get_dm_thread_messages(96319865, actor_user_id="42") == [{"id": 1}]
        assert [s[2] for s in sent] == ["Bearer tok-old", "Bearer tok-new"]  # 取り直した token で再試行
        assert all(s[1].endswith("/api/dm/threads/96319865/messages") and s[3] == 10.0 for s in sent)
        assert cal_client._calls["token"] == 2

    def test_persistent_401_raises_status_error_after_single_retry(self, cal_client, monkeypatch):
        n = {"c": 0}

        def _req(method, url, **kw):
            n["c"] += 1
            return _Resp(401)
        monkeypatch.setattr(httpx, "request", _req)
        with pytest.raises(httpx.HTTPStatusError):
            cal_client.get_dm_thread_messages(1)
        assert n["c"] == 2

    @pytest.mark.parametrize("code", [403, 404, 500])
    def test_other_errors_propagate_without_retry(self, cal_client, monkeypatch, code):
        n = {"c": 0}

        def _req(method, url, **kw):
            n["c"] += 1
            return _Resp(code)
        monkeypatch.setattr(httpx, "request", _req)
        with pytest.raises(httpx.HTTPStatusError) as ei:
            cal_client.get_dm_thread_messages(1)
        assert ei.value.response.status_code == code and n["c"] == 1

    def test_bad_json_and_transport_errors_propagate(self, cal_client, monkeypatch):
        monkeypatch.setattr(httpx, "request", lambda m, u, **kw: _Resp(200, bad_json=True))
        with pytest.raises(ValueError):
            cal_client.get_dm_thread_messages(1)

        def _timeout(m, u, **kw):
            raise httpx.ReadTimeout("slow")
        monkeypatch.setattr(httpx, "request", _timeout)
        with pytest.raises(httpx.ReadTimeout):
            cal_client.get_dm_thread_messages(1)

    def test_admin_token_fallback_is_logged_without_secrets(self, monkeypatch, capsys):
        monkeypatch.delenv("CALENDAR_MOCK", raising=False)
        from app.adapters.calendar_client import CalendarClient
        c = CalendarClient()

        def _fail():
            raise RuntimeError(f"auth failed {_SECRET_MARK}")
        monkeypatch.setattr(c, "_get_admin_token", _fail)
        h1 = c._headers("42")
        h2 = c._headers("42")  # 60秒内の2回目は重ねて出さぬ
        assert h1["Authorization"].startswith("Bearer ") and h2["X-Actor-User-Id"] == "42"
        err = capsys.readouterr().err
        assert err.count("admin token unavailable") == 1
        assert "RuntimeError" in err and _SECRET_MARK not in err and c.m2m_token not in err
