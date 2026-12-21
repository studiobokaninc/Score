"""cmd_439: パンくずの各段へホバー → 同じ階層の兄弟の一覧(取得口と共通部品の配線)。

- 兄弟一覧の取得(案件/シーケンス/カット/タスク)・今いる行の印・並び・件数の頭打ち
- 権限での絞り込み: 見てはならぬ案件を一覧に出さぬ・案件を見てよい者でなければ 403(fail-closed)・他案件のカットの task を覗けぬ
- 段そのものを押した時の遷移先(各画面のパンくずの href)が不変
- 共通部品(マクロ・読み込み)の配線

実 DB・実 .env・実 Calendar には触れない(偽 Calendar クライアントのみ)。
"""
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.routers import pages_breadcrumb

APP_DIR = Path(__file__).resolve().parent.parent
TEMPLATES = APP_DIR / "templates"

ADMIN = "31"      # 全体の管理者
MEMBER_A = "42"   # 案件 A の明示メンバー(全体の役職は user)
DIRECTOR_B = "5"  # 案件 B の director(明示メンバーではない)
NOBODY = "77"     # どの案件にも関わらぬ

PROJ_A, PROJ_B, PROJ_C = 126, 200, 300
ALL_PROJECTS = [
    {"id": PROJ_A, "name": "KDF", "status": "active"},
    {"id": PROJ_B, "name": "Beta案件", "status": "active"},
    {"id": PROJ_C, "name": "Gamma終了案件", "status": "completed"},
]
ROLES = {PROJ_A: {"director": 29, "pm": 32, "lead": 47}, PROJ_B: {"director": 5, "pm": 6, "lead": 7}, PROJ_C: {}}
GLOBAL_ROLE = {ADMIN: "admin"}


def _shot(sid, project_id, seq, code):
    return SimpleNamespace(shot_id=sid, project_id=project_id, name=code, status="wip", shot_code=code, seq_code=seq)


def make_cal(shots=None, tasks=None):
    cal = MagicMock()
    cal.get_projects.return_value = ALL_PROJECTS
    cal.get_my_projects.side_effect = lambda actor_user_id=None, **kw: (
        [ALL_PROJECTS[0]] if str(actor_user_id) == MEMBER_A else []
    )
    cal.get_project_roles.side_effect = lambda project_id, actor_user_id=None, **kw: dict(ROLES.get(int(project_id), {}))
    cal.get_shots.side_effect = lambda project_id, actor_user_id=None, **kw: [
        s for s in (shots or []) if s.project_id == project_id
    ]
    cal.get_tasks_by_project.return_value = tasks or []
    cal.get_tasks.return_value = []
    return cal


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test_secret_key_32bytes_minimum!")
    monkeypatch.setattr(
        pages_breadcrumb, "get_actor_role", lambda actor_id: GLOBAL_ROLE.get(str(actor_id), "user")
    )


def _client(monkeypatch, actor, cal):
    monkeypatch.setattr(pages_breadcrumb, "get_calendar_client", lambda: cal)
    app = FastAPI()
    app.include_router(pages_breadcrumb.router)
    app.dependency_overrides[get_actor_id] = lambda: actor
    return TestClient(app)


SHOTS_A = [
    _shot(1, PROJ_A, "s58", "c010"),
    _shot(2, PROJ_A, "s58", "c011B"),
    _shot(3, PROJ_A, "s58", "c011A"),
    _shot(4, PROJ_A, "s58", "c2"),
    _shot(5, PROJ_A, "s59", "c001"),
    _shot(6, PROJ_A, "s60", "c001"),
    _shot(9, PROJ_B, "s01", "b001"),
]


# ---------------------------------------------------------------- シーケンス・カット
class TestSeqAndShot:
    def test_shot_level_lists_same_seq_only_with_current_marked(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 2})
        assert r.status_code == 200
        items = r.json()["items"]
        labels = [i["label"] for i in items]
        # 同じシーケンス(s58)のカットだけ・自然順(c2 < c010 < c011A < c011B)
        assert labels == ["c2", "c010", "c011A", "c011B"]
        cur = [i for i in items if i["current"]]
        assert [i["label"] for i in cur] == ["c011B"]
        # 押した先はそのカットの頁(パンくずの shot の段と同じ形)
        assert {i["label"]: i["href"] for i in items}["c011B"] == f"/shot/2?project_id={PROJ_A}"

    def test_shot_level_never_includes_other_seq_or_other_project_shots(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 5})
        assert [i["label"] for i in r.json()["items"]] == ["c001"]
        assert "b001" not in r.text

    def test_shot_level_seq_spelling_variants_are_folded(self, monkeypatch):
        shots = [_shot(1, PROJ_A, "S58", "c010"), _shot(2, PROJ_A, "s58", "c020")]
        c = _client(monkeypatch, MEMBER_A, make_cal(shots))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "seq": " s58 "})
        assert [i["label"] for i in r.json()["items"]] == ["c010", "c020"]

    def test_seq_level_lists_project_seqs_with_seq_href(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "seq", "project_id": PROJ_A, "seq": "s58"})
        items = r.json()["items"]
        assert [i["label"] for i in items] == ["s58", "s59", "s60"]
        assert [i["current"] for i in items] == [True, False, False]
        assert items[1]["href"] == f"/project_detail/{PROJ_A}?seq=s59"

    def test_seq_href_is_url_encoded(self, monkeypatch):
        shots = [_shot(1, PROJ_A, "s 58&x=1", "c010")]
        c = _client(monkeypatch, MEMBER_A, make_cal(shots))
        r = c.get("/api/breadcrumb/siblings", params={"level": "seq", "project_id": PROJ_A, "seq": "s 58&x=1"})
        assert r.json()["items"][0]["href"] == f"/project_detail/{PROJ_A}?seq=s%2058%26x%3D1"

    def test_current_seq_kept_even_if_not_in_shot_table(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "seq", "project_id": PROJ_A, "seq": "s99"})
        items = r.json()["items"]
        assert any(i["label"] == "s99" and i["current"] for i in items)

    def test_many_shots_are_capped_and_current_is_kept(self, monkeypatch):
        shots = [_shot(i, PROJ_A, "s58", f"c{i:04d}") for i in range(1, 801)]
        c = _client(monkeypatch, MEMBER_A, make_cal(shots))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 790})
        body = r.json()
        assert body["total"] == 800 and body["truncated"] is True
        assert len(body["items"]) == pytest_max()
        assert any(i["current"] and i["label"] == "c0790" for i in body["items"])

    def test_response_is_not_cacheable(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 2})
        assert "no-store" in r.headers["cache-control"]


def pytest_max():
    return pages_breadcrumb.MAX_ITEMS


# ---------------------------------------------------------------- 案件
class TestProjectLevel:
    def test_non_member_sees_only_visible_projects(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        items = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_A}).json()["items"]
        assert [i["label"] for i in items] == ["KDF"]   # Beta案件は見てよい者ではないので出ない
        assert items[0]["current"] is True

    def test_director_of_other_project_sees_it_via_role(self, monkeypatch):
        c = _client(monkeypatch, DIRECTOR_B, make_cal(SHOTS_A))
        items = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_B}).json()["items"]
        assert [i["label"] for i in items] == ["Beta案件"]

    def test_admin_sees_all_but_finished_ones_are_hidden_unless_current(self, monkeypatch):
        c = _client(monkeypatch, ADMIN, make_cal(SHOTS_A))
        items = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_A}).json()["items"]
        assert [i["label"] for i in items] == ["Beta案件", "KDF"]  # 自然順(日本語/英字は casefold 比較)
        assert items[[i["label"] for i in items].index("KDF")]["current"] is True
        # 終了した案件が今いる案件なら残す
        items2 = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_C}).json()["items"]
        assert any(i["label"] == "Gamma終了案件" and i["current"] for i in items2)

    def test_nobody_sees_nothing(self, monkeypatch):
        c = _client(monkeypatch, NOBODY, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_A})
        assert r.json()["items"] == []

    def test_project_href_is_project_detail(self, monkeypatch):
        c = _client(monkeypatch, ADMIN, make_cal(SHOTS_A))
        items = c.get("/api/breadcrumb/siblings", params={"level": "project", "project_id": PROJ_A}).json()["items"]
        assert {i["label"]: i["href"] for i in items}["Beta案件"] == f"/project_detail/{PROJ_B}"


# ---------------------------------------------------------------- 権限(新たな抜け道を作らぬ)
class TestAuthorization:
    @pytest.mark.parametrize("level,extra", [("seq", {"seq": "s58"}), ("shot", {"shot_id": 2}), ("task", {"shot_id": 2})])
    def test_non_viewer_gets_403_and_no_data(self, monkeypatch, level, extra):
        c = _client(monkeypatch, NOBODY, make_cal(SHOTS_A, tasks=[{"id": 1, "name": "秘", "shot_id": 2}]))
        r = c.get("/api/breadcrumb/siblings", params={"level": level, "project_id": PROJ_A, **extra})
        assert r.status_code == 403
        assert "c011B" not in r.text and "秘" not in r.text

    def test_member_of_a_cannot_list_project_b(self, monkeypatch):
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A))
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_B, "shot_id": 9})
        assert r.status_code == 403

    def test_fail_closed_when_calendar_roles_and_membership_unavailable(self, monkeypatch):
        cal = make_cal(SHOTS_A)
        cal.get_my_projects.side_effect = RuntimeError("down")
        cal.get_project_roles.side_effect = RuntimeError("down")
        c = _client(monkeypatch, MEMBER_A, cal)
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 2})
        assert r.status_code == 403

    def test_fail_closed_when_global_role_unresolvable(self, monkeypatch):
        def boom(actor_id):
            raise RuntimeError("calendar down")
        monkeypatch.setattr(pages_breadcrumb, "get_actor_role", boom)
        cal = make_cal(SHOTS_A)
        cal.get_my_projects.side_effect = RuntimeError("down")
        cal.get_project_roles.side_effect = RuntimeError("down")
        c = _client(monkeypatch, ADMIN, cal)
        r = c.get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 2})
        assert r.status_code == 403

    def test_task_of_a_shot_in_another_project_is_not_exposed(self, monkeypatch):
        # 案件 A を見てよい者が、案件 A の URL に他案件(B)のカット id を差し込んでも task は出ぬ
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A, tasks=[{"id": 77, "name": "他案件task", "shot_id": 9}]))
        r = c.get("/api/breadcrumb/siblings", params={"level": "task", "project_id": PROJ_A, "shot_id": 9})
        assert r.status_code == 403 and "他案件task" not in r.text

    def test_bad_level_and_missing_args(self, monkeypatch):
        c = _client(monkeypatch, ADMIN, make_cal(SHOTS_A))
        assert c.get("/api/breadcrumb/siblings", params={"level": "evil"}).status_code == 422
        assert c.get("/api/breadcrumb/siblings", params={"level": "shot"}).status_code == 422
        assert c.get("/api/breadcrumb/siblings", params={"level": "task", "project_id": PROJ_A}).status_code == 422

    def test_requires_login(self, monkeypatch):
        monkeypatch.setattr(pages_breadcrumb, "get_calendar_client", lambda: make_cal(SHOTS_A))
        app = FastAPI()
        app.include_router(pages_breadcrumb.router)   # get_actor_id を差し替えぬ=実物(JWT 必須)
        r = TestClient(app).get("/api/breadcrumb/siblings", params={"level": "project"})
        assert r.status_code == 401


# ---------------------------------------------------------------- タスク
class TestTaskLevel:
    def test_tasks_of_same_shot(self, monkeypatch):
        tasks = [
            {"id": 10, "name": "統合コンプ COMP", "shot_id": 2, "shotID": "c011B"},
            {"id": 11, "name": "Roto", "shot_id": 2, "shotID": "c011B"},
            {"id": 12, "name": "別カット", "shot_id": 1, "shotID": "c010"},
        ]
        c = _client(monkeypatch, MEMBER_A, make_cal(SHOTS_A, tasks=tasks))
        r = c.get("/api/breadcrumb/siblings", params={"level": "task", "project_id": PROJ_A, "shot_id": 2, "task_id": 10})
        items = r.json()["items"]
        assert [i["label"] for i in items] == ["統合コンプ COMP", "Roto"]
        assert [i["current"] for i in items] == [True, False]
        assert items[0]["href"] == "/task/10"


# ---------------------------------------------------------------- 段そのものの href は不変
# 各画面のパンくずの <a href> を、今回の変更前と同じ文字列で固定する(段を押した時の動きは変えぬ)
_EXPECTED_HREFS = {
    "shot_detail.html": [
        '/projects',
        '/project_detail/{{ project_id or 33 }}',
        '/project_detail/{{ project_id or 33 }}',
        "/shot/{{ shot_id }}{{ '?project_id=' ~ project_id if project_id else '' }}",
    ],
    "qc_viewer.html": [
        '/projects',
        '/project_detail/{{ project_id or 33 }}',
        '/project_detail/{{ project_id or 33 }}',
        "/shot/{{ shot_id }}{{ '?project_id=' ~ project_id if project_id else '' }}",
        '/task/{{ task_id }}',
    ],
    "retake_view.html": [
        '/projects',
        '/project_detail/{{ project_id }}',
        '/project_detail/{{ project_id }}?seq={{ seq_code|urlencode }}',
        "/shot/{{ shot_id }}{{ '?project_id=' ~ project_id if project_id else '' }}",
    ],
    "director_retake_input.html": [
        '/director_dashboard',
        '/director_dashboard',
        '/project_detail/{{ project_id }}',
        '/project_detail/{{ project_id }}?seq={{ seq_code|urlencode }}',
        "/shot/{{ shot_id }}{{ '?project_id=' ~ project_id if project_id else '' }}",
    ],
    "reference_viewer.html": [
        '/projects',
        '/project_detail/{{ project_id or 33 }}',
        '/project_detail/{{ project_id or 33 }}',
        "/shot/{{ shot_id }}{{ '?project_id=' ~ project_id if project_id else '' }}",
        '/task/{{ task_id }}',
    ],
}


def _nav_block(text: str) -> str:
    # 最初の <nav ...> から </nav> まで(パンくず)。reference_viewer は 「<!-- パンくず -->」直後の nav。
    m = re.search(r"<nav\b[^>]*>.*?</nav>", text, re.S)
    assert m, "breadcrumb nav not found"
    return m.group(0)


class TestCrumbHrefUnchanged:
    @pytest.mark.parametrize("name", sorted(_EXPECTED_HREFS))
    def test_hrefs_are_exactly_as_before(self, name):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        nav = _nav_block(text)
        hrefs = re.findall(r'<a\b[^>]*?\bhref="([^"]+)"', nav)
        assert hrefs == _EXPECTED_HREFS[name]

    def test_project_detail_and_meeting_detail_crumb_hrefs(self):
        pd = _nav_block((TEMPLATES / "project_detail.html").read_text(encoding="utf-8"))
        assert re.findall(r'<a\b[^>]*?\bhref="([^"]+)"', pd) == ["/projects"]
        md = (TEMPLATES / "meeting_detail.html").read_text(encoding="utf-8")
        assert 'href="/project_detail/{{ meeting.project_id }}"' in _nav_block(md)


# ---------------------------------------------------------------- 共通部品の配線
class TestSharedPartWiring:
    def test_script_and_macro_exist_and_base_includes_once(self):
        assert (APP_DIR / "static" / "breadcrumb-hover.js").exists()
        assert (TEMPLATES / "_bc_attrs.html").exists()
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        assert base.count("{% include '_breadcrumb_hover.html' %}") == 1
        part = (TEMPLATES / "_breadcrumb_hover.html").read_text(encoding="utf-8")
        assert part.count("breadcrumb-hover.js") == 1

    @pytest.mark.parametrize("name", ["project_detail.html", "meeting_detail.html", "director_retake_input.html"])
    def test_standalone_pages_include_it(self, name):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert text.count("{% include '_breadcrumb_hover.html' %}") == 1

    def test_script_does_not_fetch_at_load_time(self):
        js = (APP_DIR / "static" / "breadcrumb-hover.js").read_text(encoding="utf-8")
        # fetch は load() の中の 1 箇所だけ(=ホバー/focus で呼ばれる遅延取得)。読み込み時に直接は呼ばぬ
        assert js.count("fetch(") == 1
        assert "function load(el)" in js
        # 一覧の文字は textContent で入れる(innerHTML を使わぬ)
        assert "innerHTML" not in js

    def _render(self, **kw):
        env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
        t = env.from_string("{% from '_bc_attrs.html' import bc %}[{{ bc(level, p, seq, shot, task) }}]")
        return t.render(**kw)

    def test_macro_emits_attrs_per_level(self):
        out = self._render(level="shot", p=126, seq="s58", shot=2, task=None)
        assert 'data-bc-level="shot"' in out and 'data-bc-project="126"' in out
        assert 'data-bc-shot="2"' in out and 'data-bc-seq="s58"' in out
        assert 'data-bc-level="project"' in self._render(level="project", p=126, seq=None, shot=None, task=None)
        assert 'data-bc-task="10"' in self._render(level="task", p=126, seq="s58", shot=2, task=10)

    def test_macro_emits_nothing_when_unresolvable(self):
        # 案件が決まらぬ・カットが無い・タスクが無い時は何も出さぬ=従来どおり
        assert self._render(level="shot", p=None, seq="s58", shot=2, task=None) == "[]"
        assert self._render(level="shot", p=126, seq="s58", shot=None, task=None) == "[]"
        assert self._render(level="task", p=126, seq="s58", shot=2, task=None) == "[]"

    def test_macro_escapes_values(self):
        out = self._render(level="seq", p=126, seq='"><script>alert(1)</script>', shot=None, task=None)
        assert "<script>" not in out and "&lt;script&gt;" in out
