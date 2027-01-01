"""cmd_498: 作業を Calendar から引く共通の口(作業の画面と提出で同じ引き方を使う)。

引けぬ時に仮の値(カット番号 1 など)を返してはならぬ。理由を分けて投げる:
無い = TaskNotFound(404) / 権限が無い = TaskForbidden(403) / それ以外 = CalendarUnavailable(503)。"""
import httpx
from fastapi import HTTPException

from app.adapters.calendar_client import CalendarUnavailable


class TaskNotFound(HTTPException):
    title = "作業が見つかりません"

    def __init__(self) -> None:
        super().__init__(status_code=404, detail="作業が見つかりません。削除されたか、番号が違う可能性があります。")


class TaskForbidden(HTTPException):
    title = "作業を開けません"

    def __init__(self) -> None:
        super().__init__(status_code=403, detail="この作業を開く権限がありません。担当の方か管理者へご確認ください。")


def _is_task(raw, task_id: int) -> bool:
    return isinstance(raw, dict) and (raw.get("id") == task_id or raw.get("task_id") == task_id)


def read_task(client, task_id: int, actor_id: str) -> dict:
    """/api/tasks/{id} → 駄目なら自分の担当一覧。どちらでも引けねば投げる。"""
    error = None
    has_direct = hasattr(client, "get_task")
    if has_direct:
        try:
            raw = client.get_task(task_id, actor_user_id=actor_id) or {}
            if _is_task(raw, task_id):
                return raw
            if raw:
                error = ValueError("別の作業が返った")
        except Exception as e:
            error = e
    mine_error = None
    if hasattr(client, "get_my_tasks"):
        try:
            for raw in (client.get_my_tasks(actor_user_id=actor_id) or []):
                if _is_task(raw, task_id):
                    return raw
        except Exception as e:
            mine_error = e
    if error is None and (has_direct or mine_error is None):
        raise TaskNotFound()
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 403:
        raise TaskForbidden()
    raise CalendarUnavailable() from (error or mine_error)
