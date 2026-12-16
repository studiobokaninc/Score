"""cmd_419 (2026-12-16・殿御命): リテイク送信の修正テスト。

(1) Calendar 受け口のキー(shot_id 整数・overall_comment・deadline・timecodes)を旧キーと併送
(2) ペイント画像が timecodes[i].paint_image / paint_mime に載る・上限超は保存前に弾く
(3) Calendar POST の失敗は ok:false+理由で返し、発行完了にせぬ・task 状態更新の失敗は warnings に出す
(4) 控えは永続フォルダへ・retake_id は同 shot 同秒でも一意
(5) 順序: 403 の時は何も保存せず・Calendar 失敗時は保存を後始末し qc_fb も DM も走らせぬ
★Calendar は必ずモック。保存先は tmp_path へ差替え(実 Calendar・実保存先へは書かぬ)。
"""
import base64
import io
import os
import struct
import zlib
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id, get_db
from app.helpers import retake_store
from app.main import app
from app.routers import bff_write as _bff_write_module

app.include_router(_bff_write_module.router)

_SECRET = "test_secret_key_32bytes_minimum!"
_ACTOR = "42"


def _auth_headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    tok = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


def _png_bytes(w=4, h=4) -> bytes:
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _data_url(raw: bytes, mime="image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setattr(retake_store, "REFS_ROOT", tmp_path / "retake_refs")
    monkeypatch.setattr(retake_store, "LEGACY_ROOT", tmp_path / "legacy_none")
    monkeypatch.setattr("app.routers.bff_write.is_qc_delegated", lambda *a, **k: False)


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = lambda: iter([MagicMock()])
    app.dependency_overrides[get_actor_id] = lambda: _ACTOR
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _cal(director=True):
    m = MagicMock()
    m.get_shot_detail.return_value = {"shotID": "SH010", "seqID": "SEQ01", "project_id": 33}
    m.get_task.return_value = {"project_id": 33}
    m.get_tasks.return_value = []
    m.get_project.return_value = {"name": "Score検証"}
    m.get_project_roles.return_value = {"director": int(_ACTOR)} if director else {"pm": 3, "director": 7, "lead": 9}
    m.get_me.return_value = None
    m.post_dm_thread.return_value = {"thread_id": 900}
    m.post_dm.return_value = {}
    m.post_retakes.return_value = {"ok": True}
    m.patch_task.return_value = {}
    return m


def _form(**over):
    d = {
        "shot_id": "5", "task_id": "10", "direction": "色味調整", "priority": "high",
        "due_date": "2026-12-24", "reference_url": "",
        "markers": '["00:01:00"]',
        "comments": '[{"tc":"00:01:00","text":"赤を弱く"},{"tc":"00:02:00","text":"暗い"}]',
    }
    d.update(over)
    return d


def _post(client, cal, data, files=None):
    with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
        return client.post("/api/bff/retakes", data=data, files=files or {"_mp": (None, "1")}, headers=_auth_headers())


def _saved_dirs():
    r = retake_store.REFS_ROOT
    return sorted(p for p in r.iterdir()) if r.exists() else []


class TestKeys:
    def test_calendar_keys_added_and_old_keys_kept(self, client):
        cal = _cal()
        resp = _post(client, cal, _form(asset_id="77", comment_paints="[\"\",\"\"]"), files={"ref_img_0": ("a.png", io.BytesIO(_png_bytes()), "image/png")})
        assert resp.status_code == 200 and resp.json()["ok"] is True
        body = cal.post_retakes.call_args[0][0]
        # Calendar の受け口
        assert body["shot_id"] == 5 and isinstance(body["shot_id"], int)
        assert body["overall_comment"] == "色味調整"
        assert body["deadline"] == "2026-12-24"
        assert body["priority"] == "high"
        assert body["timecodes"] == [
            {"timecode": "00:01:00", "comment": "赤を弱く"},
            {"timecode": "00:02:00", "comment": "暗い"},
        ]
        # 旧16キーは消さぬ
        for k in ("shot_id", "task_id", "asset_id", "direction", "markers", "comments", "priority", "due_date",
                  "reference_url", "retake_id", "ref_imgs", "ref_videos", "ref_docs",
                  "ref_img_count", "ref_video_count", "ref_doc_count"):
            assert k in body, k
        assert body["direction"] == "色味調整" and body["due_date"] == "2026-12-24"
        assert body["comments"][0] == {"tc": "00:01:00", "text": "赤を弱く"}
        assert body["ref_imgs"] == ["a.png"]

    def test_empty_due_date_sends_no_deadline(self):
        out = retake_store.build_calendar_body({"shot_id": "7", "direction": "x", "due_date": "", "comments": []})
        assert "deadline" not in out and out["shot_id"] == 7 and out["timecodes"] == []

    def test_non_integer_shot_id_rejected_before_saving(self, client):
        cal = _cal()
        resp = _post(client, cal, _form(shot_id="abc"))
        assert resp.status_code in (400, 403)
        cal.post_retakes.assert_not_called()
        assert _saved_dirs() == []


class TestPaint:
    def test_paint_goes_to_timecode_and_is_saved(self, client):
        cal = _cal()
        raw = _png_bytes()
        resp = _post(client, cal, _form(comment_paints=f'["{_data_url(raw)}",""]'))
        assert resp.status_code == 200
        tcs = cal.post_retakes.call_args[0][0]["timecodes"]
        assert tcs[0]["paint_image"] == base64.b64encode(raw).decode()
        assert tcs[0]["paint_mime"] == "image/png"
        assert "paint_image" not in tcs[1]
        d = _saved_dirs()[0]
        assert (d / "paint_0.png").read_bytes() == raw
        # 旧キー comments は巨大化させぬ(paint を載せない)
        assert cal.post_retakes.call_args[0][0]["comments"][0] == {"tc": "00:01:00", "text": "赤を弱く"}

    def test_oversize_paint_rejected_413_nothing_saved(self, client, monkeypatch):
        monkeypatch.setattr(retake_store, "MAX_PAINT_BYTES", 100)
        cal = _cal()
        resp = _post(client, cal, _form(comment_paints=f'["{_data_url(_png_bytes(64, 64))}",""]'))
        assert resp.status_code == 413 and resp.json()["ok"] is False
        cal.post_retakes.assert_not_called()
        assert _saved_dirs() == []

    def test_non_image_paint_rejected(self, client):
        cal = _cal()
        resp = _post(client, cal, _form(comment_paints=f'["{_data_url(b"not an image at all")}",""]'))
        assert resp.status_code == 400
        cal.post_retakes.assert_not_called()

    def test_paint_count_mismatch_rejected(self, client):
        cal = _cal()
        resp = _post(client, cal, _form(comment_paints=f'["{_data_url(_png_bytes())}"]'))
        assert resp.status_code == 400
        cal.post_retakes.assert_not_called()


class TestFailureVisible:
    def test_calendar_5xx_returns_502_not_ok_and_cleans_up(self, client):
        cal = _cal()
        req = httpx.Request("POST", "http://cal/api/retakes")
        cal.post_retakes.side_effect = httpx.HTTPStatusError(
            "boom", request=req, response=httpx.Response(500, text="internal oops", request=req))
        resp = _post(client, cal, _form())
        j = resp.json()
        assert resp.status_code == 502 and j["ok"] is False and j["stage"] == "calendar_post"
        assert "500" in j["detail"] and "internal oops" in j["detail"]
        # 戻すべき物を作らぬ: qc_fb も DM も走らず、保存した控えは後始末される
        cal.patch_task.assert_not_called()
        cal.post_dm_thread.assert_not_called()
        assert _saved_dirs() == []

    def test_calendar_4xx_returns_reason(self, client):
        cal = _cal()
        req = httpx.Request("POST", "http://cal/api/retakes")
        cal.post_retakes.side_effect = httpx.HTTPStatusError(
            "bad", request=req, response=httpx.Response(422, text="shot_id required", request=req))
        resp = _post(client, cal, _form())
        assert resp.status_code == 502 and "422" in resp.json()["detail"]

    def test_calendar_unreachable_returns_reason(self, client):
        cal = _cal()
        cal.post_retakes.side_effect = httpx.ConnectError("no route")
        resp = _post(client, cal, _form())
        j = resp.json()
        assert resp.status_code == 502 and j["ok"] is False and "ConnectError" in j["detail"]
        cal.patch_task.assert_not_called()
        assert _saved_dirs() == []

    @pytest.mark.parametrize("exc", [
        httpx.ReadTimeout("slow"), httpx.WriteTimeout("slow"), httpx.RemoteProtocolError("cut"),
    ])
    def test_calendar_no_response_keeps_dir_and_says_unknown(self, client, exc):
        # QC419A-1: 届いたか不明(応答なし)は控えを消さず・qc_fb も DM も走らせず・専用の文言で返す
        cal = _cal()
        cal.post_retakes.side_effect = exc
        resp = _post(client, cal, _form())
        j = resp.json()
        assert resp.status_code == 502 and j["ok"] is False and j["stage"] == "calendar_unknown"
        assert j["detail"] == retake_store.CALENDAR_UNKNOWN_DETAIL
        assert "発令が届いている事があります" in j["detail"]
        assert len(_saved_dirs()) == 1 and (_saved_dirs()[0] / "meta.json").is_file()
        cal.patch_task.assert_not_called()
        cal.post_dm_thread.assert_not_called()

    def test_connect_timeout_is_still_cleaned_up(self, client):
        # 送る前に失敗(ConnectTimeout)は従来どおり calendar_post・控えは後始末
        cal = _cal()
        cal.post_retakes.side_effect = httpx.ConnectTimeout("no connect")
        j = _post(client, cal, _form()).json()
        assert j["stage"] == "calendar_post" and _saved_dirs() == []

    def test_save_dir_name_uses_integer_shot_id(self, client):
        # QC419A-4: dir 名に整数化済みの shot_id を使う(" 5 " のような前後空白でも安全)
        cal = _cal()
        r = _post(client, cal, _form(shot_id=" 5 "))
        assert r.status_code == 200
        assert f"_5_" in r.json()["retake_id"]

    def test_resend_after_failure_works_and_leaves_one_record(self, client):
        cal = _cal()
        cal.post_retakes.side_effect = [httpx.ConnectError("down"), {"ok": True}]
        r1 = _post(client, cal, _form())
        assert r1.status_code == 502
        r2 = _post(client, cal, _form())
        assert r2.status_code == 200 and r2.json()["ok"] is True
        assert len(_saved_dirs()) == 1  # 失敗分は後始末済ゆえ二重に残らぬ

    def test_task_status_failure_is_shown_in_warnings(self, client):
        cal = _cal()
        cal.patch_task.side_effect = RuntimeError("patch down")
        resp = _post(client, cal, _form())
        j = resp.json()
        assert resp.status_code == 200 and j["ok"] is True
        assert j["task_status_error"] and "qc_fb" in j["task_status_error"]
        assert any("qc_fb" in w for w in j["warnings"])

    def test_notify_failure_is_shown_in_warnings_not_hidden(self, client, monkeypatch):
        cal = _cal()
        def _boom(*a, **k):
            raise RuntimeError("dm down")
        monkeypatch.setattr("app.routers.bff_write._notify_thread", _boom)
        resp = _post(client, cal, _form())
        j = resp.json()
        # 発令(Calendar)は済んでいるゆえ ok:true のまま、通知失敗は黙らず warnings へ
        assert resp.status_code == 200 and j["ok"] is True
        assert any("通知" in w for w in j["warnings"])


class TestOrderAndAuthz:
    def test_403_saves_nothing(self, client):
        cal = _cal(director=False)
        resp = _post(client, cal, _form(), files={"ref_img_0": ("a.png", io.BytesIO(_png_bytes()), "image/png")})
        assert resp.status_code == 403
        cal.post_retakes.assert_not_called()
        cal.patch_task.assert_not_called()
        assert _saved_dirs() == []

    def test_json_path_still_goes_through_same_keys(self, client):
        cal = _cal()
        with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
            resp = client.post("/api/bff/retakes", json={"shot_id": 5, "task_id": 10, "direction": "d"}, headers=_auth_headers())
        assert resp.status_code == 200
        body = cal.post_retakes.call_args[0][0]
        assert body["shot_id"] == 5 and body["overall_comment"] == "d" and body["timecodes"] == []

    def test_json_path_calendar_failure_is_502(self, client):
        cal = _cal()
        cal.post_retakes.side_effect = httpx.ConnectError("down")
        with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
            resp = client.post("/api/bff/retakes", json={"shot_id": 5, "task_id": 10, "direction": "d"}, headers=_auth_headers())
        assert resp.status_code == 502 and resp.json()["ok"] is False


class TestPersistence:
    def test_store_is_not_tmp_and_id_unique_same_shot_same_second(self, client, monkeypatch):
        assert not str(retake_store.REFS_ROOT).startswith("/tmp/score_retake_refs")
        monkeypatch.setattr("time.time", lambda: 1_800_000_000.0)
        cal = _cal()
        ids = set()
        for _ in range(3):
            r = _post(client, cal, _form())
            assert r.status_code == 200
            ids.add(r.json()["retake_id"])
        assert len(ids) == 3
        assert len(_saved_dirs()) == 3
        for d in _saved_dirs():
            assert (d / "meta.json").is_file()

    def test_default_store_is_under_repo_not_tmp(self):
        import importlib
        import app.helpers.retake_store as rs
        env = os.environ.pop("SCORE_RETAKE_REFS_DIR", None)
        try:
            m = importlib.reload(rs)
            assert not str(m.REFS_ROOT).startswith("/tmp")
            assert m.REFS_ROOT.name == "retake_refs"
        finally:
            if env is not None:
                os.environ["SCORE_RETAKE_REFS_DIR"] = env
            importlib.reload(rs)

    def test_reader_serves_new_store_and_legacy(self, client, tmp_path, monkeypatch):
        cal = _cal()
        r = _post(client, cal, _form(), files={"ref_img_0": ("a.png", io.BytesIO(_png_bytes()), "image/png")})
        rid = r.json()["retake_id"]
        assert retake_store.find_ref_file(rid, "a.png") is not None
        assert retake_store.find_ref_file(rid, "nope.png") is None
        legacy = tmp_path / "legacy_none"
        (legacy / "r_old").mkdir(parents=True)
        (legacy / "r_old" / "x.png").write_bytes(b"x")
        assert retake_store.find_ref_file("r_old", "x.png") is not None

    def test_lookup_helper_reads_new_store(self, client):
        cal = _cal()
        _post(client, cal, _form(asset_id="77"))
        from app.helpers.retake_lookup import get_task_retake_asset_ids
        assert get_task_retake_asset_ids(5, 10) == {77}
