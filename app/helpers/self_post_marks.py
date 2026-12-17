"""cmd_425: 自分が発信した発言(スレッドへの返信・QC依頼・リテイク発令・ステータス手動変更等)で、
発信者本人のメッセージセンターに未読の赤丸が付かぬようにする。

赤丸(サイドメニュー・メッセージ画面)の未読判定は Score 側で行う:
  『ブラウザの既読印(localStorage score_dm_read_<thread>) < スレッドの updated_at』なら未読。
発信するとスレッドの updated_at が進むのに、発信者の既読印は進まぬため、自分の発言で自分に赤丸が付いた
(メッセージ画面で当該スレッドを開いたまま送る時だけは開き直しで既読印が更新され、付かぬ=『場合がある』)。
Calendar 側のスレッド一覧には『最後の発言者』が無いため、Score が発信時に
『発信直後のスレッドの updated_at』を発信者ごとに控え、既読印の下限(self_read_upto)として配る。
他の参加者への通知(push/SSE/赤丸)には一切触れぬ。
★控えの読み書き失敗は握りつぶす(発信という主機能を巻き込まぬ)。"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

_MARKS_PATH = Path(__file__).resolve().parent.parent / "data" / "self_post_marks.json"
_LOCK = threading.Lock()


def _read() -> dict:
    try:
        d = json.loads(_MARKS_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(data: dict) -> None:
    _MARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(_MARKS_PATH.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _MARKS_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def record_self_post(thread_id, actor_id, updated_at) -> None:
    """actor_id の既読下限をスレッドの updated_at まで進める(戻さぬ)。"""
    if thread_id is None or not actor_id or not updated_at:
        return
    try:
        with _LOCK:
            data = _read()
            mine = data.setdefault(str(actor_id), {})
            key = str(thread_id)
            if str(mine.get(key) or "") < str(updated_at):
                mine[key] = str(updated_at)
                _write(data)
    except Exception as e:
        print(f"[self_post_marks] record failed thread={thread_id} exc={type(e).__name__}", file=sys.stderr, flush=True)


def get_self_read_upto(actor_id) -> dict:
    """{thread_id(str): updated_at(str)} — actor_id が自分で発信した直後の updated_at。"""
    try:
        with _LOCK:
            d = _read().get(str(actor_id)) or {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _updated_at_after_post(client, thread_id, actor_id, post_result) -> str | None:
    """発信直後のスレッドの updated_at。スレッド一覧から引く(無ければ応答の時刻・それも無ければ None)。"""
    try:
        if hasattr(client, "get_my_dm_threads"):
            for t in (client.get_my_dm_threads(actor_user_id=actor_id) or []):
                if isinstance(t, dict) and str(t.get("thread_id") or t.get("id")) == str(thread_id):
                    if t.get("updated_at"):
                        return str(t["updated_at"])
    except Exception:
        pass
    if isinstance(post_result, dict):
        for k in ("updated_at", "created_at"):
            if post_result.get(k):
                return str(post_result[k])
    return None


def post_dm_as_self(client, thread_id, body_text, actor_id):
    """client.post_dm の代わりに使う。送信し、成功したら発信者本人の既読下限を進める。
    送信の例外はそのまま上げる(従来どおり)。控えの失敗は送信を巻き込まぬ。"""
    result = client.post_dm(int(thread_id), body_text, actor_user_id=actor_id)
    try:
        ua = _updated_at_after_post(client, thread_id, actor_id, result)
        record_self_post(thread_id, actor_id, ua)
    except Exception:
        pass
    return result
