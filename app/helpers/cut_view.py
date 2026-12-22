"""『1カット1行』画面の組み立て(cmd_458)。Calendar の cut-status?group=shot を読むだけ。

値は Calendar のものをそのまま使い、空・不明は『不明』と出す(推して埋めない)。
欄名が会議室の投稿(12/22 17:19・18:24・18:25)で確かめられていないものは、候補名を順に見て、どれも無ければ『不明』。
"""

from app.helpers.task_status import COMPLETED_STATUSES

UNKNOWN = "不明"
PAGE_LIMIT = 200
MAX_PAGES = 20

# 返り値の外側の形・続きの取り方の欄名は未確定のため、候補を受ける
ROW_KEYS = ("rows", "shots", "items", "cuts", "data", "results")
CURSOR_KEYS = ("next_cursor", "nextCursor", "cursor")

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
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict):
        for k in ROW_KEYS:
            if isinstance(payload.get(k), list):
                cursor = next((payload[c] for c in CURSOR_KEYS if payload.get(c)), None)
                return payload[k], cursor
    raise ValueError("unexpected cut-status shape")


def fetch_cut_rows(client, project_id: int, actor_id: str):
    """続き(cursor)まで読んで (rows, error) を返す。error は None / 'not_found' / 'unreachable' / 'shape' / 'partial'。"""
    rows: list = []
    cursor = None
    seen: set = set()
    for _ in range(MAX_PAGES):
        try:
            payload = client.get_cut_status_by_shot(
                project_id, actor_user_id=actor_id, cursor=cursor, limit=PAGE_LIMIT)
            page, next_cursor = _extract_rows(payload)
        except ValueError:
            # JSON でない応答もここ(json.JSONDecodeError は ValueError)
            return rows, ("partial" if rows else "shape")
        except Exception as e:
            if rows:
                return rows, "partial"
            status = getattr(getattr(e, "response", None), "status_code", None)
            return [], ("not_found" if status == 404 else "unreachable")
        rows.extend(r for r in page if isinstance(r, dict))
        if not next_cursor:
            # 配列だけの返りが上限いっぱいなら、続きを知る手段が無いので『一部』と出す
            return rows, ("partial" if isinstance(payload, list) and len(page) >= PAGE_LIMIT else None)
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


# 現場要望の四つの区分け(12/22 16:43)。外す時はこの節と templates の #cv-cats を除く
CATEGORIES = (("fb", "自分のFB対応"), ("wait", "後段コンプ依頼中"), ("wip", "自分の進行中"), ("done", "AP・出荷済"))


def _after(stages: list, own: list) -> list:
    """自分の工程より後ろの工程。辺を辿り、辺の無い工程だけは Calendar の order で見る。"""
    nxt: dict = {}
    linked: set = set()
    for s in stages:
        for d in s["downstream"]:
            nxt.setdefault(s["task_id"], set()).add(d)
            linked.update((s["task_id"], d))
        for d in s["depends_on"]:
            nxt.setdefault(d, set()).add(s["task_id"])
            linked.update((s["task_id"], d))
    reach: set = set()
    queue = [s["task_id"] for s in own]
    while queue:
        for n in nxt.get(queue.pop(), ()):
            if n not in reach:
                reach.add(n)
                queue.append(n)
    orders = [s["order"] for s in own if s["order"] is not None]
    return [s for s in stages if s not in own and (
        s["task_id"] in reach
        or (s["task_id"] not in linked and s["order"] is not None and orders and s["order"] > min(orders)))]


def categorize(stages: list, uid: str):
    """uid から見たカットの区分け。状態が不明で決められない時は None(推して分けない)。"""
    own = [s for s in stages if s["assignee_id"] == uid and s["status"] != "omit"]
    if not own:
        return None
    if any(s["status"] == "qc_fb" for s in own):
        return "fb"
    if any(s["status"] not in COMPLETED_STATUSES and s["status"] != UNKNOWN for s in own):
        return "wip"
    if any(s["status"] == UNKNOWN for s in own):
        return None
    after = [s for s in _after(stages, own) if s["status"] != "omit"]
    if any(s["status"] not in COMPLETED_STATUSES and s["status"] != UNKNOWN for s in after):
        return "wait"
    return None if any(s["status"] == UNKNOWN for s in after) else "done"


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
            "ball": _ball(r.get("ball"), r.get("ball_label")),
            "awaiting": _awaiting(r),
            "shipment": _shipment(r.get("latest_shipment")),
            "open_cards": _open_cards(r),
            "assignee_ids": sorted({s["assignee_id"] for s in stages if s["assignee_id"]}),
        })
        cats = {u: categorize(stages, u) for u in out[-1]["assignee_ids"]}
        out[-1]["cats"] = " ".join(f"{u}:{c}" for u, c in cats.items() if c)
    return out
