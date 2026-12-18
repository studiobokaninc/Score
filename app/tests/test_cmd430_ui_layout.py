"""cmd_430: 画面2点の構造を確かめる(実ブラウザの見た目は別)。
 ① 案件ページ: 『ソート』が『全部展開・全部収納・CSV書き出し』の並びの左端・その並びは画面に固定
 ② 案件一覧: 『議事録』ボタンが『詳細を見る』の左・同じ大きさ・既定は畳み・aria の作法
"""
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
from app.main import app
from app.routers import pages_misc

_SECRET = "test_secret_key_32bytes_minimum!"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setenv("CALENDAR_MOCK", "0")  # 偽 Calendar 差し替えは CalendarClient の monkeypatch で行う(宛先は 127.0.0.1:9)
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")


# ---------- ① 案件ページ ----------
def _auth():
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"Authorization": "Bearer " + jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")}


class _Shot:
    def __init__(self, sid, code, seq):
        self.shot_id = sid
        self.id = sid
        self.shot_code = code
        self.seq_code = seq
        self.status = "in_progress"


_TASK = {"id": 1, "name": "t1", "type": "other", "status": "wip", "shotID": "e0400", "seqID": "01_lookdev",
         "assigned_to": 7, "status_color": None, "status_label": None, "status_category": None}


@pytest.fixture()
def detail_html(monkeypatch):
    import app.adapters.calendar_client as cc
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "Score検証")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shots", lambda self, *a, **kw: [_Shot(11, "e0400", "01_lookdev")])
    monkeypatch.setattr(cc.CalendarClient, "get_my_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [{"id": 7, "name": "佐藤"}])
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: [_TASK])
    app.dependency_overrides[get_actor_id] = lambda: "42"
    try:
        with TestClient(app) as c:
            r = c.get("/project_detail/126", headers=_auth())
            assert r.status_code == 200
            return r.text
    finally:
        app.dependency_overrides.clear()


def _fixed_bar(html):
    m = re.search(r'<div id="pd-fixed-actions" class="([^"]*)">(.*?)</div>', html, re.S)
    assert m, "固定の並びが無い"
    return m.group(1).split(), m.group(2)


def test_fixed_bar_is_viewport_fixed_and_wraps(detail_html):
    classes, _ = _fixed_bar(detail_html)
    assert "fixed" in classes and "z-40" in classes
    assert "flex-wrap" in classes            # 狭い幅で画面外へはみ出さぬ
    assert any(c.startswith("max-w-") for c in classes)


def test_fixed_bar_is_bottom_right_and_gap_small(detail_html):
    classes, _ = _fixed_bar(detail_html)
    assert "bottom-8" in classes and "right-8" in classes   # 右下の固定(帯にはしない)
    assert "gap-1.5" in classes                               # 並びの間隔を 1 段下げた
    assert "sticky" not in classes and "inset-x-0" not in classes


def test_four_buttons_share_same_smaller_size(detail_html):
    _, inner = _fixed_bar(detail_html)
    tags = re.findall(r'<(?:button|a)\b[^>]*>', inner)
    assert len(tags) == 4
    sizes = set()
    for t in tags:
        cls = re.search(r'class="([^"]*)"', t).group(1).split()
        size = tuple(c for c in cls if re.match(r'(px|py)-\d|text-(xs|sm|base|lg)$', c))
        assert "px-4" in cls and "py-2" in cls and "text-sm" in cls
        assert "px-5" not in cls and "py-3" not in cls          # 旧い大きさへ戻らぬ
        sizes.add(size)
    assert len(sizes) == 1                                       # 4 つとも同じ大きさ(ソートも揃う)


def test_ids_and_onclick_kept(detail_html):
    _, inner = _fixed_bar(detail_html)
    assert 'id="pd-sort-btn"' in inner and 'onclick="pdSortButton()"' in inner
    assert 'id="btn-expand-all"' in inner and 'onclick="setAllAccordions(true)"' in inner
    assert 'id="btn-collapse-all"' in inner and 'onclick="setAllAccordions(false)"' in inner
    assert 'id="btn-export-csv"' in inner and '/export.csv' in inner


def test_order_sort_expand_collapse_csv(detail_html):
    _, inner = _fixed_bar(detail_html)
    ids = ['id="pd-sort-btn"', 'id="btn-expand-all"', 'id="btn-collapse-all"', 'id="btn-export-csv"']
    pos = [inner.index(i) for i in ids]
    assert pos == sorted(pos)


def test_sort_button_not_left_in_list_and_handler_kept(detail_html):
    i_list = detail_html.index('id="pd-list"')
    i_split_end = detail_html.index('id="pd-fixed-actions"')
    assert 'id="pd-sort-btn"' not in detail_html[i_list:i_split_end]
    assert detail_html.count('id="pd-sort-btn"') == 1
    assert 'onclick="pdSortButton()"' in detail_html
    assert 'id="pd-sort-note"' in detail_html     # 絞り込み中の注記の置き場は残る


# ---------- ② 案件一覧 ----------
_test_app = FastAPI()
_test_app.include_router(pages_misc.router)
_PROJECTS = [
    {"id": 33, "name": "Ramps", "status": "active", "role": "director"},
    {"id": 73, "name": "Marukome", "status": "active", "role": "lead"},
]
_MEETINGS = {33: [{"id": 901, "title": "定例A", "date": "2026-12-01"}, {"id": 902, "title": "定例B", "date": "2026-12-02"}], 73: []}


def _list_html():
    mc = MagicMock()
    mc.get_my_projects.return_value = _PROJECTS
    mc.get_projects.return_value = _PROJECTS
    mc.get_meetings.side_effect = lambda pid, **kw: list(_MEETINGS.get(pid, []))
    mc.get_me.return_value = None
    _test_app.dependency_overrides[get_actor_id] = lambda: "test-actor"
    try:
        with TestClient(_test_app) as c, \
                patch("app.deps.get_actor_role", return_value="admin"), \
                patch("app.routers.pages_misc.get_calendar_client", return_value=mc):
            r = c.get("/projects", headers={"Authorization": "Bearer t"})
            assert r.status_code == 200
            return r.text
    finally:
        _test_app.dependency_overrides.clear()


def _card(html, name):
    for part in html.split("data-project-card>")[1:]:
        if name in part.split("</h2>")[0]:
            return part
    raise AssertionError(name)


def test_meetings_button_is_left_of_detail_button_and_same_size():
    card = _card(_list_html(), "Ramps")
    i_m = card.index("data-meetings-toggle")
    i_d = card.index("data-project-open")
    assert i_m < i_d
    btn = card[card.rindex("<button", 0, i_m):card.index("</button>", i_m)]
    link = card[card.rindex("<a ", 0, i_d):card.index("</a>", i_d)]
    for cls in ("rounded-2xl", "px-4", "py-2", "text-sm", "font-black"):
        assert cls in btn.split('class="')[1].split('"')[0].split()
        assert cls in link.split('class="')[1].split('"')[0].split()


def test_meetings_default_closed_with_aria():
    card = _card(_list_html(), "Ramps")
    assert 'aria-expanded="false"' in card
    assert 'aria-controls="meeting-list-33"' in card
    m = re.search(r'<ul id="meeting-list-33" class="([^"]*)"', card)
    assert m and "hidden" in m.group(1).split()
    # 一行を取る旧い見出しは本体側に無く、ボタンは見出し側(本体より前)にある
    assert card.index("data-meetings-toggle") < card.index("data-project-body")


def test_toggle_flips_aria_and_hidden_in_script():
    html = _list_html()
    assert "document.getElementById(btn.getAttribute('aria-controls'))" in html
    assert "setAttribute('aria-expanded'" in html
    assert "classList.toggle('hidden', expanded)" in html


def test_no_meetings_has_no_button():
    card = _card(_list_html(), "Marukome")
    assert "data-meetings-toggle" not in card
    assert "議事録: なし" in card
