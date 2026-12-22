import logging
import os
import re
from datetime import datetime

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from pathlib import Path
from app.deps import get_actor_id, get_actor_role
from app.adapters.calendar_factory import get_calendar_client

logger = logging.getLogger(__name__)

router = APIRouter()
_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent.parent / "templates")),
    cache_size=0,
)
_templates = Jinja2Templates(env=_env)


_MENTION_RE = re.compile(r"@\w+")
_NOTICE_KEYWORDS = ("リリース", "お知らせ", "アップデート", "メンテナンス", "新機能", "Score v", "v2.", "v3.")
_RETAKE_KEYWORDS = ("retake", "リテイク", "差し戻", "修正依頼")
_APPROVED_KEYWORDS = ("approved", "承認")


def _categorize(n: dict) -> str:
    """Return one of: 'mention', 'notice', 'unread'.

    Heuristic until Calendar adds a proper ``type`` field:
    - explicit ``type`` field if present
    - @-pattern in title/body → mention
    - release/announcement keywords → notice
    - otherwise → unread (general activity feed)
    """
    explicit = (n.get("type") or "").lower().strip()
    if explicit in ("mention", "notice", "unread"):
        return explicit

    title = n.get("title") or ""
    body = n.get("body") or ""
    blob = f"{title} {body}"

    if _MENTION_RE.search(blob):
        return "mention"
    if any(kw.lower() in blob.lower() for kw in _NOTICE_KEYWORDS):
        return "notice"
    return "unread"


def _emoji_for(n: dict, category: str) -> str:
    """Pick a leading emoji icon for the card based on content/category."""
    blob = f"{n.get('title','')} {n.get('body','')}".lower()
    if any(kw.lower() in blob for kw in _APPROVED_KEYWORDS):
        return "🟢"
    if any(kw.lower() in blob for kw in _RETAKE_KEYWORDS):
        return "🔴"
    if "ai" in blob or "提案" in blob or "朝会" in blob:
        return "🤖"
    if category == "mention":
        return "💬"
    if category == "notice":
        return "📢"
    return "🔔"


def _icon_bg(n: dict, category: str) -> str:
    """Tailwind bg class for the icon circle, matched to the emoji semantics."""
    blob = f"{n.get('title','')} {n.get('body','')}".lower()
    if any(kw.lower() in blob for kw in _APPROVED_KEYWORDS):
        return "bg-emerald-100"
    if any(kw.lower() in blob for kw in _RETAKE_KEYWORDS):
        return "bg-rose-100"
    if "ai" in blob or "提案" in blob:
        return "bg-indigo-100"
    if category == "mention":
        return "bg-indigo-100"
    if category == "notice":
        return "bg-slate-100"
    return "bg-amber-100"


def _format_when(created_at) -> str:
    """Best-effort human-readable timestamp (今日 HH:MM / 昨日 / YYYY-MM-DD)."""
    if not created_at:
        return ""
    s = str(created_at)
    formats = [
        ("%Y-%m-%d %H:%M:%S", 19),
        ("%Y-%m-%dT%H:%M:%S", 19),
        ("%Y-%m-%d %H:%M",    16),
        ("%Y-%m-%dT%H:%M",    16),
        ("%Y-%m-%d",          10),
    ]
    for fmt, length in formats:
        if len(s) < length:
            continue
        try:
            dt = datetime.strptime(s[:length], fmt)
        except ValueError:
            continue
        today = datetime.now().date()
        has_time = "%H" in fmt
        if dt.date() == today:
            return f"今日 {dt.strftime('%H:%M')}" if has_time else "今日"
        if (today - dt.date()).days == 1:
            return f"昨日 {dt.strftime('%H:%M')}" if has_time else "昨日"
        return dt.strftime("%Y-%m-%d")
    return s


def _safe_link(link):
    """cmd_445c: 通知の link を張ってよい時だけ返す(他は None)。
    制御文字・空白を含む物は不可(ブラウザは URL 中のタブ・改行を捨てるため '/\\t/evil.com' が '//evil.com' になる)。
    '/' 始まりで '//'・'/\\' 始まりでない内部パス、または http:// https:// のみ可。"""
    if not isinstance(link, str) or not link:
        return None
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in link):
        return None
    if link.startswith("/"):
        return None if link.startswith("//") or link.startswith("/\\") else link
    if link.startswith("http://") or link.startswith("https://"):
        return link
    return None


def _decorate(notifications: list[dict]) -> list[dict]:
    """Return a fresh list of notifications with category/emoji/icon_bg/when filled in."""
    out = []
    for n in (notifications or []):
        if not isinstance(n, dict):
            continue
        if n.get("read"):
            continue
        d = dict(n)
        cat = _categorize(n)
        d["category"] = cat
        d["emoji"] = _emoji_for(n, cat)
        d["icon_bg"] = _icon_bg(n, cat)
        d["when_label"] = _format_when(n.get("created_at"))
        d["safe_link"] = _safe_link(n.get("link"))
        out.append(d)
    # newest first if created_at is sortable
    out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return out


def _as_notification_list(data) -> list[dict]:
    """Calendar の応答を通知の list へ。list / {"notifications": [...]} のどちらも許し、
    欄の欠けや型違いの要素は _decorate 側の .get と既定値で耐える。"""
    if isinstance(data, dict):
        data = data.get("notifications")
    if not isinstance(data, list):
        return []
    return [n for n in data if isinstance(n, dict)]


@router.get("/notification_center")
def get_notification_center(request: Request, actor_id: str = Depends(get_actor_id)):
    role = get_actor_role(actor_id)
    client = get_calendar_client()
    try:
        user = client.get_me(actor_user_id=actor_id)
    except Exception:
        user = None
    # cmd_445: Calendar の自分宛て通知は実クライアントの get_my_notifications
    # (GET /api/me/notifications) で取る。失敗は黙って空にせず、ログと画面の帯で知らせる
    # (通知センターの頁そのものは開ける)。
    notifications = []
    calendar_notif_error = False
    try:
        notifications = _as_notification_list(client.get_my_notifications(actor_user_id=actor_id))
    except Exception as e:
        calendar_notif_error = True
        logger.warning("notification_center: Calendar の自分宛て通知を取得できず (%s: %s)", type(e).__name__, e)
    try:
        messages = client.get_messages(actor_user_id=actor_id)
    except Exception:
        messages = []

    # 殿御命 2026-06-04 (cmd_477): Calendar DM/SHOT thread を 通知化
    # (Calendar 側 POST /api/notifications 不在 — Phase 2 で nibu 殿正規 EP に切替予定)
    thread_notifs = []
    try:
        if hasattr(client, "get_my_dm_threads"):
            from app.helpers.self_post_marks import get_self_read_upto  # cmd_425
            _self_upto = get_self_read_upto(actor_id)
            for t in (client.get_my_dm_threads(actor_user_id=actor_id) or []):
                if not isinstance(t, dict):
                    continue
                # cmd_425: 自分の発信で進んだだけのスレッドは自分宛の未読通知にしない
                if t.get("updated_at") and str(_self_upto.get(str(t.get("thread_id"))) or "") >= str(t.get("updated_at")):
                    continue
                parts = t.get("participants") or []
                is_shot = len(parts) > 2
                names = [p.get("name") for p in parts if isinstance(p, dict) and p.get("name") and p.get("name") != "Me"]
                last_msg = t.get("last_message") or ""
                # title 先頭行 (本文の最初の行が見出し相当)
                head_line = (last_msg.split("\n")[0] if last_msg else "(メッセージ)").strip()
                thread_notifs.append({
                    "id": f"thread_{t.get('thread_id')}",
                    "thread_id": t.get("thread_id"),
                    "title": head_line[:80],
                    "body": last_msg[:300],
                    "created_at": t.get("updated_at"),
                    "from_names": names,
                    "is_shot": is_shot,
                    "type": "mention" if is_shot else "unread",
                })
    except Exception:
        pass

    # 既存 calendar notification + thread 通知 を合算
    all_notifs = list(notifications) + thread_notifs
    decorated = _decorate(all_notifs)
    # SHOT thread は emoji を 🎬 化 + bg 強調
    for d in decorated:
        if d.get("is_shot"):
            d["emoji"] = "🎬"
            d["icon_bg"] = "bg-purple-100"
        elif str(d.get("id","")).startswith("thread_"):
            d["emoji"] = "💬"
            d["icon_bg"] = "bg-emerald-100"
    groups = {"unread": [], "mention": [], "notice": []}
    for n in decorated:
        groups[n["category"]].append(n)
    counts = {k: len(v) for k, v in groups.items()}

    return _templates.TemplateResponse(
        request=request, name="notification_center.html",
        context={
            "role": role,
            "active": "notifications",
            "demo_mode": os.getenv("CALENDAR_MOCK", "0") == "1",
            "user": user,
            "notifications": decorated,
            "groups": groups,
            "counts": counts,
            "messages": messages,
            "calendar_notif_error": calendar_notif_error,
        },
    )
