"""cmd_391 (2026-11-30・殿御下命): Calendar 呼出の失敗を『種別を問わず一律 500』に潰さず、
原因別の HTTP status と画面に出せる理由(detail)へ分類し、サーバーのログへ原因を必ず残す。

従来は bff_write.get_dm_thread_messages_bff が except Exception で全例外を HTTPException(500) に
包み直し、画面は『取得失敗 HTTP 500』としか出せず、ログも無かった(403=参加者でない・
404=スレッド不在・401=資格失効・不通・時切れ・JSON 不正が全て同じに見えた)。
★detail には Calendar の応答本文・トークン・メッセージ本文を決して入れぬ(status・例外の型名・固定の説明のみ)。"""
import sys

import httpx
from fastapi import HTTPException


class CalendarBadPayload(Exception):
    """Calendar が 200 を返したが、本文の形が想定外(例: メッセージ一覧が list でない)。"""


def classify_calendar_error(exc: BaseException) -> tuple[int, str, str, int | None]:
    """例外 → (Score が返す HTTP status, 画面に出す理由, ログ用の種別, Calendar の status or None)。"""
    if isinstance(exc, httpx.HTTPStatusError):
        s = exc.response.status_code
        if s == 403:
            return 403, "このスレッドを読む権限がありません(参加者ではない可能性・Calendar 403)", "calendar_403", s
        if s == 404:
            return 404, "スレッドが見つかりません(削除済み、または別環境の thread・Calendar 404)", "calendar_404", s
        if s == 401:
            # 利用者本人の認証ではなく Score→Calendar の資格の失敗。401 のまま返すと画面が
            # 利用者のログイン切れと誤解するため 502(上流の不調)として返す。
            return 502, "Score から Calendar への認証に失敗しました(管理者資格の期限切れ・未設定の可能性・Calendar 401)", "calendar_401", s
        if s in (408, 504):
            return 504, f"Calendar の応答が時間切れです(Calendar {s})", f"calendar_{s}", s
        if s >= 500:
            return 502, f"Calendar の内部エラーです(Calendar {s})", f"calendar_{s}", s
        return 502, f"Calendar が要求を受け付けませんでした(Calendar {s})", f"calendar_{s}", s
    if isinstance(exc, httpx.TimeoutException):
        return 504, "Calendar の応答が時間切れです", "calendar_timeout", None
    if isinstance(exc, httpx.RequestError):
        return 502, f"Calendar に繋がりません({type(exc).__name__})", "calendar_unreachable", None
    if isinstance(exc, CalendarBadPayload):
        return 502, "Calendar の応答の形が想定外です", "calendar_bad_payload", None
    if isinstance(exc, ValueError):  # json.JSONDecodeError / requests 系の JSON 不正
        return 502, "Calendar の応答が JSON として読めません", "calendar_bad_json", None
    return 500, f"想定外のエラーです({type(exc).__name__})", "internal_error", None


def raise_calendar_http_error(exc: BaseException, *, op: str, thread_id=None, actor_id=None):
    """分類してログを出し、HTTPException を送出する(握り潰さぬ)。
    ログ: 操作名・thread ID・actor・種別・Calendar の status・例外の型名。トークン・本文は出さぬ。"""
    status, detail, kind, cal_status = classify_calendar_error(exc)
    print(
        f"[{op}] thread={thread_id} actor={actor_id} kind={kind} "
        f"calendar_status={cal_status if cal_status is not None else '-'} "
        f"exc={type(exc).__name__} -> HTTP {status}",
        file=sys.stderr,
        flush=True,
    )
    raise HTTPException(status_code=status, detail=detail) from exc
