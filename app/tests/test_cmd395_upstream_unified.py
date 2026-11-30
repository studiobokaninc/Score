"""cmd_395: カット画面(/shot/{id})とタスク画面(/task/{id})の『アップストリーム工程』を同じ規則に揃える。
規則: 案件全task → shotID一致 → dependsOn整列(Kahn) → name付。取れぬ/空/例外ならカット画面は従来の
get_tasks(shot_id) の素の順へ落とす。循環で漏れた task は末尾に足す。
★Calendar へは一切出ぬ(httpx 送信口を全て ConnectError・CalendarClient の各メソッドを偽物へ差替え)。
"""
import html as _html
import os
import re

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.adapters.dto import CalendarShot, CalendarTask
from app.deps import get_actor_id
from app.helpers.upstream_tasks import sort_same_shot_tasks
from app.main import app

SHOT_ID = 979
SHOT_CODE = "SHOT_979"
PROJECT_ID = 115


def _t(i, name, typ, deps=(), shot=SHOT_CODE):
    return {"id": i, "name": name, "type": typ, "status": "wip", "shotID": shot,
            "shot_id": SHOT_ID if shot == SHOT_CODE else 5, "dependsOn": list(deps), "assigned_to": 1}


# 返却順(登録順)は依存順と食い違う: Comp(13)→Light(12)→Anim(11)→Layout(10)。他 shot のタスク(99)も混在。
DEFAULT_TASKS = [
    _t(13, "Comp作業", "Composite", [12]),
    _t(99, "他ショット作業", "FX", [], shot="SHOT_005"),
    _t(12, "Light作業", "Lighting", [11]),
    _t(11, "Anim作業", "Animation", [10]),
    _t(10, "Layout作業", "Layout"),
]


@pytest.fixture
def client(monkeypatch):
    import app.adapters.calendar_client as cc

    def _boom(*a, **k):
        raise httpx.ConnectError("blocked by test (no Calendar network)")
    for n in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, n, _boom)

    st = {"project_tasks": list(DEFAULT_TASKS), "by_project_raises": False, "calls": 0,
          "shot_tasks": [CalendarTask(task_id=i, shot_id=SHOT_ID, type=ty, assignee_id=1, status="wip")
                         for i, ty in ((13, "Composite"), (12, "Lighting"), (11, "Animation"), (10, "Layout"))]}

    def get_by_project(self, pid, *a, **k):
        st["calls"] += 1
        if st["by_project_raises"]:
            raise RuntimeError("calendar down")
        return st["project_tasks"] if pid == PROJECT_ID else []

    monkeypatch.setattr("app.routers.pages_shot.resolve_project_name", lambda pid, uid, **kw: "P")
    monkeypatch.setattr("app.routers.pages_shot.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_users", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_me", lambda self, *a, **kw: None)
    monkeypatch.setattr(cc.CalendarClient, "next_version", lambda self, *a, **kw: "v001")
    monkeypatch.setattr(cc.CalendarClient, "get_assets_by_task", lambda self, *a, **kw: [])
    monkeypatch.setattr(cc.CalendarClient, "get_shot_detail", lambda self, *a, **kw: {})
    monkeypatch.setattr(cc.CalendarClient, "get_shot",
                        lambda self, sid, *a, **kw: CalendarShot(shot_id=SHOT_ID, project_id=PROJECT_ID, name="s",
                                                                 status="", shot_code=SHOT_CODE) if sid == SHOT_ID else None)
    monkeypatch.setattr(cc.CalendarClient, "get_tasks", lambda self, sid, *a, **kw: list(st["shot_tasks"]))
    monkeypatch.setattr(cc.CalendarClient, "get_tasks_by_project", get_by_project)
    monkeypatch.setattr(cc.CalendarClient, "get_task",
                        lambda self, tid, *a, **kw: {"id": tid, "shot_id": SHOT_ID, "project_id": PROJECT_ID,
                                                     "shotID": SHOT_CODE, "type": "Lighting", "status": "wip", "name": "Light作業"})
    app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(app) as c:
        c.state = st
        yield c
    app.dependency_overrides.clear()


_ITEM = re.compile(r'<a href="/task/(\d+)".*?translate="no">(.*?)</div>', re.S)


def _expected(ids):
    names = {t["id"]: t["name"] for t in DEFAULT_TASKS}
    return [(i, names[i]) for i in ids]


def _page_items(resp):
    """上流カードだけ(次の大きなカードまで)を切り出して (task_id, 表示名) を返す。"""
    seg = resp.text.split("⬆️ アップストリーム工程</h2>", 1)[1]
    end = seg.find("</div>\n      </div>")
    seg = seg[: end if end > 0 else len(seg)]
    return [(int(m.group(1)), _html.unescape(m.group(2)).strip()) for m in _ITEM.finditer(seg)]


class TestSameOnBothScreens:
    def test_cut_and_task_screens_show_same_order_count_and_name(self, client):
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        task = _page_items(client.get("/task/12"))
        assert cut == task
        assert cut == _expected([10, 11, 12, 13])  # 依存順(返却順 13,12,11,10 とは逆)・name つき

    def test_cut_screen_uses_dependency_order_not_return_order(self, client):
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        assert [i for i, _ in cut] == [10, 11, 12, 13]

    def test_other_shot_tasks_do_not_leak_in(self, client):
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        assert 99 not in [i for i, _ in cut] and len(cut) == 4

    def test_project_id_resolved_from_shot_when_query_missing(self, client):
        cut = _page_items(client.get(f"/shot/{SHOT_ID}"))
        assert cut == _expected([10, 11, 12, 13])


class TestFallbackNeverWorse:
    def test_project_fetch_exception_falls_back_to_raw_get_tasks_order(self, client):
        client.state["by_project_raises"] = True
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        assert [i for i, _ in cut] == [13, 12, 11, 10]  # 従来どおり素の返却順
        assert cut[0][1] == "Composite"  # name 無し→type 表示(従来どおり)

    def test_no_matching_tasks_falls_back_to_raw(self, client):
        client.state["project_tasks"] = [_t(99, "他", "FX", shot="SHOT_005")]
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        assert [i for i, _ in cut] == [13, 12, 11, 10]

    def test_task_screen_fallback_unchanged(self, client):
        client.state["by_project_raises"] = True
        task = _page_items(client.get("/task/12"))
        assert [i for i, _ in task] == [13, 12, 11, 10]

    def test_nonexistent_shot_branch_unchanged(self, client):
        # shot 不在 + project_id: shotID 未設定の task を出す従来分岐(上流の組み直しは起きぬ)
        client.state["project_tasks"] = DEFAULT_TASKS + [_t(50, "未紐付け", "Misc", shot="")]
        r = client.get(f"/shot/0?project_id={PROJECT_ID}")
        assert [i for i, _ in _page_items(r)] == [50]


class TestCycle:
    def test_cycle_members_are_appended_not_dropped_helper(self):
        ts = [_t(1, "a", "A"), _t(2, "b", "B", [3]), _t(3, "c", "C", [2])]
        assert [t["id"] for t in sort_same_shot_tasks(ts)] == [1, 2, 3]

    def test_cycle_members_are_appended_not_dropped_both_screens(self, client):
        client.state["project_tasks"] = [_t(1, "a", "A"), _t(2, "b", "B", [3]), _t(3, "c", "C", [2])]
        cut = _page_items(client.get(f"/shot/{SHOT_ID}?project_id={PROJECT_ID}"))
        assert [i for i, _ in cut] == [1, 2, 3]
        assert cut == _page_items(client.get("/task/1"))

    def test_other_shot_dependency_is_ignored(self):
        ts = [_t(1, "a", "A", [777]), _t(2, "b", "B", [1])]
        assert [t["id"] for t in sort_same_shot_tasks(ts)] == [1, 2]
