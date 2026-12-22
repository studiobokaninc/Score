"""cmd_458: 案件内の『1カット1行』画面。Calendar は全て偽物(通信しない)。"""
import os
import re
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.adapters.calendar_client import CalendarClient
from app.deps import get_actor_id
from app.helpers.cut_view import build_rows, fetch_cut_rows
from app.routers import pages_cut_view

_app = FastAPI()
_app.include_router(pages_cut_view.router)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CALENDAR_MOCK", "0")


@pytest.fixture()
def web():
    _app.dependency_overrides[get_actor_id] = lambda: "7"
    with TestClient(_app) as c:
        yield c
    _app.dependency_overrides.clear()


def _row(n, **kw):
    row = {
        "shot_id": n, "shot_code": f"c{n:03d}", "seq_code": "s01",
        "stages": [
            {"task_id": n * 10 + 2, "task_name": "comp", "task_status": "wt", "order": 2,
             "depends_on": [n * 10 + 1], "downstream_task_ids": []},
            {"task_id": n * 10 + 1, "task_name": "fx", "task_status": "ap", "order": 1,
             "depends_on": [], "downstream_task_ids": [n * 10 + 2]},
        ],
        "order_basis": "dependsOn", "downstream_phase": "作業中", "ball": None,
        "awaiting_reply": None, "latest_shipment": None, "open_cards": 0,
    }
    row.update(kw)
    return row


def _client(pages, tasks=None):
    mc = MagicMock()
    mc.get_cut_status_by_shot.side_effect = pages
    mc.get_tasks_by_project.return_value = tasks if tasks is not None else [{"id": 11, "assigned_to": 7}]
    mc.get_users.return_value = [{"id": 7, "name": "試験太郎"}]
    return mc


def _get(web, mc):
    with patch("app.routers.pages_cut_view.get_calendar_client", return_value=mc), \
         patch("app.routers.pages_cut_view.get_actor_project_role", return_value="user"), \
         patch("app.routers.pages_cut_view.resolve_project_name", return_value="KDF"):
        r = web.get("/project_detail/115/cuts")
    assert r.status_code == 200
    return r.text


def _http_error(status):
    req = httpx.Request("GET", "http://127.0.0.1:9/x")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(status, request=req))


def test_one_row_per_cut_in_calendar_order(web):
    html = _get(web, _client([{"rows": [_row(2), _row(1)], "next_cursor": None}]))
    assert html.count('class="cv-row') == 2
    assert html.index("s01 / c002") < html.index("s01 / c001")
    assert 'href="/shot/1?project_id=115"' in html


def test_stages_follow_calendar_order_field():
    row = build_rows([_row(1)], [], {})[0]
    assert [s["name"] for s in row["stages"]] == ["fx", "comp"]
    assert row["order_tag"] == ""


def test_empty_values_are_unknown():
    row = build_rows([_row(1, downstream_phase=None, open_cards=None, order_basis="type_table")], [], {})[0]
    assert (row["phase"], row["ball"], row["awaiting"], row["shipment"], row["open_cards"]) == ("不明",) * 5
    assert row["order_tag"] == "順は仮"


def test_values_are_passed_through():
    row = build_rows([_row(1, ball="client", awaiting_reply=False, downstream_phase="差し戻し",
                           latest_shipment={"version": "v003", "shipped_at": "2026-12-20T10:00:00"},
                           open_cards=2, order_basis="mixed", order_notes=["order_unplaced: 5"])], [], {})[0]
    assert row["ball"] == "client(先方)"
    assert row["awaiting"] == "なし"
    assert row["phase"] == "差し戻し"
    assert row["shipment"] == "v003(2026-12-20)"
    assert row["open_cards"] == "2"
    assert row["has_unplaced"]


def test_assignee_joined_by_task_id_and_my_cut_count(web):
    html = _get(web, _client([{"rows": [_row(1), _row(2)]}]))
    assert "自分が関わったカット(1)" in html
    assert html.count('data-assignees="7"') == 1
    assert "担当: 試験太郎" in html


def test_cursor_pages_are_followed(web):
    mc = _client([
        {"rows": [_row(n) for n in range(1, 201)], "next_cursor": "s200"},
        {"rows": [_row(201)], "next_cursor": None},
    ])
    html = _get(web, mc)
    assert html.count('class="cv-row') == 201
    assert mc.get_cut_status_by_shot.call_args_list[1].kwargs["cursor"] == "s200"
    assert 'id="cv-error"' not in html


def test_second_page_failure_keeps_first_page(web):
    html = _get(web, _client([{"rows": [_row(1)], "next_cursor": "s1"}, httpx.ConnectError("down")]))
    assert html.count('class="cv-row') == 1
    assert "表示はカットの一部です" in html


def test_repeated_cursor_does_not_loop():
    mc = MagicMock()
    mc.get_cut_status_by_shot.return_value = {"rows": [_row(1)], "next_cursor": "s1"}
    rows, error = fetch_cut_rows(mc, 115, "7")
    assert error == "partial" and mc.get_cut_status_by_shot.call_count == 2


@pytest.mark.parametrize("failure,text", [
    (httpx.ConnectError("down"), "取得できませんでした"),
    (_http_error(500), "取得できませんでした"),
    (_http_error(404), "(404)"),
    ({"unexpected": 1}, "形が想定と違う"),
    (ValueError("not json"), "形が想定と違う"),
])
def test_failures_render_a_message(web, failure, text):
    html = _get(web, _client([failure]))
    assert text in html
    assert 'class="cv-row' not in html
    assert "この案件にカットはありません" not in html


def test_no_cuts(web):
    assert "この案件にカットはありません" in _get(web, _client([{"rows": []}]))


def test_task_list_failure_disables_person_filter(web):
    mc = _client([{"rows": [_row(1)]}])
    mc.get_tasks_by_project.side_effect = httpx.ConnectError("down")
    html = _get(web, mc)
    assert 'id="cv-no-tasks"' in html
    assert 'id="cv-mine"' not in html
    assert html.count('class="cv-row') == 1


def test_calendar_strings_are_escaped(web):
    html = _get(web, _client([{"rows": [_row(1, downstream_phase="<script>x()</script>")]}]))
    assert "<script>x()</script>" not in html


def test_adapter_only_reads(monkeypatch):
    seen = []

    def fake(method, url, **kw):
        seen.append((method, url, kw["params"]))
        return httpx.Response(200, json={"rows": []}, request=httpx.Request(method, url))

    monkeypatch.setattr("app.adapters.calendar_client.httpx.request", fake)
    client = CalendarClient()
    monkeypatch.setattr(client, "_headers", lambda actor_user_id=None: {})
    client.get_cut_status_by_shot(115, actor_user_id="7", cursor="s9")
    assert seen == [("GET", "http://127.0.0.1:9/api/readonly/projects/115/cut-status",
                     {"group": "shot", "limit": 200, "cursor": "s9"})]


def test_project_detail_has_one_entry_link():
    path = os.path.join(os.path.dirname(__file__), "..", "templates", "project_detail.html")
    with open(path, encoding="utf-8") as f:
        assert len(re.findall(r'href="/project_detail/\{\{ project_id \}\}/cuts"', f.read())) == 1


def test_route_registered_in_app():
    from app.main import app
    assert app.url_path_for("get_cut_view", project_id=115) == "/project_detail/115/cuts"


def test_ball_label_is_used_and_reference_note_shown(web):
    assert build_rows([_row(1, ball="client", ball_label="先方確認中")], [], {})[0]["ball"] == "先方確認中"
    html = _get(web, _client([{"rows": [_row(1)]}]))
    assert 'id="cv-reference"' in html
    assert html.count(">参考</span>") == 2


def test_bare_list_response():
    mc = MagicMock()
    mc.get_cut_status_by_shot.return_value = [_row(1)]
    assert fetch_cut_rows(mc, 115, "7") == ([_row(1)], None)
    mc.get_cut_status_by_shot.return_value = [_row(n) for n in range(200)]
    assert fetch_cut_rows(mc, 115, "7")[1] == "partial"


@pytest.mark.parametrize("mine,after,expected", [
    ("qc_fb", "wt", "fb"),
    ("wip", "wt", "wip"),
    ("ap", "wip", "wait"),
    ("ap", "client_ap", "done"),
    ("ap", "omit", "done"),
    ("ap", None, None),
    (None, "wt", None),
])
def test_four_categories(mine, after, expected):
    row = _row(1)
    row["stages"][1]["task_status"] = mine
    row["stages"][0]["task_status"] = after
    built = build_rows([row], [{"id": 11, "assigned_to": 7}], {})[0]
    assert built["cats"] == (f"7:{expected}" if expected else "")


def test_category_filter_is_rendered(web):
    html = _get(web, _client([{"rows": [_row(1)]}]))
    for label in ("自分のFB対応", "後段コンプ依頼中", "自分の進行中", "AP・出荷済"):
        assert label in html
    assert 'data-cats="7:wait"' in html
    assert "境が粗くなります" in html
