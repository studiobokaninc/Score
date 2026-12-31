"""書込BFF 10EP テスト — calender_api_complete_list.md §8 実在EPのみ
10EP × 2ケース (valid_jwt / no_auth) = 20テスト + resolve関連テスト
"""
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id, get_db
from app.main import app
from app.routers import bff_write as _bff_write_module

# bff_write router は subtask_445s が main.py に結線するまでテスト用に登録
app.include_router(_bff_write_module.router)

_SECRET = "test_secret_key_32bytes_minimum!"
_MOCK_RESULT = {"ok": True}
_RESOLVED_ACTOR_ID = "42"


def _make_token(sub: str = "sato@studio.jp") -> str:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return jwt.encode({"sub": sub, "exp": exp}, _SECRET, algorithm="HS256")


def _db_override():
    mock_db = MagicMock()
    yield mock_db


def _mock_get_actor_id():
    return _RESOLVED_ACTOR_ID


@pytest.fixture(autouse=True)
def patch_jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)


@pytest.fixture(autouse=True)
def isolated_score_db(monkeypatch):
    """cmd_172 QC172B-2(本タスクsubtask_172cで発覚): 本物の score.db を汚さない
    よう、専用の in-memory SQLite に差し替える(test_cmd172_service_actor_
    override.py の isolated_audit_db・test_pages_routine.py の
    isolated_routine_db と同型)。★POST /api/bff/timecards/clock_out・
    POST /api/bff/routines は Depends(get_db) を使わず、関数内で都度
    `from app.database import SessionLocal` して直接書込むため、client
    fixtureのget_db差替え(_db_override)はこの書込経路には一切効かない
    (呼び出し時import=毎回app.database側の値を見るため、app.database.
    SessionLocal自体を差し替えれば足りる。app.deps等モジュールロード時に
    importを固定するモジュールはこの方式では効かない点が異なる)。
    (実DB汚染の実例: 本タスクの点検で timecard_logs id22-26・routine_logs
    id37-41 に本ファイルの試験由来と特定できる偽データ(user_id=42固定・
    raw_json='{"hours": 8}'・condition='good')が混入済みと判明した。ローカル
    score.db がroot所有でbokanユーザからは書込不可のため今回のテスト実行
    自体はエラーを内部で握り潰していたが、書込可能な環境では実際に混入する)。
    """
    from app.database import Base

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr("app.database.SessionLocal", TestSessionLocal)
    return TestSessionLocal


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_actor_id] = _mock_get_actor_id
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def client_no_auth():
    app.dependency_overrides[get_db] = _db_override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {_make_token()}"}


# ─── POST /api/bff/retakes ───────────────────────────────────────────────────

class TestBffWriteRetakes:
    def test_post_retakes_valid_jwt(self, client, monkeypatch):
        # cmd_141: post_retakes は判定権限アクター(director/pm/admin)限定のserver側gate新設済
        # cmd_167: role は系B(get_project_roles)で解決 (actor_id=42 を該当案件の director に)
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_retakes.return_value = _MOCK_RESULT
            mock_inst.get_shot_detail.return_value = {"project_id": 33}
            mock_inst.get_project_roles.return_value = {"director": int(_RESOLVED_ACTOR_ID)}
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/retakes", json={"shot_id": 1}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_retakes.assert_called_once()

    def test_post_retakes_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/retakes", json={"shot_id": 1})
        assert resp.status_code == 401


# ─── POST /api/bff/shots/{id}/approve ───────────────────────────────────────

class TestBffWriteShotApprove:
    def test_post_shot_approve_valid_jwt(self, client):
        # cmd_401: カット一括承認は廃止。410 で断り Calendar へは中継しない
        # (詳細は test_cmd401_bulk_approve_refused.py)
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_shot_approve.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/shots/1/approve", json={}, headers=_auth_headers())
        assert resp.status_code == 410
        mock_inst.post_shot_approve.assert_not_called()

    def test_post_shot_approve_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/shots/1/approve", json={})
        assert resp.status_code == 401


# ─── POST /api/bff/look_distributions ───────────────────────────────────────

class TestBffWriteLookDistributions:
    def test_post_look_distributions_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_look_distributions.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/look_distributions", json={"look_id": 5}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_look_distributions.assert_called_once()

    def test_post_look_distributions_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/look_distributions", json={"look_id": 5})
        assert resp.status_code == 401


# ─── POST /api/bff/timecards/clock_out ──────────────────────────────────────

class TestBffWriteTimecardClockOut:
    def test_post_timecard_clock_out_valid_jwt(self, client, isolated_score_db):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_timecard_clock_out.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/timecards/clock_out", json={"hours": 8}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_timecard_clock_out.assert_called_once()
        # QC172B-2: isolated_score_db への差替えが実際に効き、この付随書込
        # (app/routers/bff_write.py の TimecardLog 保存)がisolated DBへ着地
        # していること(=本物のscore.dbへは書き込まれていないこと)を確認する。
        from app.models import TimecardLog
        db = isolated_score_db()
        try:
            rows = db.query(TimecardLog).all()
        finally:
            db.close()
        assert len(rows) == 1
        assert rows[0].user_id == _RESOLVED_ACTOR_ID

    def test_post_timecard_clock_out_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/timecards/clock_out", json={"hours": 8})
        assert resp.status_code == 401


# ─── POST /api/bff/routines ─────────────────────────────────────────────────

class TestBffWriteRoutines:
    def test_post_routines_valid_jwt(self, client, isolated_score_db):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_routines.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/routines", json={"condition": "good"}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_routines.assert_called_once()
        # QC172B-2: isolated_score_db への差替えが実際に効き、この付随書込
        # (app/routers/bff_write.py の RoutineLog 保存)がisolated DBへ着地
        # していること(=本物のscore.dbへは書き込まれていないこと)を確認する。
        from app.models import RoutineLog
        db = isolated_score_db()
        try:
            rows = db.query(RoutineLog).all()
        finally:
            db.close()
        assert len(rows) == 1
        assert rows[0].user_id == _RESOLVED_ACTOR_ID

    def test_post_routines_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/routines", json={"condition": "good"})
        assert resp.status_code == 401


# ─── POST /api/bff/change_requests ──────────────────────────────────────────

class TestBffWriteChangeRequests:
    def test_post_change_requests_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_change_requests.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/change_requests", json={"reason": "delay"}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_change_requests.assert_called_once()

    def test_post_change_requests_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/change_requests", json={"reason": "delay"})
        assert resp.status_code == 401


# ─── POST /api/bff/troubles ─────────────────────────────────────────────────

class TestBffWriteTroubles:
    def test_post_troubles_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_troubles.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            # Lead が引けぬ時は送信先の指定が要る(指定なしは 400)
            resp = client.post("/api/bff/troubles", json={"description": "render error", "mentions": [2]}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_troubles.assert_called_once()

    def test_post_troubles_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/troubles", json={"description": "render error"})
        assert resp.status_code == 401


# ─── PATCH /api/bff/troubles/{id}/resolve ───────────────────────────────────

class TestBffWriteTroubleResolve:
    def test_patch_trouble_resolve_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.patch_trouble_resolve.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.patch("/api/bff/troubles/1/resolve", json={}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.patch_trouble_resolve.assert_called_once()

    def test_patch_trouble_resolve_no_auth(self, client_no_auth):
        resp = client_no_auth.patch("/api/bff/troubles/1/resolve", json={})
        assert resp.status_code == 401


# ─── POST /api/bff/messages ─────────────────────────────────────────────────

class TestBffWriteMessages:
    def test_post_messages_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.post_messages.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/messages", json={"text": "hello"}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.post_messages.assert_called_once()

    def test_post_messages_no_auth(self, client_no_auth):
        resp = client_no_auth.post("/api/bff/messages", json={"text": "hello"})
        assert resp.status_code == 401


# ─── PATCH /api/bff/notifications/{id}/read ─────────────────────────────────

class TestBffWriteNotificationRead:
    def test_patch_notification_read_valid_jwt(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.patch_notification_read.return_value = _MOCK_RESULT
            MockClient.return_value = mock_inst
            resp = client.patch("/api/bff/notifications/1/read", json={}, headers=_auth_headers())
        assert resp.status_code == 200
        mock_inst.patch_notification_read.assert_called_once()

    def test_patch_notification_read_no_auth(self, client_no_auth):
        resp = client_no_auth.patch("/api/bff/notifications/1/read", json={})
        assert resp.status_code == 401


# ─── PATCH /api/bff/tasks/{task_id} ──────────────────────────────────────────
# cmd_169b(d): Casper経由書込も本EPを共用するため、role/認可の検証は
# test_bff_write_qc_authz.py に集約済み (画面側と同一経路ゆえ区別不要)。
# 本クラスは無認証(401)のみを補う — get_actor_id を上書きしない real dependency
# 経由の 401 検証が test_bff_write_qc_authz.py 側には無かったための追加。

class TestBffWriteTaskPatchNoAuth:
    def test_patch_task_no_auth(self, client_no_auth):
        resp = client_no_auth.patch("/api/bff/tasks/10", json={"status": "wip"})
        assert resp.status_code == 401


# ─── resolve失敗(403) テスト ─────────────────────────────────────────────────

class TestBffWriteResolveFailure:
    def test_retakes_user_not_found_returns_403(self):
        from fastapi import HTTPException

        def _actor_id_not_found():
            raise HTTPException(status_code=403, detail="User not found in Calendar")

        app.dependency_overrides[get_db] = _db_override
        app.dependency_overrides[get_actor_id] = _actor_id_not_found
        with TestClient(app) as c:
            resp = c.post("/api/bff/retakes", json={"shot_id": 1}, headers={"Authorization": f"Bearer {_make_token()}"})
        app.dependency_overrides.clear()
        assert resp.status_code == 403
