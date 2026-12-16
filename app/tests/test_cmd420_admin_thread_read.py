"""cmd_420 回帰試験: 管理者が参加者でなくともタスクスレッドを『読むだけ』(actor 無し再試行・書込なし)。
★Calendar は一切呼ばぬ(get_calendar_client を偽クライアントへ差替え・httpx 送信口は全て ConnectError)。"""
import os
from datetime import datetime, timedelta, timezone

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
THREAD = 96319865
TASK = 4178
ADMIN = 30
OUTSIDER_TASK = {"id": TASK, "project_id": 80, "shot_id": 500, "assigned_to": 99}


def _auth():
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"Authorization": "Bearer " + jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")}


@pytest.fixture(autouse=True)
def _jwt(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)


@pytest.fixture(autouse=True)
def _no_net(monkeypatch):
    def _boom(*a, **k):
        raise httpx.ConnectError("blocked by test")
    for n in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, n, _boom)


@pytest.fixture
def db(monkeypatch, tmp_path):
    from app.database import Base
    import app.models  # noqa: F401
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    fac = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    monkeypatch.setattr("app.helpers.task_threads.SessionLocal", fac)
    monkeypatch.setattr("app.helpers.task_threads._COLLISION_LOG_PATH", tmp_path / "c.jsonl")
    from app.models import TaskThread
    d = fac()
    d.add(TaskThread(task_id=str(TASK), thread_id=str(THREAD), title="x"))
    d.commit()
    d.close()
    return fac


def _err(code):
    req = httpx.Request("GET", "http://calendar.invalid/x")
    return httpx.HTTPStatusError(str(code), request=req, response=httpx.Response(code, request=req))


class FakeCal:
    """actor 付き読みは(first_ok でなければ)403。actor 無し読みは admin_read_ok / noactor_exc で決まる。書込系は記録。"""
    def __init__(self, admin_read_ok=True, noactor_exc=None, first_ok=False):
        self.admin_read_ok, self.noactor_exc, self.first_ok = admin_read_ok, noactor_exc, first_ok
        self.reads = []      # actor_user_id の列
        self.adds = []
        self.writes = []

    def get_dm_thread_messages(self, thread_id, actor_user_id=None):
        self.reads.append(actor_user_id)
        if actor_user_id is None:
            if self.noactor_exc is not None:
                raise self.noactor_exc
            if self.admin_read_ok:
                return [{"id": 1, "body": "hello"}]
            raise _err(403)
        if self.first_ok:
            return [{"id": 2, "body": "direct"}]
        raise _err(403)

    def post_dm_thread_participant(self, thread_id, user_id, actor_user_id=None):
        self.adds.append(user_id)
        return {"added": True}

    def post_dm_thread_read(self, *a, **k):
        self.writes.append("read")

    def post_dm(self, *a, **k):
        self.writes.append("post")

    def get_task(self, task_id, actor_user_id=None):
        return OUTSIDER_TASK

    def get_project_roles(self, pid, actor_user_id=None):
        return {}

    def get_tasks(self, shot_id, actor_user_id=None):
        return []


def _setup(monkeypatch, db, cal, role):
    monkeypatch.setattr("app.routers.bff_write.get_calendar_client", lambda: cal)
    if isinstance(role, Exception):
        def _r(_a):
            raise role
    else:
        def _r(_a):
            return role
    monkeypatch.setattr("app.deps.get_actor_role", _r)
    app.dependency_overrides[get_actor_id] = lambda: str(ADMIN)


def _get(c):
    return c.get(f"/api/bff/dm/threads/{THREAD}/messages", headers=_auth())


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_1_admin_403_then_noactor_retry_ok_no_participant_added(monkeypatch, db, client, capfd):
    cal = FakeCal()
    _setup(monkeypatch, db, cal, "admin")
    r = _get(client)
    assert r.status_code == 200 and r.json() == [{"id": 1, "body": "hello"}]
    assert cal.reads == [str(ADMIN), None]
    assert cal.adds == []
    assert "admin_read_fallback=used" in capfd.readouterr().err


def test_2_admin_retry_also_403_keeps_original_message(monkeypatch, db, client, capfd):
    cal = FakeCal(admin_read_ok=False)
    _setup(monkeypatch, db, cal, "admin")
    r = _get(client)
    assert r.status_code == 403
    assert "このスレッドを読む権限がありません" in r.json()["detail"]
    assert cal.adds == []
    assert "admin_read_fallback=failed" in capfd.readouterr().err


def test_2b_admin_retry_other_error_keeps_403_message(monkeypatch, db, client):
    cal = FakeCal(noactor_exc=_err(500))
    _setup(monkeypatch, db, cal, "admin")
    r = _get(client)
    assert r.status_code == 403 and "このスレッドを読む権限がありません" in r.json()["detail"]


def test_3_non_admin_403_no_retry(monkeypatch, db, client, capfd):
    cal = FakeCal()
    _setup(monkeypatch, db, cal, "user")
    r = _get(client)
    assert r.status_code == 403
    assert cal.reads == [str(ADMIN)]
    assert cal.adds == []
    assert "admin_read_fallback=not_needed" in capfd.readouterr().err


def test_4_admin_first_read_ok_no_retry(monkeypatch, db, client):
    cal = FakeCal(first_ok=True)
    _setup(monkeypatch, db, cal, "admin")
    r = _get(client)
    assert r.status_code == 200 and r.json() == [{"id": 2, "body": "direct"}]
    assert cal.reads == [str(ADMIN)]


def test_5_role_lookup_exception_treated_as_non_admin(monkeypatch, db, client):
    cal = FakeCal()
    _setup(monkeypatch, db, cal, RuntimeError("boom"))
    r = _get(client)
    assert r.status_code == 403
    assert cal.reads == [str(ADMIN)]


def _get_id(c, tid):
    return c.get(f"/api/bff/dm/threads/{tid}/messages", headers=_auth())


def test_7_admin_encoded_pair_thread_no_retry(monkeypatch, db, client, capfd):
    """QC420C-1 ①: 1 対 1 の符号化スレッド(< 10,000,000)は管理者でも再試行せず 403 のまま・reads は 1 回のみ。"""
    cal = FakeCal()
    _setup(monkeypatch, db, cal, "admin")
    r = _get_id(client, 9_999_999)
    assert r.status_code == 403
    assert cal.reads == [str(ADMIN)]
    assert cal.adds == [] and cal.writes == []
    assert "admin_read_fallback=not_task_thread" in capfd.readouterr().err


def test_8_admin_thread_not_in_task_threads_no_retry(monkeypatch, db, client, capfd):
    """QC420C-1 ②: task_threads に行の無いスレッド(>= 10,000,000)は管理者でも 403 のまま・再試行せず。"""
    cal = FakeCal()
    _setup(monkeypatch, db, cal, "admin")
    r = _get_id(client, THREAD + 1)  # 台帳に無い
    assert r.status_code == 403
    assert cal.reads == [str(ADMIN)]
    assert cal.adds == [] and cal.writes == []
    assert "admin_read_fallback=not_task_thread" in capfd.readouterr().err


def test_6_retry_is_get_only(monkeypatch, db, client):
    cal = FakeCal()
    _setup(monkeypatch, db, cal, "admin")
    assert _get(client).status_code == 200
    assert cal.adds == [] and cal.writes == []
