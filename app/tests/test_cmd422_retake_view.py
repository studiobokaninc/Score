"""cmd_422: retake_view の3点
 ① マーカー/コメント押下 = 指定時刻へ飛んで【一時停止】(再生しない)
 ② コメントに添えた描き込み(meta.json の paints)を動画の上へ重ねる。無い行は従来のまま
 ③ 動画の操作部の黒いグラデーション背景を透明にする
Calendar クライアントは必ず mock(実 Calendar へは触れぬ)。控えの置き場は tmp_path へ差し替える。"""
import json
import os
import re
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.helpers import retake_store
from app.routers import pages_director

_app = FastAPI()
_app.include_router(pages_director.router)

SHOT, TASK = 7, 321


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", "test_secret_key_32bytes_minimum!")
    monkeypatch.setattr("app.routers.pages_director.get_actor_project_role", lambda *a, **kw: "director")
    # 控えの置き場を空の tmp へ(旧 /tmp 互換の置き場は読ませぬ)
    monkeypatch.setattr(retake_store, "REFS_ROOT", tmp_path)
    monkeypatch.setattr(retake_store, "LEGACY_ROOT", tmp_path / "_no_legacy")
    _app.dependency_overrides[get_actor_id] = lambda: "test-actor"
    with TestClient(_app) as c:
        yield c
    _app.dependency_overrides.clear()


def _mock_calendar():
    m = MagicMock()
    m.get_me.return_value = None
    m.get_shot.return_value = None
    m.get_task.return_value = {"project_id": 80}
    m.get_tasks.return_value = []
    m.get_users.return_value = []
    m.get_assets_by_task.return_value = []
    m.get_shot_detail.return_value = {"asset_list": [
        {"id": 100, "task_id": TASK, "version": "v1", "file_path": "/x/clip.mp4", "created_at": "2026-12-01"},
    ]}
    return m


def _write_meta(root, name, **fields):
    d = root / name
    d.mkdir(parents=True)
    base = {
        "retake_id": name, "shot_id": SHOT, "task_id": TASK, "asset_id": 100,
        "priority": "high", "due_date": "", "reference_url": "", "direction": "指摘",
        "markers": ["00:00:05.00", "00:00:09.00"],
        "comments": [{"tc": "00:00:05.00", "text": "赤枠の所"}, {"tc": "00:00:09.00", "text": "描き込み無し"}],
        "ref_imgs": [], "ref_videos": [], "ref_docs": [],
        "submitted_at": "2026-12-17T10:00:00", "submitted_by": "1",
    }
    base.update(fields)
    (d / "meta.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    return d


def _get(client, path=f"/retake_view/{SHOT}/{TASK}?asset_id=100"):
    with patch("app.routers.pages_director.get_calendar_client", return_value=_mock_calendar()):
        return client.get(path, headers={"Authorization": "Bearer t"})


def _seek_fn_body(html: str) -> str:
    m = re.search(r"window\.rvSeekTC = function.*?\n};", html, re.S)
    assert m, "rvSeekTC が見当たらぬ"
    return m.group(0)


# ── ① 一時停止 ───────────────────────────────────────────
def test_seek_pauses_and_never_plays(client, tmp_path):
    _write_meta(tmp_path, "r_a", paints=[])
    resp = _get(client)
    assert resp.status_code == 200
    body = _seek_fn_body(resp.text)
    assert ".pause()" in body
    assert ".play(" not in body


def test_comment_and_marker_buttons_call_seek(client, tmp_path):
    _write_meta(tmp_path, "r_a", paints=[])
    html = _get(client).text
    assert "rvSeekTC(&#34;00:00:05.00&#34;, 0)" in html
    assert "rvSeekTC(&#34;00:00:09.00&#34;)" in html


# ── ② 描き込み ───────────────────────────────────────────
def test_paint_overlay_and_map_for_comment_with_paint(client, tmp_path):
    _write_meta(tmp_path, "r_p", paints=[{"index": 0, "file": "paint_0.png", "mime": "image/png"}])
    html = _get(client).text
    assert 'id="rv-paint-overlay"' in html
    assert "pointer-events-none" in html.split('id="rv-paint-overlay"')[1][:200]
    assert 'RV_PAINT_BY_IDX[0] = "/api/bff/retake/refs/r_p/paint_0.png"' in html
    assert 'RV_PAINT_BY_TC["00:00:05.00"]' in html
    # 行のサムネ(描き込みのある行のみ)
    assert html.count('src="/api/bff/retake/refs/r_p/paint_0.png"') == 1
    assert "描き込みあり" in html


def test_comment_without_paint_unchanged(client, tmp_path):
    _write_meta(tmp_path, "r_p", paints=[{"index": 0, "file": "paint_0.png", "mime": "image/png"}])
    html = _get(client).text
    assert "RV_PAINT_BY_IDX[1] =" not in html
    assert 'RV_PAINT_BY_TC["00:00:09.00"]' not in html
    assert html.count("描き込みあり") == 1


def test_paint_index_maps_to_second_comment(client, tmp_path):
    """index は comments の並び番号。2 件目にだけ描き込みがある場合も正しく対応する。"""
    _write_meta(tmp_path, "r_q", paints=[{"index": 1, "file": "paint_1.png", "mime": "image/png"}])
    html = _get(client).text
    assert 'RV_PAINT_BY_IDX[1] = "/api/bff/retake/refs/r_q/paint_1.png"' in html
    assert "RV_PAINT_BY_IDX[0] =" not in html


def test_old_meta_without_paints_key_still_renders(client, tmp_path):
    """cmd_419 以前の控え(paints キー無し)・Calendar 直入れで paint の無い物は従来表示。"""
    _write_meta(tmp_path, "r_old")
    resp = _get(client)
    assert resp.status_code == 200
    assert "描き込みあり" not in resp.text
    assert "RV_PAINT_BY_IDX[0] =" not in resp.text and "RV_PAINT_BY_IDX[1] =" not in resp.text


def test_paint_file_is_served_by_existing_route(client, tmp_path):
    """画面が指す URL(/api/bff/retake/refs/...)で実際に画像が返ること(保存→配信→表示の一本道)。"""
    d = _write_meta(tmp_path, "r_s", paints=[{"index": 0, "file": "paint_0.png", "mime": "image/png"}])
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    (d / "paint_0.png").write_bytes(png)
    from app.routers import bff_write
    _app.include_router(bff_write.router)
    resp = client.get("/api/bff/retake/refs/r_s/paint_0.png", headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200
    assert resp.content == png


# ── ③ コントロールバーのグラデーション ───────────────────────
def test_control_bar_gradient_made_transparent(client, tmp_path):
    _write_meta(tmp_path, "r_a", paints=[])
    html = _get(client).text
    assert "video::-webkit-media-controls-panel" in html
    assert "background-image: none !important" in html
    assert "background-color: transparent !important" in html
    # 動画本体の controls 属性は残す(ボタン・シークバーは見える・押せるまま)
    assert re.search(r'<video id="rv-video"[^>]*\bcontrols\b', html)
