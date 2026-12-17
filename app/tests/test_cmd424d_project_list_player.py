"""cmd_424④ (subtask_424b): project_detail リスト表示 — 左半分=リスト・右半分=最新アセットのプレーヤー。

- 画面: 左右分割の枠(lg 以上で半々・狭い幅は縦積み)・プレーヤー枠・各カット箱の shot id 印
- 開閉: カットを開いた時だけ最新アセットを取りに行く(閉じる・全部展開では取らぬ)・既存の開閉は保つ
- 経路 GET /project_detail/{pid}/shot/{sid}/latest_asset: 最新の 1 件・画像/動画の別・無ければ found=false・
  非 member / 別案件は見せぬ・Calendar へは GET のみ
"""
import os
import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.main import app

_SECRET = "test_secret_key_32bytes_minimum!"


def _auth_headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    token = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def patch_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    # 接続先を試験自身が塞ぐ(未定のまま既定の本番 Calendar へ出ぬよう、到達不能な口へ向ける)
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")


@pytest.fixture()
def client():
    app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _task(tid, seq, shot):
    return {"id": tid, "name": f"t{tid}", "type": "other", "status": "wip",
            "shotID": shot, "seqID": seq, "assigned_to": None,
            "status_color": None, "status_label": None, "status_category": None}


class _Shot:
    def __init__(self, sid, code, seq):
        self.shot_id = sid
        self.id = sid
        self.shot_code = code
        self.seq_code = seq
        self.status = "in_progress"


def _patch_page(monkeypatch, tasks, shots):
    import app.adapters.calendar_client as cc
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "Score検証")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shots", lambda self, *a, **kw: shots)
    monkeypatch.setattr(cc.CalendarClient, "get_my_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: tasks)


def _page(client, monkeypatch):
    _patch_page(monkeypatch, [_task(1, "01_lookdev", "e0400"), _task(2, "01_lookdev", "e0500")],
                [_Shot(11, "e0400", "01_lookdev"), _Shot(12, "e0500", "01_lookdev")])
    resp = client.get("/project_detail/126", headers=_auth_headers())
    assert resp.status_code == 200
    return resp.text


class TestSplitLayout:
    def test_split_container_and_player_panel(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        assert 'id="pd-split"' in html
        assert 'id="pd-player-panel"' in html
        assert 'id="pd-player"' in html

    def test_list_is_left_half_and_player_right_half_on_wide(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        list_tag = re.search(r'<div id="pd-list" class="([^"]+)"', html).group(1)
        panel_tag = re.search(r'<aside id="pd-player-panel" class="([^"]+)"', html).group(1)
        assert "lg:w-1/2" in list_tag and "w-full" in list_tag
        assert "lg:w-1/2" in panel_tag and "w-full" in panel_tag
        # 左=リスト・右=プレーヤー(広い幅では横並び)・狭い幅は縦積み(プレーヤーが先)
        assert "lg:flex-row" in re.search(r'<div id="pd-split" class="([^"]+)"', html).group(1)
        assert "order-first" in panel_tag and "lg:order-last" in panel_tag

    def test_empty_guidance_before_any_expand(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        assert "カットを開くと、そのカットの最新アセットがここに出ます" in html
        assert "pd-player-media" not in html.split("<script>")[0]  # 未展開ではメディア要素は無い

    def test_each_shot_panel_carries_shot_id(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        assert re.search(r'data-acc-panel="shot-[^"]+" data-shot-id="11" data-shot-code="e0400"', html)
        assert re.search(r'data-acc-panel="shot-[^"]+" data-shot-id="12" data-shot-code="e0500"', html)

    def test_list_only_change_other_views_untouched(self, client, monkeypatch):
        """リスト(SEQ>SHOT>TASK)の枠だけを変え、task 行・CSV ボタン・全部展開の道具は従前どおり。"""
        html = _page(client, monkeypatch)
        assert 'id="btn-expand-all"' in html and 'id="btn-collapse-all"' in html
        assert 'id="btn-export-csv"' in html
        assert 'href="/task/1"' in html and 'href="/task/2"' in html


class TestToggleBehaviour:
    def test_toggle_still_flips_hidden_and_arrow(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        body = html.split("function toggleShot(key) {", 1)[1].split("var _pdAssetToken", 1)[0]
        assert "content.classList.toggle('hidden')" in body
        assert "arrow.classList.toggle('rotate-90')" in body

    def test_loads_asset_only_when_opening(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        body = html.split("function toggleShot(key) {", 1)[1].split("var _pdAssetToken", 1)[0]
        assert "if (!content.classList.contains('hidden')) showShotLatestAsset(content);" in body

    def test_expand_all_does_not_fetch_assets(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        body = html.split("function setAllAccordions(open) {", 1)[1].split("// 旧 alias", 1)[0]
        assert "showShotLatestAsset" not in body

    def test_fetch_uses_get_to_latest_asset_route_for_this_project(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        assert "'/project_detail/126/shot/' + encodeURIComponent(shotId) + '/latest_asset'" in html
        fn = html.split("function showShotLatestAsset(panel) {", 1)[1].split("// 全部展開", 1)[0]
        assert "method:" not in fn and "POST" not in fn  # 読み取りのみ

    def test_last_opened_wins_via_token(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        assert "++_pdAssetToken" in html and "token !== _pdAssetToken" in html

    def test_player_renders_image_video_and_other(self, client, monkeypatch):
        html = _page(client, monkeypatch)
        fn = html.split("function showShotLatestAsset(panel) {", 1)[1].split("// 全部展開", 1)[0]
        assert "d.kind === 'image'" in fn and "createElement('img')" in fn
        assert "d.kind === 'video'" in fn and "createElement('video')" in fn and "el.controls = true" in fn

    def test_shotless_box_shows_guidance_without_fetch(self, client, monkeypatch):
        _patch_page(monkeypatch, [_task(1, "01_lookdev", None)], [])
        html = client.get("/project_detail/126", headers=_auth_headers()).text
        assert re.search(r'data-shot-id=""', html)
        fn = html.split("function showShotLatestAsset(panel) {", 1)[1].split("fetch(", 1)[0]
        assert "if (!shotId)" in fn and "SHOT 紐付けなし" in fn


def _asset(aid, fp, created, version="v001", shot_id=11):
    return {"id": aid, "shot_id": shot_id, "task_id": 1, "version": version,
            "file_path": fp, "created_at": created}


def _patch_detail(monkeypatch, shot, extra_assets=None, calls=None):
    import app.adapters.calendar_client as cc

    def _detail(self, sid, *a, **kw):
        if calls is not None:
            calls.append(("get_shot_detail", sid))
        if isinstance(shot, Exception):
            raise shot
        return shot

    monkeypatch.setattr(cc.CalendarClient, "get_shot_detail", _detail)
    monkeypatch.setattr(cc.CalendarClient, "get_assets_by_shot",
                        lambda self, sid, *a, **kw: (calls.append(("get_assets_by_shot", sid)) if calls is not None else None) or (extra_assets or []))


class TestLatestAssetRoute:
    URL = "/project_detail/126/shot/11/latest_asset"

    def test_picks_latest_by_created_at(self, client, monkeypatch):
        shot = {"id": 11, "project_id": 126, "asset_list": [
            _asset(1, "uploads/a_v1.mp4", "2026-12-01T10:00:00Z"),
            _asset(3, "uploads/c_v3.mp4", "2026-12-10T10:00:00Z"),
            _asset(2, "uploads/b_v2.png", "2026-12-05T10:00:00Z"),
        ]}
        _patch_detail(monkeypatch, shot)
        d = client.get(self.URL, headers=_auth_headers()).json()
        assert d["found"] is True
        assert d["asset_id"] == 3 and d["kind"] == "video" and d["name"] == "c_v3.mp4"
        assert d["url"] == "http://192.168.44.253:8001/static/assets/c_v3.mp4"

    def test_image_kind(self, client, monkeypatch):
        shot = {"id": 11, "project_id": 126, "asset_list": [_asset(2, "uploads/b_v2.PNG", "2026-12-05T10:00:00Z")]}
        _patch_detail(monkeypatch, shot)
        d = client.get(self.URL, headers=_auth_headers()).json()
        assert d["kind"] == "image" and d["name"] == "b_v2.PNG"

    def test_unplayable_kind_is_other(self, client, monkeypatch):
        shot = {"id": 11, "project_id": 126, "asset_list": [_asset(2, "uploads/b.exr", "2026-12-05T10:00:00Z")]}
        _patch_detail(monkeypatch, shot)
        assert client.get(self.URL, headers=_auth_headers()).json()["kind"] == "other"

    def test_sample_file_uses_local_static(self, client, monkeypatch):
        # QC ビューアーと同じ規則: sample_ の名(と CALENDAR_MOCK=1 の demo)は Score 自身の /static/assets から配る
        shot = {"id": 11, "project_id": 126, "asset_list": [_asset(2, "uploads/sample_b.mp4", "2026-12-05T10:00:00Z")]}
        _patch_detail(monkeypatch, shot)
        assert client.get(self.URL, headers=_auth_headers()).json()["url"] == "/static/assets/sample_b.mp4"

    def test_same_time_falls_back_to_version_then_id(self, client, monkeypatch):
        shot = {"id": 11, "project_id": 126, "asset_list": [
            _asset(1, "uploads/a.mp4", "2026-12-05T10:00:00Z", version="v001"),
            _asset(2, "uploads/b.mp4", "2026-12-05T10:00:00Z", version="v002"),
        ]}
        _patch_detail(monkeypatch, shot)
        assert client.get(self.URL, headers=_auth_headers()).json()["asset_id"] == 2

    def test_no_assets_found_false(self, client, monkeypatch):
        _patch_detail(monkeypatch, {"id": 11, "project_id": 126, "asset_list": []}, extra_assets=[])
        assert client.get(self.URL, headers=_auth_headers()).json() == {"found": False}

    def test_falls_back_to_assets_by_shot_when_detail_has_no_list(self, client, monkeypatch):
        _patch_detail(monkeypatch, {"id": 11, "project_id": 126},
                      extra_assets=[_asset(7, "uploads/z.mp4", "2026-12-05T10:00:00Z")])
        assert client.get(self.URL, headers=_auth_headers()).json()["asset_id"] == 7

    def test_non_member_denied(self, client, monkeypatch):
        _patch_detail(monkeypatch, Exception("403"))
        assert client.get(self.URL, headers=_auth_headers()).json() == {"found": False}

    def test_other_project_shot_denied(self, client, monkeypatch):
        shot = {"id": 11, "project_id": 999, "asset_list": [_asset(2, "uploads/b.mp4", "2026-12-05T10:00:00Z")]}
        _patch_detail(monkeypatch, shot)
        assert client.get(self.URL, headers=_auth_headers()).json() == {"found": False}

    def test_read_only_calendar_calls(self, client, monkeypatch):
        calls = []
        shot = {"id": 11, "project_id": 126, "asset_list": []}
        _patch_detail(monkeypatch, shot, calls=calls)
        client.get(self.URL, headers=_auth_headers())
        assert all(c[0].startswith("get_") for c in calls)
