"""cmd_424①②③ (subtask_424a)
 ① retake_view / director_retake_input のパンくず: 案件名・シーケンス名がリンク
 ② /shot/{id} のアセット履歴: 最新が先頭・最古が最後
 ③ /shot/{id} のショット情報の見出し: 最新の動画の最初のコマを背景に(無ければ従来のグラデ)
Calendar は必ず mock(実 Calendar へは触れぬ)。"""
import os
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.helpers import retake_store
from app.routers import pages_director, pages_shot

_SECRET = "test_secret_key_32bytes_minimum!"
_app = FastAPI()
_app.include_router(pages_shot.router)
_app.include_router(pages_director.router)


def _headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    tok = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def _secret(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    # 接続先を試験自身が塞ぐ（実 Calendar へ向かう穴を作らぬ）
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    monkeypatch.setattr(retake_store, "REFS_ROOT", tmp_path)
    monkeypatch.setattr(retake_store, "LEGACY_ROOT", tmp_path / "_no_legacy")


@pytest.fixture()
def client():
    _app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(_app) as c:
        yield c
    _app.dependency_overrides.clear()


def _a(i, ver, fname, created):
    return {"id": i, "shot_id": 1, "task_id": 7, "version": ver,
            "file_path": f"a/shot_1_task_7_{ver}_{fname}", "created_by": 1,
            "created_at": created, "status": "submitted"}


def _setup_shot(monkeypatch, assets):
    from app.adapters import calendar_client as cc
    from app.adapters.dto import CalendarShot
    shot = CalendarShot(shot_id=1, project_id=33, name="c023", status="in_progress",
                        shot_code="c023", seq_code="SQ001")
    monkeypatch.setattr(cc.CalendarClient, "get_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shot", lambda self, *a, **kw: shot)
    monkeypatch.setattr(cc.CalendarClient, "get_shot_detail", lambda self, *a, **kw: {"asset_list": list(assets)})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr("app.routers.pages_shot.resolve_project_name", lambda pid, uid, **kw: "P")


# ---------- ② 並び ----------
def test_asset_history_newest_first(client, monkeypatch):
    # Calendar は古い順で返す想定
    _setup_shot(monkeypatch, [
        _a(1, "v001", "old.mov", "2026-12-01T10:00:00"),
        _a(2, "v002", "mid.mov", "2026-12-05T10:00:00"),
        _a(3, "v003", "new.mov", "2026-12-10T10:00:00"),
    ])
    html = client.get("/shot/1", headers=_headers()).text
    grid = html[html.index('id="asset-history-grid"'):]
    order = [m for m in re.findall(r"(v00[123])</span>\s*<span class=\"text-xs bg-emerald", grid)]
    assert order == ["v003", "v002", "v001"]


def test_asset_history_same_time_uses_id_desc(client, monkeypatch):
    _setup_shot(monkeypatch, [
        _a(1, "v001", "a.mov", "2026-12-01T10:00:00"),
        _a(2, "v002", "b.mov", "2026-12-01T10:00:00"),
    ])
    html = client.get("/shot/1", headers=_headers()).text
    grid = html[html.index('id="asset-history-grid"'):]
    assert grid.index("v002") < grid.index("v001")


def test_asset_history_keeps_count_and_latest_by_task(client, monkeypatch):
    _setup_shot(monkeypatch, [
        _a(1, "v001", "a.mov", "2026-12-01T10:00:00"),
        _a(2, "v002", "b.mov", "2026-12-02T10:00:00"),
    ])
    html = client.get("/shot/1", headers=_headers()).text
    assert "アセット履歴 (2 件)" in html
    assert "/qc/1?task_id=7&asset_id=2" in html and "/qc/1?task_id=7&asset_id=1" in html


# ---------- ③ 見出し背景 ----------
def test_header_uses_latest_video_first_frame(client, monkeypatch):
    _setup_shot(monkeypatch, [
        _a(1, "v001", "old.mp4", "2026-12-01T10:00:00"),
        _a(2, "v002", "shot.png", "2026-12-12T10:00:00"),   # 画像は対象外
        _a(3, "v003", "new.mov", "2026-12-10T10:00:00"),
    ])
    html = client.get("/shot/1", headers=_headers()).text
    m = re.search(r'id="shot-info-thumb" src="([^"]+)"', html)
    assert m, "見出しに動画サムネが出ておらぬ"
    assert "shot_1_task_7_v003_new.mov#t=0.1" in m.group(1)
    assert 'id="shot-info-overlay"' in html          # 文字を保つ暗い被せ
    assert "from-amber-200 via-rose-300 to-orange-400" in html  # 失敗時の戻り先グラデは残す


def test_header_keeps_gradient_without_video(client, monkeypatch):
    _setup_shot(monkeypatch, [_a(1, "v001", "only.png", "2026-12-01T10:00:00")])
    html = client.get("/shot/1", headers=_headers()).text
    assert 'id="shot-info-header"' in html
    assert 'id="shot-info-thumb"' not in html
    assert 'id="shot-info-overlay"' not in html
    assert "from-amber-200 via-rose-300 to-orange-400" in html


def test_header_keeps_gradient_without_assets(client, monkeypatch):
    _setup_shot(monkeypatch, [])
    html = client.get("/shot/1", headers=_headers()).text
    assert 'id="shot-info-thumb"' not in html


# ---------- ① パンくず ----------
def _mock_cal():
    from app.adapters.dto import CalendarShot
    m = MagicMock()
    m.get_me.return_value = None
    m.get_shot.return_value = CalendarShot(shot_id=7, project_id=80, name="c023", status="in_progress",
                                           shot_code="c023", seq_code="s62 c")
    m.get_project.return_value = {"name": "KDF"}
    m.get_task.return_value = {"project_id": 80, "name": "Comp"}
    m.get_tasks.return_value = []
    m.get_users.return_value = []
    m.get_assets_by_task.return_value = []
    m.get_shot_detail.return_value = {"asset_list": []}
    return m


def test_retake_view_breadcrumb_links(client, monkeypatch):
    monkeypatch.setattr("app.routers.pages_director.get_actor_project_role", lambda *a, **kw: "director")
    with patch("app.routers.pages_director.get_calendar_client", return_value=_mock_cal()):
        html = client.get("/retake_view/7/321", headers=_headers()).text
    assert re.search(r'<a id="bc-project" href="/project_detail/80"[^>]*>KDF</a>', html)
    assert re.search(r'<a id="bc-seq" href="/project_detail/80\?seq=s62%20c"[^>]*>s62 c</a>', html)


def test_retake_view_breadcrumb_plain_when_project_unknown(client, monkeypatch):
    monkeypatch.setattr("app.routers.pages_director.get_actor_project_role", lambda *a, **kw: "user")
    m = _mock_cal()
    m.get_shot.return_value = None
    m.get_task.return_value = {}
    with patch("app.routers.pages_director.get_calendar_client", return_value=m):
        html = client.get("/retake_view/7/321", headers=_headers()).text
    assert 'id="bc-project"' not in html and 'id="bc-seq"' not in html


def test_director_retake_input_breadcrumb_links(client, monkeypatch):
    monkeypatch.setattr("app.routers.pages_director.get_actor_project_role", lambda *a, **kw: "director")
    with patch("app.routers.pages_director.get_calendar_client", return_value=_mock_cal()):
        resp = client.get("/director_retake_input?shot_id=7&task_id=321", headers=_headers())
    assert resp.status_code == 200
    html = resp.text
    assert 'id="bc-project" href="/project_detail/80"' in html
    assert 'id="bc-seq" href="/project_detail/80?seq=s62%20c"' in html
