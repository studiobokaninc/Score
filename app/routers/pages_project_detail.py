import csv
import io
import os
from urllib.parse import quote
from fastapi import APIRouter, Depends, Request, Response
from fastapi.templating import Jinja2Templates
from app.deps import get_actor_id, get_actor_project_role
from app.helpers.shot_key import AMBIGUOUS, MISSING, ShotIndex, seq_key
from app.helpers.project_resolver import resolve_project_name, resolve_project_members
from app.adapters.calendar_factory import get_calendar_client
from app.helpers.task_status import attach_status_meta

router = APIRouter()
_NO_SHOT_LABEL = "📋 (SHOT 紐付けなし)"
_templates = Jinja2Templates(directory="app/templates")


@router.get("/project_detail/{project_id}")
def get_project_detail(project_id: int, request: Request, seq: str = "", actor_id: str = Depends(get_actor_id)):
    client = get_calendar_client()
    # cmd_378: 役職は「その案件での役職」で解く(URL の project_id 基準)
    role = get_actor_project_role(actor_id, project_id, client=client)
    project_name = resolve_project_name(project_id, actor_id) or "-"

    # Project 詳細(start_date / end_date / status etc.)
    project_info = {}
    try:
        if hasattr(client, "get_my_project_detail"):
            project_info = client.get_my_project_detail(project_id, actor_user_id=actor_id) or {}
        else:
            all_projects = client.get_my_projects(actor_user_id=actor_id) or []
            for p in all_projects:
                if p.get("id") == project_id:
                    project_info = p
                    break
    except Exception:
        project_info = {}

    # cmd_346: プロジェクト概要 = Calendar の description (編集時の「説明」)。GET のみ。
    project_description = _resolve_project_description(client, project_id, project_info, actor_id)

    # 進捗 = completed task 数 / 全 task 数
    total_tasks = 0
    completed_tasks = 0
    try:
        # /api/me/tasks は actor 担当のみ・全 project 共有なので、project_id filter
        my_tasks = client.get_my_tasks(actor_user_id=actor_id) if hasattr(client, "get_my_tasks") else []
        for t in (my_tasks or []):
            if isinstance(t, dict) and t.get("project_id") == project_id:
                total_tasks += 1
                if t.get("status") in ("deliver",):
                    completed_tasks += 1
    except Exception:
        pass

    # 進捗 % — 全 project task 一括取得して再計算 (上の my_tasks ベースより正確)
    try:
        all_proj_tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []
        if all_proj_tasks:
            total_tasks = len(all_proj_tasks)
            completed_tasks = sum(1 for t in all_proj_tasks if t.get("status") in ("deliver",))
    except Exception:
        all_proj_tasks = []
    progress_pct = int(completed_tasks / total_tasks * 100) if total_tasks > 0 else 0

    # user_id → name 解決 map を構築 (task 担当者名表示用 + member 一覧の名前解決)
    uid_to_name: dict = {}
    try:
        resp_users = httpx_get_users(client)
        for u in resp_users:
            uid = u.get("id") or u.get("user_id")
            if uid is None:
                continue
            uid_to_name[uid] = (u.get("name") or u.get("full_name")
                                or u.get("username") or f"user_{uid}")
    except Exception:
        uid_to_name = {}

    # 参加メンバー一覧 = team member 登録 + task 担当者 + director/pm/lead (auto-membership)
    # cmd_076④(殿要件確定): 旧実装は task の assigned_to のみを member としており、
    # task を持たない director/PM/lead が一覧から漏れていた。resolve_project_members
    # (cmd_076③ で auto-membership 実装済) に一本化し、重複なく統合する。
    try:
        members = resolve_project_members(int(project_id), actor_id, client=client, user_name_map=uid_to_name)
    except Exception:
        members = []

    seq_groups_list = _build_seq_groups(client, project_id, actor_id, all_proj_tasks, uid_to_name)

    from app.helpers.colors import (
        get_project_palette, get_task_type_palette,
        get_seq_palette, get_shot_palette,
    )
    project_palette = get_project_palette(project_id)
    # decorate seq groups with seq_palette, shots with shot_palette, tasks with type palette
    for seq_idx, sg in enumerate(seq_groups_list):
        # project-level (PM/管理) seq is rendered separately — keep neutral slate
        is_pm = "📋" in (sg.get("seq_code") or "")
        sg["palette"] = (
            {"key": "slate", "card_bg": "bg-slate-50", "card_border": "border-slate-300",
             "title": "text-slate-700", "side_bar": "bg-slate-400",
             "badge_bg": "bg-slate-600", "badge_text": "text-white"}
            if is_pm else get_seq_palette(project_id, seq_idx)
        )
        for shot_idx, shot in enumerate(sg.get("shots", [])):
            shot["palette"] = (
                {"key": "slate", "shade": 100, "bg": "bg-slate-100",
                 "border": "border-slate-300", "title": "text-slate-700"}
                if is_pm else get_shot_palette(project_id, seq_idx, shot_idx)
            )
            for tk in shot.get("tasks", []):
                tk["palette"] = get_task_type_palette(tk.get("type"))
            shot["tasks"] = attach_status_meta(shot.get("tasks", []), client)  # cmd_075

    # cmd_424⑦: 『ソート』用 — 各カットの担当者 id(文字列)を data 属性用に付け、選べるメンバー一覧を作る。
    # 取り元は既に取得済みのデータのみ(カットの task 担当者 + 案件の参加者)。Calendar へは何も足さない。
    _cut_count: dict = {}
    _names: dict = {}
    for sg in seq_groups_list:
        for shot in sg.get("shots", []):
            ids = sorted({str(tk["assigned_to"]) for tk in shot.get("tasks", [])
                          if tk.get("assigned_to") not in (None, "")})
            shot["assignee_ids"] = ids
            for i in ids:
                _cut_count[i] = _cut_count.get(i, 0) + 1
            for tk in shot.get("tasks", []):
                if tk.get("assigned_to") not in (None, "") and tk.get("assigned_user_name"):
                    _names.setdefault(str(tk["assigned_to"]), tk["assigned_user_name"])
    for m in members or []:
        _uid = m.get("user_id") if isinstance(m, dict) else getattr(m, "user_id", None)
        _nm = m.get("name") if isinstance(m, dict) else getattr(m, "name", None)
        if _uid not in (None, "") and _nm:
            _names.setdefault(str(_uid), _nm)
    _sort_ids = set(_cut_count) | set(_names)
    sort_members = sorted(
        ({"id": i, "name": _names.get(i) or f"user_{i}", "cuts": _cut_count.get(i, 0)} for i in _sort_ids),
        key=lambda x: (x["name"], x["id"]),
    )

    # cmd_424: ?seq=<SEQ 名> で開かれたら、その SEQ の位置(1 始まりの整数)だけをテンプレートへ渡す。
    # 利用者の文字列は出力へ入れず、既知の SEQ 名と一致した時だけ番号に置き換える(不明・空は 0 = 従来どおり)。
    # 一致は、まず完全一致。無ければ綴りの揺れ(前後の空白・大小文字・SEQ001SEQ001 のような重複)を均して照合する
    # (リテイク画面はカット表の seq_code、この画面は task の seqID を使うため、綴りが揺れ得る)。
    def _norm_seq(v: str) -> str:
        v = (v or "").strip()
        half = len(v) // 2
        if half > 0 and v[:half] == v[half:]:
            v = v[:half]
        return v.casefold()

    focus_seq_idx = 0
    if seq:
        for _i, _sg in enumerate(seq_groups_list, start=1):
            if _sg.get("seq_code") == seq:
                focus_seq_idx = _i
                break
        if not focus_seq_idx:
            _want = _norm_seq(seq)
            for _i, _sg in enumerate(seq_groups_list, start=1):
                if _want and _norm_seq(_sg.get("seq_code")) == _want:
                    focus_seq_idx = _i
                    break

    return _templates.TemplateResponse(
        request=request, name="project_detail.html",
        context={
            "role": role,
            "active": "project",
            "project_id": project_id,
            "my_cuid": actor_id,
            "focus_seq_idx": focus_seq_idx,
            "sort_members": sort_members,
            "project_name": project_name,
            "project_info": project_info,
            "project_description": project_description,
            "members": members,
            "total_tasks": total_tasks,
            "completed_tasks": completed_tasks,
            "progress_pct": progress_pct,
            "seq_groups": seq_groups_list,
            "project_palette": project_palette,
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
        },
    )


def _build_seq_groups(client, project_id: int, actor_id: str, all_proj_tasks: list, uid_to_name: dict) -> list:
    """SEQ > SHOT > TASK 階層構築 (動的) — task 主軸構築。画面と CSV 書き出しで共用する。"""
    # 判明:
    #  (a) Calendar task の shot 紐付けは整数 shot_id ではなく 文字列 shotID (shot_code) 経由
    #  (b) shot table に存在しないが task の shotID で参照されてる shot もある(例: c10)
    # → task の shotID + seqID を主軸に SEQ > SHOT 構造を組む(shot table は補足情報源)
    seq_groups = {}  # {seq_code: {"seq_code": str, "shots": {shot_code: {...}}}}
    try:
        all_shots = client.get_shots(project_id, actor_user_id=actor_id) or []
        # cmd_462: カットは番号だけで引かず『SEQ+番号』で引く(helpers/shot_key.py)
        shot_index = ShotIndex(all_shots)

        # task を SEQ + SHOT 別に group
        for t in all_proj_tasks:
            scode = t.get("shotID") or ""
            # seq/shot 両方未設定 = project-level task (PM 系成果物管理タスク)
            entry, how = shot_index.resolve_task(t) if scode else (None, MISSING)
            _seq_raw = t.get("seqID") or (entry["seq_code"] if entry else "")
            # 同じ番号のカットが複数ある時は、SEQ の名は表の側を正とする(seqID の欠け・誤りで別の段へ入れぬ)
            if entry and entry["seq_code"] and (
                    shot_index.collides(scode) or seq_key(_seq_raw) == seq_key(entry["seq_code"])):
                _seq_raw = entry["seq_code"]
            if not _seq_raw and not scode:
                seqid = "📋 プロジェクト管理タスク"
            else:
                seqid = _seq_raw or "(SEQ 未設定)"
            # seqID に同じ文字列が重複してる場合 (例: SEQ001SEQ001) — normalize
            if seqid and len(seqid) > 0:
                # 「SEQ001SEQ001」のような重複 prefix を発見したら最初の半分を採用
                half = len(seqid) // 2
                if seqid[:half] == seqid[half:] and half > 0:
                    seqid = seqid[:half]
            if not scode:
                scode = "📋 (SHOT 紐付けなし)"
            if seqid not in seq_groups:
                seq_groups[seqid] = {"seq_code": seqid, "shots": {}}
            if entry and entry["id"] is not None:
                row_key = ("id", entry["id"])
            else:
                row_key = (how, scode)
            if row_key not in seq_groups[seqid]["shots"]:
                # cmd_088 修正: shotID 未設定の集約バケットは実 shot が無いため id=None のまま
                # だと /shot/None リンクとなり遷移不能。get_shot_detail 側の id=0 (SHOT_000)
                # フォールバックに合わせ、id=0 を割り当てる。
                _shot_id = entry["id"] if entry else None
                if _shot_id is None and scode == "📋 (SHOT 紐付けなし)":
                    _shot_id = 0
                seq_groups[seqid]["shots"][row_key] = {
                    "id": _shot_id,
                    "shot_code": scode,
                    "status": entry["status"] if entry else "",
                    "tasks": [],
                    "in_shot_table": entry is not None,
                    # cmd_462: どのショットのカットか判らぬ(寄せずにその旨を出す)
                    "unknown_shot": how == AMBIGUOUS,
                }
            _assignee = t.get("assigned_to") or t.get("assignee_id")
            seq_groups[seqid]["shots"][row_key]["tasks"].append({
                "id": t.get("id"),
                "name": t.get("name"),
                "type": t.get("type"),
                "status": t.get("status"),
                "assigned_to": _assignee,
                "assigned_user_name": uid_to_name.get(_assignee, "") if _assignee else "",
                # cmd_376: タスクの進捗 %(shot_detail の進捗スライダーと同じ値。未設定は 0)
                "progress": t.get("progress") if t.get("progress") is not None else 0,
                # cmd_075: Calendar が inline 同梱する動的色/ラベル
                "status_color": t.get("status_color"),
                "status_label": t.get("status_label"),
                "status_category": t.get("status_category"),
            })

        # dict → list 変換 + 順序 sort + task_count 付与
        seq_groups_list = []
        for seq_c, sg in sorted(seq_groups.items()):
            shots_list = []
            for shot in sorted(sg["shots"].values(), key=lambda s: s["shot_code"]):
                shot["task_count"] = len(shot["tasks"])
                shots_list.append(shot)
            seq_groups_list.append({
                "seq_code": seq_c,
                "shots": shots_list,
                "shot_count": len(shots_list),
            })
    except Exception:
        seq_groups_list = []
    return seq_groups_list


_IMAGE_EXTS = ("png", "jpg", "jpeg", "webp", "gif")
_VIDEO_EXTS = ("mp4", "webm", "m4v", "mov")


def _asset_basename(asset: dict) -> str:
    return str(asset.get("file_path") or "").replace("\\", "/").split("/")[-1]


def _latest_asset(assets: list):
    """Calendar の asset 一覧から最新の 1 件(作成日時 → version → id の順で比べる)。無ければ None。"""
    rows = [a for a in (assets or []) if isinstance(a, dict) and _asset_basename(a)]
    if not rows:
        return None
    return max(rows, key=lambda a: (str(a.get("created_at") or ""), str(a.get("version") or ""), int(a.get("id") or 0)))


@router.get("/project_detail/{project_id}/shot/{shot_id}/latest_asset")
def get_shot_latest_asset(project_id: int, shot_id: int, actor_id: str = Depends(get_actor_id)):
    """cmd_424④: リスト右のプレーヤー用。カット(shot)の最新アセットを返す(読み取りのみ・Calendar へは GET だけ)。

    関所: get_shot_detail(member 限定応答)が空/例外なら見せず、別案件の shot なら見せない。
    再生 URL は QC ビューアーと同じ配信路(Calendar の static/assets・demo は /static/assets)。
    """
    client = get_calendar_client()
    try:
        shot = client.get_shot_detail(shot_id, actor_user_id=actor_id) or {}
    except Exception:
        shot = {}
    if not shot:
        return {"found": False}
    shot_pid = shot.get("project_id")
    if shot_pid is not None and int(shot_pid) != int(project_id):
        return {"found": False}
    assets = list(shot.get("asset_list") or [])
    if not assets:
        try:
            assets = client.get_assets_by_shot(shot_id, actor_user_id=actor_id) or []
        except Exception:
            assets = []
    latest = _latest_asset(assets)
    if latest is None:
        return {"found": False}
    bn = _asset_basename(latest)
    ext = bn.lower().rsplit(".", 1)[-1] if "." in bn else ""
    kind = "image" if ext in _IMAGE_EXTS else ("video" if ext in _VIDEO_EXTS else "other")
    if os.getenv("CALENDAR_MOCK", "0") == "1" or "sample_" in bn:
        url = f"/static/assets/{quote(bn)}"
    else:
        url = f"http://192.168.44.253:8001/static/assets/{quote(bn)}"
    return {"found": True, "kind": kind, "url": url, "name": bn, "version": latest.get("version"), "asset_id": latest.get("id")}


def _overall_progress_pct(all_proj_tasks: list) -> int:
    """案件全体の進捗 %。画面(get_project_detail)と同じ式: 納品(deliver)件数 ÷ 全タスク件数、小数切り捨て。"""
    total = len(all_proj_tasks)
    done = sum(1 for t in all_proj_tasks if t.get("status") in ("deliver",))
    return int(done / total * 100) if total > 0 else 0


def _csv_safe(value) -> str:
    """CSV の式注入対策: 先頭が = + - @ タブ CR の文字列には ' を前置する。"""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _csv_label(value) -> str:
    """CSV 用に Score が飾りで付ける『📋 』を外す(cp932 に無く、CSV 全体が UTF-8 へ退くため)。画面は変えぬ。"""
    return str(value or "").replace("📋 ", "")


def _encode_csv_for_excel(text: str) -> tuple[bytes, str]:
    """日本語 Windows の Excel でダブルクリックして化けぬ符号化を選ぶ。

    BOM 付き UTF-8 は Excel の版・設定によっては無視され化ける(殿の実機 cmd_374)ため、
    cp932 で表せる内容は cp932(Shift_JIS)で返す。cp932 に無い文字を含む時だけ BOM 付き UTF-8。
    """
    try:
        return text.encode("cp932"), "shift_jis"
    except UnicodeEncodeError:
        return ("\ufeff" + text).encode("utf-8"), "utf-8"


@router.get("/project_detail/{project_id}/export.csv")
def export_project_detail_csv(project_id: int, actor_id: str = Depends(get_actor_id)):
    """project_detail の一覧を CSV で返す(画面と同じ取得元・同じ権限)。

    列: ショット(SEQ)・カット(SHOT)・工程(task 名)・ステータス・担当者・進捗(%)。
    末尾に空行を一つ空け、「案件全体の進捗」の行(進捗(%)列に画面と同じ案件全体の値)を置く。
    SHOT 紐付けなしの task は カット列を空欄にする。cp932(Excel で化けぬ)。cp932 に無い文字を含む時のみ UTF-8 BOM 付き。
    """
    client = get_calendar_client()
    try:
        all_proj_tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []
    except Exception:
        all_proj_tasks = []
    uid_to_name: dict = {}
    try:
        for u in httpx_get_users(client):
            uid = u.get("id") or u.get("user_id")
            if uid is not None:
                uid_to_name[uid] = u.get("name") or u.get("full_name") or u.get("username") or f"user_{uid}"
    except Exception:
        uid_to_name = {}

    seq_groups_list = _build_seq_groups(client, project_id, actor_id, all_proj_tasks, uid_to_name)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["ショット", "カット", "工程", "ステータス", "担当者", "進捗(%)"])
    for sg in seq_groups_list:
        for shot in sg.get("shots", []):
            tasks = attach_status_meta(shot.get("tasks", []), client)
            shotless = shot.get("shot_code") == _NO_SHOT_LABEL
            for tk in tasks:
                writer.writerow([
                    _csv_safe(_csv_label(sg.get("seq_code"))),
                    "" if shotless else _csv_safe(_csv_label(shot.get("shot_code"))
                                                  + ("(ショット不明)" if shot.get("unknown_shot") else "")),
                    _csv_safe(tk.get("name") or tk.get("type")),
                    _csv_safe(tk.get("status_label") or tk.get("status")),
                    _csv_safe(tk.get("assigned_user_name")),
                    tk.get("progress") if tk.get("progress") is not None else 0,
                ])
    # 表の列を崩さぬよう、空行を空けて末尾に案件全体の進捗を置く(値は進捗(%)列)
    writer.writerow([])
    writer.writerow(["案件全体の進捗", "", "", "", "", _overall_progress_pct(all_proj_tasks)])
    filename = f"project_{project_id}_tasks.csv"
    body, charset = _encode_csv_for_excel(buf.getvalue())
    return Response(
        content=body,
        media_type=f"text/csv; charset={charset}",
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}"},
    )


def _clean_description(value) -> str:
    """description を表示用の文字列へ。文字列以外・空白のみは空文字。改行は保つ(HTML 化はテンプレートで自動エスケープ)。"""
    return value.strip() if isinstance(value, str) else ""


def _resolve_project_description(client, project_id: int, project_info: dict, actor_id: str) -> str:
    """Calendar のプロジェクト説明を返す(読み取りのみ)。

    1) project_info (get_my_project_detail) に description が入っておればそれ。
    2) 無ければ get_project() (GET /api/projects/{id}) へ。
    取れぬ・空・Calendar 不通のときは空文字(画面は「未設定」を出す)。例外は外へ出さぬ。
    """
    desc = _clean_description(project_info.get("description") if isinstance(project_info, dict) else None)
    if desc:
        return desc
    try:
        if hasattr(client, "get_project"):
            info = client.get_project(project_id, actor_user_id=actor_id) or {}
            return _clean_description(info.get("description") if isinstance(info, dict) else None)
    except Exception:
        pass
    return ""


def httpx_get_users(client):
    """Calendar /api/users 全件取得 (member 名解決用)。

    優先: client.get_users() (mock/adapter が実装してれば)
    fallback: httpx で /api/users を直接叩く (real Calendar BE)
    """
    if hasattr(client, "get_users"):
        try:
            return client.get_users() or []
        except Exception:
            pass
    import httpx as _httpx
    base_url = getattr(client, "base_url", "http://192.168.44.253:8001")
    token = getattr(client, "m2m_token", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = _httpx.get(f"{base_url}/api/users", headers=headers, timeout=5)
    resp.raise_for_status()
    return resp.json()
