"""cmd_427b (Step A・Score 側): Calendar の新しい受け(名・client_request_id・409)への送り。

- 既定(環境変数なし)は従来の旧キー併送のまま(切替は SCORE_CALENDAR_RETAKE_SCHEMA=v2)。
- v2: Calendar のスキーマ名だけで送る/client_request_id は発令ごとに一意・再送で同値/
  409 は殿向けの平明な理由/task_id は整数/source は省く(Calendar は internal_qc か client_fb のみ・省けば internal_qc)/
  shot の無い発令は送る前に止める/assigned_to は送らぬ(Calendar の R12 が補う)。
Calendar は偽物(MagicMock)。実 Calendar へは出ぬ。
"""
import io
import re
import struct
import zlib
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app.deps import get_actor_id, get_db
from app.helpers import retake_store
from app.main import app
from app.routers import bff_write as _bff_write_module

app.include_router(_bff_write_module.router)

_SECRET = "test_secret_key_32bytes_minimum!"
_ACTOR = "42"
_CRID = "8f0c2a64-1d7e-4b55-9a33-0c1d2e3f4a5b"
_OLD_KEYS = ("direction", "due_date", "comments", "markers", "retake_id", "ref_imgs", "ref_videos",
             "ref_docs", "ref_img_count", "ref_video_count", "ref_doc_count", "asset_id")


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


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    # 接続先を自ら塞ぐ: get_calendar_client() は CalendarClient() を要求ごとに作り、接続先を
    # CALENDAR_API_BASE_URL から読む(未設定だと既定の実 Calendar)。bff_write 側は偽物に差し替えるが、
    # deps.py の経路(app.adapters.calendar_factory.get_calendar_client)は差し替えぬため、ここで塞ぐ。
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.delenv(retake_store.SCHEMA_ENV, raising=False)
    monkeypatch.setattr(retake_store, "REFS_ROOT", tmp_path / "retake_refs")
    monkeypatch.setattr(retake_store, "LEGACY_ROOT", tmp_path / "legacy_none")
    monkeypatch.setattr("app.routers.bff_write.is_qc_delegated", lambda *a, **k: False)


@pytest.fixture()
def v2(monkeypatch):
    monkeypatch.setenv(retake_store.SCHEMA_ENV, "v2")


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
        "shot_id": "5", "task_id": "10", "asset_id": "77", "direction": "色味調整", "priority": "high",
        "due_date": "2026-12-24", "reference_url": "https://example.test/ref",
        "markers": '["00:01:00","00:03:00"]',
        "comments": '[{"tc":"00:01:00","text":"赤を弱く"},{"tc":"00:02:00","text":"暗い"}]',
        "client_request_id": _CRID,
    }
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def _post(client, cal, data, files=None):
    with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
        return client.post("/api/bff/retakes", data=data, files=files or {"_mp": (None, "1")}, headers=_auth_headers())


def _saved_dirs():
    r = retake_store.REFS_ROOT
    return sorted(p for p in r.iterdir()) if r.exists() else []


def _err(status, text="x"):
    req = httpx.Request("POST", "http://cal/api/retakes")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(status, text=text, request=req))


class TestDefaultIsLegacy:
    def test_default_sends_old_keys_and_never_the_new_key(self, client):
        cal = _cal()
        assert _post(client, cal, _form()).status_code == 200
        body = cal.post_retakes.call_args[0][0]
        assert body["direction"] == "色味調整" and body["due_date"] == "2026-12-24" and "retake_id" in body
        # 新しい鍵・source は既定では Calendar へ流さぬ(画面が送ってきても)
        assert "client_request_id" not in body and "source" not in body

    def test_default_ignores_invalid_key_without_error(self, client):
        cal = _cal()
        assert _post(client, cal, _form(client_request_id="!!")).status_code == 200

    def test_switch_value_must_be_exactly_v2(self, monkeypatch):
        for val in ("", "0", "legacy", "v1", "true"):
            monkeypatch.setenv(retake_store.SCHEMA_ENV, val)
            assert retake_store.schema_is_v2() is False
        monkeypatch.setenv(retake_store.SCHEMA_ENV, " V2 ")
        assert retake_store.schema_is_v2() is True


class TestV2Body:
    def test_only_calendar_names_and_types(self, client, v2):
        cal = _cal()
        r = _post(client, cal, _form())
        assert r.status_code == 200 and r.json()["ok"] is True
        body = cal.post_retakes.call_args[0][0]
        assert body["shot_id"] == 5 and isinstance(body["shot_id"], int)
        assert body["task_id"] == 10 and isinstance(body["task_id"], int)
        assert body["overall_comment"] == "色味調整" and body["priority"] == "high"
        assert body["deadline"] == "2026-12-24"
        assert body["reference_url"] == "https://example.test/ref"
        assert "source" not in body and body["client_request_id"] == _CRID   # source は省く(Calendar が internal_qc にする)
        assert body["timecodes"] == [
            {"timecode": "00:01:00", "comment": "赤を弱く"},
            {"timecode": "00:02:00", "comment": "暗い"},
            {"timecode": "00:03:00", "comment": ""},   # コメントの無いマーカーも落とさぬ
        ]
        # 旧い名は一つも送らぬ(併送を止めた)
        for k in _OLD_KEYS:
            assert k not in body, k
        # assigned_to は送らぬ(Calendar の R12 が task の担当から補う)
        assert "assigned_to" not in body
        # 未知キーを足していない: 許す名の集合に収まる
        assert set(body) <= {"shot_id", "task_id", "overall_comment", "priority", "deadline", "timecodes",
                             "reference_url", "client_request_id"}

    def test_no_optional_keys_when_empty(self, client, v2):
        cal = _cal()
        _post(client, cal, _form(task_id=None, due_date="", reference_url="", markers="[]"))
        body = cal.post_retakes.call_args[0][0]
        assert "task_id" not in body and "deadline" not in body and "reference_url" not in body

    def test_paint_goes_to_timecode_row(self, client, v2):
        import base64
        raw = _png_bytes()
        du = "data:image/png;base64," + base64.b64encode(raw).decode()
        cal = _cal()
        r = _post(client, cal, _form(comment_paints=f'["{du}",""]'))
        assert r.status_code == 200
        tcs = cal.post_retakes.call_args[0][0]["timecodes"]
        assert tcs[0]["paint_image"] == base64.b64encode(raw).decode() and tcs[0]["paint_mime"] == "image/png"
        assert "paint_image" not in tcs[1]

    def test_shotless_task_is_stopped_before_calendar_in_v2(self, client, v2):
        # Calendar 陣 12/18: shot_id は実在の整数が必須で 0 は 422。送る前に止め、控えも残さぬ。
        cal = _cal()
        r = _post(client, cal, _form(shot_id="0", task_id="123"))
        j = r.json()
        assert r.status_code == 422 and j["ok"] is False and j["stage"] == "shot_required"
        assert "ショットが結ばれておらず" in j["detail"] and "Calendar へはまだ送れません" in j["detail"]
        cal.post_retakes.assert_not_called()
        cal.patch_task.assert_not_called()
        cal.post_dm_thread.assert_not_called()
        assert _saved_dirs() == []   # 控えの残骸なし(再送しても二重発令にならぬ)

    @pytest.mark.parametrize("bad", ["0", "-1", None])
    def test_shot_missing_values_all_stopped(self, client, v2, bad):
        cal = _cal()
        r = _post(client, cal, _form(shot_id=bad))
        assert r.status_code == 422 and r.json()["stage"] == "shot_required"
        cal.post_retakes.assert_not_called()
        assert _saved_dirs() == []

    def test_shotless_stop_comes_after_authority_check(self, client, v2, monkeypatch):
        from fastapi import HTTPException

        def _deny(*a, **k):
            raise HTTPException(status_code=403, detail="no")
        monkeypatch.setattr("app.routers.bff_write._require_qc_judge_authority", _deny)
        assert _post(client, _cal(), _form(shot_id="0")).status_code == 403

    def test_legacy_shotless_unchanged_keeps_shot_zero(self, client):
        # 旧方式(既定)は一字も変えぬ: shot_id=0 をそのまま送る
        cal = _cal()
        r = _post(client, cal, _form(shot_id="0", task_id="123"))
        assert r.status_code == 200
        assert cal.post_retakes.call_args[0][0]["shot_id"] == 0

    def test_page_has_plain_branch_for_shot_required(self):
        from pathlib import Path
        html = (Path(__file__).parent.parent / "templates" / "director_retake_input.html").read_text(encoding="utf-8")
        assert "data.stage === 'shot_required'" in html

    def test_legacy_save_failure_wording_keeps_space(self):
        # 旧方式の文言は一字も変えぬ: 『失敗しました: 』(コロンの後に空白)
        from pathlib import Path
        src = (Path(__file__).parent.parent / "routers" / "bff_write.py").read_text(encoding="utf-8")
        assert "控えの保存に失敗しました: {type(_e).__name__}" in src
        assert "控えの保存に失敗しました:{type" not in src

    def test_json_path_also_v2(self, client, v2):
        cal = _cal()
        with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
            r = client.post("/api/bff/retakes", json={
                "shot_id": 5, "task_id": 10, "direction": "x", "client_request_id": _CRID,
                "comments": [{"tc": "00:01:00", "text": "a"}]}, headers=_auth_headers())
        assert r.status_code == 200
        body = cal.post_retakes.call_args[0][0]
        assert body["client_request_id"] == _CRID and body["timecodes"][0]["comment"] == "a" and "comments" not in body


class TestClientRequestId:
    def test_unique_per_page_and_echoed(self, client, v2):
        cal = _cal()
        a = _post(client, cal, _form(client_request_id="aaaaaaaa-1111-2222-3333-444444444444")).json()
        b = _post(client, cal, _form(client_request_id="bbbbbbbb-1111-2222-3333-444444444444")).json()
        assert a["client_request_id"] != b["client_request_id"]
        sent = [c[0][0]["client_request_id"] for c in cal.post_retakes.call_args_list]
        assert sent == ["aaaaaaaa-1111-2222-3333-444444444444", "bbbbbbbb-1111-2222-3333-444444444444"]

    def test_server_makes_a_uuid_when_page_sent_none(self, client, v2):
        cal = _cal()
        j = _post(client, cal, _form(client_request_id=None)).json()
        assert re.fullmatch(r"[0-9a-f-]{36}", j["client_request_id"])
        assert cal.post_retakes.call_args[0][0]["client_request_id"] == j["client_request_id"]

    @pytest.mark.parametrize("bad", ["short", "has space 12345678", "日本語の鍵にしてはならない", "a" * 65, "../../etc/pwd1"])
    def test_malformed_key_rejected_before_saving(self, client, v2, bad):
        cal = _cal()
        r = _post(client, cal, _form(client_request_id=bad))
        assert r.status_code == 400 and r.json()["ok"] is False
        cal.post_retakes.assert_not_called()
        assert _saved_dirs() == []

    def test_malformed_key_is_403_first_when_not_authorized(self, client, v2, monkeypatch):
        # R5: 契約の順は 権限(403)→入力(400)。権限の無い者には形式の不正より先に 403 を返す。
        # 役職の解決は環境(CALENDAR_MOCK)で結果が変わるため、検査を 403 に固定して『順』だけを見る。
        from fastapi import HTTPException

        def _deny(*a, **k):
            raise HTTPException(status_code=403, detail="no")
        monkeypatch.setattr("app.routers.bff_write._require_qc_judge_authority", _deny)
        cal = _cal()
        r = _post(client, cal, _form(client_request_id="short"))
        assert r.status_code == 403
        cal.post_retakes.assert_not_called()
        assert _saved_dirs() == []

    def test_resend_after_no_response_uses_same_key_and_one_record(self, client, v2):
        cal = _cal()
        cal.post_retakes.side_effect = [httpx.ReadTimeout("slow"), {"ok": True}]
        r1 = _post(client, cal, _form())
        j1 = r1.json()
        assert r1.status_code == 502 and j1["stage"] == "calendar_unknown" and j1["idempotent_resend"] is True
        assert j1["client_request_id"] == _CRID
        assert "二重にはなりません" in j1["detail"]            # 殿向け: 再送しても二重にならぬ
        assert len(_saved_dirs()) == 1
        r2 = _post(client, cal, _form())
        assert r2.status_code == 200 and r2.json()["ok"] is True
        keys = [c[0][0]["client_request_id"] for c in cal.post_retakes.call_args_list]
        assert keys == [_CRID, _CRID]
        assert len(_saved_dirs()) == 1                       # 控えは増えぬ(同じ置き場へ書き直す)
        assert r2.json()["retake_id"] == j1["retake_id"]

    def test_legacy_unknown_wording_unchanged(self, client):
        cal = _cal()
        cal.post_retakes.side_effect = httpx.ReadTimeout("slow")
        j = _post(client, cal, _form()).json()
        assert j["detail"] == retake_store.CALENDAR_UNKNOWN_DETAIL and "idempotent_resend" not in j

    def test_meta_json_keeps_key(self, client, v2):
        import json
        cal = _cal()
        _post(client, cal, _form())
        meta = json.loads((_saved_dirs()[0] / "meta.json").read_text(encoding="utf-8"))
        assert meta["client_request_id"] == _CRID


class TestConflict409:
    def test_409_shows_plain_reason_and_renews_key(self, client, v2):
        cal = _cal()
        cal.post_retakes.side_effect = _err(409, '{"detail":"idempotency conflict"}')
        r = _post(client, cal, _form())
        j = r.json()
        assert r.status_code == 409 and j["ok"] is False and j["stage"] == "calendar_conflict"
        assert "内容の違う発令" in j["detail"] and "idempotency conflict" in j["detail"]
        # R3: 前の内容の発令が Calendar に残る事と、不要なら Calendar 側で閉じる事を殿向けに添える
        assert "前の内容の発令が Calendar に残っております。不要なら Calendar 側で閉じてください" in j["detail"]
        assert j["renew_client_request_id"] is True
        # 戻すべき物を作らぬ: qc_fb も DM も走らず、今回作った控えは後始末
        cal.patch_task.assert_not_called()
        cal.post_dm_thread.assert_not_called()
        assert _saved_dirs() == []

    def test_409_on_reused_dir_keeps_earlier_record(self, client, v2):
        cal = _cal()
        cal.post_retakes.side_effect = [httpx.ReadTimeout("slow"), _err(409)]
        _post(client, cal, _form())
        assert len(_saved_dirs()) == 1
        r = _post(client, cal, _form(direction="中身を変えた"))
        assert r.status_code == 409
        assert len(_saved_dirs()) == 1   # 前の送信が届いていたかもしれぬ控えは消さぬ

    def test_409_on_reused_dir_marks_rejected_and_keeps_first_sent(self, client, v2):
        # R2: 応答なし→内容を直して同じ鍵で再送→409。控えは新内容に書き直されるが、Calendar の行は
        # 最初の内容のまま。食い違いを『拒まれた』印と最初に送った内容の控えで残す。
        import json
        cal = _cal()
        cal.post_retakes.side_effect = [httpx.ReadTimeout("slow"), _err(409, "idempotency conflict")]
        _post(client, cal, _form())
        d = _saved_dirs()[0]
        assert "calendar_rejected" not in json.loads((d / "meta.json").read_text(encoding="utf-8"))
        r = _post(client, cal, _form(direction="中身を変えた"))
        assert r.status_code == 409 and "mark_error" not in r.json()
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        assert meta["direction"] == "中身を変えた"
        assert meta["calendar_rejected"]["status"] == 409
        first = json.loads((d / "meta.first_sent.json").read_text(encoding="utf-8"))
        assert first["direction"] == "色味調整" and "calendar_rejected" not in first

    def test_after_409_same_key_success_clears_rejected_mark(self, client, v2):
        import json
        cal = _cal()
        cal.post_retakes.side_effect = [httpx.ReadTimeout("slow"), _err(409), {"ok": True}]
        _post(client, cal, _form())
        _post(client, cal, _form(direction="変えた"))
        assert _post(client, cal, _form(direction="変えた")).status_code == 200
        meta = json.loads((_saved_dirs()[0] / "meta.json").read_text(encoding="utf-8"))
        assert "calendar_rejected" not in meta

    def test_409_then_new_key_goes_through(self, client, v2):
        cal = _cal()
        cal.post_retakes.side_effect = [_err(409), {"ok": True}]
        assert _post(client, cal, _form()).status_code == 409
        r = _post(client, cal, _form(client_request_id="cccccccc-1111-2222-3333-444444444444"))
        assert r.status_code == 200
        assert cal.post_retakes.call_args[0][0]["client_request_id"] == "cccccccc-1111-2222-3333-444444444444"

    def test_other_4xx_stays_generic_calendar_post(self, client, v2):
        cal = _cal()
        cal.post_retakes.side_effect = _err(422, "bad field")
        r = _post(client, cal, _form())
        j = r.json()
        assert r.status_code == 502 and j["stage"] == "calendar_post" and "422" in j["detail"] and "bad field" in j["detail"]

    def test_legacy_409_is_generic(self, client):
        cal = _cal()
        cal.post_retakes.side_effect = _err(409, "dup")
        r = _post(client, cal, _form())
        assert r.status_code == 502 and r.json()["stage"] == "calendar_post"


class TestAfterCalendar:
    def test_v2_success_still_moves_task_and_notifies(self, client, v2):
        cal = _cal()
        r = _post(client, cal, _form())
        assert r.status_code == 200
        cal.patch_task.assert_called_once()
        assert cal.patch_task.call_args[0][0] == 10 and cal.patch_task.call_args[0][1] == {"status": "qc_fb"}
        assert r.json()["warnings"] == []   # 通知の段も黙って落ちていない


class TestPageSnippet:
    def test_page_generates_and_reuses_key(self):
        from pathlib import Path
        html = (Path(__file__).parent.parent / "templates" / "director_retake_input.html").read_text(encoding="utf-8")
        assert "fd.append('client_request_id', _getClientRequestId());" in html
        assert "randomUUID" in html
        # 再送(応答なし)では鍵を保ち、成功・409 では作り直す
        assert html.count("_clientRequestId = null;") == 3   # 宣言+成功+409


# ---- cmd_427b5: Calendar 陣 12/18 の答えに沿った偽 Calendar(契約を守らぬ本体は 422/409 で返す) ----
def _strict_calendar(store=None):
    store = {} if store is None else store

    def post_retakes(body, actor_user_id=None):
        def bad(detail, status=422):
            raise _err(status, '{"detail": "%s"}' % detail)
        if body.get("source") not in (None, "internal_qc", "client_fb"):
            bad("source は internal_qc か client_fb")
        sid = body.get("shot_id")
        if not isinstance(sid, int) or isinstance(sid, bool) or sid <= 0:
            bad("shot が存在しません")
        crid = body.get("client_request_id")
        if not isinstance(crid, str) or not crid.strip() or len(crid) > 255:
            bad("client_request_id が不正です")
        att = body.get("attachments")
        if att is not None and (not isinstance(att, list) or len(att) > 50
                                or any(not isinstance(a, str) or len(a) > 1024 for a in att)):
            bad("attachments が不正です")
        for canon, alias in (("overall_comment", "direction"), ("deadline", "due_date"),
                             ("timecodes", "markers"), ("timecodes", "comments")):
            if canon in body and alias in body:
                bad("正名と旧名が同着しています")
        sig = (sid, body.get("task_id"), body.get("overall_comment"),
               tuple((t.get("timecode"), t.get("comment")) for t in body.get("timecodes") or []))
        key = (body.get("source") or "internal_qc", crid)
        if key in store:
            if store[key] != sig:
                raise _err(409, '{"detail": "同じ client_request_id で中身の異なる発令が既に登録されています"}')
            return {"id": 1, "existing": True}   # 同鍵同中身は既存行で 200
        store[key] = sig
        return {"id": 1}
    cal = _cal()
    cal.post_retakes.side_effect = post_retakes
    return cal


class TestCalendarContract427b5:
    def test_strict_calendar_accepts_v2_body(self, client, v2):
        cal = _strict_calendar()
        r = _post(client, cal, _form())
        assert r.status_code == 200 and r.json()["ok"] is True

    def test_strict_calendar_would_reject_old_source_and_zero_shot(self):
        cal = _strict_calendar()
        for body in ({"source": "score", "shot_id": 5, "client_request_id": _CRID},
                     {"shot_id": 0, "client_request_id": _CRID}):
            with pytest.raises(httpx.HTTPStatusError):
                cal.post_retakes(body)

    def test_source_is_omitted_by_default_and_explicit_value_is_valid(self, client, v2, monkeypatch):
        cal = _strict_calendar()
        _post(client, cal, _form())
        assert "source" not in cal.post_retakes.call_args[0][0]
        monkeypatch.setattr(retake_store, "SOURCE_VALUE", "internal_qc")
        cal2 = _strict_calendar()
        assert _post(client, cal2, _form()).status_code == 200
        assert cal2.post_retakes.call_args[0][0]["source"] == "internal_qc"

    def test_409_with_real_calendar_body_is_shown_as_is(self, client, v2):
        store = {}
        cal = _strict_calendar(store)
        assert _post(client, cal, _form()).status_code == 200
        r = _post(client, cal, _form(direction="中身を変えた"))   # 同鍵・中身違い
        j = r.json()
        assert r.status_code == 409 and j["stage"] == "calendar_conflict"
        assert "同じ client_request_id で中身の異なる発令が既に登録されています" in j["detail"]
        assert "内容の違う発令" in j["detail"] and j["renew_client_request_id"] is True

    def test_same_key_same_content_is_200(self, client, v2):
        cal = _strict_calendar()
        assert _post(client, cal, _form()).status_code == 200
        r = _post(client, cal, _form())
        assert r.status_code == 200 and r.json()["ok"] is True

    @pytest.mark.parametrize("n", [8, 36, 64])
    def test_score_key_format_fits_calendar_limit(self, n):
        # Score の 8〜64 字は Calendar の 255 字・空白のみ不可に収まる
        assert retake_store.normalize_client_request_id("a" * n) == "a" * n
        assert 64 <= 255
        assert retake_store.normalize_client_request_id("a" * 65) is None
        assert retake_store.normalize_client_request_id("a" * 7) is None

    @pytest.mark.parametrize("text", ['{"detail": "操作者の id が存在しません"}', '{"detail": "操作者のアカウントが無効です"}'])
    def test_actor_422_bodies_are_surfaced(self, client, v2, text):
        cal = _cal()
        cal.post_retakes.side_effect = _err(422, text)
        r = _post(client, cal, _form())
        j = r.json()
        assert r.status_code == 502 and j["stage"] == "calendar_post"
        assert "422" in j["detail"] and text.split('"')[3] in j["detail"]

    def test_no_attachments_or_asset_id_sent_in_step_a(self, client, v2):
        cal = _strict_calendar()
        _post(client, cal, _form())
        body = cal.post_retakes.call_args[0][0]
        assert "attachments" not in body and "asset_id" not in body
