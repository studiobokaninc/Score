"""cmd_382 (2026-11-25): QC 承認で Calendar への ap 書込が失敗しても成功と返していた不具合の是正試験。

従来 post_qc_approve_bff は patch_task の例外を except: pass で握りつぶし、Calendar に
ap が書けていないのに ok:true・承認通知(スレッド/Push/SSE)を返していた。
是正後: 書込失敗は HTTP エラー(detail=日本語の理由)で返し、承認通知は飛ばさない。
成功時の返り値・通知は従来と同じ。
★全て偽 Calendar クライアント(MagicMock)で完結。実 Calendar/実 DB には触れない。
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
_ACTOR = "42"


def _auth_headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    tok = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


def _db_override():
    yield MagicMock()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    # 判定権限ゲートは通す(本試験の関心は ap 書込の成否)
    monkeypatch.setattr(
        "app.routers.bff_write.get_actor_project_role",
        lambda actor_id, project_id, client=None: "director",
    )


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_actor_id] = lambda: _ACTOR
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _fake_calendar(**kw):
    inst = MagicMock()
    inst.get_tasks.return_value = []
    inst.get_my_dm_threads.return_value = []
    inst.patch_task.return_value = {}
    inst.get_shot_detail.return_value = {"shotID": "SH010", "seqID": "SEQ01", "project_id": 33}
    inst.get_task.return_value = {"project_id": 33, "type": "Comp"}
    inst.get_project.return_value = {"name": "PRJ"}
    inst.get_assets_by_task.return_value = []
    for k, v in kw.items():
        setattr(inst, k, v)
    return inst


def _post(client, inst, body):
    with patch("app.routers.bff_write.get_calendar_client", return_value=inst), \
         patch("app.routers.bff_write._notify_thread") as notify, \
         patch("app.routers.bff_write._resolve_notify_participants") as resolve:
        resolve.return_value = ([1, 2], 1)
        notify.return_value = (99, {"sent": 1, "failed": 0, "details": []}, {"delivered": 1, "skipped_no_listener": 0})
        resp = client.post("/api/bff/qc/approve", json=body, headers=_auth_headers())
    return resp, notify, resolve


class TestApproveWriteFailure:
    def test_patch_task_raises_returns_502_and_no_notify(self, client):
        inst = _fake_calendar()
        inst.patch_task.side_effect = RuntimeError("calendar down")
        resp, notify, resolve = _post(client, inst, {"shot_id": 5, "task_id": 10})
        assert resp.status_code == 502
        assert "承認" in resp.json()["detail"] and "失敗" in resp.json()["detail"]
        notify.assert_not_called()
        resolve.assert_not_called()

    def test_patch_task_returns_ok_false_is_failure(self, client):
        inst = _fake_calendar()
        inst.patch_task.return_value = {"ok": False, "reason": "rejected"}
        resp, notify, _ = _post(client, inst, {"shot_id": 5, "task_id": 10})
        assert resp.status_code == 502
        assert "rejected" in resp.json()["detail"]
        notify.assert_not_called()

    def test_client_without_patch_task_is_not_silent_success(self, client):
        inst = _fake_calendar()
        del inst.patch_task  # MagicMock: 属性削除で hasattr が False になる
        resp, notify, _ = _post(client, inst, {"shot_id": 5, "task_id": 10})
        assert resp.status_code == 501
        notify.assert_not_called()

    def test_unresolved_task_id_is_not_silent_success(self, client):
        # task_id 指定なし・shot 内に qc タスクも無い → 自動選択でも解けない
        inst = _fake_calendar()
        inst.get_tasks.return_value = [{"id": 7, "status": "wip"}]
        with patch("app.routers.bff_write._require_qc_judge_authority"):
            resp, notify, _ = _post(client, inst, {"shot_id": 5})
        assert resp.status_code == 400
        assert "task_id" in resp.json()["detail"]
        inst.patch_task.assert_not_called()
        notify.assert_not_called()

    def test_invalid_task_id_is_400(self, client):
        inst = _fake_calendar()
        with patch("app.routers.bff_write._require_qc_judge_authority"):
            resp, notify, _ = _post(client, inst, {"shot_id": 5, "task_id": "abc"})
        assert resp.status_code == 400
        notify.assert_not_called()


class TestApproveWriteSuccessUnchanged:
    def test_success_returns_ok_and_notifies(self, client):
        inst = _fake_calendar()
        resp, notify, _ = _post(client, inst, {"shot_id": 5, "task_id": 10, "comment": "OK"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["task_id"] == 10 and body["shot_id"] == 5
        assert body["thread_notified"] is True
        inst.patch_task.assert_called_once_with(10, {"status": "ap"}, actor_user_id=_ACTOR)
        notify.assert_called_once()

    def test_auto_select_first_qc_task_still_works(self, client):
        # 殿未決の「task_id 無し→最初の qc タスクを自動選択」は今回据え置き(挙動不変)
        inst = _fake_calendar()
        inst.get_tasks.return_value = [{"id": 3, "status": "wip"}, {"id": 8, "status": "qc"}, {"id": 9, "status": "qc"}]
        resp, notify, _ = _post(client, inst, {"shot_id": 5})
        assert resp.status_code == 200
        assert resp.json()["task_id"] == 8
        inst.patch_task.assert_called_once_with(8, {"status": "ap"}, actor_user_id=_ACTOR)
