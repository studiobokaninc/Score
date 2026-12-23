"""cmd_462: 同じカット番号でもショット(SEQ)が違えば別のカットとして扱う。

s58 の c011A(shot 101)と s57B の c011A(shot 202)を必ず併置する。Calendar は偽物のみ。
"""
import os
import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.adapters.dto import CalendarShot, CalendarTask
from app.deps import get_actor_id
from app.main import app

_SECRET = "test_secret_key_32bytes_minimum!"
PID = 7


def _headers() -> dict:
    exp = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"Authorization": "Bearer " + jwt.encode({"sub": "sato@studio.jp", "exp": exp}, _SECRET, algorithm="HS256")}


def _shot(sid, seq, code):
    return CalendarShot(shot_id=sid, project_id=PID, name=code, status="in_progress", shot_code=code, seq_code=seq)


def _task(tid, seq, code, shot_id=None, name=None):
    return {"id": tid, "name": name or f"工程{tid}", "type": "FX", "status": "wip", "project_id": PID,
            "shot_id": shot_id, "shotID": code, "seqID": seq, "assigned_to": None, "dependsOn": []}


def _default_shots():
    return [_shot(101, "s58", "c011A"), _shot(202, "s57B", "c011A")]


def _default_tasks(with_shot_id=True):
    a, b = (101, 202) if with_shot_id else (None, None)
    return [_task(1, "s58", "c011A", a), _task(2, "s57B", "c011A", b), _task(3, "s57B", "c011A", b)]


@pytest.fixture()
def world(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", _SECRET)
    monkeypatch.setenv("CALENDAR_MOCK", "0")
    monkeypatch.setenv("CALENDAR_API_BASE_URL", "http://127.0.0.1:9")
    state = {"shots": _default_shots(), "tasks": _default_tasks()}
    import app.adapters.calendar_client as cc

    def get_shot(self, sid, *a, **kw):
        return next((s for s in state["shots"] if s.shot_id == sid), None)

    def get_task(self, tid, *a, **kw):
        return next((t for t in state["tasks"] if t["id"] == tid), {})

    def get_tasks(self, sid, *a, **kw):
        return [CalendarTask(task_id=t["id"], shot_id=sid, type=t["type"], status=t["status"], assignee_id=0)
                for t in state["tasks"] if t["shot_id"] == sid]

    fakes = {
        "get_shots": lambda self, *a, **kw: state["shots"],
        "get_shot": get_shot, "get_task": get_task, "get_tasks": get_tasks,
        "get_tasks_by_project": lambda self, *a, **kw: state["tasks"],
        "get_my_tasks": lambda self, *a, **kw: [],
        "get_my_projects": lambda self, *a, **kw: [{"id": PID, "name": "KDF"}],
        "get_my_project_detail": lambda self, *a, **kw: {},
        "get_users": lambda self, *a, **kw: [],
        "get_shot_detail": lambda self, *a, **kw: {},
    }
    for name, fn in fakes.items():
        monkeypatch.setattr(cc.CalendarClient, name, fn)
    for mod in ("pages_project_detail", "pages_shot"):
        monkeypatch.setattr(f"app.routers.{mod}.resolve_project_name", lambda *a, **kw: "KDF")
    monkeypatch.setattr("app.routers.pages_project_detail.resolve_project_members", lambda *a, **kw: [])
    monkeypatch.setattr("app.routers.pages_breadcrumb._actor_can_see_project", lambda *a, **kw: True)
    return state


@pytest.fixture()
def client(world):
    app.dependency_overrides[get_actor_id] = lambda: "42"
    with TestClient(app) as c:
        c.headers.update(_headers())
        yield c
    app.dependency_overrides.clear()


def _rows(client):
    """案件詳細の行: [(SEQ, 番号, 飛び先の shot_id | None, 不明か, {task id})]。"""
    html = client.get(f"/project_detail/{PID}").text
    out = []
    for chunk in html.split("data-shot-li")[1:]:
        m = re.search(r'data-shot-id="(\d*)" data-shot-code="([^"]*)"(?: data-shot-seq="([^"]*)")?', chunk)
        if not m:
            continue
        link = re.search(r'href="/shot/(\w+)\?project_id', chunk)
        seq = m.group(3)
        if seq is None:   # 直す前の画面は行に SEQ を持たぬ
            seq = ""
        out.append({"seq": seq, "code": m.group(2), "link": link.group(1) if link else None,
                    "sid": int(m.group(1)) if m.group(1) else None, "unknown": "ショット不明" in chunk.split("data-shot-code")[0],
                    "tasks": {int(t) for t in re.findall(r'href="/task/(\d+)"', chunk)}})
    return out


def _by_tasks(rows):
    return {frozenset(r["tasks"]): r["sid"] for r in rows}


def _upstream_ids(client, url):
    html = client.get(url).text
    seg = html.split("アップストリーム工程", 1)[1]
    seg = seg[:seg.index("</ul>")] if "</ul>" in seg else seg
    return sorted({int(x) for x in re.findall(r'href="/task/(\d+)', seg)})


def _crumb_ids(client, sid):
    body = client.get(f"/api/breadcrumb/siblings?level=task&project_id={PID}&shot_id={sid}").json()
    return sorted(int(i["href"].rsplit("/", 1)[1]) for i in body["items"])


def _bundle(client):
    body = client.get(f"/api/breadcrumb/bundle?scope=project&project_id={PID}").json()
    return {int(k): sorted(t["id"] for t in v) for k, v in body["tasks"].items()}


# ---- 案件詳細(A / A2) ----
def test_project_detail_links_each_cut_to_its_own_shot(client):
    assert _by_tasks(_rows(client)) == {frozenset({1}): 101, frozenset({2, 3}): 202}


def test_project_detail_order_of_shot_table_does_not_matter(client, world):
    world["shots"] = list(reversed(world["shots"]))
    assert _by_tasks(_rows(client)) == {frozenset({1}): 101, frozenset({2, 3}): 202}


def test_project_detail_without_task_shot_id(client, world):
    world["tasks"] = _default_tasks(with_shot_id=False)
    assert _by_tasks(_rows(client)) == {frozenset({1}): 101, frozenset({2, 3}): 202}


def test_project_detail_missing_seq_is_unknown_not_guessed(client, world):
    world["tasks"] = _default_tasks(with_shot_id=False) + [_task(4, None, "c011A")]
    rows = _rows(client)
    row = next(r for r in rows if 4 in r["tasks"])
    assert row["tasks"] == {4} and row["sid"] is None and row["link"] is None and row["unknown"]
    assert "/shot/None" not in client.get(f"/project_detail/{PID}").text


def test_project_detail_wrong_seqid_with_shot_id_goes_to_right_shot(client, world):
    world["tasks"] = [_task(1, "KDF", "c011A", 101), _task(2, "s57B", "c011A", 202)]
    rows = _rows(client)
    assert _by_tasks(rows) == {frozenset({1}): 101, frozenset({2}): 202}
    assert {r["seq"] for r in rows} == {"s58", "s57B"}


def test_player_title_carries_seq(client):
    assert {r["seq"] for r in _rows(client)} == {"s58", "s57B"}


def test_csv_keeps_the_two_cuts_apart(client, world):
    world["tasks"] = _default_tasks(with_shot_id=False) + [_task(4, None, "c011A")]
    text = client.get(f"/project_detail/{PID}/export.csv").content.decode("cp932")
    assert "s58,c011A,工程1" in text and "s57B,c011A,工程2" in text
    assert "c011A(ショット不明),工程4" in text


# ---- カット画面・タスク画面の上流工程(B) ----
@pytest.mark.parametrize("with_shot_id", [True, False])
def test_upstream_of_task_screen(client, world, with_shot_id):
    world["tasks"] = _default_tasks(with_shot_id)
    assert _upstream_ids(client, "/task/1") == [1]
    assert _upstream_ids(client, "/task/2") == [2, 3]


@pytest.mark.parametrize("with_shot_id", [True, False])
def test_upstream_of_cut_screen(client, world, with_shot_id):
    world["tasks"] = _default_tasks(with_shot_id)
    assert _upstream_ids(client, f"/shot/101?project_id={PID}") == [1]
    assert _upstream_ids(client, f"/shot/202?project_id={PID}") == [2, 3]


def test_cut_screen_heading_shows_seq(client):
    a = client.get(f"/shot/101?project_id={PID}").text
    b = client.get(f"/shot/202?project_id={PID}").text
    assert "s58 / c011A — 作業詳細" in a and "s57B / c011A — 作業詳細" in b


# ---- パンくず(C / C2) ----
@pytest.mark.parametrize("with_shot_id", [True, False])
def test_breadcrumb_task_level(client, world, with_shot_id):
    world["tasks"] = _default_tasks(with_shot_id)
    assert _crumb_ids(client, 101) == [1]
    assert _crumb_ids(client, 202) == [2, 3]


@pytest.mark.parametrize("with_shot_id", [True, False])
def test_breadcrumb_bundle(client, world, with_shot_id):
    world["tasks"] = _default_tasks(with_shot_id)
    assert _bundle(client) == {101: [1], 202: [2, 3]}


def test_breadcrumb_bundle_leaves_unknown_task_out(client, world):
    world["tasks"] = _default_tasks(False) + [_task(4, None, "c011A")]
    assert _bundle(client) == {101: [1], 202: [2, 3]}


# ---- 綴りの揺れ ----
@pytest.mark.parametrize("seq_a,seq_b,code_a,code_b", [
    ("s57A", "s57B", "c011", "c011"),                        # ショットの英字違い
    ("s58", "s57B", "C011A", "c011a"),                       # 大文字小文字
    ("s58", "s57B", "s58_c011A", "s57B_c011A"),              # 番号に SEQ 入り(区切りあり)
    ("s58", "s57B", "s58c011A", "s57Bc011A"),                # 同(区切りなし)
])
def test_spelling_variants(client, world, seq_a, seq_b, code_a, code_b):
    world["shots"] = [_shot(101, seq_a, code_a), _shot(202, seq_b, code_b)]
    world["tasks"] = [_task(1, seq_a, code_a), _task(2, seq_b, code_b)]
    assert _by_tasks(_rows(client)) == {frozenset({1}): 101, frozenset({2}): 202}
    assert _bundle(client) == {101: [1], 202: [2]}


@pytest.mark.parametrize("task_code,task_seq", [
    ("s58c011A", None), ("s58_c011A", None), ("c011A", "S58 "), ("c011a", "s58"),
])
def test_task_spelled_differently_from_table(client, world, task_code, task_seq):
    world["tasks"] = [_task(1, task_seq, task_code), _task(2, "s57B", "c011A")]
    assert _bundle(client) == {101: [1], 202: [2]}


def test_cut_letter_variants_are_separate(client, world):
    world["shots"] = [_shot(1, "s58", "c011A"), _shot(2, "s58", "c011B"), _shot(3, "s58", "c011C")]
    world["tasks"] = [_task(i, "s58", f"c011{x}") for i, x in ((1, "A"), (2, "B"), (3, "C"))]
    assert _bundle(client) == {1: [1], 2: [2], 3: [3]}


def test_named_shot_that_is_not_registered_is_not_merged(client, world):
    world["shots"] = [_shot(202, "s57B", "c011A")]
    world["tasks"] = [_task(1, "s58", "c011A"), _task(2, "s57B", "c011A")]
    assert _bundle(client) == {202: [2]}
    assert _upstream_ids(client, "/task/2") == [2]


# ---- 旧データ・他案件は今のまま ----
def test_unique_cut_with_odd_seqid_still_resolves(client, world):
    world["shots"] = [_shot(5, "sq01", "c01")]
    world["tasks"] = [_task(1, "marukome", "c01"), _task(2, None, "c01")]
    assert _bundle(client) == {5: [1, 2]}


def test_cut_missing_from_table_keeps_its_row(client, world):
    world["shots"] = [_shot(5, "sq01", "c01")]
    world["tasks"] = [_task(1, "sq01", "c10"), _task(2, "sq01", "c10")]
    rows = _rows(client)
    assert [(r["code"], r["tasks"], r["sid"], r["unknown"]) for r in rows] == [("c10", {1, 2}, None, False)]
    assert _upstream_ids(client, "/task/1") == [1, 2]


# ---- カット名が表と違う task(改名等)は、shot_id でパンくずに残す ----
def _renamed_cut(world):
    world["shots"] = [_shot(101, "s58", "c010")]
    world["tasks"] = [_task(1, "s58", "c10", 101)]


def test_breadcrumb_siblings_keeps_renamed_cut_task_by_shot_id(client, world):
    _renamed_cut(world)
    assert _crumb_ids(client, 101) == [1]


def test_breadcrumb_bundle_keeps_renamed_cut_task_by_shot_id(client, world):
    _renamed_cut(world)
    assert _bundle(client) == {101: [1]}


def test_breadcrumb_siblings_mixes_renamed_and_matching_tasks(client, world):
    world["shots"] = [_shot(101, "s58", "c010")]
    world["tasks"] = [_task(1, "s58", "c10", 101), _task(2, "s58", "c010", 101)]
    assert _crumb_ids(client, 101) == [1, 2]
    assert _bundle(client) == {101: [1, 2]}
