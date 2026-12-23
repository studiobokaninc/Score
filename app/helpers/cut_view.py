"""『1カット1行』画面の組み立て(cmd_458)。Calendar の cut-status?group=shot を読むだけ。

値は Calendar のものをそのまま使い、空・不明は『不明』と出す(推して埋めない)。
外側の形・行・続きの欄名と downstream_phase の語は、会議室の投稿(12/22 20:28)で確定した物。
出荷版の版名と未対応合計の欄名だけは投稿に無いため、候補名を順に見て、どれも無ければ『不明』。
"""

from app.helpers.task_status import COMPLETED_STATUSES

UNKNOWN = "不明"
PAGE_LIMIT = 200
MAX_PAGES = 20

BALL_LABELS = {"worker": "作業側", "internal_review": "社内確認", "client": "先方"}


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v is not None and v != "":
            return v
    return None


def _text(value) -> str:
    """表示用の文字列。空・'unknown' は『不明』。"""
    if value is None:
        return UNKNOWN
    s = str(value).strip()
    return UNKNOWN if s == "" or s.lower() == "unknown" else s


def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).removeprefix("task-"))
    except (TypeError, ValueError):
        return None


def _extract_rows(payload):
    """外側は object。カットの行は items、続きは next_cursor(無ければ null)。(rows, cursor, 続きの欄の有無)"""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("unexpected cut-status shape")
    items = payload["items"]
    rows = [r for r in items if isinstance(r, dict)]
    # 行は有るのに中の欄名が一つも当たらぬ時は、『不明』だらけで出さず形違いとする
    if items and not any("shot_code" in r or "stages" in r for r in rows):
        raise ValueError("unexpected cut-status row")
    return rows, payload.get("next_cursor"), "next_cursor" in payload


def fetch_cut_rows(client, project_id: int, actor_id: str):
    """続き(next_cursor)まで読んで (rows, error) を返す。
    error は None / 'not_found' / 'forbidden' / 'unreachable' / 'shape' / 'partial'。"""
    rows: list = []
    cursor = None
    seen: set = set()
    for _ in range(MAX_PAGES):
        try:
            payload = client.get_cut_status_by_shot(
                project_id, actor_user_id=actor_id, cursor=cursor, limit=PAGE_LIMIT)
            page, next_cursor, has_cursor = _extract_rows(payload)
        except ValueError:
            # JSON でない応答もここ(json.JSONDecodeError は ValueError)
            return rows, ("partial" if rows else "shape")
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (401, 403):
                return [], "forbidden"
            if rows:
                return rows, "partial"
            return [], ("not_found" if status == 404 else "unreachable")
        rows.extend(page)
        if not next_cursor:
            # 上限いっぱいなのに続きの欄そのものが無ければ、続きを知る手段が無いので『一部』と出す
            return rows, ("partial" if not has_cursor and len(page) >= PAGE_LIMIT else None)
        if next_cursor in seen:
            return rows, "partial"
        seen.add(next_cursor)
        cursor = next_cursor
    return rows, "partial"


def _ball(value, label=None) -> str:
    # Calendar の表示名(ball_label)があればそのまま使う
    if label not in (None, ""):
        return _text(label)
    if isinstance(value, dict):
        value = _first(value, "ball", "value", "label")
    s = _text(value)
    return f"{s}({BALL_LABELS[s]})" if s in BALL_LABELS else s


def _awaiting(row: dict) -> str:
    v = row.get("awaiting_reply")
    if v is True:
        text = "あり"
    elif v is False:
        text = "なし"
    else:
        text = _text(v)
    tasks = row.get("awaiting_tasks")
    if isinstance(tasks, list) and tasks:
        text += f"({len(tasks)}件)"
    return text


def _shipment(value) -> str:
    if not isinstance(value, dict) or not value:
        return _text(value) if isinstance(value, str) else UNKNOWN
    version = _text(_first(value, "version", "version_label", "version_no", "ver", "version_name"))
    shipped = str(_first(value, "shipped_at") or "")[:10]
    return f"{version}({shipped})" if shipped else version


def _open_cards(row: dict) -> str:
    v = _first(row, "open_cards_total", "open_cards", "open_cards_count")
    if isinstance(v, list):
        return str(len(v))
    n = _as_int(v)
    return UNKNOWN if n is None else str(n)


def _basis(value) -> str:
    """下流の段階の根拠(表示は title のみ)。無ければ空。"""
    if isinstance(value, dict):
        return " / ".join(f"{k}: {v}" for k, v in value.items() if v not in (None, ""))
    if isinstance(value, list):
        return " / ".join(str(v) for v in value)
    return "" if value is None else str(value)


def _stages(row: dict, assignees: dict, names: dict) -> list:
    stages = [s for s in (row.get("stages") or []) if isinstance(s, dict)]
    # 並びは Calendar の order に従う。order の無いものは受け取った順のまま末尾へ
    stages.sort(key=lambda s: (0, _as_int(s.get("order"))) if _as_int(s.get("order")) is not None else (1, 0))
    out = []
    for s in stages:
        tid = _as_int(_first(s, "task_id", "id"))
        uid = assignees.get(tid, "")
        down = s.get("downstream_task_ids")
        deps = s.get("depends_on")
        out.append({
            "task_id": tid,
            "name": _text(_first(s, "task_name", "task_type")),
            "status": _text(s.get("task_status")),
            "order": _as_int(s.get("order")),
            "assignee_id": uid,
            "assignee_name": names.get(uid, f"user_{uid}") if uid else UNKNOWN,
            "depends_on": [i for i in map(_as_int, deps if isinstance(deps, list) else []) if i is not None],
            "downstream": [i for i in map(_as_int, down if isinstance(down, list) else []) if i is not None],
        })
    return out


# 現場要望の四つの区分け(12/22 16:43)と、そのどれとも決められぬカットの『後ろの工程が不明』。
# 外す時はこの節と templates の #cv-cats を除く
CATEGORIES = (("fb", "自分のFB対応"), ("wait", "後段コンプ依頼中"), ("wip", "自分の進行中"), ("done", "AP・出荷済"),
              ("unk", "後ろの工程が不明"))


def _edges(stages: list):
    """辺の (前→後ろ) と (後ろ→前)、および辺を持つ task id。"""
    nxt: dict = {}
    prev: dict = {}
    for s in stages:
        pairs = [(s["task_id"], d) for d in s["downstream"]] + [(d, s["task_id"]) for d in s["depends_on"]]
        for a, b in pairs:
            nxt.setdefault(a, set()).add(b)
            prev.setdefault(b, set()).add(a)
    return nxt, prev, set(nxt) | set(prev)


def _reach(edges: dict, own: list) -> set:
    reach: set = set()
    queue = [s["task_id"] for s in own]
    while queue:
        for n in edges.get(queue.pop(), ()):
            if n not in reach:
                reach.add(n)
                queue.append(n)
    return reach


def _after(stages: list, own: list) -> list:
    """自分の工程より後ろの工程。辺を辿り、辺の無い工程だけは Calendar の order で見る。"""
    nxt, _, linked = _edges(stages)
    reach = _reach(nxt, own)
    orders = [s["order"] for s in own if s["order"] is not None]
    return [s for s in stages if s not in own and (
        s["task_id"] in reach
        or (s["task_id"] not in linked and s["order"] is not None and orders and s["order"] > min(orders)))]


def _rear_is_known(stages: list, own: list) -> bool:
    """『後ろは残っていない』と言い切れるか。自分の工程に辺も order も無い時と、
    未完の他工程に「自分より前」と言える根拠が無い時は False。"""
    _, prev, linked = _edges(stages)
    if any(s["task_id"] not in linked and s["order"] is None for s in own):
        return False
    before = _reach(prev, own)
    own_linked = any(s["task_id"] in linked for s in own)
    orders = [s["order"] for s in own if s["order"] is not None]
    for s in stages:
        if s in own or s["status"] == "omit" or s["status"] in COMPLETED_STATUSES or s["task_id"] in before:
            continue
        # 辺を双方が持つのに辿れぬ(枝分かれ)時は、order では決めない
        if own_linked and s["task_id"] in linked:
            return False
        if s["order"] is None or not orders or s["order"] >= min(orders):
            return False
    return True


def categorize(stages: list, uid: str):
    """uid から見たカットの区分け。担当の工程が無ければ None。
    後ろを決められぬ時や状態が不明の時は 'unk'(推して出荷済にしない)。"""
    own = [s for s in stages if s["assignee_id"] == uid and s["status"] != "omit"]
    if not own:
        return None
    if any(s["status"] == "qc_fb" for s in own):
        return "fb"
    if any(s["status"] not in COMPLETED_STATUSES and s["status"] != UNKNOWN for s in own):
        return "wip"
    if any(s["status"] == UNKNOWN for s in own):
        return "unk"
    after = [s for s in _after(stages, own) if s["status"] != "omit"]
    if any(s["status"] not in COMPLETED_STATUSES and s["status"] != UNKNOWN for s in after):
        return "wait"
    if any(s["status"] == UNKNOWN for s in after) or not _rear_is_known(stages, own):
        return "unk"
    return "done"


def build_rows(rows: list, tasks: list, names: dict) -> list:
    """Calendar の行(受け取った順のまま)を画面の行へ。担当者は案件の task 一覧を task id で突き合わせる。"""
    assignees: dict = {}
    for t in tasks or []:
        if not isinstance(t, dict):
            continue
        tid = _as_int(t.get("id"))
        uid = t.get("assigned_to") or t.get("assignee_id")
        if tid is not None and uid not in (None, ""):
            assignees[tid] = str(uid)

    out = []
    for r in rows:
        stages = _stages(r, assignees, names)
        basis = str(r.get("order_basis") or "")
        if basis == "dependsOn":
            order_tag = ""
        elif basis in ("type_table", "mixed"):
            order_tag = "順は仮"
        else:
            order_tag = "順は不明"
        out.append({
            "shot_id": _as_int(r.get("shot_id")),
            "shot_code": _text(r.get("shot_code")),
            "seq_code": _text(r.get("seq_code")),
            "stages": stages,
            "order_tag": order_tag,
            "has_unplaced": "order_unplaced" in str(r.get("order_notes") or ""),
            "phase": _text(r.get("downstream_phase")),
            "phase_basis": _basis(r.get("downstream_phase_basis")),
            "ball": _ball(r.get("ball"), r.get("ball_label")),
            "awaiting": _awaiting(r),
            "shipment": _shipment(r.get("latest_shipment")),
            "open_cards": _open_cards(r),
            "assignee_ids": sorted({s["assignee_id"] for s in stages if s["assignee_id"]}),
        })
        cats = {u: categorize(stages, u) for u in out[-1]["assignee_ids"]}
        out[-1]["cats"] = " ".join(f"{u}:{c}" for u, c in cats.items() if c)
    return out
