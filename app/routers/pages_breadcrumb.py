"""cmd_439: パンくずの各段へホバーすると、同じ階層の兄弟(別の案件・別のシーケンス・別のカット・別のタスク)を
縦に並べて素早く飛べるようにするための、軽い一覧取得口。

- 画面(共通部品 static/breadcrumb-hover.js)がホバー時に【遅延で】1 段ぶんだけ取りに来る。頁の描画は重くならぬ。
- 見られる範囲は今の権限どおり。新たな抜け道は作らぬ:
    * 案件の一覧   = /projects 画面と同じ規則(pm/admin は全件、他は resolve_visible_projects)。
    * シーケンス・カット・タスクの一覧 = 先に「その案件を見てよい者か」を確かめ(pm/admin、明示メンバー、
      その案件の director/pm/lead のいずれか)、通らねば 403(fail-closed)。通った後の中身は、
      案件画面・カット画面が使うのと同じ Calendar の取得口(actor 付き)から取る。
- 段そのものを押した時の動き(各画面の <a href>)には一切触れぬ。ここは一覧を返すだけ。
"""
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from app.adapters.calendar_factory import get_calendar_client
from app.helpers.shot_key import MISSING, ShotIndex, tasks_of_cut
from app.deps import get_actor_id, get_actor_role

router = APIRouter()

# 一覧が極端に長くなっても画面と通信が重くならぬよう頭打ちにする(超えた分は truncated で知らせる)。
MAX_ITEMS = 300

# /projects 画面が一覧から外す状態(今いる案件だけは外さず残す)
_HIDDEN_PROJECT_STATUS = {"completed", "complete", "cancelled", "canceled", "archived"}

_LEVELS = ("project", "seq", "shot", "task")


def _natural_key(text: str):
    """c2 < c10 になる自然順(数字の塊は数として比べる)。"""
    return [int(p) if p.isdigit() else p.casefold() for p in re.split(r"(\d+)", text or "")]


def _norm_seq(v) -> str:
    """綴りの揺れ(前後の空白・大小文字・SEQ001SEQ001 のような重複)を均す。pages_project_detail と同じ規則。"""
    v = (v or "").strip()
    half = len(v) // 2
    if half > 0 and v[:half] == v[half:]:
        v = v[:half]
    return v.casefold()


def _int_or_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _named_by_shot_id(index: ShotIndex, task: dict):
    """カット名が表に無い(改名等)task は、持っている shot_id が案件の表に在ればそのカット。
    どのショットか判らぬ(AMBIGUOUS)時は寄せない。"""
    entry, how = index.resolve_task(task)
    if how == MISSING:
        return index.by_id.get(_int_or_none(task.get("shot_id")))
    return entry


def _actor_can_see_project(client, actor_id: str, project_id: int) -> bool:
    """その案件を見てよい者か。決められぬ時は通さぬ(fail-closed)。
    /projects 画面の規則と同じ集合: pm/admin は全件、他は 明示メンバー + その案件の director/pm/lead。"""
    try:
        if get_actor_role(actor_id) in ("pm", "admin"):
            return True
    except Exception:
        return False
    try:
        mine = client.get_my_projects(actor_user_id=actor_id)
        mine = mine if isinstance(mine, list) else (mine or {}).get("projects", [])
        if any(isinstance(p, dict) and _int_or_none(p.get("id")) == project_id for p in mine):
            return True
    except Exception:
        pass
    try:
        roles = client.get_project_roles(project_id, actor_user_id=actor_id) or {}
        uid = _int_or_none(actor_id)
        if uid is not None and isinstance(roles, dict):
            for key in ("director", "pm", "lead", "lighting_lead"):
                if _int_or_none(roles.get(key)) == uid:
                    return True
    except Exception:
        pass
    return False


def _visible_projects(client, actor_id: str) -> list:
    """/projects 画面と同じ規則で、見てよい案件の一覧を返す。"""
    from app.helpers.project_resolver import resolve_visible_projects
    try:
        role = get_actor_role(actor_id)
    except Exception:
        role = "user"
    if role in ("pm", "admin"):
        try:
            projects = client.get_projects(actor_user_id=actor_id) or []
        except Exception:
            projects = resolve_visible_projects(actor_id, client)
    else:
        projects = resolve_visible_projects(actor_id, client)
    return [p for p in (projects or []) if isinstance(p, dict)]


def _finish(level: str, items: list) -> JSONResponse:
    total = len(items)
    truncated = total > MAX_ITEMS
    # 頭打ちで今いる段が切れぬよう、今いる段が圏外なら末尾でなく先頭側へ寄せる
    if truncated:
        head = items[:MAX_ITEMS]
        if not any(i.get("current") for i in head):
            cur = [i for i in items if i.get("current")]
            head = head[:-1] + cur[:1] if cur else head
        items = head
    return JSONResponse(
        {"level": level, "items": items, "total": total, "truncated": truncated},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/api/breadcrumb/siblings")
def get_breadcrumb_siblings(
    level: str = Query(..., description="project | seq | shot | task"),
    project_id: int | None = None,
    seq: str = "",
    shot_id: int | None = None,
    task_id: int | None = None,
    actor_id: str = Depends(get_actor_id),
):
    if level not in _LEVELS:
        raise HTTPException(status_code=422, detail="unknown level")
    client = get_calendar_client()

    # ---- 案件の段: 見てよい案件を並べる ----
    if level == "project":
        items = []
        seen = set()
        for p in _visible_projects(client, actor_id):
            pid = _int_or_none(p.get("id"))
            if pid is None or pid in seen:
                continue
            seen.add(pid)
            is_current = pid == project_id
            if (p.get("status") or "").lower() in _HIDDEN_PROJECT_STATUS and not is_current:
                continue
            items.append({
                "label": str(p.get("name") or p.get("title") or f"Project {pid}"),
                "href": f"/project_detail/{pid}",
                "current": is_current,
            })
        items.sort(key=lambda i: _natural_key(i["label"]))
        return _finish(level, items)

    # ---- 以降は案件の中の段: 案件が決まり、見てよい者であること ----
    if project_id is None:
        raise HTTPException(status_code=422, detail="project_id required")
    if not _actor_can_see_project(client, actor_id, project_id):
        raise HTTPException(status_code=403, detail="forbidden")

    try:
        shots = client.get_shots(project_id, actor_user_id=actor_id) or []
    except Exception:
        shots = []

    def _sid(s):
        return _int_or_none(getattr(s, "shot_id", None) or getattr(s, "id", None))

    # 今いるカットのシーケンス(カット表を正とし、無ければ画面の渡す seq)
    cur_seq = seq or ""
    if shot_id is not None:
        for s in shots:
            if _sid(s) == shot_id and getattr(s, "seq_code", None):
                cur_seq = s.seq_code
                break

    # ---- シーケンスの段: 同じ案件のシーケンスを並べる ----
    if level == "seq":
        names = {}
        for s in shots:
            sc = (getattr(s, "seq_code", None) or "").strip()
            if sc:
                names.setdefault(_norm_seq(sc), sc)
        want = _norm_seq(cur_seq)
        if want and want not in names:
            names[want] = cur_seq.strip()
        items = [
            {
                "label": n,
                "href": f"/project_detail/{project_id}?seq={quote(n, safe='')}",
                "current": k == want,
            }
            for k, n in sorted(names.items(), key=lambda kv: _natural_key(kv[1]))
        ]
        return _finish(level, items)

    # ---- カットの段: 同じシーケンスに属するカットを並べる ----
    if level == "shot":
        want = _norm_seq(cur_seq)
        items = []
        for s in shots:
            if _norm_seq(getattr(s, "seq_code", None)) != want:
                continue
            sid = _sid(s)
            if sid is None:
                continue
            label = getattr(s, "shot_code", None) or getattr(s, "name", None) or f"SHOT_{sid:03d}"
            items.append({
                "label": str(label),
                "href": f"/shot/{sid}?project_id={project_id}",
                "current": sid == shot_id,
            })
        items.sort(key=lambda i: _natural_key(i["label"]))
        return _finish(level, items)

    # ---- タスクの段: 同じカットのタスクを並べる ----
    if shot_id is None:
        raise HTTPException(status_code=422, detail="shot_id required")
    # カットが本当にこの案件のものかを確かめる(他案件のカットの task を覗かせぬ)
    owner = next((s for s in shots if _sid(s) == shot_id), None)
    if owner is None:
        raise HTTPException(status_code=403, detail="forbidden")
    shot_code = getattr(owner, "shot_code", None) or ""
    rows = []
    try:
        all_tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []
        rows = tasks_of_cut(all_tasks, shots,
                            shot_id=shot_id, code=shot_code, seq=getattr(owner, "seq_code", None))
        index = ShotIndex(shots)
        picked = {id(t) for t in rows}
        rows = [t for t in all_tasks if isinstance(t, dict)
                and (id(t) in picked or (_named_by_shot_id(index, t) or {}).get("id") == shot_id)]
    except Exception:
        rows = []
    if not rows:
        try:
            for t in (client.get_tasks(shot_id, actor_user_id=actor_id) or []):
                rows.append({"id": getattr(t, "task_id", None), "name": "", "type": getattr(t, "type", "")})
        except Exception:
            rows = []
    items = []
    seen = set()
    for t in rows:
        tid = _int_or_none(t.get("id") if t.get("id") is not None else t.get("task_id"))
        if tid is None or tid in seen:
            continue
        seen.add(tid)
        items.append({
            "label": str(t.get("name") or t.get("type") or f"Task {tid}"),
            "href": f"/task/{tid}",
            "current": tid == task_id,
        })
    return _finish(level, items)


# ---------------------------------------------------------------------------
# cmd_447: 一括取得の口。その日の初回に、ブラウザが「見られる範囲の兄弟一覧」を全部取って保存するための口。
# 段ごとの口(上の /siblings)と【同じ絞り】を通す(fail-closed)。新しい抜け道は作らぬ。
#   scope=projects          : 見てよい案件の一覧(Calendar 1〜2 回)
#   scope=project&project_id: その案件の seq・カット・タスクの兄弟一覧を【まとめて】(get_shots 1 回 + get_tasks_by_project 1 回
#                             + 権限の確認。案件を見てよい者でなければ 403)。
# 画面へ返すのは id と名のみ(href は画面側が id から組む=保存を小さく・改ざんされても / 始まりの自サイト URL にしかならぬ)。
# 案件ごとに分けるので、1 回の応答が大きくなり過ぎず、1 案件が遅くても他へ響かぬ。
# ---------------------------------------------------------------------------
def _bundle_resp(payload: dict) -> JSONResponse:
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})


@router.get("/api/breadcrumb/bundle")
def get_breadcrumb_bundle(
    scope: str = Query(..., description="projects | project"),
    project_id: int | None = None,
    actor_id: str = Depends(get_actor_id),
):
    if scope not in ("projects", "project"):
        raise HTTPException(status_code=422, detail="unknown scope")
    client = get_calendar_client()

    if scope == "projects":
        items, seen = [], set()
        for p in _visible_projects(client, actor_id):
            pid = _int_or_none(p.get("id"))
            if pid is None or pid in seen:
                continue
            seen.add(pid)
            hidden = (p.get("status") or "").lower() in _HIDDEN_PROJECT_STATUS
            items.append({
                "id": pid,
                "label": str(p.get("name") or p.get("title") or f"Project {pid}"),
                "hidden": hidden,   # 完了等。今いる案件でなければ一覧から外す(クライアントが判断)
            })
        items.sort(key=lambda i: _natural_key(i["label"]))
        return _bundle_resp({"scope": "projects", "items": items[:MAX_ITEMS * 4], "total": len(items)})

    if project_id is None:
        raise HTTPException(status_code=422, detail="project_id required")
    if not _actor_can_see_project(client, actor_id, project_id):
        raise HTTPException(status_code=403, detail="forbidden")

    try:
        shots = client.get_shots(project_id, actor_user_id=actor_id) or []
    except Exception:
        shots = []

    def _sid(s):
        return _int_or_none(getattr(s, "shot_id", None) or getattr(s, "id", None))

    seq_names = {}                 # norm -> 表示名
    shots_by_seq = {}              # norm -> [{id,label}]
    shot_ids = {}                  # id -> (norm, code)
    for s in shots:
        sid = _sid(s)
        sc = (getattr(s, "seq_code", None) or "").strip()
        key = _norm_seq(sc)
        if sc:
            seq_names.setdefault(key, sc)
        if sid is None:
            continue
        label = getattr(s, "shot_code", None) or getattr(s, "name", None) or f"SHOT_{sid:03d}"
        shots_by_seq.setdefault(key, []).append({"id": sid, "label": str(label)})
        shot_ids[sid] = (key, getattr(s, "shot_code", None) or "")

    seqs = [
        {"key": k, "label": n}
        for k, n in sorted(seq_names.items(), key=lambda kv: _natural_key(kv[1]))
    ]
    for k in shots_by_seq:
        shots_by_seq[k].sort(key=lambda i: _natural_key(i["label"]))
        shots_by_seq[k] = shots_by_seq[k][:MAX_ITEMS]

    tasks_by_shot = {}
    shot_index = ShotIndex(shots)
    try:
        for t in (client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []):
            if not isinstance(t, dict):
                continue
            entry = _named_by_shot_id(shot_index, t)   # cmd_462: SEQ+番号で引く。判らぬ task は含めぬ
            sid = entry["id"] if entry else None
            if sid is None or sid not in shot_ids:
                continue   # この案件のカットに属さぬ task は含めぬ
            tid = _int_or_none(t.get("id") if t.get("id") is not None else t.get("task_id"))
            if tid is None:
                continue
            bucket = tasks_by_shot.setdefault(sid, {})
            bucket.setdefault(tid, {"id": tid, "label": str(t.get("name") or t.get("type") or f"Task {tid}")})
    except Exception:
        tasks_by_shot = {}
    tasks_out = {str(sid): list(b.values())[:MAX_ITEMS] for sid, b in tasks_by_shot.items()}

    return _bundle_resp({
        "scope": "project", "project_id": project_id,
        "seqs": seqs,
        "shots": {k: v for k, v in shots_by_seq.items()},
        "shot_seq": {str(sid): k for sid, (k, _c) in shot_ids.items()},
        "tasks": tasks_out,
    })
