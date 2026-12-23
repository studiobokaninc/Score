import os
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from app.adapters.calendar_factory import get_calendar_client
from app.deps import get_actor_id, get_actor_project_role
from app.helpers.project_resolver import resolve_project_name, resolve_project_members
from app.helpers.upstream_tasks import build_upstream_tasks
from app.helpers.task_status import attach_status_meta, get_status_meta_map, NEW_TASK_STATUSES
from app.qc_delegation import is_qc_delegated

router = APIRouter()

# cmd_149 (2026-07-29): 手動ステータス変更UIの選択肢表示順 (NEW_TASK_STATUSES と同一集合・
# 表示順のみの都合であり新たな遷移可否ロジックではない — from→to の合法遷移グラフは
# 制作部+Calendar側で確定作業中のため本タスクでは発明しない)
NEW_TASK_STATUSES_ORDERED = ("wt", "mk", "wip", "qc", "qc_fb", "ap", "client_ap", "deliver", "completed", "omit")
assert set(NEW_TASK_STATUSES_ORDERED) == set(NEW_TASK_STATUSES)

_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent.parent / "templates")),
    cache_size=0,
)
_templates = Jinja2Templates(env=_env)


@router.get("/shot/{id}")
def get_shot_detail(
    id: int,
    request: Request,
    actor_id: str = Depends(get_actor_id),
    project_id: int | None = None,
):
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None

    shot = client.get_shot(id, actor_user_id=actor_id)

    # cmd_088 修正: shot が実在しない場合(代表例 id=0・パンくずの "SHOT_000")は
    # client.get_tasks(id) が /api/shots/{id}/tasks 404→[] となり、project 側の
    # shotID 未設定task(project_detail の「📋 (SHOT 紐付けなし)」集約分)が一切
    # 辿れなかった。project_id が判れば project 全task から shotID 未設定分を
    # 抽出し、project_detail.py と同じ集約対象を表示する。
    upstream_override = []
    if shot is None and project_id:
        try:
            all_proj_tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []
        except Exception:
            all_proj_tasks = []
        tasks = [
            type("_TT", (), {
                "task_id": t.get("id"),
                "shot_id": t.get("shot_id") or 0,
                "type": t.get("type", ""),
                "status": t.get("status", ""),
                "assignee_id": t.get("assigned_to") or 0,
                "name": t.get("name", ""),
                "status_color": t.get("status_color"),
                "status_label": t.get("status_label"),
                "status_category": t.get("status_category"),
            })()
            for t in all_proj_tasks if not t.get("shotID")
        ]
    else:
        try:
            tasks = client.get_tasks(id, actor_user_id=actor_id)
        except httpx.ConnectError:
            tasks = []
        # cmd_395: カット画面の上流工程もタスク画面と同じ規則(案件全task→shotID一致→dependsOn整列→name付)で出す。
        # project_id は query 優先→shot から。取れぬ/空/例外の時は従来の tasks(get_tasks の素の順)へ落とす。
        try:
            _up_pid = (shot.project_id if shot else None) or project_id
            _up_code = getattr(shot, "shot_code", None) if shot else None
            upstream_override = build_upstream_tasks(
                client, _up_pid, _up_code, actor_user_id=actor_id,
                shot_id=id, seq_code=getattr(shot, "seq_code", None) if shot else None)
        except Exception:
            upstream_override = []

    try:
        shot_detail_raw = client.get_shot_detail(id, actor_user_id=actor_id) if hasattr(client, "get_shot_detail") else {}
    except Exception:
        shot_detail_raw = {}
    project_id = shot.project_id if shot else project_id
    project_name = resolve_project_name(project_id, actor_id) if project_id else "-"
    seq_code = getattr(shot, "seq_code", None) if shot else None
    task_name = (
        getattr(shot, "shot_code", None) or getattr(shot, "name", None) or f"SHOT_{id:03d}"
    ) if shot else f"SHOT_{id:03d}"

    from app.helpers.colors import attach_task_palettes, get_project_palette
    tasks = attach_task_palettes(tasks)
    tasks = attach_status_meta(tasks, client)  # cmd_075: status_color/status_label 動的付与
    upstream_for_page = tasks
    if upstream_override:
        upstream_for_page = attach_status_meta(attach_task_palettes(upstream_override), client)
    project_palette = get_project_palette(project_id) if project_id else None

    # 殿御命 2026-07-09 (cmd_076③): project members 取得 (mention 選択用)
    # 旧実装は本 route (/shot/{id}・isolated_task=False の通常 SHOT 全体表示) に
    # project_members を一切渡していなかった (get_task_detail 側の /task/{task_id}
    # のみ実装済)。project_detail.html からの通常導線はこの route を経由するため、
    # mention/メンバー系 UI が常に「project 担当者 0 件」表示になっていた不具合を修正。
    user_name_map = {}
    try:
        if hasattr(client, "get_users"):
            for u in (client.get_users(actor_user_id=actor_id) or []):
                if not isinstance(u, dict):
                    continue
                uid = u.get("id") or u.get("user_id")
                if uid is None:
                    continue
                disp = u.get("name") or u.get("full_name") or u.get("username") or ""
                if disp:
                    user_name_map[uid] = disp
    except Exception:
        user_name_map = {}
    project_members = []
    try:
        if project_id:
            project_members = resolve_project_members(int(project_id), actor_id, client=client, user_name_map=user_name_map)
    except Exception:
        project_members = []

    # 殿御命 2026-06-08: asset_list を context に追加 + tasks 各 task に latest_asset attach
    asset_list = list((shot_detail_raw.get("asset_list", []) or [])) if isinstance(shot_detail_raw, dict) else []
    # cmd_424②: アセット履歴は「最新が先頭・最古が最後」。Calendar は古い順で返すため
    # ここ(サーバ側)で 作成日時の降順 → 同時刻は id 降順 に並べ直す。
    # 画面の 提出済成果物/アセット履歴 は同じ asset_list を回すので両方が揃う。
    # latest_by_task は version 比較で最新を決めるため並びに依らず不変。
    def _asset_sort_key(a):
        if not isinstance(a, dict):
            return ("", 0)
        try:
            _id = int(a.get("id") or 0)
        except (TypeError, ValueError):
            _id = 0
        return (str(a.get("created_at") or ""), _id)
    asset_list.sort(key=_asset_sort_key, reverse=True)
    # cmd_424③: ショット情報見出しの背景に使う「そのカットの最新の動画」(無ければ None=従来のグラデ)
    _VIDEO_EXTS = ("mp4", "mov", "webm", "m4v")
    header_video_asset = next(
        (a for a in asset_list
         if isinstance(a, dict)
         and (a.get("file_path") or "").rsplit(".", 1)[-1].lower() in _VIDEO_EXTS
         and "." in (a.get("file_path") or "")),
        None,
    )
    latest_by_task = {}
    for a in asset_list:
        if isinstance(a, dict):
            tid = a.get("task_id")
            if tid is None: continue
            cur = latest_by_task.get(tid)
            if cur is None or (a.get("version", "") > cur.get("version", "")):
                latest_by_task[tid] = a
    for t in tasks:
        try:
            t.latest_asset = latest_by_task.get(getattr(t, "task_id", None))
        except Exception: pass
    return _templates.TemplateResponse(
        request=request,
        name="shot_detail.html",
        context={
            "tasks": tasks,
            "upstream_tasks": upstream_for_page,
            "shot_id": id,
            "shot": shot,
            "task_id": None,
            "project_name": project_name,
            "project_id": project_id,
            "project_palette": project_palette,
            "seq_code": seq_code,
            "task_name": task_name,
            "user": user,
            # cmd_378: 役職は「その案件での役職」で解く(全体の役職ではない)
            "role": get_actor_project_role(actor_id, project_id, client=client),
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
            "isolated_task": False,
            "shot_detail_raw": shot_detail_raw,
            "asset_list": asset_list,
            "header_video_asset": header_video_asset,
            "latest_by_task": latest_by_task,
            "project_members": project_members,
            "user_name_map": user_name_map,
        },
    )


@router.get("/task/{task_id}")
def get_task_detail(
    task_id: int,
    request: Request,
    actor_id: str = Depends(get_actor_id),
):
    """単独タスクページ — shot_detail.html を流用し isolated 表示 (1 task のみ)."""
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None

    # task_id から所属 shot を解決:
    # 優先: client.get_task(task_id) (Calendar /api/tasks/{id})
    # fallback 1: get_my_tasks (actor 関連 task のみ)
    found_task = None
    found_shot_id = None
    found_shotID = None
    found_seqID = None
    found_name = None
    # 優先: 直接 /api/tasks/{id} で取得
    if hasattr(client, "get_task"):
        try:
            raw = client.get_task(task_id, actor_user_id=actor_id) or {}
            if raw and (raw.get("id") == task_id or raw.get("task_id") == task_id):
                found_task = type("_T", (), {
                    "task_id": raw.get("id") or task_id,
                    "shot_id": raw.get("shot_id") or 0,
                    "type": raw.get("type", "Unknown"),
                    "status": raw.get("status", "mk"),
                    "assignee_id": raw.get("assigned_to") or raw.get("assignee_id") or 0,
                    # 殿御命 2026-06-01: 詳細 field (cost/priority/期日/dependsOn 等)
                    "cost": raw.get("cost"),
                    "priority": raw.get("priority"),
                    "due_date": raw.get("due_date"),
                    "start_date": raw.get("start_date"),
                    "progress": raw.get("progress"),
                    "depends_on": raw.get("dependsOn") or [],
                    "description": raw.get("description"),
                    "deliverables": raw.get("deliverables"),
                    "project_id": raw.get("project_id"),
                    "shotID": raw.get("shotID"),
                    "seqID": raw.get("seqID"),
                    "name": raw.get("name"),
                    "thread_id": raw.get("thread_id"),
                    # cmd_075: Calendar が inline 同梱する動的色/ラベル
                    "status_color": raw.get("status_color"),
                    "status_label": raw.get("status_label"),
                    "status_category": raw.get("status_category"),
                })()
                found_shot_id = raw.get("shot_id") or 0
                found_shotID = raw.get("shotID")
                found_seqID = raw.get("seqID")
                found_name = raw.get("name")
        except Exception:
            pass
    # fallback 1: get_my_tasks
    if not found_task and hasattr(client, "get_my_tasks"):
        try:
            for raw in (client.get_my_tasks(actor_user_id=actor_id) or []):
                if isinstance(raw, dict) and (raw.get("id") == task_id or raw.get("task_id") == task_id):
                    found_task = type("_T", (), {
                        "task_id": raw.get("id") or raw.get("task_id"),
                        "shot_id": raw.get("shot_id") or 0,
                        "type": raw.get("type", "Unknown"),
                        "status": raw.get("status", "mk"),
                        "assignee_id": raw.get("assigned_to") or raw.get("assignee_id") or 0,
                        "thread_id": raw.get("thread_id"),
                        "status_color": raw.get("status_color"),
                        "status_label": raw.get("status_label"),
                        "status_category": raw.get("status_category"),
                    })()
                    found_shot_id = raw.get("shot_id") or 0
                    found_shotID = raw.get("shotID")
                    found_seqID = raw.get("seqID")
                    found_name = raw.get("name")
                    break
        except Exception:
            pass

    if not found_task:
        # fallback: stub task (task_id を class 内で安全に default 指定)
        _stub = type("_Stub", (), {
            "task_id": task_id,
            "shot_id": 1,
            "type": "Unknown",
            "status": "mk",
            "assignee_id": 0,
        })()
        found_task = _stub
        found_shot_id = 1

    # get_shot は found_shot_id が 0/None なら失敗するため try/except
    shot = None
    if found_shot_id:
        try:
            shot = client.get_shot(found_shot_id, actor_user_id=actor_id)
        except Exception:
            shot = None
    # 既存 project_id を Calendar の get_task response からも取得試行 (project_id 不在解消用)
    fetched_project_id = None
    if hasattr(client, "get_task"):
        try:
            raw_full = client.get_task(task_id, actor_user_id=actor_id) or {}
            fetched_project_id = raw_full.get("project_id")
        except Exception:
            pass
    project_id = (shot.project_id if shot else None) or fetched_project_id
    project_name = resolve_project_name(project_id, actor_id) if project_id else "-"
    seq_code = (getattr(shot, "seq_code", None) if shot else None) or found_seqID
    # shot table 不在の場合 found_shotID (文字列・shot_code) を fallback として stub object に
    if not shot and found_shotID:
        shot = type("_ShotStub", (), {
            "shot_id": found_shot_id or 0,
            "shot_code": found_shotID,
            "name": found_shotID,
            "project_id": project_id or 33,
            "status": "",
            "seq_code": found_seqID or "",
        })()
    task_name = found_name or found_task.type or "task"

    # upstream: 同 shotID(shot_code) の全 task を dependsOn chain で sort
    # 表示順: Layout → Animation → Lighting → Composite ... の workflow 順
    upstream_tasks = []
    try:
        # cmd_395: 組み立て規則は共有ヘルパ(カット画面と同一)
        target_shot_code = found_shotID or (shot.shot_code if shot else None)
        upstream_tasks = build_upstream_tasks(client, project_id, target_shot_code, actor_user_id=actor_id,
                                              shot_id=found_shot_id, seq_code=seq_code)
        # 何も取れなければ fallback (旧)
        if not upstream_tasks and found_shot_id:
            upstream_tasks = client.get_tasks(found_shot_id, actor_user_id=actor_id) or [found_task]
        elif not upstream_tasks:
            upstream_tasks = [found_task]
    except Exception:
        try:
            upstream_tasks = client.get_tasks(found_shot_id, actor_user_id=actor_id) if found_shot_id else [found_task]
        except Exception:
            upstream_tasks = [found_task]

    # user_id → 表示名 map (assignee 表示用・殿御命 2026-06-01)
    user_name_map = {}
    try:
        if hasattr(client, "get_users"):
            for u in (client.get_users(actor_user_id=actor_id) or []):
                if not isinstance(u, dict):
                    continue
                uid = u.get("id") or u.get("user_id")
                if uid is None:
                    continue
                disp = u.get("name") or u.get("full_name") or u.get("username") or ""
                if disp:
                    user_name_map[uid] = disp
    except Exception:
        user_name_map = {}

    # 殿御命 2026-06-03: version 事前入力 (追記可) — next_version 自動採番
    # 2026-06-03 hotfix: actor_user_id を渡し /api/me/shots/{id} 経由で asset 取得
    try:
        next_version = client.next_version(found_shot_id, task_id, actor_user_id=actor_id) if hasattr(client, "next_version") else "v001"
    except Exception:
        next_version = "v001"

    # 殿御命 2026-06-03: project members 取得 (mention 選択用 multi-select)
    # 殿御命 2026-07-09 (cmd_076③): auto-membership 共通ヘルパーに統一
    # (director/pm/lead は明示的 team member 登録・task 担当実績の有無に関わらず常にメンバー扱い)
    project_members = []
    try:
        if project_id:
            project_members = resolve_project_members(int(project_id), actor_id, client=client, user_name_map=user_name_map)
    except Exception:
        project_members = []

    # cmd_058 真因修正: shot_detail().asset_list 経由だと shot に紐付かぬ task
    # (PM task 等・shot_id=None) の asset が永久に一覧不可視となる不具合があった
    # (upload 自体は成功するが shot_id 側から辿れず孤立)。
    # task_id で直接取得する経路 (get_assets_by_task) に変更し、shot 紐付けの
    # 有無に関わらず asset history が表示されるようにする。
    asset_list = []
    try:
        if hasattr(client, "get_assets_by_task"):
            asset_list = list(client.get_assets_by_task(task_id, actor_user_id=actor_id) or [])
        elif found_shot_id and hasattr(client, "get_shot_detail"):
            shot_dict = client.get_shot_detail(found_shot_id, actor_user_id=actor_id) or {}
            asset_list = list(shot_dict.get("asset_list", []) or [])
            asset_list = [a for a in asset_list if (a.get("task_id") if isinstance(a, dict) else getattr(a, "task_id", None)) == task_id]
        # created_at 降順
        asset_list.sort(key=lambda a: (a.get("created_at") if isinstance(a, dict) else getattr(a, "created_at", "")) or "", reverse=True)
    except Exception:
        asset_list = []

    _isolated_tasks = attach_status_meta([found_task], client)  # cmd_075
    upstream_tasks = attach_status_meta(upstream_tasks, client)  # cmd_075
    # cmd_149 (2026-07-29・殿御命): 手動ステータス変更UIの表示可否 (qc_viewer.html と同一基準
    # role in (director,pm,admin) or can_qc(=is_qc_delegated) — server側ゲートは
    # /api/bff/tasks/{id}/status_manual 内 _require_qc_judge_authority が別途 fail-closed で担保)
    try:
        can_qc = is_qc_delegated(actor_id, task_id=task_id, shot_id=found_shot_id)
    except Exception:
        can_qc = False
    # cmd_151 (2026-07-30・殿御命): タスク画面→retake確認への導線。retake が無いアセットには
    # ボタンを出さないため、事前に (shot_id, task_id) に紐づく retake の asset_id 集合を解決。
    from app.helpers.retake_lookup import get_task_retake_asset_ids
    from app.helpers.task_threads import (
        get_task_thread_id, get_or_create_task_thread, build_task_thread_label,
        refresh_task_thread_title,
    )
    # cmd_391 (2026-11-30・殿御下命): 押す釦の文字(shot_detail.html)と開いた先のスレッド表題を
    # 同じ文字にそろえる。ショット略称はテンプレートの _shot_code と同じ規則で組む。
    try:
        if shot and getattr(shot, "shot_code", None):
            _label_shot_code = shot.shot_code
        elif isinstance(found_shot_id, int):
            _label_shot_code = "SHOT_%03d" % found_shot_id
        else:
            _label_shot_code = ""
        task_thread_label = build_task_thread_label(_label_shot_code, task_name)
    except Exception:
        task_thread_label = None
    try:
        retake_asset_ids = get_task_retake_asset_ids(found_shot_id, task_id)
    except Exception:
        retake_asset_ids = set()

    # cmd_157② (2026-07-31・殿御命): Score はタスクを自ら作成せず上流Calendarが正本の
    # ため、Score側に「作成時点」のフックが無い。この task ページ (/task/{task_id}) が
    # Score がそのタスクを最初に取り込む(=表示する)地点であるため、ここでスレッド未作成
    # なら「何の操作もせぬうちに」(状態変更・Retake等より前に)作成する。既存の
    # get_task_thread_id と同じ DB を参照する get_or_create_task_thread が土台なので、
    # 既存スレッドがあれば新規作成せず再利用(二重作成なし)。失敗時は従来通り
    # None のままページ表示は継続する(通知送信という重要機能を巻き込まない・cmd_156踏襲)。
    task_thread_id = get_task_thread_id(task_id)
    if task_thread_id is None:
        try:
            from app.routers.bff_write import _resolve_notify_participants
            _participants, _ = _resolve_notify_participants(client, actor_id, pid=project_id, task_id=task_id)
            # cmd_391: 表題は押した釦の文字(task_thread_label)と同じ『{ショット} {タスク名} task thread』
            task_thread_id = get_or_create_task_thread(
                client, actor_id, task_id, _participants,
                title=task_thread_label,
            )
        except Exception:
            task_thread_id = None
    # cmd_391 案2(自己修復): 台帳の表題が空/自動生成の旧形式の既存行を、押した釦の文字へそろえる。
    # 人が付けた表題・共用threadは触らぬ(refresh_task_thread_title 参照)。fail-soft。
    if task_thread_id is not None and task_thread_label:
        try:
            refresh_task_thread_title(task_id, task_thread_label)
        except Exception:
            pass

    # cmd_325a (2026-10-15): このtaskのthreadを他taskと共用していれば、その task_id 一覧を
    # 渡して💬釦に明示する(共用threadには他taskの会話も載るため)。
    try:
        from app.helpers.task_threads import get_thread_sharing
        task_thread_shared_with = [t for t in get_thread_sharing(task_thread_id) if t != str(task_id)]
    except Exception:
        task_thread_shared_with = []

    return _templates.TemplateResponse(
        request=request,
        name="shot_detail.html",
        context={
            "task_thread_shared_with": task_thread_shared_with,
            "tasks": _isolated_tasks,          # asset history: アイソレーション 単独タスクのみ
            "upstream_tasks": upstream_tasks,  # upstream 可視化: 全工程 (context 保持)
            "shot_id": found_shot_id,
            "shot": shot,
            "task_id": task_id,
            "project_name": project_name,
            "project_id": project_id,
            "seq_code": seq_code,
            "shot_code": found_shotID or (shot.shot_code if shot and getattr(shot, "shot_code", None) else None),
            "task_name": task_name,
            "user": user,
            "user_name_map": user_name_map,
            # cmd_378: 役職は「その案件での役職」で解く(全体の役職ではない)
            "role": get_actor_project_role(actor_id, project_id, client=client),
            "can_qc": can_qc,
            "status_meta_map": get_status_meta_map(client),
            "canonical_statuses": list(NEW_TASK_STATUSES_ORDERED),
            "isolated_task": True,
            "next_version": next_version,
            "asset_list": asset_list,
            "retake_asset_ids": retake_asset_ids,
            "project_members": project_members,
            # cmd_156① (2026-07-31・殿御命): task_thread_id はScore自身のDB(task_threads)を
            # 正本とする(旧: 外部Calendarのtask.thread_idパススルー・実際は常に未設定だった)。
            # cmd_157② (2026-07-31): 上で未作成なら先んじて作成済のIDをそのまま使う。
            "task_thread_id": task_thread_id,
            "task_thread_label": task_thread_label,
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
        },
    )
