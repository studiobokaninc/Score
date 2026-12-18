"""cmd_424⑦: project_detail の『ソート』— 左端のボタン・メンバー選択・担当のカットへ絞る。

- 画面: 『ソート』ボタンが一覧の左端(最初)に在る・選択の表示(Shift 複数選択の案内)・決定/キャンセル
- データ: 各カットの li に担当者 id(data-assignees)・選べるメンバーは「カットの担当者+案件の参加者」(重複なし)
- 切替点: PD_SORT_MODE が一箇所・filter と reorder の両実装・既定は filter
- 既存を壊さぬ: ?seq= の寄せ・左右分割・プレーヤー・全部展開/収納
- 安全: メンバー名に script を含めてもエスケープされる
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


def _task(tid, seq, shot, who=None):
    return {"id": tid, "name": f"t{tid}", "type": "other", "status": "wip",
            "shotID": shot, "seqID": seq, "assigned_to": who,
            "status_color": None, "status_label": None, "status_category": None}


class _Shot:
    def __init__(self, sid, code, seq):
        self.shot_id = sid
        self.id = sid
        self.shot_code = code
        self.seq_code = seq
        self.status = "in_progress"


def _open(client, monkeypatch, users=None, members=None, tasks=None):
    import app.adapters.calendar_client as cc
    tasks = tasks if tasks is not None else [
        _task(1, "01_lookdev", "e0400", 7),
        _task(2, "01_lookdev", "e0400", 8),
        _task(3, "01_lookdev", "e0410", 8),
        _task(4, "02_comp", "e0500", None),
    ]
    shots = [_Shot(11, "e0400", "01_lookdev"), _Shot(12, "e0410", "01_lookdev"), _Shot(13, "e0500", "02_comp")]
    users = users if users is not None else [{"id": 7, "name": "佐藤"}, {"id": 8, "name": "鈴木"}]
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_name", lambda pid, uid, **kw: "Score検証")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members",
                        lambda *a, **kw: members or [])
    monkeypatch.setattr(cc.CalendarClient, "get_shots", lambda self, *a, **kw: shots)
    monkeypatch.setattr(cc.CalendarClient, "get_my_tasks", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_my_project_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: users)
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", lambda self, *a, **kw: tasks)
    resp = client.get("/project_detail/126", headers=_auth_headers())
    assert resp.status_code == 200
    return resp.text


class TestButtonAndModal:
    def test_sort_button_is_leftmost_of_fixed_actions(self, client, monkeypatch):
        # cmd_430: 『ソート』は固定の並び(全部展開・全部収納・CSV)の左端へ移った
        html = _open(client, monkeypatch)
        i_btn = html.index('id="pd-sort-btn"')
        assert html.index('id="pd-fixed-actions"') < i_btn
        assert i_btn < html.index('id="btn-expand-all"')
        assert ">ソート</button>" in html

    def test_modal_explains_shift_and_has_confirm_cancel(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert 'id="pd-sort-modal"' in html
        assert "Shift" in html
        assert 'id="pd-sort-ok"' in html and "キャンセル" in html

    def test_release_label_is_in_script(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert "ソート解除" in html


class TestMembersAndAssignees:
    def test_members_are_cut_assignees_unique_with_counts(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        opts = re.findall(r'data-uid="([^"]+)"', html)
        assert sorted(opts) == ["7", "8"]
        # 鈴木(8)は 2 カット(e0400・e0410)・佐藤(7)は 1 カット
        assert re.search(r'data-uid="8".*?2 カット', html, re.S)
        assert re.search(r'data-uid="7".*?1 カット', html, re.S)

    def test_li_carries_assignee_ids(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        lis = re.findall(r'<li[^>]*data-shot-li[^>]*data-assignees="([^"]*)"', html)
        assert sorted(lis) == ["", "7 8", "8"]

    def test_project_participants_are_included_even_without_a_cut(self, client, monkeypatch):
        html = _open(client, monkeypatch, members=[{"user_id": 99, "name": "田中"}])
        assert 'data-uid="99"' in html and "田中" in html

    def test_no_members_shows_empty_note_and_page_renders(self, client, monkeypatch):
        html = _open(client, monkeypatch, tasks=[_task(1, "01_lookdev", "e0400", None)], users=[])
        assert "選べるメンバーがいません" in html
        assert 'id="pd-sort-btn"' in html

    def test_member_name_is_escaped(self, client, monkeypatch):
        html = _open(client, monkeypatch, users=[{"id": 7, "name": "<script>alert(1)</script>"}, {"id": 8, "name": "鈴木"}])
        assert "<script>alert(1)</script>" not in html


class TestSwitchPoint:
    def test_single_mode_switch_default_filter(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert html.count("var PD_SORT_MODE = ") == 1
        assert "var PD_SORT_MODE = 'filter';" in html

    def test_both_modes_implemented(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert "filter: {" in html and "reorder: {" in html


class TestTaskLevelFilterAndMemory:
    def test_each_task_carries_its_assignee(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        got = re.findall(r'<a href="/task/(\d+)" data-sort-task data-assignee="([^"]*)"', html)
        assert dict(got) == {"1": "7", "2": "8", "3": "8", "4": ""}

    def test_task_judgment_is_in_one_place(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert html.count("function pdSortTaskMatch(") == 1
        # カット単位の判定は工程の判定から導く(別の担当者判定を持たぬ)
        assert "function _pdSortShotMatch(" in html and "pdSortTaskMatch(t, ids)" in html
        assert "data-assignees') || '').split" not in html

    def test_filter_hides_non_matching_tasks(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert "pdSortTaskMatch(t, ids)" in html and "toggle('pd-sort-off', !pdSortTaskMatch" in html

    def test_memory_is_keyed_by_project_and_guarded(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert "var PD_SORT_KEY = 'pdSort:v1:126';" in html
        for fn in ("_pdSortSave", "_pdSortForget", "_pdSortLoad"):
            body = html[html.index("function " + fn):]
            body = body[: body.index("\n    }") ]
            assert "try {" in body and "catch (e)" in body, fn

    def test_memory_other_project_uses_other_key(self, client, monkeypatch):
        import app.adapters.calendar_client as cc  # noqa: F401
        _open(client, monkeypatch)
        resp = client.get("/project_detail/127", headers=_auth_headers())
        assert resp.status_code == 200
        assert "var PD_SORT_KEY = 'pdSort:v1:127';" in resp.text

    def test_release_forgets_and_load_restores_by_default(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        rel = html[html.index("function pdSortRelease"):]
        rel = rel[: rel.index("\n    }")]
        assert "_pdSortForget()" in rel
        assert "DOMContentLoaded" in html and "_pdSortApply(s.ids, s.names)" in html

    def test_confirm_saves_memory(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        conf = html[html.index("function pdSortConfirm"):]
        conf = conf[: conf.index("\n    }")]
        assert "_pdSortSave(ids, names)" in conf


class TestNoBreakage:
    def test_seq_focus_still_works(self, client, monkeypatch):
        import app.adapters.calendar_client as cc  # noqa: F401
        html = _open(client, monkeypatch)
        assert "var n = " in html and "function toggleSeq" in html

    def test_split_player_and_bulk_buttons_kept(self, client, monkeypatch):
        html = _open(client, monkeypatch)
        assert 'id="pd-list"' in html and 'id="pd-player"' in html
        assert 'id="btn-expand-all"' in html and "function setAllAccordions" in html
