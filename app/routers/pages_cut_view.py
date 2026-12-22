"""案件内の『1カット1行』画面(cmd_458)。読み取りのみ。"""
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from app.adapters.calendar_factory import get_calendar_client
from app.deps import get_actor_id, get_actor_project_role
from app.helpers.cut_view import CATEGORIES, build_rows, fetch_cut_rows
from app.helpers.project_resolver import resolve_project_name
from app.routers.pages_breadcrumb import _actor_can_see_project
from app.routers.pages_project_detail import httpx_get_users

router = APIRouter()
_templates = Jinja2Templates(directory="app/templates")

_ERRORS = {
    "not_found": "Calendar にこの一覧の取得口がありません(404)。案件が無いか、Calendar が未対応の可能性があります。",
    "forbidden": "見る権限がありません。",
    "unreachable": "Calendar から一覧を取得できませんでした。時間をおいて開き直してください。",
    "shape": "Calendar の返り値の形が想定と違うため、表示できません。",
    "partial": "続きの取得に失敗しました。表示はカットの一部です。",
}


@router.get("/project_detail/{project_id}/cuts")
def get_cut_view(project_id: int, request: Request, actor_id: str = Depends(get_actor_id)):
    client = get_calendar_client()
    if not _actor_can_see_project(client, actor_id, project_id):
        raise HTTPException(status_code=403, detail="見る権限がありません")
    role = get_actor_project_role(actor_id, project_id, client=client)
    project_name = resolve_project_name(project_id, actor_id) or "-"

    raw_rows, error = fetch_cut_rows(client, project_id, actor_id)

    tasks: list = []
    tasks_ok = True
    names: dict = {}
    if raw_rows:
        try:
            tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_id) or []
        except Exception:
            tasks_ok = False
        try:
            for u in httpx_get_users(client):
                uid = u.get("id") or u.get("user_id")
                if uid is not None:
                    names[str(uid)] = u.get("name") or u.get("full_name") or u.get("username") or f"user_{uid}"
        except Exception:
            names = {}

    rows = build_rows(raw_rows, tasks, names)

    counts: dict = {}
    for row in rows:
        for uid in row["assignee_ids"]:
            counts[uid] = counts.get(uid, 0) + 1
    people = sorted(
        ({"id": u, "name": names.get(u, f"user_{u}"), "cuts": c} for u, c in counts.items()),
        key=lambda p: (p["name"], p["id"]),
    )

    return _templates.TemplateResponse(
        request=request, name="cut_view.html",
        context={
            "role": role,
            "active": "project",
            "project_id": project_id,
            "project_name": project_name,
            "my_cuid": actor_id,
            "rows": rows,
            "people": people,
            "categories": CATEGORIES,
            "my_cuts": counts.get(str(actor_id), 0),
            "tasks_ok": tasks_ok,
            "error": _ERRORS.get(error),
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
        },
    )
