import os
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from app.adapters.calendar_factory import get_calendar_client
from app.deps import get_actor_id, get_actor_project_role
from app.qc_delegation import is_qc_delegated
from app.helpers.project_resolver import resolve_project_name, resolve_project_members
from app.helpers.task_status import attach_status_meta, JUDGE_TARGET_STATUSES
from app.helpers.task_threads import get_task_thread_id

router = APIRouter()

_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent.parent / "templates")),
    cache_size=0,
)
_templates = Jinja2Templates(env=_env)


def _resolve_task(client, shot_id: int, task_id: int | None, actor_id: str):
    """task_id 指定時は当該タスクを探す。なければ None。
    殿御命 2026-06-05: get_task (full DTO with name field) を優先し fallback で get_tasks"""
    if task_id is None:
        return None
    # 優先: get_task で full DTO (name field 含む) 取得
    if hasattr(client, "get_task"):
        try:
            raw = client.get_task(task_id, actor_user_id=actor_id) or {}
            if raw and (raw.get("id") == task_id or raw.get("task_id") == task_id):
                # dict から attr-like object 作成 (name 含む)
                return type("_T", (), {
                    "task_id": raw.get("id") or task_id,
                    "shot_id": raw.get("shot_id") or shot_id,
                    "type": raw.get("type", "Unknown"),
                    "name": raw.get("name") or raw.get("type") or "task",
                    "status": raw.get("status", "mk"),
                    "assignee_id": raw.get("assigned_to") or raw.get("assignee_id") or 0,
                    "thread_id": raw.get("thread_id"),
                    # cmd_075: Calendar が inline 同梱する動的色/ラベル
                    "status_color": raw.get("status_color"),
                    "status_label": raw.get("status_label"),
                    "status_category": raw.get("status_category"),
                    # cmd_091: SHOT_000 (shot 紐付なし task) fallback で project 特定に使用
                    "project_id": raw.get("project_id"),
                })()
        except Exception:
            pass
    # fallback: get_tasks (CalendarTask DTO — name 無いが type は有)
    try:
        tlist = client.get_tasks(shot_id, actor_user_id=actor_id) or []
        for t in tlist:
            if getattr(t, "task_id", None) == task_id:
                return t
    except Exception:
        pass
    return None


def _task_labels(tasks, task_id: int | None, task_name: str | None) -> tuple[dict, dict]:
    """cmd_494: 比較画面の作業名(左右の名札)と、選択欄の作業ごとの見出し。
    同じ名の作業が 2 つ以上ある時は #task_id を添えて区別する。Calendar は呼ばない。"""
    rows = {}
    for t in tasks or []:
        tid = getattr(t, "task_id", None)
        if tid is not None:
            rows[int(tid)] = (getattr(t, "type", None) or "task",
                              getattr(t, "status_label", None) or getattr(t, "status", None) or "")
    if task_id is not None:
        kind, status = rows.get(task_id, (f"task {task_id}", ""))
        rows[task_id] = (task_name or kind, status)
    names = [name for name, _ in rows.values()]
    labels, headers = {}, {}
    for tid, (name, status) in rows.items():
        labels[tid] = f"{name} #{tid}" if names.count(name) > 1 else name
        headers[tid] = f"{labels[tid]}（{status}）" if status else labels[tid]
    return labels, headers


def _compare_groups(asset_list, task_id: int | None, headers: dict) -> list[dict]:
    """cmd_494: 比較の選択欄を作業ごとにまとめる(開いた作業が先頭)。asset_list は変えない。"""
    groups: dict = {}
    for a in asset_list:
        tid = (a.get("task_id") if isinstance(a, dict) else getattr(a, "task_id", None)) or task_id
        groups.setdefault(tid, []).append(a)
    order = sorted(groups, key=lambda tid: tid != task_id)
    return [{"task_id": tid,
             "header": headers.get(tid) or (f"task {tid}" if tid else "作業なし"),
             "assets": groups[tid]} for tid in order]


@router.get("/qc/{id}/compare_assets")
def get_compare_assets(
    id: int,
    task_id: int,
    actor_id: str = Depends(get_actor_id),
):
    """cmd_494: 比較の候補に足す「同じカットの別の作業」の版。「比較モードに切替」を押した時だけ呼ぶ。

    出所は get_shot_detail(案件の参加者でなければ 403)だけ。失敗しても作業ごとの取得へは回らない
    (そちらは参加者でなくても 200 が返るため、見えてはならぬ版が並ぶ)。"""
    client = get_calendar_client()
    try:
        shot_dict = client.get_shot_detail(id, actor_user_id=actor_id) or {}
        assets = [dict(a) for a in (shot_dict.get("asset_list") or [])
                  if isinstance(a, dict) and a.get("id") is not None
                  and a.get("task_id") not in (None, task_id)]
    except Exception:
        return {"ok": False, "assets": []}
    assets.sort(key=lambda a: a.get("created_at") or "", reverse=True)
    from app.helpers.asset_names import attach_display_names
    attach_display_names(assets)
    keys = ("id", "task_id", "version", "display_name", "file_path", "created_at")
    return {"ok": True, "assets": [
        {**{k: a.get(k) for k in keys},
         "download_url": f"/api/bff/assets/{int(a['id'])}/download?task_id={int(a['task_id'])}"}
        for a in assets
    ]}


@router.get("/qc/{id}")
def get_qc_viewer(
    id: int,
    request: Request,
    actor_id: str = Depends(get_actor_id),
    task_id: int | None = None,
    asset_id: int | None = None,
    as_role: str | None = None,  # 殿御命 2026-06-05 (B 案): admin 限定 role preview
    project_id: int | None = None,  # cmd_091: SHOT_000 (shot 紐付なし task) fallback 用 (cmd_088 の /shot/{id} と同一パターン)
):
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None
    try:
        tasks = client.get_tasks(id, actor_user_id=actor_id)
    except httpx.ConnectError:
        tasks = []
    shot = client.get_shot(id, actor_user_id=actor_id)
    selected_task = _resolve_task(client, id, task_id, actor_id)

    # cmd_091 (cmd_088 と同根の不具合): shot 不在 (代表例 id=0・パンくず "SHOT_000" =
    # project 配下だが shotID 未設定の task 集約) の場合、client.get_tasks(id) は
    # /api/shots/{id}/tasks が 404→[] となり、実際に project 配下に存在する task が
    # 「このSHOTにはTaskが0件」と誤表示され、QC判定ボタンも活性化しない不具合があった
    # (実機再現: project 80 "Score 検証" task_id=3255 status=qc)。
    # selected_task (get_task 直接解決・shot 非依存で既に解決成功している) の project_id か
    # クエリの project_id で project を特定し、get_tasks_by_project から shot 紐付なし分を
    # 抽出する (pages_shot.py の /shot/{id} cmd_088 修正と同一パターンで根治)。
    if shot is None:
        project_id = project_id or (getattr(selected_task, "project_id", None) if selected_task else None)
        if not tasks and project_id:
            try:
                all_proj_tasks = client.get_tasks_by_project(int(project_id), actor_user_id=actor_id) or []
            except Exception:
                all_proj_tasks = []
            tasks = [
                type("_TT", (), {
                    "task_id": t.get("id"),
                    "shot_id": t.get("shot_id") or 0,
                    "type": t.get("type") or "task",
                    "status": t.get("status", ""),
                    "assignee_id": t.get("assigned_to") or 0,
                    "thread_id": t.get("thread_id"),
                    "status_color": t.get("status_color"),
                    "status_label": t.get("status_label"),
                    "status_category": t.get("status_category"),
                })()
                for t in all_proj_tasks if not t.get("shotID") and not t.get("shot_id")
            ]
    else:
        project_id = shot.project_id

    tasks = attach_status_meta(tasks, client)  # cmd_075: status_color/status_label 動的付与
    project_name = resolve_project_name(project_id, actor_id) if project_id else "-"
    seq_code = getattr(shot, "seq_code", None) if shot else None
    shot_code = getattr(shot, "shot_code", None) if shot else None
    # 殿御命 2026-06-03: breadcrumb は task.name (例 "Compositing") を優先・fallback で type
    task_name = (getattr(selected_task, "name", None) or getattr(selected_task, "type", None)) if selected_task else None

    # 殿御命 2026-06-03 Phase B: real asset_list 取得 (nibu 仕様: /api/me/shots/{id}.asset_list)
    # cmd_059④ 真因修正: task_id 指定時は「shot取得→task_idフィルタ」だと shot_id 不整合の
    # asset (cmd_058①と同種・shot_id=None の孤立task 等) が取得段階で漏れる。
    # get_assets_by_task(task_id) で直接取得する経路に変更 (根治・pages_shot.py と同方針)。
    asset_list = []
    try:
        if task_id and hasattr(client, "get_assets_by_task"):
            asset_list = list(client.get_assets_by_task(task_id, actor_user_id=actor_id) or [])
        elif hasattr(client, "get_shot_detail"):
            try:
                shot_dict = client.get_shot_detail(id, actor_user_id=actor_id) or {}
            except Exception:
                # 殿御命 2026-07-09 (cmd_076⑤): get_shot_detail (/api/me/shots/{id}) は
                # Calendar 側で明示的 project member 限定 (非member は 403・実機確認済み。
                # task assignee であっても member 登録が無ければ同様に 403)。task_id 未指定で
                # /qc/{shot_id} に来た非member director/PM/assignee はここで asset_list が
                # 常に空になり「QC 確認する対象が何も無い」ページになっていた。
                shot_dict = {}
            asset_list = list(shot_dict.get("asset_list", []) or [])
            if not asset_list and hasattr(client, "get_assets_by_task"):
                # membership 非依存 fallback: get_assets_by_task は member 限定
                # ("/me/" prefix) ではなく実機で non-member でも 200 を確認済み。
                # tasks は上(L76) で既に取得済みのため再取得しない (冗長呼出防止)。
                try:
                    for _t in (tasks or []):
                        _tid = getattr(_t, "task_id", None)
                        if _tid is not None:
                            asset_list.extend(client.get_assets_by_task(_tid, actor_user_id=actor_id) or [])
                except Exception:
                    pass
            if task_id:
                asset_list = [a for a in asset_list if (a.get("task_id") if isinstance(a, dict) else getattr(a, "task_id", None)) == task_id]
        asset_list.sort(key=lambda a: (a.get("created_at") if isinstance(a, dict) else "") or "", reverse=True)
    except Exception:
        asset_list = []

    # 殿御命 2026-07-06 (cmd_068②③): .exr/.mov 等変換済 asset は DL リンクを原本ファイルへ差替え
    _demo_mode = os.getenv("CALENDAR_MOCK", "0") == "1"
    from app.helpers.asset_originals import resolve_download_url
    from app.helpers.asset_names import attach_display_names
    attach_display_names(asset_list)  # cmd_372: 画面・DL に出す名 = 上げた時の元のファイル名
    for _a in asset_list:
        if isinstance(_a, dict):
            _a["download_url"] = resolve_download_url(_a, _demo_mode)
            # cmd_372: DL は Score 中継 (元の名で Content-Disposition)。task_id が分かる時のみ。
            if task_id and _a.get("id") is not None:
                _a["download_url"] = f"/api/bff/assets/{int(_a['id'])}/download?task_id={int(task_id)}"

    # 殿御命 2026-06-05: project_members 取得 (mention 選択用)
    # 殿御命 2026-07-09 (cmd_076③): auto-membership 共通ヘルパーに統一
    # (director/pm/lead は明示的 team member 登録の有無に関わらず常にメンバー扱い)
    project_members = []
    try:
        if project_id:
            user_name_map = {}
            try:
                for u in (client.get_users(actor_user_id=actor_id) or []):
                    if isinstance(u, dict):
                        uid = u.get("id") or u.get("user_id")
                        if uid is not None:
                            user_name_map[int(uid)] = u.get("name") or u.get("full_name") or (u.get("email") or "").split("@")[0] or f"uid {uid}"
            except Exception:
                pass
            project_members = resolve_project_members(int(project_id), actor_id, client=client, user_name_map=user_name_map)
            # 加えて殿御本人 (admin) も含む (役 user.role admin)
            if hasattr(user, 'user_id') and user.user_id and int(user.user_id) not in {m["user_id"] for m in project_members}:
                project_members.append({"user_id": int(user.user_id), "name": getattr(user, 'name', '') or f"uid {user.user_id}", "role": getattr(user, 'role', '') or "admin"})
    except Exception:
        project_members = []

    # cmd_378: 画面の役職は「全体の役職」でなく「その案件での役職」で解く(系B)。
    # 案件は task(Calendar 正本) 優先→shot→クエリ。解けねば get_actor_project_role が
    # "user" へ倒す(fail-closed)。admin(全体の管理者)のみ案件に依らず "admin"。
    _role_pid = (getattr(selected_task, "project_id", None) if selected_task else None) or project_id
    _actual_role = get_actor_project_role(actor_id, _role_pid, client=client)
    task_labels, task_headers = _task_labels(tasks, task_id, task_name)

    return _templates.TemplateResponse(
        request=request,
        name="qc_viewer.html",
        context={
            "tasks": tasks, "shot_id": id, "shot": shot, "project_name": project_name,
            "project_id": project_id, "seq_code": seq_code, "shot_code": shot_code,
            "task_id": task_id, "task_name": task_name,
            "judge_target_statuses": tuple(JUDGE_TARGET_STATUSES),  # cmd_075: _can_judge 判定対象
            "project_members": project_members,  # 殿御命 2026-06-05: mention 選択用
            # 殿御命 2026-06-05 (B 案): admin role 元 user のみ as_role で別 role preview 可
            "role": (as_role if (as_role in ('director', 'pm', 'lead', 'user') and _actual_role == 'admin') else _actual_role),
            "actual_role": _actual_role,
            "preview_role": as_role if (as_role and _actual_role == 'admin') else None,
            # 殿御命 2026-06-09 (案A): この依頼で mention された user は委任で Approve/Retake 可
            "can_qc": is_qc_delegated(actor_id, task_id=task_id, shot_id=id),
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
            "user": user,
            "asset_list": asset_list,
            # cmd_494: 比較の表示にだけ使う(承認・上申の相手は task_id / asset_list のまま)
            "task_labels": task_labels,
            "task_headers": task_headers,
            "compare_groups": _compare_groups(asset_list, task_id, task_headers),
            "selected_asset_id": asset_id,
            # cmd_156① (2026-07-31・殿御命): task_thread_id はScore自身のDB(task_threads)を正本とする。
            "task_thread_id": get_task_thread_id(task_id),
            # 暫定: Calendar コメント/リテイク schema 確認中 → 空リスト (cmd_475 Phase A)
            "comment_list": [],
            "retake_history": [],
        },
    )


@router.post("/qc/{id}/retake")
def post_qc_retake(
    id: int,
    retake_comment: str = Form(...),
    asset_id: int | None = Form(None),
    actor_id: str = Depends(get_actor_id),
):
    client = get_calendar_client()
    shot = client.get_shot(id, actor_user_id=actor_id)
    project_id = shot.project_id if shot else None
    directors = client.get_project_directors(project_id, actor_user_id=actor_id) if project_id else []
    pms = client.get_project_pms(project_id, actor_user_id=actor_id) if project_id else []
    notify_uids = list({str(u) for u in directors + pms})
    if notify_uids:
        title = f"Retake 発行 — SHOT_{id}" + (f" asset_id={asset_id}" if asset_id else "")
        body = f"{actor_id} が Retake を発行しました: {retake_comment[:120]}"
        client.send_notification_to_users(notify_uids, title, body, actor_user_id=actor_id)
    return {"ok": True, "notified": len(notify_uids)}


@router.get("/reference/{id}")
def get_reference_viewer(
    id: int,
    request: Request,
    actor_id: str = Depends(get_actor_id),
    task_id: int | None = None,
):
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None
    try:
        tasks = client.get_tasks(id, actor_user_id=actor_id)
    except httpx.ConnectError:
        tasks = []
    shot = client.get_shot(id, actor_user_id=actor_id)
    selected_task = _resolve_task(client, id, task_id, actor_id)
    # cmd_094a (SHOT000-PROACTIVE-AUDIT): shot_id=0 (SHOT_000・shot 紐付なし task) は
    # get_shot(0) が常に None を返すため project_id が解決できず、breadcrumb が
    # ハードコード fallback (/project_detail/33) に誤誘導されていた。get_qc_viewer
    # (cmd_091) と同一パターンで selected_task.project_id へ fallback する。
    project_id = shot.project_id if shot else getattr(selected_task, "project_id", None)
    project_name = resolve_project_name(project_id, actor_id) if project_id else "-"
    seq_code = getattr(shot, "seq_code", None) if shot else None
    task_name = selected_task.type if selected_task else None

    return _templates.TemplateResponse(
        request=request,
        name="reference_viewer.html",
        context={
            "tasks": tasks, "shot_id": id, "project_name": project_name,
            "project_id": project_id, "seq_code": seq_code,
            "task_id": task_id, "task_name": task_name,
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
            "user": user,
        },
    )
