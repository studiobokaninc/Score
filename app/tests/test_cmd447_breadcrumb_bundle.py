"""cmd_447: パンくずの一覧を【その日の初回に全部まとめて取り、ブラウザへ保存】する形(殿の御案)の試験。

- サーバ: 一括取得の口(/api/breadcrumb/bundle)の権限(段ごとの口と同じ絞り・fail-closed)・Calendar への問い合わせ回数・中身
- 画面(breadcrumb-hover.js)の保存: キーが利用者ごと+日付・別の人の物を使わぬ・ログアウトで消す・枠が足りぬ時の落ち方・
  先読みが外れた・保存に無ければ取り直す・保存の改ざんに耐える(Node で本物の JS を偽 localStorage・偽 fetch で動かす)

実 DB・実 .env・実 Calendar には触れない。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

from app.deps import get_actor_id
from app.routers import pages_breadcrumb

APP_DIR = Path(__file__).resolve().parent.parent
JS_PATH = APP_DIR / "static" / "breadcrumb-hover.js"
JS = JS_PATH.read_text(encoding="utf-8")
HARNESS = APP_DIR / "tests" / "bc_store_harness.js"

ADMIN, MEMBER_A, NOBODY = "31", "42", "77"
PROJ_A, PROJ_B, PROJ_C = 126, 200, 300
ALL_PROJECTS = [
    {"id": PROJ_A, "name": "KDF", "status": "active"},
    {"id": PROJ_B, "name": "Beta案件", "status": "active"},
    {"id": PROJ_C, "name": "Gamma終了案件", "status": "completed"},
]
ROLES = {PROJ_A: {"director": 29, "pm": 32, "lead": 47}, PROJ_B: {"director": 5}, PROJ_C: {}}


def _shot(sid, project_id, seq, code):
    return SimpleNamespace(shot_id=sid, project_id=project_id, name=code, status="wip", shot_code=code, seq_code=seq)


SHOTS = [
    _shot(1, PROJ_A, "s58", "c010"), _shot(2, PROJ_A, "s58", "c011B"), _shot(3, PROJ_A, "s58", "c2"),
    _shot(5, PROJ_A, "s59", "c001"), _shot(9, PROJ_B, "s01", "b001"),
]
TASKS_A = [
    {"id": 11, "name": "FX", "shot_id": 2}, {"id": 12, "name": "Comp", "shot_id": 2},
    {"id": 13, "name": "Light", "shot_id": 5},
    {"id": 99, "name": "他案件のtask", "shot_id": 9},     # 他案件のカットに属す物は A の束へ入れてはならぬ
]


def make_cal():
    cal = MagicMock()
    cal.get_projects.return_value = ALL_PROJECTS
    cal.get_my_projects.side_effect = lambda actor_user_id=None, **kw: [ALL_PROJECTS[0]] if str(actor_user_id) == MEMBER_A else []
    cal.get_project_roles.side_effect = lambda project_id, actor_user_id=None, **kw: dict(ROLES.get(int(project_id), {}))
    cal.get_shots.side_effect = lambda project_id, actor_user_id=None, **kw: [s for s in SHOTS if s.project_id == project_id]
    cal.get_tasks_by_project.side_effect = lambda project_id, actor_user_id=None, **kw: TASKS_A if project_id == PROJ_A else []
    cal.get_tasks.return_value = []
    return cal


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test_secret_key_32bytes_minimum!")
    monkeypatch.setattr(pages_breadcrumb, "get_actor_role", lambda a: "admin" if str(a) == ADMIN else "user")


def _client(monkeypatch, actor, cal):
    monkeypatch.setattr(pages_breadcrumb, "get_calendar_client", lambda: cal)
    app = FastAPI()
    app.include_router(pages_breadcrumb.router)
    app.dependency_overrides[get_actor_id] = lambda: actor
    return TestClient(app)


# ------------------------------------------------------------------ サーバ: 一括取得の口
class TestBundleEndpoint:
    def test_project_bundle_contents(self, monkeypatch):
        cal = make_cal()
        r = _client(monkeypatch, MEMBER_A, cal).get("/api/breadcrumb/bundle", params={"scope": "project", "project_id": PROJ_A})
        assert r.status_code == 200
        b = r.json()
        assert [q["label"] for q in b["seqs"]] == ["s58", "s59"]
        assert [x["label"] for x in b["shots"]["s58"]] == ["c2", "c010", "c011B"]     # 自然順
        assert b["shot_seq"]["2"] == "s58"
        assert sorted(t["id"] for t in b["tasks"]["2"]) == [11, 12]
        assert "99" not in b["tasks"] and "他案件" not in r.text      # 他案件のカットの task は載せぬ
        assert "href" not in r.text                                    # id と名のみ(href は画面が組む)
        assert r.headers["cache-control"] == "private, no-store"

    def test_calendar_calls_per_project_are_small(self, monkeypatch):
        cal = make_cal()
        _client(monkeypatch, ADMIN, cal).get("/api/breadcrumb/bundle", params={"scope": "project", "project_id": PROJ_A})
        assert cal.get_shots.call_count == 1 and cal.get_tasks_by_project.call_count == 1
        assert cal.get_tasks.call_count == 0     # カットごとに task を取らぬ(250 カットでも 1 回)

    def test_projects_scope_marks_hidden_and_filters_by_visibility(self, monkeypatch):
        r = _client(monkeypatch, ADMIN, make_cal()).get("/api/breadcrumb/bundle", params={"scope": "projects"})
        items = {i["label"]: i for i in r.json()["items"]}
        assert set(items) == {"KDF", "Beta案件", "Gamma終了案件"} and items["Gamma終了案件"]["hidden"] is True
        r = _client(monkeypatch, MEMBER_A, make_cal()).get("/api/breadcrumb/bundle", params={"scope": "projects"})
        assert [i["label"] for i in r.json()["items"]] == ["KDF"]       # 見てよい案件のみ
        r = _client(monkeypatch, NOBODY, make_cal()).get("/api/breadcrumb/bundle", params={"scope": "projects"})
        assert r.json()["items"] == []

    def test_other_project_bundle_is_403_and_leaks_nothing(self, monkeypatch):
        cal = make_cal()
        c = _client(monkeypatch, MEMBER_A, cal)
        for pid in (PROJ_B, PROJ_C, 99999):               # 他人の案件・存在せぬ id を直接叩く
            r = c.get("/api/breadcrumb/bundle", params={"scope": "project", "project_id": pid})
            assert r.status_code == 403 and "b001" not in r.text and "shots" not in r.text
        assert cal.get_shots.call_count == 0              # 通らねば Calendar の中身へ進まぬ
        assert _client(monkeypatch, NOBODY, make_cal()).get("/api/breadcrumb/bundle", params={"scope": "project", "project_id": PROJ_A}).status_code == 403

    def test_fail_closed_when_membership_unavailable(self, monkeypatch):
        cal = make_cal()
        cal.get_my_projects.side_effect = RuntimeError("down")
        cal.get_project_roles.side_effect = RuntimeError("down")
        r = _client(monkeypatch, MEMBER_A, cal).get("/api/breadcrumb/bundle", params={"scope": "project", "project_id": PROJ_A})
        assert r.status_code == 403

    def test_bad_args(self, monkeypatch):
        c = _client(monkeypatch, ADMIN, make_cal())
        assert c.get("/api/breadcrumb/bundle", params={"scope": "all"}).status_code == 422
        assert c.get("/api/breadcrumb/bundle", params={"scope": "project"}).status_code == 422
        assert c.get("/api/breadcrumb/bundle").status_code == 422

    def test_requires_login(self, monkeypatch):
        monkeypatch.setattr(pages_breadcrumb, "get_calendar_client", lambda: make_cal())
        app = FastAPI()
        app.include_router(pages_breadcrumb.router)
        r = TestClient(app).get("/api/breadcrumb/bundle", params={"scope": "projects"})
        assert r.status_code in (401, 403)

    def test_old_per_level_endpoint_still_there_for_fallback(self, monkeypatch):
        r = _client(monkeypatch, MEMBER_A, make_cal()).get("/api/breadcrumb/siblings", params={"level": "shot", "project_id": PROJ_A, "shot_id": 2})
        assert r.status_code == 200 and len(r.json()["items"]) == 3


class TestLogoutMarker:
    def test_logout_sets_purge_marker_cookie(self):
        from app.main import app
        r = TestClient(app).post("/api/auth/logout", follow_redirects=False)
        sc = r.headers.get_list("set-cookie") if hasattr(r.headers, "get_list") else [r.headers.get("set-cookie", "")]
        joined = " | ".join(sc).lower()
        assert "bc_purge=1" in joined and "score_token=" in joined


    def test_login_page_purges_store_and_login_sets_marker(self):
        html = (APP_DIR / "templates" / "login.html").read_text(encoding="utf-8")
        assert "bc:v1:" in html and "localStorage.removeItem" in html
        src = (APP_DIR / "routers" / "auth_login.py").read_text(encoding="utf-8")
        assert src.count('"bc_purge"') == 3 and src.count('key="bc_purge"') == 1     # 模擬ログイン・本物のログイン・ログアウトの各 1 箇所


# ------------------------------------------------------------------ 画面: 保存(本物の JS を Node で動かす)
def run_js(code, uid="42", **kw):
    node = shutil.which("node")
    assert node, "node が無い(この試験の前提)"
    scen = dict(uid=uid, code=code, **kw)
    p = subprocess.run([node, str(HARNESS), str(JS_PATH), json.dumps(scen)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


BUNDLE_A = {
    "scope": "project", "project_id": PROJ_A,
    "seqs": [{"key": "s58", "label": "s58"}, {"key": "s59", "label": "s59"}],
    "shots": {"s58": [{"id": 1, "label": "c010"}, {"id": 2, "label": "c011B"}], "s59": [{"id": 5, "label": "c001"}]},
    "shot_seq": {"1": "s58", "2": "s58", "5": "s59"},
    "tasks": {"2": [{"id": 11, "label": "FX"}, {"id": 12, "label": "Comp"}]},
}
PROJECTS = {"scope": "projects", "items": [
    {"id": 126, "label": "KDF", "hidden": False}, {"id": 200, "label": "Beta案件", "hidden": False}, {"id": 300, "label": "終了", "hidden": True}]}
ROUTES = {
    "/api/breadcrumb/bundle?scope=projects": {"body": PROJECTS},
    "/api/breadcrumb/bundle?scope=project&project_id=126": {"body": BUNDLE_A},
    "/api/breadcrumb/bundle?scope=project&project_id=200": {"body": dict(BUNDLE_A, project_id=200)},
    "/api/breadcrumb/siblings": {"body": {"level": "shot", "items": [{"label": "LIVE", "href": "/shot/2?project_id=126", "current": True}], "total": 1, "truncated": False}},
}
SEED = ("T.sSet('projects',{t:1000,items:%s});T.sSet('p:126',Object.assign({t:2000},%s));"
        % (json.dumps(PROJECTS["items"]), json.dumps({k: v for k, v in BUNDLE_A.items() if k not in ("scope", "project_id")})))
SHOT_EL = "mkEl({bcLevel:'shot',bcProject:'126',bcShot:'2',bcSeq:'s58'})"


class TestStoreInBrowser:
    def test_levels_come_from_store_without_any_request(self):
        out = run_js(SEED + """
          const r={};
          for (const [k,d] of Object.entries({
            project:{bcLevel:'project',bcProject:'126'}, seq:{bcLevel:'seq',bcProject:'126',bcShot:'2'},
            shot:{bcLevel:'shot',bcProject:'126',bcShot:'2',bcSeq:'s58'}, task:{bcLevel:'task',bcProject:'126',bcShot:'2',bcTask:'12'}}))
            r[k]=await T.load(mkEl(d));
          return r;""", routes=ROUTES)
        r = out["res"]
        assert out["calls"] == []                                           # ホバーで Calendar(サーバ)へ問い合わせぬ
        assert [i["label"] for i in r["project"]["items"]] == ["KDF", "Beta案件"]   # 終了案件は今いる物でなければ外す
        assert [i["label"] for i in r["seq"]["items"]] == ["s58", "s59"] and [i["current"] for i in r["seq"]["items"]] == [True, False]
        assert [i["href"] for i in r["shot"]["items"]] == ["/shot/1?project_id=126", "/shot/2?project_id=126"]
        assert [i["current"] for i in r["task"]["items"]] == [False, True] and r["task"]["items"][1]["href"] == "/task/12"
        assert r["shot"]["savedAt"] == 2000

    def test_key_has_user_id_and_date_and_other_user_never_reads_it(self):
        out = run_js(SEED + "return T.base();", uid="42", routes=ROUTES)
        assert re.fullmatch(r"bc:v1:42:\d{4}-\d{2}-\d{2}:", out["res"])
        assert all(k.startswith(out["res"]) for k in out["keys"])
        # 同じブラウザで別の人(77)がログイン: 前の人の保存は読まれず、起動時に消される
        seed = {k: "x" for k in out["keys"]}
        seeded = {}
        for k in out["keys"]:
            seeded[k] = "{}"
        out2 = run_js("return [T.base(), await T.fromStore(%s)];" % SHOT_EL, uid="77", seed=seeded, routes=ROUTES)
        assert out2["res"][1] is None and out2["keys"] == []

    def test_yesterdays_store_is_dropped(self):
        old = {"bc:v1:42:2000-01-01:projects": "{}", "bc:v1:42:2000-01-01:p:126": "{}"}
        out = run_js("return 1;", seed=old)
        assert out["keys"] == []

    def test_logout_marker_purges_everything_and_login_page_too(self):
        out = run_js(SEED + "return 1;")
        seeded = {k: "{}" for k in out["keys"]}
        assert run_js("return 1;", seed=seeded, cookie="a=b; bc_purge=1")["keys"] == []
        assert run_js("return 1;", uid="", seed=seeded, path="/login")["keys"] == []
        # 利用者 id の無い他の頁(base を使わぬ画面)では消さぬ
        assert len(run_js("return 1;", uid="", seed=seeded, path="/x")["keys"]) == len(seeded)

    def test_quota_exceeded_falls_back_to_hover_fetch(self):
        out = run_js("""
          const ok = await T.saveProject(126);
          const hit = T.fromStore(%s);
          const live = await T.load(%s);
          return {ok, full: T.full(), hit, live: live.items[0].label};""" % (SHOT_EL, SHOT_EL), routes=ROUTES, quota=50)
        r = out["res"]
        assert r["ok"] is False and r["full"] is True and r["hit"] is None and r["live"] == "LIVE"
        assert any(c.startswith("/api/breadcrumb/siblings?") for c in out["calls"])   # 今まで通り 1 段ぶんをホバー時に取る

    def test_item_missing_from_store_refetches_that_project_once(self):
        # 保存はあるが、日中に増えたカット(id 7)が載っていない
        out = run_js(SEED + """
          const el = mkEl({bcLevel:'shot',bcProject:'126',bcShot:'7',bcSeq:'s58'});
          const a = T.fromStore(el);
          const l1 = await T.load(el); const l2 = await T.load(el);
          return {a, l1: l1.items[0].label, l2: l2.items[0].label};""", routes=ROUTES)
        assert out["res"]["a"] is None and out["res"]["l1"] == "LIVE"
        assert sum(c.startswith("/api/breadcrumb/bundle?scope=project&project_id=126") for c in out["calls"]) == 1   # 取り直しは 1 回だけ
        assert sum(c.startswith("/api/breadcrumb/siblings?") for c in out["calls"]) == 1                              # 段の取得も覚えて二重に取らぬ

    def test_tampered_store_is_not_trusted(self):
        evil = {
            "t": 5,
            "seqs": [{"label": "<img src=x onerror=alert(1)>"}, "junk", None],
            "shots": {"s58": [{"id": "2);alert(1)", "label": "javascript:alert(1)", "href": "javascript:alert(2)"},
                              {"id": "x", "label": "bad"}, {"id": 3, "label": "//evil.example/x"}]},
            "shot_seq": {"2": "s58"}, "tasks": {"2": "notalist"},
        }
        out = run_js("""
          T.sSet('p:126', %s);
          const shot = T.fromStore(%s);
          const task = T.fromStore(mkEl({bcLevel:'task',bcProject:'126',bcShot:'2',bcTask:'1'}));
          const seq = T.fromStore(mkEl({bcLevel:'seq',bcProject:'126',bcShot:'2'}));
          return {shot, task, seq};""" % (json.dumps(evil), SHOT_EL))
        r = out["res"]
        hrefs = [i["href"] for i in r["shot"]["items"]] + [i["href"] for i in r["seq"]["items"]]
        assert all(h.startswith("/") and not h.startswith("//") and "javascript" not in h for h in hrefs)
        assert r["shot"]["items"][0]["href"] == "/shot/2?project_id=126"      # id は整数へ直る(2);alert(1) → 2)
        assert [i["label"] for i in r["shot"]["items"]] == ["javascript:alert(1)", "//evil.example/x"]  # 名は文字のまま(textContent で入る)
        assert r["task"] is None                                              # 形が壊れた物は使わず取り直しへ
        assert "innerHTML" not in JS and "insertAdjacentHTML" not in JS and "document.write" not in JS

    def test_saved_form_is_packed_and_reads_back_the_same(self):
        out = run_js("""
          await T.saveProject(126);
          const raw = localStorage.getItem(T.base()+'p:126');
          const task = T.fromStore(mkEl({bcLevel:'task',bcProject:'126',bcShot:'2',bcTask:'12'}));
          const shot = T.fromStore(%s);
          return {raw, task, shot};""" % SHOT_EL, routes=ROUTES)
        raw = json.loads(out["res"]["raw"])
        assert raw["tasks"]["2"] == [[11, 0], [12, 1]] and raw["tl"] == ["FX", "Comp"]    # 名は表で 1 つに・task は [id, 番号]
        assert raw["shots"]["s58"][0] == [1, "c010"]
        assert [i["label"] for i in out["res"]["task"]["items"]] == ["FX", "Comp"] and out["res"]["task"]["items"][1]["current"] is True
        assert [i["href"] for i in out["res"]["shot"]["items"]] == ["/shot/1?project_id=126", "/shot/2?project_id=126"]

    def test_tampered_label_index_does_not_break(self):
        out = run_js("""
          T.sSet('p:126', {t:5, seqs:[], shots:{}, shot_seq:{"2":"s58"}, tasks:{"2":[[12,99],[13,"__proto__"]]}, tl:["FX"]});
          return T.fromStore(mkEl({bcLevel:'task',bcProject:'126',bcShot:'2',bcTask:'12'}));""")
        items = out["res"]["items"]
        assert all(i["href"].startswith("/task/") for i in items) and items[0]["label"] == "Task 12"

    def test_corrupt_json_is_discarded(self):
        out = run_js("""
          localStorage.setItem(T.base()+'p:126','{not json');
          const hit = T.fromStore(%s);
          return {hit, left: localStorage.getItem(T.base()+'p:126')};""" % SHOT_EL, routes=ROUTES)
        assert out["res"] == {"hit": None, "left": None}

    def test_first_login_sync_fetches_all_once_in_order_and_skips_finished(self):
        out = run_js("""
          T.syncAll(200);
          for (let i=0;i<60;i++) await new Promise(r=>setTimeout(r,50));
          const first = T.fromStore(mkEl({bcLevel:'project',bcProject:'200'})) !== null;
          return {first, full: T.full()};""", routes=ROUTES)
        bundles = [c for c in out["calls"] if c.startswith("/api/breadcrumb/bundle")]
        assert bundles == ["/api/breadcrumb/bundle?scope=projects",
                           "/api/breadcrumb/bundle?scope=project&project_id=200",    # 今いる案件が先頭
                           "/api/breadcrumb/bundle?scope=project&project_id=126"]   # 終了した案件(300)は取らぬ
        assert out["res"]["first"] is True and out["res"]["full"] is False
        # その日の 2 回目の頁: もう取らぬ
        seeded = {k: "{}" for k in out["keys"]}
        again = run_js("T.syncAll(126); await new Promise(r=>setTimeout(r,300)); return 1;", seed={k: json.dumps({"t": 1}) for k in out["keys"]}, routes=ROUTES)
        assert [c for c in again["calls"] if "scope=project&" in c] == []

    def test_sync_does_not_run_without_user_or_while_locked(self):
        assert run_js("T.syncAll(126); await new Promise(r=>setTimeout(r,200)); return 1;", uid="", routes=ROUTES)["calls"] == []
        locked = run_js("localStorage.setItem(T.base()+'lock', String(Date.now())); T.syncAll(126); await new Promise(r=>setTimeout(r,200)); return 1;", routes=ROUTES)
        assert locked["calls"] == []

    def test_403_project_is_stored_as_denied_and_not_listed(self):
        routes = dict(ROUTES)
        routes["/api/breadcrumb/bundle?scope=project&project_id=126"] = {"status": 403, "body": {}}
        out = run_js("await T.saveProject(126); return T.fromStore(%s);" % SHOT_EL, routes=routes)
        assert out["res"] is None


class TestWiring:
    def test_prefetch_by_page_removed_and_hover_fallback_kept(self):
        assert "startPreload" not in JS and "prefetchQ" not in JS and "PREFETCH" not in JS
        assert "fetchLive(qs(el))" in JS and "ENDPOINT" in JS          # 保存が無い・落ちた時のホバー時の取得は残す

    def test_sync_runs_after_load_and_idle(self):
        init = JS[JS.index("function init()"):]
        assert "syncAll" in init and "requestIdleCallback" in init and "'load'" in init and "fetch(" not in init

    def test_cache_buster_and_single_include(self):
        part = (APP_DIR / "templates" / "_breadcrumb_hover.html").read_text(encoding="utf-8")
        assert "breadcrumb-hover.js?v=cmd447" in part and part.count("breadcrumb-hover.js") == 1

    def test_user_id_comes_from_body_not_from_url_or_storage(self):
        assert "dataset.myCuid" in JS
        assert "/^[0-9A-Za-z_.@-]{1,64}$/" in JS                         # 保存のキーへ入れる前に形を確かめる
