"""cmd_424: /project_detail/{id}?seq=<SEQ 名> — そのシーケンスへ寄る(展開・スクロール・強調)。

- 既知の SEQ 名: テンプレートへ整数の番号を渡す(利用者の文字列は出力へ入れぬ)
- ?seq= 無し・空・不明: 従来どおり(寄せぬ)
- 注入: script や引用符を含む値でも、出力へ現れぬ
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


def _open(client, monkeypatch, query=""):
    import app.adapters.calendar_client as cc
    tasks = [_task(1, "01_lookdev", "e0400"), _task(2, "02_comp", "e0500")]
    shots = [_Shot(11, "e0400", "01_lookdev"), _Shot(12, "e0500", "02_comp")]
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "Score検証")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shots", lambda self, *a, **kw: shots)
    monkeypatch.setattr(cc.CalendarClient, "get_my_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: tasks)
    resp = client.get("/project_detail/126" + query, headers=_auth_headers())
    assert resp.status_code == 200
    return resp.text


def _focus_n(html):
    m = re.search(r"var n = (\d+);", html)
    assert m, "寄せ先の番号の行が無い"
    return int(m.group(1))


def test_known_seq_focuses_first_group(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch, "?seq=01_lookdev")) == 1


def test_known_seq_focuses_second_group(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch, "?seq=02_comp")) == 2


def test_no_seq_does_not_focus(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch)) == 0


def test_empty_seq_does_not_focus(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch, "?seq=")) == 0


def test_unknown_seq_does_not_focus_and_page_still_renders(client, monkeypatch):
    html = _open(client, monkeypatch, "?seq=99_nothing")
    assert _focus_n(html) == 0
    assert "01_lookdev" in html and "02_comp" in html


def test_case_and_space_difference_still_focuses(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch, "?seq=%2002_COMP%20")) == 2


def test_doubled_spelling_still_focuses(client, monkeypatch):
    assert _focus_n(_open(client, monkeypatch, "?seq=01_lookdev01_lookdev")) == 1


def test_url_encoded_non_ascii_seq_is_decoded(client, monkeypatch):
    import app.adapters.calendar_client as cc
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "x")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shots", lambda self, *a, **kw: [_Shot(11, "e0400", "シーケンスA")])
    monkeypatch.setattr(cc.CalendarClient, "get_my_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: [_task(1, "シーケンスA", "e0400")])
    from urllib.parse import quote
    resp = client.get("/project_detail/126?seq=" + quote("シーケンスA"), headers=_auth_headers())
    assert resp.status_code == 200 and _focus_n(resp.text) == 1


def test_injection_value_never_reaches_output(client, monkeypatch):
    html = _open(client, monkeypatch, "?seq=%22%3E%3Cscript%3Ealert(1)%3C/script%3E")
    assert "alert(1)" not in html
    assert _focus_n(html) == 0


def test_existing_toggle_and_player_kept(client, monkeypatch):
    html = _open(client, monkeypatch, "?seq=01_lookdev")
    assert "function toggleSeq" in html and "function toggleShot" in html
    assert 'id="pd-player"' in html and 'id="pd-list"' in html
