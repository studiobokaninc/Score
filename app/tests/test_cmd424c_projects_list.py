"""/projects 一覧: 既定で説明が見える・議事録は件数ボタンで開閉(既定は閉)。"""
import os
import re
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.routers import pages_misc

_test_app = FastAPI()
_test_app.include_router(pages_misc.router)

_DESC = "この案件の説明文ABC"
_PROJECTS = [
    {"id": 33, "name": "Ramps", "status": "active", "role": "director", "description": _DESC},
    {"id": 73, "name": "Marukome", "status": "active", "role": "lead"},
]
_MEETINGS = {
    33: [
        {"id": 901, "title": "定例A", "date": "2026-12-01", "decisions": ["x"]},
        {"id": 902, "title": "定例B", "date": "2026-12-02"},
    ],
    73: [],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test_secret_key_32bytes_minimum!")
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")


@pytest.fixture()
def client():
    _test_app.dependency_overrides[get_actor_id] = lambda: "test-actor"
    with TestClient(_test_app) as c:
        yield c
    _test_app.dependency_overrides.clear()


def _get(client, role="admin"):
    mc = MagicMock()
    mc.get_my_projects.return_value = _PROJECTS
    mc.get_projects.return_value = _PROJECTS
    mc.get_meetings.side_effect = lambda pid, **kw: list(_MEETINGS.get(pid, []))
    mc.get_me.return_value = None
    with patch("app.deps.get_actor_role", return_value=role), \
         patch("app.routers.pages_misc.get_calendar_client", return_value=mc):
        r = client.get("/projects", headers={"Authorization": "Bearer t"})
    assert r.status_code == 200
    return r.text


def _card(html, name):
    parts = html.split("data-project-card>")
    for part in parts[1:]:
        if name in part.split("</h2>")[0]:
            return part
    raise AssertionError(name)


def test_description_visible_by_default_not_hidden(client):
    card = _card(_get(client), "Ramps")
    m = re.search(r'<div class="([^"]*)" data-project-body>', card)
    assert m and "hidden" not in m.group(1).split()
    assert _DESC in card
    assert re.search(r'<p class="[^"]*" data-project-description>', card)
    assert 'class="hidden px-6' not in card


def test_no_card_level_toggle_remains(client):
    html = _get(client)
    assert "toggleProjectCard" not in html
    assert "data-project-arrow" not in html


def test_detail_link_still_present(client):
    html = _get(client)
    assert 'href="/project_detail/33"' in html
    assert 'href="/project_detail/73"' in html


def test_detail_button_sits_in_header_right_where_arrow_was(client):
    card = _card(_get(client), "Ramps")
    assert card.count('href="/project_detail/33"') == 1
    assert card.index("data-project-open") < card.index("data-project-body")
    assert card.index('href="/project_detail/33"') < card.index("data-project-body")


def test_meetings_closed_by_default_with_count_button(client):
    card = _card(_get(client), "Ramps")
    assert "議事録 2件" in card
    assert 'aria-expanded="false"' in card
    assert 'aria-controls="meeting-list-33"' in card
    m = re.search(r'<ul id="meeting-list-33" class="([^"]*)"', card)
    assert m and "hidden" in m.group(1).split()
    assert "toggleMeetingList(this)" in card


def test_meeting_rows_and_modals_kept(client):
    html = _get(client)
    assert "openMeetingModal(901)" in html and "openMeetingModal(902)" in html
    assert 'id="meeting-modal-901"' in html and 'id="meeting-modal-902"' in html


def test_no_meetings_shows_none_without_toggle(client):
    card = _card(_get(client), "Marukome")
    assert "議事録: なし" in card
    assert "data-meetings-toggle" not in card


def test_toggle_script_present_and_flips_state(client):
    html = _get(client)
    assert "function toggleMeetingList(btn)" in html
    assert "classList.toggle('hidden', expanded)" in html


@pytest.mark.parametrize("role", ["user", "pm", "admin"])
def test_same_display_for_roles(client, role):
    card = _card(_get(client, role), "Ramps")
    assert _DESC in card and "議事録 2件" in card


def test_collapsed_meetings_leave_no_blank_space(client):
    """cmd_464b: 本文の枠と説明文は、畳んだ一覧の分の余白を持たぬ。"""
    html = _get(client)
    assert '<div class="px-6" data-project-body>' in html
    ramps, maru = _card(html, "Ramps"), _card(html, "Marukome")
    assert re.search(r'<p class="[^"]*\bpb-4\b[^"]*" data-project-description>', ramps)
    assert not re.search(r'<p class="[^"]*\bmb-4\b[^"]*" data-project-description>', ramps)
    # 説明の無い案件は、下の余白を見出し側が持つ
    assert 'pt-4 pb-2">' in ramps and 'pt-4 pb-4">' in maru
