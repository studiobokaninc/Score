"""cmd_419 (2026-12-16・殿御命): リテイク発令の保存先・採番・Calendar 向けキー組立・ペイント検査。

- 保存先は再起動で消える /tmp ではなく Score リポジトリ直下の retake_refs/
  (環境変数 SCORE_RETAKE_REFS_DIR で差替可)。旧 /tmp/score_retake_refs は読むのみ(互換)。
- retake_id は秒+shot+乱数で一意(同 shot・同秒でも上書きせぬ)。
- Calendar の受け口 RetakeBase(shot_id 整数・overall_comment・priority・deadline・
  timecodes[{timecode, comment, paint_image, paint_mime}])のキーを、旧キーを消さずに併せて組む。
"""
import base64
import binascii
import os
import secrets
import time
from pathlib import Path

REFS_ROOT = Path(os.environ.get("SCORE_RETAKE_REFS_DIR") or (Path(__file__).parent.parent.parent / "retake_refs"))
LEGACY_ROOT = Path("/tmp/score_retake_refs")

# ペイント画像の上限(サーバー側。画面側でも長辺1280pxへ縮小して送る)
MAX_PAINT_BYTES = 3 * 1024 * 1024      # 1枚あたり(復号後)
MAX_PAINT_COUNT = 20                   # 1発令あたり
MAX_PAINT_TOTAL = 12 * 1024 * 1024     # 1発令の合計(復号後)


class RetakeInputError(Exception):
    """入力の不備(保存前に弾く)。status と理由を持つ。"""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def roots() -> list[Path]:
    """読む側が走査する置き場(新しい順・旧 /tmp は互換で最後)。"""
    return [REFS_ROOT, LEGACY_ROOT]


def find_ref_file(retake_id: str, filename: str) -> Path | None:
    for r in roots():
        p = r / retake_id / filename
        if p.is_file():
            return p
    return None


def make_retake_dir(shot_id) -> tuple[str, Path]:
    """一意な retake_id とその保存 dir を作る(exist_ok=False・衝突時は採番し直す)。"""
    REFS_ROOT.mkdir(parents=True, exist_ok=True)
    for _ in range(10):
        rid = f"r_{int(time.time())}_{shot_id}_{secrets.token_hex(4)}"
        d = REFS_ROOT / rid
        try:
            d.mkdir(exist_ok=False)
            return rid, d
        except FileExistsError:
            continue
    raise RuntimeError("retake_id の採番に失敗(衝突が続いた)")


def _sniff_mime(raw: bytes) -> str | None:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def decode_paints(raw_list, n_comments: int) -> list[dict | None]:
    """comment_paints(dataURL か空の配列)を検査し、comments と同じ並びの
    [{"mime","b64","bytes"} | None] を返す。違反は RetakeInputError(黙って捨てぬ)。"""
    if raw_list in (None, "", []):
        return [None] * n_comments
    if not isinstance(raw_list, list):
        raise RetakeInputError(400, "ペイント(comment_paints)の形式が不正です")
    if len(raw_list) != n_comments:
        raise RetakeInputError(400, f"ペイントの数({len(raw_list)})がコメントの数({n_comments})と合いません")
    out: list[dict | None] = []
    count = 0
    total = 0
    for i, item in enumerate(raw_list):
        if not item:
            out.append(None)
            continue
        count += 1
        if count > MAX_PAINT_COUNT:
            raise RetakeInputError(413, f"ペイントが多すぎます(上限 {MAX_PAINT_COUNT} 枚)")
        if not isinstance(item, str) or not item.startswith("data:") or "," not in item:
            raise RetakeInputError(400, f"{i + 1} 件目のペイントが画像データ(data URL)ではありません")
        b64 = item.split(",", 1)[1]
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise RetakeInputError(400, f"{i + 1} 件目のペイントを復号できません")
        if len(raw) > MAX_PAINT_BYTES:
            raise RetakeInputError(413, f"{i + 1} 件目のペイントが大きすぎます({len(raw) // 1024}KB・上限 {MAX_PAINT_BYTES // 1024}KB)")
        mime = _sniff_mime(raw)
        if mime is None:
            raise RetakeInputError(400, f"{i + 1} 件目のペイントは PNG/JPEG/WebP ではありません")
        total += len(raw)
        if total > MAX_PAINT_TOTAL:
            raise RetakeInputError(413, f"ペイントの合計が大きすぎます(上限 {MAX_PAINT_TOTAL // 1024 // 1024}MB)")
        out.append({"mime": mime, "b64": base64.b64encode(raw).decode("ascii"), "raw": raw})
    return out


def paint_ext(mime: str) -> str:
    return _EXT.get(mime, "bin")


def to_int(v):
    try:
        return int(v) if v not in (None, "", "None") else None
    except (ValueError, TypeError):
        return None


def build_calendar_body(body: dict, paints: list[dict | None] | None = None) -> dict:
    """旧キーを残したまま、Calendar の受け口のキーを併せて載せた body を返す(body は書き換えぬ)。"""
    out = dict(body)
    shot_int = to_int(body.get("shot_id"))
    if shot_int is not None:
        out["shot_id"] = shot_int
    out["overall_comment"] = (body.get("direction") or "")
    due = body.get("due_date")
    if due:
        out["deadline"] = due
    comments = body.get("comments") or []
    timecodes = []
    for i, c in enumerate(comments):
        if not isinstance(c, dict):
            continue
        tc = {"timecode": c.get("tc", ""), "comment": c.get("text", "")}
        p = paints[i] if paints and i < len(paints) else None
        if p:
            tc["paint_image"] = p["b64"]
            tc["paint_mime"] = p["mime"]
        timecodes.append(tc)
    out["timecodes"] = timecodes
    return out


CALENDAR_UNKNOWN_DETAIL = "Calendar の応答がありませんでした。発令が届いている事があります。Calendar 側で確かめてから再送してください"

try:  # httpx は Calendar 呼出で既に必須依存
    import httpx as _httpx
    # 送信後に応答が来ぬ型 = Calendar が受け取ったか不明(再送で二重発令になり得る)
    _DELIVERY_UNKNOWN = (_httpx.ReadTimeout, _httpx.WriteTimeout, _httpx.RemoteProtocolError)
except Exception:  # pragma: no cover
    _DELIVERY_UNKNOWN = ()


def is_delivery_unknown(exc: Exception) -> bool:
    """届いたか不明な失敗か(ConnectError/ConnectTimeout=送る前に失敗 は含まぬ)。"""
    return bool(_DELIVERY_UNKNOWN) and isinstance(exc, _DELIVERY_UNKNOWN)


def describe_calendar_error(exc: Exception) -> str:
    """Calendar POST の例外を、画面に出せる理由の文へ(握りつぶさぬ)。"""
    if is_delivery_unknown(exc):
        return CALENDAR_UNKNOWN_DETAIL
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            text = (resp.text or "")[:200]
        except Exception:
            text = ""
        return f"Calendar が HTTP {getattr(resp, 'status_code', '?')} を返しました: {text}".rstrip(": ")
    return f"Calendar へ届きませんでした({type(exc).__name__}: {str(exc)[:120]})"
