"""cmd_401 (subtask_401a): カット(SHOT)一括承認の口 POST /api/bff/shots/{id}/approve を
『呼ばれたら断る』形へ改めた件の試験。

  (a) 一括承認の口が 410 と分かる文言を返す(権限の如何を問わず・body の如何を問わず)
  (b) Calendar を呼ばぬ(get_calendar_client 自体を偽物へ差し替え、post_shot_approve も
      他の書込も一度も呼ばれぬことを確かめる。実 Calendar へは決して書かぬ)
  (c) タスク単位の承認 POST /api/bff/qc/approve は従来どおり(director は 200・無権限は 403)

★隔離: bff_write.get_calendar_client を MagicMock へ差し替えるので実 Calendar へは出ぬ。
  (app/main.py の load_dotenv(override=True) がシェル環境変数を無効化する点は
   memory feedback_score_env_override_breaks_test_isolation 参照。環境変数に頼らず
   モジュール属性を patch する)
"""
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id, get_db
from app.main import app
from app.routers import bff_write as _bff_write_module

app.include_router(_bff_write_module.router)

_SECRET = "test_secret_key_32bytes_minimum!"
_RESOLVED_ACTOR_ID = "42"
_MSG = "カット一括承認は廃止されました。タスク単位で承認してください"


def _make_token(sub: str = "sato@studio.jp") -> str:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return jwt.encode({"sub": sub, "exp": exp}, _SECRET, algorithm="HS256")


def _db_override():
    yield MagicMock()


@pytest.fixture(autouse=True)
def patch_jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_actor_id] = lambda: _RESOLVED_ACTOR_ID
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {_make_token()}"}


class TestBulkApproveRefused:
    def test_refused_with_410_and_message(self, client):
        """(a) 拒否コードと文言"""
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            MockClient.return_value = MagicMock()
            resp = client.post("/api/bff/shots/1/approve", json={}, headers=_auth_headers())
        assert resp.status_code == 410
        data = resp.json()
        assert data["ok"] is False
        assert data["error"] == _MSG
        assert data["detail"] == _MSG

    def test_refused_regardless_of_body_and_shot_id(self, client):
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            MockClient.return_value = MagicMock()
            r1 = client.post("/api/bff/shots/999/approve", json={"status": "ap"}, headers=_auth_headers())
            r2 = client.post("/api/bff/shots/7/approve", headers=_auth_headers())
        assert r1.status_code == 410
        assert r2.status_code == 410

    def test_calendar_never_called(self, client):
        """(b) Calendar へ中継せぬ(偽物を差し込み、何も呼ばれぬことを確かめる)"""
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            MockClient.return_value = mock_inst
            resp = client.post("/api/bff/shots/1/approve", json={"x": 1}, headers=_auth_headers())
        assert resp.status_code == 410
        mock_inst.post_shot_approve.assert_not_called()
        assert mock_inst.method_calls == []  # 他の Calendar 呼出も一切なし

    def test_no_auth_still_401(self):
        """認証なしは従来どおり 401(口の前の認証は残す)"""
        app.dependency_overrides[get_db] = _db_override
        try:
            with TestClient(app) as c:
                resp = c.post("/api/bff/shots/1/approve", json={})
        finally:
            app.dependency_overrides.clear()
        assert resp.status_code == 401


class TestTaskApproveUnchanged:
    def test_director_task_approve_200(self, client):
        """(c) タスク単位の承認は従来どおり(director は 200・patch_task が呼ばれる)"""
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.get_my_dm_threads.return_value = []
            mock_inst.patch_task.return_value = {}
            mock_inst.get_task.return_value = {"project_id": 33}
            mock_inst.get_project_roles.return_value = {"director": int(_RESOLVED_ACTOR_ID)}
            MockClient.return_value = mock_inst
            resp = client.post(
                "/api/bff/qc/approve",
                json={"shot_id": 5, "task_id": 10, "comment": ""},
                headers=_auth_headers(),
            )
        assert resp.status_code == 200
        mock_inst.patch_task.assert_called_once_with(10, {"status": "ap"}, actor_user_id=_RESOLVED_ACTOR_ID)

    def test_unauthorized_task_approve_403(self, client, monkeypatch):
        monkeypatch.setattr("app.routers.bff_write.is_qc_delegated", lambda *a, **k: False)
        with patch("app.routers.bff_write.get_calendar_client") as MockClient:
            mock_inst = MagicMock()
            mock_inst.get_my_dm_threads.return_value = []
            MockClient.return_value = mock_inst
            resp = client.post(
                "/api/bff/qc/approve",
                json={"shot_id": 5, "task_id": 10, "comment": ""},
                headers=_auth_headers(),
            )
        assert resp.status_code == 403
        mock_inst.patch_task.assert_not_called()
