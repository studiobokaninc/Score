"""cmd_393 (2026-11-30・殿御裁可A) 回帰試験: 担当者が Calendar のスレッドを開くと 403 になる件の直し。
  (1) 作成時に担当者を必ず participant_ids へ含める(取れぬ時はログに残し作成は続く)
  (2) 403 かつ操作者がそのタスクの関係者(担当者/同カット担当者/案件の PM・Director・Lead)なら、
      当人のみを参加者へ足して 1 回だけ読み直す。関係者以外・1 対 1 符号化スレッド・403 以外は従来どおり。
★本ファイルは Calendar を一切呼ばぬ(get_calendar_client を偽クライアントへ差し替え・httpx 送信口は全て ConnectError)。"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.main import app

_SECRET = "test_secret_key_32bytes_minimum!"
_SECRET_MARK = "SECRET-BODY-TOKEN-XYZ"
THREAD = 96319865     # >= 10000000 (Calendar 採番のタスクスレッド)
TASK = 4178
ME = 42               # 操作者(殿)


def _auth():
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"Authorization": "Bearer " + jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")}


@pytest.fixture(autouse=True)
def _jwt(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)


@pytest.fixture
def db(monkeypatch, tmp_path):
    from app.database import Base
    import app.models  # noqa: F401
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    fac = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    monkeypatch.setattr("app.helpers.task_threads.SessionLocal", fac)
    monkeypatch.setattr("app.helpers.task_threads._COLLISION_LOG_PATH", tmp_path / "c.jsonl")
    return fac


@pytest.fixture(autouse=True)
def _no_net(monkeypatch):
    def _boom(*a, **k):
        raise httpx.ConnectError("blocked by test (no Calendar network)")
    for n in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, n, _boom)


def _seed(fac, task_id=TASK, thread_id=THREAD):
    from app.models import TaskThread
    d = fac()
    try:
        d.add(TaskThread(task_id=str(task_id), thread_id=str(thread_id), title="x"))
        d.commit()
    finally:
        d.close()


def _status_err(code, op="GET"):
    req = httpx.Request(op, "http://calendar.invalid/x")
    return httpx.HTTPStatusError(f"{code} {_SECRET_MARK}", request=req,
                                 response=httpx.Response(code, request=req, text=_SECRET_MARK))


class FakeCal:
    """403 は『操作者が参加者に足されるまで』返す偽 Calendar。"""
    def __init__(self, task=None, roles=None, siblings=None, read_exc=None, add_exc=None, add_resp=None):
        self.task = {"id": TASK, "project_id": 80, "shot_id": 500, "assigned_to": ME} if task is None else task
        self.roles = roles or {}
        self.siblings = siblings or []
        self.read_exc, self.add_exc = read_exc, add_exc
        self.add_resp = {"added": True} if add_resp is None else add_resp
        self.participants = set()
        self.reads = 0
        self.read_actors = []   # cmd_420: 各読みの actor_user_id(None=管理者 JWT のみの再試行)
        self.adds = []
        self.created = []

    def get_dm_thread_messages(self, thread_id, actor_user_id=None):
        self.reads += 1
        self.read_actors.append(actor_user_id)
        if self.read_exc is not None:
            raise self.read_exc
        if actor_user_id is None:
            # cmd_420: 管理者 JWT のみの読み。本ファイルの偽 Calendar は参加者外の管理者も 403(再試行は救わぬ)。
            # 成功側の再試行は test_cmd420_admin_thread_read.py が担う(重複させぬ)。
            raise _status_err(403)
        if int(actor_user_id) not in self.participants:
            raise _status_err(403)
        return [{"id": 1, "body": "hello"}]

    def post_dm_thread_participant(self, thread_id, user_id, actor_user_id=None):
        self.adds.append((thread_id, user_id, actor_user_id))
        if self.add_exc is not None:
            raise self.add_exc
        self.participants.add(int(user_id))
        return self.add_resp

    def get_task(self, task_id, actor_user_id=None):
        return self.task

    def get_project_roles(self, pid, actor_user_id=None):
        return self.roles

    def get_tasks(self, shot_id, actor_user_id=None):
        return self.siblings

    def post_dm_thread(self, participant_ids, task_id=None, actor_user_id=None):
        self.created.append(list(participant_ids))
        return {"thread_id": THREAD}


@pytest.fixture
def bff(monkeypatch, db):
    holder = {"c": FakeCal()}
    monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: holder["c"])
    # cmd_420: 管理者の再試行(reads==2)は操作者が admin の時だけ走る。役職を自ら固定し、
    # 共有の模擬状態ファイル(/tmp/score_mock_state.yaml)に頼らぬ。
    monkeypatch.setattr("app.deps.get_actor_role", lambda _a: "admin")
    app.dependency_overrides[get_actor_id] = lambda: str(ME)
    with TestClient(app) as c:
        c.h = holder
        yield c
    app.dependency_overrides.clear()


def _get(c, thread_id=THREAD):
    return c.get(f"/api/bff/dm/threads/{thread_id}/messages", headers=_auth())


# ═══════════ (1) 作成時に担当者を含める ═══════════

class TestCreateIncludesAssignee:
    def test_a_assignee_is_added_to_participant_ids(self, db):
        from app.helpers.task_threads import get_or_create_task_thread
        cal = FakeCal(task={"id": TASK, "assigned_to": 77})
        get_or_create_task_thread(cal, "42", TASK, [42, 52])
        assert cal.created == [[42, 52, 77]]

    @pytest.mark.parametrize("task", [
        {"assignee_id": 77}, {"assignee": 77}, {"assignee": {"id": 77}}, {"assignees": [{"id": 77}]},
        {"assigned_to": "77"},
    ])
    def test_a_alias_keys_are_picked(self, db, task):
        from app.helpers.task_threads import get_or_create_task_thread
        cal = FakeCal(task=task)
        get_or_create_task_thread(cal, "42", TASK, [42, 52])
        assert cal.created == [[42, 52, 77]]

    def test_a_already_included_is_not_duplicated(self, db):
        from app.helpers.task_threads import get_or_create_task_thread
        cal = FakeCal(task={"assigned_to": 52})
        get_or_create_task_thread(cal, "42", TASK, [42, 52])
        assert cal.created == [[42, 52]]

    def test_a_resolve_notify_participants_includes_assignee_alias(self):
        from app.routers.bff_write import _resolve_notify_participants
        cal = FakeCal(task={"assignee": {"id": 77}})
        parts, _ = _resolve_notify_participants(cal, "42", pid=80, task_id=TASK)
        assert 77 in parts

    def test_b_lookup_failure_is_logged_and_creation_continues(self, db, capsys):
        from app.helpers.task_threads import get_or_create_task_thread

        class Boom(FakeCal):
            def get_task(self, *a, **k):
                raise RuntimeError(_SECRET_MARK)
        cal = Boom()
        tid = get_or_create_task_thread(cal, "42", TASK, [42, 52])
        assert tid == THREAD and cal.created == [[42, 52]]
        err = capsys.readouterr().err
        assert "assignee lookup failed" in err and "RuntimeError" in err and _SECRET_MARK not in err

    def test_b_resolve_notify_participants_logs_instead_of_silent_pass(self, capsys):
        from app.routers.bff_write import _resolve_notify_participants

        class Boom(FakeCal):
            def get_task(self, *a, **k):
                raise RuntimeError("x")
        parts, _ = _resolve_notify_participants(Boom(), "42", pid=None, task_id=TASK)
        assert 42 in parts
        assert "assignee lookup failed" in capsys.readouterr().err

    def test_existing_thread_is_reused_without_lookup(self, db):
        from app.helpers.task_threads import get_or_create_task_thread
        _seed(db)
        cal = FakeCal(task={"assigned_to": 77})
        assert get_or_create_task_thread(cal, "42", TASK, [42, 52]) == THREAD
        assert cal.created == []


# ═══════════ (2) 403 → 関係者なら当人を足して読み直す ═══════════

class TestSelfHeal:
    def test_c_assignee_403_adds_self_and_rereads(self, bff, db, capsys):
        _seed(db)
        r = _get(bff)
        assert r.status_code == 200 and r.json() == [{"id": 1, "body": "hello"}]
        cal = bff.h["c"]
        assert cal.adds == [(THREAD, ME, None)] and cal.reads == 2
        err = capsys.readouterr().err
        assert "[dm_self_heal] added" in err and f"actor={ME}" in err and f"thread={THREAD}" in err and f"task={TASK}" in err
        assert _SECRET_MARK not in err and "hello" not in err

    @pytest.mark.parametrize("role", ["pm", "director", "lead", "lighting_lead"])
    def test_d_project_role_holders(self, bff, db, role):
        _seed(db)
        bff.h["c"] = FakeCal(task={"id": TASK, "project_id": 80, "shot_id": 500, "assigned_to": 99}, roles={role: ME})
        assert _get(bff).status_code == 200
        assert bff.h["c"].adds == [(THREAD, ME, None)]

    def test_d_same_cut_assignee(self, bff, db):
        _seed(db)
        from app.adapters.dto import CalendarTask
        sib = [CalendarTask(task_id=1, shot_id=500, type="FX", assignee_id=ME, status="wip")]
        bff.h["c"] = FakeCal(task={"id": TASK, "project_id": 80, "shot_id": 500, "assigned_to": 99}, siblings=sib)
        assert _get(bff).status_code == 200
        assert bff.h["c"].adds == [(THREAD, ME, None)]

    def test_e_unrelated_user_stays_403_with_reason_and_nothing_added(self, bff, db, capsys):
        _seed(db)
        bff.h["c"] = FakeCal(task={"id": TASK, "project_id": 80, "shot_id": 500, "assigned_to": 99},
                             roles={"pm": 1, "director": 2, "lead": 3},
                             siblings=[{"assigned_to": 98}])
        r = _get(bff)
        assert r.status_code == 403 and "参加者ではない可能性" in r.json()["detail"]
        # cmd_420: 1 回目=actor 付き 403・2 回目=管理者の再試行(actor 無し・読むだけ)も 403。書込なし。
        assert bff.h["c"].adds == [] and bff.h["c"].reads == 2
        assert bff.h["c"].read_actors == [str(ME), None]
        assert "not_stakeholder" in capsys.readouterr().err

    def test_e_unverifiable_task_is_not_stakeholder(self, bff, db):
        _seed(db)
        bff.h["c"] = FakeCal(task={})
        assert _get(bff).status_code == 403 and bff.h["c"].adds == []

    def test_e_thread_without_task_is_not_healed(self, bff):
        # 台帳に無い thread(=どのタスクか不明)は足さぬ
        assert _get(bff).status_code == 403 and bff.h["c"].adds == []

    def test_f_encoded_pair_thread_is_excluded(self, bff, db):
        _seed(db, thread_id=420043)
        r = _get(bff, thread_id=420043)
        assert r.status_code == 403 and bff.h["c"].adds == [] and bff.h["c"].reads == 1

    def test_f_boundary_just_below_and_at_threshold(self, bff, db):
        _seed(db, task_id=1, thread_id=9999999)
        assert _get(bff, thread_id=9999999).status_code == 403 and bff.h["c"].adds == []
        _seed(db, task_id=2, thread_id=10000000)
        assert _get(bff, thread_id=10000000).status_code == 200 and len(bff.h["c"].adds) == 1

    @pytest.mark.parametrize("code,reason_part", [
        (403, "Calendar 403"), (500, "Calendar 500"), (404, "Calendar 404")])
    def test_g_add_api_http_failure_shows_reason_and_logs(self, bff, db, capsys, code, reason_part):
        _seed(db)
        bff.h["c"] = FakeCal(add_exc=_status_err(code, "POST"))
        r = _get(bff)
        detail = r.json()["detail"]
        assert detail.startswith("参加者への自動追加に失敗しました") and reason_part in detail
        assert r.status_code == {403: 403, 500: 502, 404: 404}[code]
        # cmd_420: 追加失敗後に管理者の再試行(actor 無し)が 1 回走る。追加の試みは 1 回のみ(再試行は書かぬ)。
        assert bff.h["c"].reads == 2 and len(bff.h["c"].adds) == 1
        assert bff.h["c"].read_actors == [str(ME), None]
        err = capsys.readouterr().err
        assert "self_heal=add_failed" in err and f"calendar_status={code}" in err and _SECRET_MARK not in err
        assert _SECRET_MARK not in r.text

    @pytest.mark.parametrize("exc,status", [
        (httpx.ConnectError("x " + _SECRET_MARK), 502), (httpx.ReadTimeout("x " + _SECRET_MARK), 504)])
    def test_g_add_api_unreachable_or_timeout(self, bff, db, exc, status):
        _seed(db)
        bff.h["c"] = FakeCal(add_exc=exc)
        r = _get(bff)
        assert r.status_code == status and r.json()["detail"].startswith("参加者への自動追加に失敗しました")
        assert _SECRET_MARK not in r.text

    def test_h_added_false_still_rereads_and_only_once(self, bff, db):
        _seed(db)
        bff.h["c"] = FakeCal(add_resp={"added": False})
        # 既に参加者の扱いだが偽 Calendar は足されるまで 403 を返す=読み直し成功
        assert _get(bff).status_code == 200
        assert len(bff.h["c"].adds) == 1 and bff.h["c"].reads == 2

    def test_h_still_403_after_add_does_not_loop(self, bff, db):
        _seed(db)

        class Stubborn(FakeCal):
            def post_dm_thread_participant(self, *a, **k):
                self.adds.append(a)
                return {"added": False}   # 足したのに 403 のまま
        bff.h["c"] = Stubborn()
        r = _get(bff)
        assert r.status_code == 403 and len(bff.h["c"].adds) == 1 and bff.h["c"].reads == 2

    @pytest.mark.parametrize("code", [401, 404, 500, 502, 504])
    def test_i_non_403_never_adds(self, bff, db, code):
        _seed(db)
        bff.h["c"] = FakeCal(read_exc=_status_err(code))
        _get(bff)
        assert bff.h["c"].adds == [] and bff.h["c"].reads == 1

    def test_i_network_error_never_adds(self, bff, db):
        _seed(db)
        bff.h["c"] = FakeCal(read_exc=httpx.ConnectError("x"))
        assert _get(bff).status_code == 502 and bff.h["c"].adds == []

    def test_success_path_unchanged(self, bff, db):
        bff.h["c"].participants.add(ME)
        assert _get(bff).status_code == 200 and bff.h["c"].adds == [] and bff.h["c"].reads == 1

    def test_only_the_actor_is_added_never_someone_else(self, bff, db):
        _seed(db)
        bff.h["c"] = FakeCal(task={"id": TASK, "assigned_to": ME, "assignee_id": 77})
        _get(bff)
        assert [u for (_t, u, _a) in bff.h["c"].adds] == [ME]


# ═══════════ アダプタ(薄い関数) ═══════════

class TestAdapter:
    @pytest.fixture
    def cal(self, monkeypatch):
        monkeypatch.delenv("CALENDAR_MOCK", raising=False)
        monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://calendar.invalid")
        from app.adapters.calendar_client import CalendarClient
        c = CalendarClient()
        monkeypatch.setattr(c, "_get_admin_token", lambda: "tok")
        return c

    def test_post_participant_url_body_and_admin_credential(self, cal, monkeypatch):
        seen = {}

        class R:
            status_code = 200
            def raise_for_status(self): pass
            def json(self): return {"added": True}

        def _req(method, url, **kw):
            seen.update(method=method, url=url, **kw)
            return R()
        monkeypatch.setattr(httpx, "request", _req)
        assert cal.post_dm_thread_participant(THREAD, ME) == {"added": True}
        assert seen["method"] == "POST"
        assert seen["url"] == f"http://calendar.invalid/api/admin/score/dm/threads/{THREAD}/participants"
        assert seen["json"] == {"user_id": ME} and seen["headers"]["Authorization"] == "Bearer tok"

    def test_get_participants_url(self, cal, monkeypatch):
        seen = {}

        class R:
            status_code = 200
            def raise_for_status(self): pass
            def json(self): return [{"user_id": 1}]
        monkeypatch.setattr(httpx, "request", lambda m, u, **kw: (seen.update(m=m, u=u), R())[1])
        assert cal.get_dm_thread_participants(THREAD) == [{"user_id": 1}]
        assert seen["m"] == "GET" and seen["u"].endswith(f"/threads/{THREAD}/participants")

    def test_http_error_propagates(self, cal, monkeypatch):
        class R:
            status_code = 400
            request = httpx.Request("POST", "http://calendar.invalid/x")
            def raise_for_status(self):
                raise httpx.HTTPStatusError("e", request=self.request, response=httpx.Response(400, request=self.request))
        monkeypatch.setattr(httpx, "request", lambda *a, **k: R())
        with pytest.raises(httpx.HTTPStatusError):
            cal.post_dm_thread_participant(THREAD, ME)


class TestKnownTaskNoDoubleLookup:
    def test_known_task_is_used_without_get_task_call(self, db):
        from app.helpers.task_threads import get_or_create_task_thread

        class NoFetch(FakeCal):
            def get_task(self, *a, **k):
                raise AssertionError("get_task must not be called when known_task is given")
        cal = NoFetch()
        get_or_create_task_thread(cal, "42", TASK, [42, 52], known_task={"assigned_to": 77})
        assert cal.created == [[42, 52, 77]]
