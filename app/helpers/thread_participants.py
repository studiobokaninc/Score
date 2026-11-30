"""cmd_393 (2026-11-30・殿御裁可A): タスクスレッドの 403(担当者が参加者に入っておらぬ)の直し。

Calendar の参加判定は X-Actor-User-Id の操作者で行われ、担当者は自動で参加者に入らぬ。ゆえに
 (1) 作成時: 担当者を必ず participant_ids に含める(取れぬ時は黙って捨てずログへ)。
 (2) 取得時 403: 操作者がそのタスクの『関係者』なら、当人のみを参加者へ足して 1 回だけ読み直す。
★権限の考えを広げぬ: 足す対象は操作者本人のみ・関係者(担当者/同カット担当者/案件の PM・Director・Lead)に
  限る・thread_id < 10000000 の 1 対 1 符号化スレッドは対象外。関係者でなければ従来どおり 403。
★ログ・画面の理由にトークン・メッセージ本文・Calendar 応答本文は出さぬ。"""
import sys

# Calendar の 1 対 1 符号化スレッド(min*10000+max)の上限。これ未満へは参加者追加不可(400)ゆえ Score 側で除外する。
ENCODED_PAIR_THREAD_MAX = 10_000_000


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _as_uid(v):
    """int/数字文字列/{id|user_id|uid: ..} を int にする。取れねば None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, dict):
        for k in ("id", "user_id", "uid"):
            if v.get(k) is not None:
                return _as_uid(v[k])
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def extract_assignee_ids(task) -> set[int]:
    """get_task の返しから担当者 uid を拾う。別名(assigned_to・assignee_id・assignee・assigned_user_id・
    assignees・assigned_users・assignee_ids)と、単数/複数・id そのもの/{id:..} の形を許す。dict でなければ空。"""
    if not isinstance(task, dict):
        return set()
    out: set[int] = set()
    for key in ("assigned_to", "assignee_id", "assignee", "assigned_user_id", "assigned_to_id",
                "assignees", "assigned_users", "assignee_ids", "assigned_to_ids"):
        v = task.get(key)
        if v is None:
            continue
        items = v if isinstance(v, (list, tuple, set)) else [v]
        for it in items:
            u = _as_uid(it)
            if u is not None:
                out.add(u)
    return out


def task_ids_for_thread(thread_id) -> list[str]:
    """台帳(task_threads)でこの thread_id を使っている task_id 一覧(共用 thread なら複数)。失敗時は空。"""
    try:
        import app.helpers.task_threads as tt  # 試験が tt.SessionLocal を差し替えるため属性参照
        db = tt.SessionLocal()
        try:
            from app.models import TaskThread
            rows = db.query(TaskThread).filter(TaskThread.thread_id == str(thread_id)).all()
            return [r.task_id for r in rows]
        finally:
            db.close()
    except Exception as e:
        _log(f"[dm_self_heal] task lookup failed thread={thread_id} exc={type(e).__name__}")
        return []


def stakeholder_reason(client, actor_id, task_id) -> str | None:
    """操作者が task の『関係者』ならその根拠(assignee/pm/director/lead/same_cut_assignee)、でなければ None。
    根拠は既存の宛先解決(_resolve_notify_participants=PM/Director/Lead/担当・SHOT 内 task の担当)と同じ集合。
    確かめられぬ(取得失敗・空)場合は関係者とみなさぬ(fail-closed)。"""
    actor = _as_uid(actor_id)
    if actor is None:
        return None
    try:
        task = client.get_task(int(task_id), actor_user_id=actor_id) if hasattr(client, "get_task") else {}
    except Exception as e:
        _log(f"[dm_self_heal] get_task failed task={task_id} exc={type(e).__name__} -> not stakeholder")
        return None
    if not isinstance(task, dict) or not task:
        return None
    if actor in extract_assignee_ids(task):
        return "assignee"
    pid = _as_uid(task.get("project_id"))
    if pid is not None and hasattr(client, "get_project_roles"):
        try:
            roles = client.get_project_roles(pid, actor_user_id=actor_id) or {}
        except Exception as e:
            _log(f"[dm_self_heal] get_project_roles failed project={pid} exc={type(e).__name__}")
            roles = {}
        if isinstance(roles, dict):
            for name, vals in (("pm", ("pm",)), ("director", ("director",)), ("lead", ("lead", "lighting_lead"))):
                for k in vals:
                    if _as_uid(roles.get(k)) == actor:
                        return name
    shot_id = _as_uid(task.get("shot_id"))
    if shot_id and hasattr(client, "get_tasks"):
        try:
            siblings = client.get_tasks(shot_id, actor_user_id=actor_id) or []
        except Exception as e:
            _log(f"[dm_self_heal] get_tasks failed shot={shot_id} exc={type(e).__name__}")
            siblings = []
        for t in siblings:
            a = t.get("assigned_to") if isinstance(t, dict) else getattr(t, "assignee_id", None)
            if _as_uid(a) == actor:
                return "same_cut_assignee"
    return None


class SelfHealFailed(Exception):
    """参加者の追加に失敗した。cause=元の例外(画面の理由は classify_calendar_error で作る)。"""

    def __init__(self, cause: BaseException):
        super().__init__(type(cause).__name__)
        self.cause = cause


def try_self_heal(client, actor_id, thread_id) -> str | None:
    """403 を受けた操作者を、関係者であればそのタスクのスレッドへ参加者として足す(1 回のみ)。
    戻り値: 足した(または既に参加者=added=false)なら根拠文字列、足す対象でなければ None(従来どおり 403)。
    足す API が失敗したら SelfHealFailed を送出する(握り潰さぬ・ログ済み)。"""
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return None
    if tid < ENCODED_PAIR_THREAD_MAX:
        _log(f"[dm_self_heal] skip thread={tid} actor={actor_id} reason=encoded_pair_thread")
        return None
    if not hasattr(client, "post_dm_thread_participant"):
        return None
    tasks = task_ids_for_thread(tid)
    if not tasks:
        _log(f"[dm_self_heal] skip thread={tid} actor={actor_id} reason=no_task_for_thread")
        return None
    why = None
    hit_task = None
    for task_id in tasks:
        why = stakeholder_reason(client, actor_id, task_id)
        if why:
            hit_task = task_id
            break
    if not why:
        _log(f"[dm_self_heal] skip thread={tid} actor={actor_id} tasks={','.join(tasks)} reason=not_stakeholder")
        return None
    actor = _as_uid(actor_id)
    try:
        # 管理者サービス資格のみで呼ぶ(admin 限定 API ゆえ操作者の名乗りは付けぬ・足す相手は body の user_id=当人)。
        resp = client.post_dm_thread_participant(tid, actor)
    except Exception as e:
        _log(f"[dm_self_heal] add_failed thread={tid} actor={actor_id} task={hit_task} basis={why} exc={type(e).__name__}")
        raise SelfHealFailed(e) from e
    added = resp.get("added") if isinstance(resp, dict) else None
    _log(f"[dm_self_heal] added actor={actor_id} thread={tid} task={hit_task} basis={why} added={added}")
    return why
