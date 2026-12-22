"""cmd_460: リテイク発令の「社内QC / 先方FB」。
- 既定(社内QC)は送る中身が従来と同じ(source を送らぬ)。
- 先方FB の時だけ source=client_fb(従来方式・v2 の両方)。
- 名乗る本人が admin か can_register_client_fb の時のみ送る。確かめられぬ時も送らぬ。
Calendar は偽物(MagicMock)。実 Calendar へは出ぬ。
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app.deps import get_actor_id, get_db
from app.helpers import retake_store
from app.main import app
from app.routers import bff_write as _bff_write_module
from app.routers import pages_director

app.include_router(_bff_write_module.router)

_SECRET = "test_secret_key_32bytes_minimum!"
_ACTOR = "42"
_TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")   # 漏れても実 Calendar へ出ぬ
    monkeypatch.delenv(retake_store.SCHEMA_ENV, raising=False)
    monkeypatch.setattr(retake_store, "REFS_ROOT", tmp_path / "retake_refs")
    monkeypatch.setattr(retake_store, "LEGACY_ROOT", tmp_path / "legacy_none")
    monkeypatch.setattr("app.routers.bff_write.is_qc_delegated", lambda *a, **k: False)


@pytest.fixture(params=["legacy", "v2"])
def schema(request, monkeypatch):
    if request.param == "v2":
        monkeypatch.setenv(retake_store.SCHEMA_ENV, "v2")
    return request.param


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = lambda: iter([MagicMock()])
    app.dependency_overrides[get_actor_id] = lambda: _ACTOR
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _user(**over):
    u = {"id": int(_ACTOR), "role": "user", "is_active": True, "can_register_client_fb": True}
    u.update(over)
    return {k: v for k, v in u.items() if v is not None}


def _cal(users=None):
    m = MagicMock()
    m.get_shot_detail.return_value = {"shotID": "SH010", "seqID": "SEQ01", "project_id": 33}
    m.get_task.return_value = {"project_id": 33}
    m.get_tasks.return_value = []
    m.get_project.return_value = {"name": "Score検証"}
    m.get_project_roles.return_value = {"director": int(_ACTOR)}
    m.get_me.return_value = None
    m.get_users.return_value = [_user()] if users is None else users
    m.post_dm_thread.return_value = {"thread_id": 900}
    m.post_dm.return_value = {}
    m.post_retakes.return_value = {"ok": True}
    m.patch_task.return_value = {}
    return m


def _form(**over):
    d = {
        "shot_id": "5", "task_id": "10", "asset_id": "77", "direction": "色味調整", "priority": "high",
        "due_date": "2026-12-24", "markers": '["00:01:00"]',
        "comments": '[{"tc":"00:01:00","text":"赤を弱く"}]',
        "client_request_id": "8f0c2a64-1d7e-4b55-9a33-0c1d2e3f4a5b",
    }
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def _post(client, cal, data):
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    tok = jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")
    with patch("app.routers.bff_write.get_calendar_client", return_value=cal):
        return client.post("/api/bff/retakes", data=data, files={"_mp": (None, "1")},
                           headers={"Authorization": f"Bearer {tok}"})


def _sent(cal):
    body = dict(cal.post_retakes.call_args.args[0])
    body.pop("retake_id", None)   # 発令ごとに採番される
    return body


def _saved_dirs():
    r = retake_store.REFS_ROOT
    return sorted(p for p in r.iterdir()) if r.exists() else []


def _meta():
    return json.loads((_saved_dirs()[0] / "meta.json").read_text(encoding="utf-8"))


def _dm_text(cal):
    return repr(cal.post_dm_thread.call_args_list) + repr(cal.post_dm.call_args_list)


def _err(status):
    req = httpx.Request("POST", "http://cal/api/retakes")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(status, text="denied", request=req))


# ── 既定は従来どおり ──────────────────────────────────────
def test_default_and_explicit_internal_qc_send_same_body_without_source(client, schema):
    a, b = _cal(users=[]), _cal(users=[])
    assert _post(client, a, _form()).status_code == 200
    assert _post(client, b, _form(source="internal_qc")).status_code == 200
    assert _sent(a) == _sent(b)
    assert "source" not in _sent(a)
    if schema == "v2":
        assert "asset_id" not in _sent(a)
    a.get_users.assert_not_called()


# ── 先方FB ───────────────────────────────────────────────
@pytest.mark.parametrize("user", [_user(), _user(role="admin", can_register_client_fb=False)],
                         ids=["registrar", "admin"])
def test_client_fb_is_sent_with_source_and_asset(client, schema, user):
    cal = _cal(users=[user])
    r = _post(client, cal, _form(source="client_fb"))
    assert r.status_code == 200 and r.json()["ok"] is True
    body = _sent(cal)
    assert body["source"] == "client_fb"
    assert body["asset_id"] in (77, "77")
    assert body["task_id"] in (10, "10")
    assert _meta()["source"] == "client_fb"


@pytest.mark.parametrize("users,detail", [
    ([_user(can_register_client_fb=False)], retake_store.CLIENT_FB_DENIED_DETAIL),
    ([_user(is_active=False)], retake_store.CLIENT_FB_DENIED_DETAIL),
    ([_user(can_register_client_fb=None)], retake_store.CLIENT_FB_UNVERIFIED_DETAIL),
    ([_user(id=999)], retake_store.CLIENT_FB_UNVERIFIED_DETAIL),
    ([], retake_store.CLIENT_FB_UNVERIFIED_DETAIL),
], ids=["no-right", "inactive", "no-column", "not-found", "empty"])
def test_client_fb_without_right_is_not_sent_at_all(client, schema, users, detail):
    cal = _cal(users=users)
    r = _post(client, cal, _form(source="client_fb"))
    assert r.status_code == 403
    assert r.json() == {"ok": False, "stage": "client_fb_permission", "detail": detail}
    cal.post_retakes.assert_not_called()   # 社内QC へ落として送らぬ
    cal.patch_task.assert_not_called()
    assert _saved_dirs() == []


def test_client_fb_users_lookup_failure_is_not_sent(client, schema):
    cal = _cal()
    cal.get_users.side_effect = _err(401)
    r = _post(client, cal, _form(source="client_fb"))
    assert r.status_code == 403
    assert r.json()["detail"] == retake_store.CLIENT_FB_UNVERIFIED_DETAIL
    cal.post_retakes.assert_not_called()


@pytest.mark.parametrize("missing", [{"asset_id": None}, {"asset_id": "0"}, {"task_id": None}],
                         ids=["no-asset", "asset-0", "no-task"])
def test_client_fb_without_task_or_asset_is_stopped_before_send(client, schema, missing):
    cal = _cal()
    r = _post(client, cal, _form(source="client_fb", **missing))
    assert r.status_code == 422
    assert r.json()["stage"] == "client_fb_target"
    cal.post_retakes.assert_not_called()


def test_unknown_source_is_rejected(client, schema):
    cal = _cal()
    r = _post(client, cal, _form(source="score"))
    assert r.status_code == 400
    cal.post_retakes.assert_not_called()


def test_calendar_403_for_client_fb_shows_reason_and_does_not_retry(client, schema):
    cal = _cal()
    cal.post_retakes.side_effect = _err(403)
    r = _post(client, cal, _form(source="client_fb"))
    assert r.status_code == 502
    assert retake_store.CLIENT_FB_REFUSED_DETAIL in r.json()["detail"]
    assert cal.post_retakes.call_count == 1
    assert _saved_dirs() == []


# ── 発令済みの表示(Calendar の応答の値) ──────────────────
@pytest.mark.parametrize("answer,expected,in_dm", [
    ({"source": "client_fb"}, "client_fb", True),
    ({"source": "internal_qc"}, "internal_qc", False),
    ({"ok": True}, None, False),
    ({"source": "other"}, None, False),
])
def test_calendar_source_is_kept_only_when_answered(client, answer, expected, in_dm):
    cal = _cal()
    cal.post_retakes.return_value = answer
    assert _post(client, cal, _form(source="client_fb")).status_code == 200
    assert _meta().get("calendar_source") == expected
    assert ("区分: 先方FB" in _dm_text(cal)) is in_dm


@pytest.mark.parametrize("fields,label", [
    ({"calendar_source": "client_fb"}, "先方FB"),
    ({"calendar_source": "internal_qc"}, "社内QC"),
    ({}, None),
    ({"source": "client_fb"}, None),   # 画面の選びだけで Calendar の応答が無ければ出さぬ
])
def test_retake_view_shows_source_only_from_calendar_answer(client, monkeypatch, fields, label):
    monkeypatch.setattr("app.routers.pages_director.get_actor_project_role", lambda *a, **kw: "director")
    app.include_router(pages_director.router)
    d = retake_store.REFS_ROOT / "r_a"
    d.mkdir(parents=True)
    meta = {"retake_id": "r_a", "shot_id": 7, "task_id": 321, "asset_id": 100, "priority": "high",
            "direction": "指摘", "markers": [], "comments": [], "ref_imgs": [], "ref_videos": [],
            "ref_docs": [], "submitted_at": "2026-12-22T10:00:00", "submitted_by": "1", **fields}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    cal = _cal(users=[])
    cal.get_shot.return_value = None
    cal.get_assets_by_task.return_value = []
    with patch("app.routers.pages_director.get_calendar_client", return_value=cal):
        html = client.get("/retake_view/7/321?asset_id=100", headers={"Authorization": "Bearer t"}).text
    assert "指摘" in html
    assert (">区分</p>" in html) is (label is not None)
    if label:
        assert f'<p class="font-bold">{label}</p>' in html


# ── 応答の区分が client_fb でない時は知らせる ─────────────
@pytest.mark.parametrize("answer,warned", [
    ({"source": "internal_qc"}, True),
    ({"source": "client_fb"}, False),
    ({"ok": True}, False),   # source が無い時は警告せず、画面の窓が『未確認』と出す
])
def test_client_fb_accepted_as_internal_qc_is_warned(client, schema, answer, warned):
    cal = _cal()
    cal.post_retakes.return_value = answer
    r = _post(client, cal, _form(source="client_fb"))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["source_warning"] == (retake_store.CLIENT_FB_AS_INTERNAL_WARNING if warned else None)
    assert r.json()["warnings"] == []   # 「処理に失敗」の枠には載せぬ
    assert r.json()["calendar_result"] == answer


def test_internal_qc_issue_is_not_warned_about_source(client, schema):
    cal = _cal()
    cal.post_retakes.return_value = {"source": "internal_qc"}
    r = _post(client, cal, _form())
    assert r.json()["source_warning"] is None


def test_source_warning_wording():
    assert retake_store.CLIENT_FB_AS_INTERNAL_WARNING == (
        "発令は済みましたが、Calendar では『先方FB』ではなく『社内QC』として登録されました。再送せず、管理者へご連絡ください")


def test_source_warning_and_other_warning_are_both_returned(client, schema):
    cal = _cal()
    cal.post_retakes.return_value = {"source": "internal_qc"}
    cal.patch_task.side_effect = RuntimeError("boom")
    j = _post(client, cal, _form(source="client_fb")).json()
    assert j["ok"] is True
    assert j["source_warning"] == retake_store.CLIENT_FB_AS_INTERNAL_WARNING
    assert len(j["warnings"]) == 1 and "qc_fb" in j["warnings"][0]


def test_screen_puts_source_warning_first_and_hides_modal():
    html = (_TEMPLATES / "director_retake_input.html").read_text(encoding="utf-8")
    assert "if (warns.length || data.source_warning) {" in html
    first = html.index("msgs.push(_escapeHtml(data.source_warning))")
    second = html.index("msgs.push('発令は Calendar へ届きましたが、次の処理に失敗しました: '")
    assert first < second
    assert "msgs.join('。')" in html


# ── 画面 ─────────────────────────────────────────────────
def test_input_screen_defaults_to_internal_qc_and_sends_source_only_for_client_fb():
    html = (_TEMPLATES / "director_retake_input.html").read_text(encoding="utf-8")
    assert 'name="source" value="internal_qc" checked' in html
    assert 'name="source" value="client_fb" autocomplete="off"' in html
    assert "if (d.source === 'client_fb') fd.append('source', d.source);" in html
    assert html.count("fd.append('source'") == 1


def test_input_screen_modal_and_lock_follow_the_answer():
    html = (_TEMPLATES / "director_retake_input.html").read_text(encoding="utf-8")
    assert "showRetakeModal((data.calendar_result || {}).source);" in html
    assert "先方FB(Calendar の登録は未確認)" in html
    assert "if (resp.status >= 500 && !data.stage) _lockSource(true);" in html
    assert html.count("_lockSource(true)") == 3    # calendar_unknown・stage の無い 5xx・通信断
    assert html.count("_lockSource(false)") == 2   # 409 の後・発令が済んだ後
