"""cmd_494: QC 比較画面の第1段(同じカットの別の作業の版を並べる)の守り。"""
import re
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adapters.dto import CalendarShot, CalendarTask
from app.deps import get_actor_id
from app.routers import pages_qc

_app = FastAPI()
_app.include_router(pages_qc.router)


def _asset(aid, task_id, version, day):
    return {"id": aid, "task_id": task_id, "shot_id": 1, "version": version,
            "file_path": f"/x/sample_{task_id}_{version}.mp4", "created_at": f"2026-12-{day:02d}T10:00:00"}


COMP = [_asset(101, 10, "v001", 1), _asset(102, 10, "v002", 5)]
FX = [_asset(201, 20, "v001", 3), _asset(202, 20, "v009", 9)]
NO_TASK = [_asset(301, None, "v001", 2)]


@pytest.fixture()
def cal(monkeypatch):
    mock = MagicMock()
    mock.get_tasks.return_value = [
        CalendarTask(task_id=10, shot_id=1, type="Comp", assignee_id=5, status="qc"),
        CalendarTask(task_id=20, shot_id=1, type="FX", assignee_id=6, status="qc"),
    ]
    mock.get_task.return_value = {"id": 10, "name": "Compositing", "type": "Comp", "status": "qc", "project_id": 33}
    mock.get_shot.return_value = CalendarShot(shot_id=1, project_id=33, name="c001", status="in_progress",
                                              shot_code="c001", seq_code="s01")
    mock.get_assets_by_task.side_effect = lambda tid, **kw: [dict(a) for a in {10: COMP, 20: FX}.get(tid, [])]
    mock.get_shot_detail.return_value = {"asset_list": [dict(a) for a in COMP + FX + NO_TASK]}
    mock.get_users.return_value = []
    monkeypatch.setattr(pages_qc, "get_calendar_client", lambda: mock)
    monkeypatch.setattr(pages_qc, "resolve_project_name", lambda *a, **kw: "P")
    monkeypatch.setattr(pages_qc, "resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(pages_qc, "get_actor_project_role", lambda *a, **kw: _ROLE[0])
    monkeypatch.setattr(pages_qc, "is_qc_delegated", lambda *a, **kw: False)
    monkeypatch.setattr(pages_qc, "get_task_thread_id", lambda *a, **kw: None)
    _ROLE[0] = "director"
    return mock


_ROLE = ["director"]


@pytest.fixture()
def client(cal):
    _app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(_app) as c:
        yield c
    _app.dependency_overrides.clear()


def _select(html):
    return re.search(r'<select id="compare-asset-select".*?</select>', html, re.S).group(0)


def _values(html):
    return re.findall(r'<option value="(\d+)"', html)


def test_page_open_adds_no_calendar_call_for_other_tasks(client, cal):
    """比較を使わぬ時: カット全体の取得は 0 回、素材の取得は開いた作業の 1 回だけ。"""
    assert client.get("/qc/1?task_id=10").status_code == 200
    assert cal.get_shot_detail.call_count == 0
    assert cal.get_assets_by_task.call_count == 1
    assert sorted(c[0] for c in cal.method_calls) == sorted(
        ["get_me", "get_tasks", "get_shot", "get_task", "get_task_statuses", "get_assets_by_task", "get_users"])


def test_compare_assets_calls_shot_detail_once_and_returns_only_other_tasks(client, cal):
    body = client.get("/qc/1/compare_assets?task_id=10").json()
    assert body["ok"] is True
    assert [a["id"] for a in body["assets"]] == [202, 201]
    assert body["assets"][0]["download_url"] == "/api/bff/assets/202/download?task_id=20"
    assert [c[0] for c in cal.method_calls] == ["get_shot_detail"]
    assert cal.get_shot_detail.call_args.kwargs == {"actor_user_id": "42"}


@pytest.mark.parametrize("error", [
    httpx.HTTPStatusError("403", request=httpx.Request("GET", "http://x"), response=httpx.Response(403)),
    httpx.ConnectError("down"),
    RuntimeError("boom"),
])
def test_compare_assets_failure_never_falls_back_to_per_task_fetch(client, cal, error):
    cal.get_shot_detail.side_effect = error
    resp = client.get("/qc/1/compare_assets?task_id=10")
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "assets": []}
    assert cal.get_assets_by_task.call_count == 0
    assert cal.get_tasks.call_count == 0


def test_compare_assets_needs_task_id_and_login(client, cal):
    assert client.get("/qc/1/compare_assets").status_code == 422
    _app.dependency_overrides.clear()
    assert client.get("/qc/1/compare_assets?task_id=10").status_code == 401
    assert cal.get_shot_detail.call_count == 0


def test_targets_stay_on_opened_task(client, cal):
    """承認・リテイク・上申の相手は開いた作業。比較の一覧は asset_list と別。"""
    html = client.get("/qc/1?task_id=10").text
    assert "doApprove(1, 10)" in html
    assert "/director_retake_input?shot_id=1&task_id=10" in html
    target = re.search(r'id="qc-target".*?</p>', html, re.S).group(0)
    assert "Compositing" in target and "v002" in target
    # 版の履歴・選択欄・JS の _assets は開いた作業の版だけ
    assert re.findall(r'id="asset-row-(\d+)"', html) == ["102", "101"]
    assert _values(_select(html)) == ["102", "101"]
    assert "_taskId = 10;" in html
    assert "sample_20_" not in html
    # JS は別の作業の版を _assets へ混ぜない
    assert not re.search(r"_assets\s*(\.push|=\s*_assets\.concat|\.splice|\.unshift)", html)


def test_lead_submit_target_is_opened_task(client, cal):
    _ROLE[0] = "lead"
    html = client.get("/qc/1?task_id=10").text
    assert "const assetId = 102;" in html
    assert "task_id: 10," in html
    target = re.search(r'id="qc-submit-target".*?</p>', html, re.S).group(0)
    assert "Compositing" in target and "v002" in target
    html = client.get("/qc/1?task_id=10&asset_id=101").text
    assert "const assetId = 101;" in html
    assert "v001" in re.search(r'id="qc-submit-target".*?</p>', html, re.S).group(0)


def test_left_default_matches_select_and_labels_have_task_and_version(client, cal):
    html = client.get("/qc/1?task_id=10").text
    assert re.search(r'<option value="101" selected>', _select(html))
    assert 'id="compare-left-name">Compositing v001<' in html
    assert 'id="compare-right-name">Compositing v002<' in html
    assert '<optgroup label="Compositing（' in _select(html)


def test_single_asset_shows_placeholder_not_a_version(client, cal):
    cal.get_assets_by_task.side_effect = lambda tid, **kw: [dict(COMP[0])]
    html = client.get("/qc/1?task_id=10").text
    assert '<option value="" selected disabled>比較対象を選択</option>' in _select(html)
    assert 'id="compare-left-name">—<' in html


def test_same_type_tasks_are_told_apart(client, cal):
    cal.get_tasks.return_value = [
        CalendarTask(task_id=10, shot_id=1, type="FX", assignee_id=5, status="qc"),
        CalendarTask(task_id=20, shot_id=1, type="FX", assignee_id=6, status="wip"),
    ]
    cal.get_task.return_value = {"id": 10, "type": "FX", "status": "qc", "project_id": 33}
    html = client.get("/qc/1?task_id=10").text
    assert 'id="compare-right-name">FX #10 v002<' in html
    assert '"20": "FX #20"' in html or '"20":"FX #20"' in html


def test_without_task_id_groups_existing_list_by_task(client, cal):
    """task_id 無しは元からカット全体が候補。追加の取得をせず、作業ごとの見出しを付ける。"""
    html = client.get("/qc/1").text
    select = _select(html)
    assert select.count("<optgroup") == 3
    assert sorted(_values(select)) == ["101", "102", "201", "202", "301"]
    assert cal.get_shot_detail.call_count == 1
    assert cal.get_assets_by_task.call_count == 0
    assert "_taskId = null;" in html
    assert "作業の指定なし" in html
