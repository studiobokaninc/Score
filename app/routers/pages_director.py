import os
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from pathlib import Path
from app.deps import get_actor_id, get_actor_project_role
from app.adapters.calendar_factory import get_calendar_client
from app.qc_delegation import is_qc_delegated

router = APIRouter()
_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent.parent / "templates")),
    cache_size=0,
)
_templates = Jinja2Templates(env=_env)

@router.get("/director_retake_input")
def get_director_retake_input(
    request: Request,
    actor_id: str = Depends(get_actor_id),
    shot_id: int | None = None,
    task_id: int | None = None,
    as_role: str | None = None,  # 殿御命 2026-06-05 (B 案): admin 限定 role preview
    embed: int | None = None,  # cmd_155 (2026-07-30・殿御命): shot_detail.htmlのQC_FB詳細
    # iframe埋込時のみサイドメニュー等を非表示にするためのフラグ。単体表示(通常URL)
    # では従来通り表示するため、クエリパラメータ未指定時の挙動は無変更。
):
    client = get_calendar_client()
    # cmd_167 (殿ご裁可=案あ): 役職ゲート(系B)の解決に要る project_id を本体処理より
    # 先に解決する (shot_id優先→task_idフォールバック・本ファイル get_retake_view と同型)。
    # 取得した shot DTO / task 情報はキャッシュし、後段の shot_code/pj 解決で再利用する
    # (get_shot/get_task の二重呼び出し防止)。
    _gate_pid = None
    _s_dto_cache = None
    _task_info_cache = None
    if shot_id is not None:
        try:
            _s_dto_cache = client.get_shot(int(shot_id), actor_user_id=actor_id)
            if _s_dto_cache:
                _gate_pid = getattr(_s_dto_cache, "project_id", None)
        except Exception:
            pass
    if _gate_pid is None and task_id and hasattr(client, "get_task"):
        try:
            _task_info_cache = client.get_task(int(task_id), actor_user_id=actor_id) or {}
            _gate_pid = _task_info_cache.get("project_id")
        except Exception:
            pass
    actual_role = get_actor_project_role(actor_id, _gate_pid, client=client)
    # admin 元 user は as_role=director で進入可
    role = "director" if (as_role == "director" and actual_role == "admin") else actual_role
    # 殿御命 2026-06-09: admin=Director 同等で直接可・pm も可・案A 委任 user も この依頼に限り可
    _delegated = is_qc_delegated(actor_id, task_id=task_id, shot_id=shot_id)
    if role not in ("director", "pm", "admin") and not _delegated:
        # 殿御命 2026-06-09: 権限なき者 (push/link 経由含む) は生 JSON 403 でなく QC ビューアへ誘導
        from fastapi.responses import RedirectResponse as _RR
        if shot_id is not None:
            _q = f"?task_id={task_id}" if task_id else ""
            return _RR(url=f"/qc/{shot_id}{_q}", status_code=303)
        return _RR(url="/dashboard", status_code=303)
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None
    try:
        projects = client.get_my_projects(actor_user_id=actor_id)
        pid = projects[0]["id"] if projects else 33
        shots = client.get_shots(pid, actor_user_id=actor_id)
    except Exception:
        shots = []

    # 殿御命 2026-06-05: shot_id 受領時 動的に shot/asset 解決
    shot_code = ""
    seq_code = ""
    proj_name = ""
    task_type = ""
    latest_asset = None
    asset_list = []
    assignee_name = ""   # 殿御命 2026-06-09: 通知先 = 実 assignee
    assignee_uid = None
    pj = None
    if shot_id is not None:
        # shot DTO (cmd_167: 役職ゲート解決時に取得済のキャッシュを再利用・get_shot二重呼び出し防止)
        try:
            s_dto = _s_dto_cache
            if s_dto:
                shot_code = getattr(s_dto, "shot_code", "") or getattr(s_dto, "name", "") or f"SHOT_{shot_id:03d}"
                seq_code = getattr(s_dto, "seq_code", "") or ""
                pj = getattr(s_dto, "project_id", None)
        except Exception:
            pass
        # cmd_094a (SHOT000-PROACTIVE-AUDIT): shot_id=0 (SHOT_000) は get_shot が常に
        # None を返し pj が解決できない。task_id から project_id を直接解決する
        # (get_retake_view/post_troubles と同一パターン)。
        if pj is None and task_id and hasattr(client, "get_task"):
            try:
                task_info = _task_info_cache if _task_info_cache is not None else (client.get_task(int(task_id), actor_user_id=actor_id) or {})
                pj = task_info.get("project_id")
            except Exception:
                pass
        if not shot_code:
            shot_code = f"SHOT_{shot_id:03d}"
        if pj is not None:
            try:
                if hasattr(client, "get_project"):
                    p = client.get_project(int(pj), actor_user_id=actor_id) or {}
                    proj_name = p.get("name") or ""
                if not proj_name:
                    for p in (client.get_my_projects(actor_user_id=actor_id) or []):
                        if isinstance(p, dict) and p.get("id") == pj:
                            proj_name = p.get("name") or ""; break
            except Exception:
                pass
        # asset_list (task_id filter)
        try:
            if hasattr(client, "get_shot_detail"):
                shot_dict = client.get_shot_detail(int(shot_id), actor_user_id=actor_id) or {}
                asset_list = list(shot_dict.get("asset_list", []) or [])
                if task_id:
                    asset_list = [a for a in asset_list if isinstance(a, dict) and a.get("task_id") == task_id]
            # cmd_093: shotless task (SHOT_000) では get_shot_detail(0) が常に空を返すため
            # asset が見つからない。get_assets_by_task (cmd_058・next_version と同一設計) で
            # task_id 直接解決へ fallback する。
            if not asset_list and task_id and hasattr(client, "get_assets_by_task"):
                asset_list = list(client.get_assets_by_task(int(task_id), actor_user_id=actor_id) or [])
            asset_list.sort(key=lambda a: (a.get("created_at") if isinstance(a, dict) else "") or "", reverse=True)
            if asset_list:
                latest_asset = asset_list[0]
        except Exception:
            pass
        # task_type
        if task_id:
            try:
                for tk in (client.get_tasks(int(shot_id), actor_user_id=actor_id) or []):
                    tid = getattr(tk, "task_id", None) if not isinstance(tk, dict) else (tk.get("id") or tk.get("task_id"))
                    if tid == task_id:
                        task_type = (getattr(tk, "type", "") if not isinstance(tk, dict) else (tk.get("type") or tk.get("task_type") or "")) or ""
                        break
            except Exception:
                pass
        # 殿御命 2026-06-09: 通知先表示を実 assignee に (ハードコード 'Sato' 撤廃)
        if task_id:
            try:
                if hasattr(client, "get_task"):
                    _tr = client.get_task(int(task_id), actor_user_id=actor_id) or {}
                    _au = _tr.get("assigned_to") or _tr.get("assignee_id") if isinstance(_tr, dict) else None
                    if _au is not None:
                        assignee_uid = int(_au)
                        for u in (client.get_users(actor_user_id=actor_id) or []):
                            if isinstance(u, dict):
                                _uid = u.get("id") or u.get("user_id")
                                if _uid is not None and int(_uid) == assignee_uid:
                                    assignee_name = (u.get("name") or u.get("full_name") or (u.get("email") or "").split("@")[0]) or ""
                                    break
            except Exception:
                pass

    return _templates.TemplateResponse(
        request=request, name="director_retake_input.html",
        context={
            "role": role, "active": "director",
            "my_cuid": actor_id,
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
            "user": user,
            "shots": shots,
            "shot_id": shot_id or 0,
            "task_id": task_id,
            "project_id": pj,
            "shot_code": shot_code,
            "seq_code": seq_code,
            "proj_name": proj_name,
            "task_type": task_type,
            "latest_asset": latest_asset,
            "asset_list": asset_list,
            "assignee_name": assignee_name,
            "assignee_uid": assignee_uid,
            "embed": bool(embed),
        },
    )


@router.get("/retake_view/{shot_id}/{task_id}")
def get_retake_view(
    request: Request,
    shot_id: int,
    task_id: int,
    asset_id: int | None = None,
    actor_id: str = Depends(get_actor_id),
):
    """殿御命 2026-06-05 (②採択): Retake 内容 view-only page
    SHOT thread 最新 Retake 内容 parse + 添付素材表示 + task thread link

    従来は shot_id/task_id 一致の Retake meta を submitted_at 降順で並べ「直近1件のみ」
    を採っており、どの版 (asset) から遷移しても常に最後の版の Retake が表示される
    不具合があった。asset_id (クエリ引数、未指定なら従来通り最新1件) で絞り込める
    ようにし、指定された版に紐づく meta が無い場合は黙って他の版へ逃がさず
    「この版の記録は残っておりません」を表示する。"""
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None

    # 階層解決
    proj_name = seq_code = shot_code = task_type = ""
    pid = None
    try:
        s_dto = client.get_shot(shot_id, actor_user_id=actor_id)
        if s_dto:
            shot_code = getattr(s_dto, "shot_code", "") or getattr(s_dto, "name", "") or f"SHOT_{shot_id:03d}"
            seq_code = getattr(s_dto, "seq_code", "") or ""
            pid = getattr(s_dto, "project_id", None)
    except Exception: pass
    # cmd_094a (SHOT000-PROACTIVE-AUDIT): shot_id=0 (SHOT_000・shot 紐付なし task) は
    # get_shot が常に None を返し pid が解決できない。post_troubles/post_qc_notify_existing
    # と同一パターンで task_id から project_id を直接解決する fallback を追加する。
    if pid is None and task_id and hasattr(client, "get_task"):
        try:
            task_info = client.get_task(int(task_id), actor_user_id=actor_id) or {}
            pid = task_info.get("project_id")
        except Exception:
            pass
    # cmd_378: 役職は「その案件での役職」で解く(pid が解けねば fail-closed で "user")
    role = get_actor_project_role(actor_id, pid, client=client)
    if not shot_code:
        shot_code = f"SHOT_{shot_id:03d}"
    if pid is not None:
        try:
            if hasattr(client, "get_project"):
                p = client.get_project(int(pid), actor_user_id=actor_id) or {}
                proj_name = p.get("name") or ""
            if not proj_name:
                for p in (client.get_my_projects(actor_user_id=actor_id) or []):
                    if isinstance(p, dict) and p.get("id") == pid:
                        proj_name = p.get("name") or ""; break
        except Exception: pass
    try:
        for tk in (client.get_tasks(shot_id, actor_user_id=actor_id) or []):
            tid = getattr(tk, "task_id", None)
            if tid == task_id:
                task_type = getattr(tk, "type", "") or ""
                break
    except Exception: pass
    # task full name (Compositing 等)
    task_name = task_type
    if hasattr(client, "get_task"):
        try:
            t_raw = client.get_task(task_id, actor_user_id=actor_id) or {}
            task_name = t_raw.get("name") or task_type
        except Exception: pass

    # retake meta を /tmp/score_retake_refs/ から検索 (task_id/shot_id 一致)
    # asset_id 指定時はその版の meta のみを候補とする (未指定なら従来通り
    # 全候補の中から最新1件 — 旧リンク・テストの挙動を変えない)。
    import json as _json_m
    from pathlib import Path as _Path

    def _to_int_safe(v):
        try:
            return int(v) if v not in (None, "", "None") else None
        except (TypeError, ValueError):
            return None

    latest_meta = None
    version_record_missing = False
    # cmd_419: 新置き場 retake_refs/ と旧 /tmp(互換)の両方を走査
    from app.helpers import retake_store as _rs419
    _ref_roots = [r for r in _rs419.roots() if r.exists()]
    if _ref_roots:
        candidates = []
        for d in [x for r in _ref_roots for x in r.iterdir()]:
            if d.is_dir() and (d / "meta.json").exists():
                try:
                    m = _json_m.loads((d / "meta.json").read_text(encoding="utf-8"))
                    if str(m.get("task_id")) == str(task_id) and str(m.get("shot_id")) == str(shot_id):
                        candidates.append((m.get("submitted_at",""), m, d))
                except Exception: pass
        if asset_id is not None:
            matched = [c for c in candidates if _to_int_safe(c[1].get("asset_id")) == asset_id]
            if matched:
                candidates = matched
            else:
                # 指定版の記録が無い: 黙って他の版 (例えば最新) へ逃がさず、
                # 「この版の記録は残っておりません」を表示する。
                candidates = []
                version_record_missing = True
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            latest_meta = candidates[0][1]
            latest_meta["_dir"] = str(candidates[0][2])
            # 殿御命 2026-06-05: submitted_by uid → name 解決
            sb = latest_meta.get("submitted_by")
            if sb:
                try:
                    from app.adapters.calendar_client import _to_calendar_uid
                    sb_cuid = _to_calendar_uid(str(sb))
                    target_uid = int(sb_cuid) if sb_cuid is not None else (int(sb) if str(sb).isdigit() else None)
                    if target_uid is not None and hasattr(client, "get_users"):
                        for u in (client.get_users(actor_user_id=actor_id) or []):
                            if isinstance(u, dict):
                                uid = u.get("id") or u.get("user_id")
                                if uid is not None and int(uid) == target_uid:
                                    latest_meta["submitted_by_name"] = u.get("name") or u.get("full_name") or (u.get("email") or "").split("@")[0] or f"uid {target_uid}"
                                    break
                except Exception: pass

    # 殿御命 2026-06-05: 対象 asset 取得 (qc_viewer 同様の latest mp4 / 最新 asset)
    # latest_meta が特定の版 (asset_id) を持つ場合は「task の最新 asset」を
    # 別途取り直すのではなく、その下げ戻しの meta.json が持つ asset_id から引く。
    # asset_id を持たぬ旧い meta (latest_meta はあるが asset_id フィールド無し) の場合は
    # 従来通り「task の最新 asset」にフォールバックする (既存挙動・既存テスト維持)。
    # クエリの asset_id が指定され、かつその版の meta が見つからなかった場合
    # (version_record_missing) は latest_meta が None になるため上のフォールバックに
    # 落ちると「文の側(記録なし)」と「絵の側(最新版の素材)」が食い違う。
    # これを避けるため、指定 asset_id があれば常にそれを優先する。
    target_meta_asset_id = asset_id if asset_id is not None else (
        _to_int_safe(latest_meta.get("asset_id")) if latest_meta else None
    )

    def _pick_target_asset(assets_for_task):
        if not assets_for_task:
            return None
        if target_meta_asset_id is not None:
            return next((a for a in assets_for_task if a.get("id") == target_meta_asset_id), None)
        return assets_for_task[0]

    target_asset = None
    target_url = ""
    try:
        if hasattr(client, "get_shot_detail"):
            shot_dict = client.get_shot_detail(int(shot_id), actor_user_id=actor_id) or {}
            assets_for_task = [a for a in (shot_dict.get("asset_list") or []) if isinstance(a, dict) and a.get("task_id") == task_id]
            assets_for_task.sort(key=lambda a: (a.get("created_at") or ""), reverse=True)
            target_asset = _pick_target_asset(assets_for_task)
            if target_asset:
                _bn = (target_asset.get("file_path") or "").split("/")[-1]
                if _bn:
                    target_url = f"http://192.168.44.253:8001/static/assets/{_bn}"
    except Exception: pass
    # cmd_094a (SHOT000-PROACTIVE-AUDIT): shot_id=0 (SHOT_000) は get_shot_detail(0) が
    # 常に空を返すため target_asset が永久に None のまま (=Retake 対象の参照素材が
    # 表示されない)。get_director_retake_input (cmd_093) と同一パターンで
    # get_assets_by_task へ直接 fallback する。
    if target_asset is None and hasattr(client, "get_assets_by_task"):
        try:
            assets_for_task = list(client.get_assets_by_task(int(task_id), actor_user_id=actor_id) or [])
            assets_for_task = [a for a in assets_for_task if isinstance(a, dict)]
            assets_for_task.sort(key=lambda a: (a.get("created_at") or ""), reverse=True)
            target_asset = _pick_target_asset(assets_for_task)
            if target_asset:
                _bn = (target_asset.get("file_path") or "").split("/")[-1]
                if _bn:
                    target_url = f"http://192.168.44.253:8001/static/assets/{_bn}"
        except Exception: pass

    # cmd_156① (2026-07-31・殿御命): 旧・last_message文字列一致による段階fallback探索を廃止。
    # task_thread_id はScore自身のDB(task_threads)を正本として引く
    # (宛先の組み合わせが変わっても同一taskは同一threadに集約される新設計・回帰不可能な
    # テキストマッチングに依存しない)。
    from app.helpers.task_threads import get_task_thread_id
    task_thread_id = get_task_thread_id(task_id)

    return _templates.TemplateResponse(
        request=request, name="retake_view.html",
        context={
            "role": role, "active": "qc",
            "user": user,
            "shot_id": shot_id, "task_id": task_id,
            "project_id": pid,
            "shot_code": shot_code, "seq_code": seq_code, "proj_name": proj_name,
            "task_type": task_type, "task_name": task_name,
            "latest_meta": latest_meta,
            "task_thread_id": task_thread_id,
            "target_asset": target_asset,
            "target_url": target_url,
            "requested_asset_id": asset_id,
            "version_record_missing": version_record_missing,
        },
    )
