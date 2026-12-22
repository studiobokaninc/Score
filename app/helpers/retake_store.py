"""cmd_419 (2026-12-16・殿御命): リテイク発令の保存先・採番・Calendar 向けキー組立・ペイント検査。

- 保存先は再起動で消える /tmp ではなく Score リポジトリ直下の retake_refs/
  (環境変数 SCORE_RETAKE_REFS_DIR で差替可)。旧 /tmp/score_retake_refs は読むのみ(互換)。
- retake_id は秒+shot+乱数で一意(同 shot・同秒でも上書きせぬ)。
- Calendar の受け口 RetakeBase(shot_id 整数・overall_comment・priority・deadline・
  timecodes[{timecode, comment, paint_image, paint_mime}])のキーを、旧キーを消さずに併せて組む。
"""
import base64
import binascii
import json as _json
import os
import re
import secrets
import time
import uuid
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


# ---- cmd_427 Step A(Score 側): Calendar の新しい受けの契約(v2) ----------------------
# 切替: 環境変数 SCORE_CALENDAR_RETAKE_SCHEMA=v2 の時だけ新方式。既定(未設定・その他)は従来の
# 旧キー併送のまま。切替の時機は殿の許し(Calendar 先行出荷)の後。値は要求ごとに読む(再起動不要)。
SCHEMA_ENV = "SCORE_CALENDAR_RETAKE_SCHEMA"
# source: Calendar は internal_qc か client_fb のみ受け、'score' は 422(Calendar 陣 12/18 02:02)。
# 省けば Calendar が internal_qc にする。既定は『省く』: 値の綴りが将来変わっても 422 にならず、本番の版が
# 手元の木と違っても未知の値で拒まれぬ(食い違いに最も強い)。明示したい時はここへ "internal_qc" を入れる
# (鍵 (source, client_request_id) の source を Score 側で固定できるが、綴りが変われば 422 で止まる)。
SOURCE_VALUE: str | None = None
# cmd_460: 画面の「社内QC / 先方FB」。社内QC は従来どおり source を送らぬ。先方FB の時だけ client_fb を足す。
SOURCE_INTERNAL_QC = "internal_qc"
SOURCE_CLIENT_FB = "client_fb"
SOURCES = (SOURCE_INTERNAL_QC, SOURCE_CLIENT_FB)
CLIENT_FB_AS_INTERNAL_WARNING = ("発令は済みましたが、Calendar では『先方FB』ではなく『社内QC』として登録されました。"
                                 "再送せず、管理者へご連絡ください")
CLIENT_FB_DENIED_DETAIL = ("先方FBを登録する権限がありません(管理者か、先方FB登録役の方のみ登録できます)。"
                           "発令はしておりません。入力はそのまま残してあります")
CLIENT_FB_REFUSED_DETAIL = "Calendar が先方FBの登録を認めませんでした(登録できるのは管理者か、先方FB登録役の方のみです)"
CLIENT_FB_UNVERIFIED_DETAIL = ("先方FBを登録する権限を Calendar で確かめられませんでした。"
                               "発令はしておりません。入力はそのまま残してあります。時間をおいて再送してください")
CLIENT_FB_TARGET_DETAIL = ("先方FBの発令には、対象の task と版(素材)が必要です。この画面ではどちらかが決まっていないため、"
                           "発令はしておりません。入力はそのまま残してあります")
SHOT_REQUIRED_DETAIL = ("この task にはショットが結ばれておらず、Calendar へはまだ送れません。"
                        "ショットの無い task の受け方を Calendar 側で確かめている最中です。入力はそのまま残してあります")


def shot_missing(shot_id) -> bool:
    """Calendar は実在の整数の shot_id を必須とする。0・負・無しは実在せず 422 になる。"""
    return not isinstance(shot_id, int) or isinstance(shot_id, bool) or shot_id <= 0
_CRID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def schema_is_v2() -> bool:
    return (os.environ.get(SCHEMA_ENV) or "").strip().lower() == "v2"


def new_client_request_id() -> str:
    return str(uuid.uuid4())


def normalize_client_request_id(v) -> str | None:
    """画面が作った発令ごとの鍵。形式が合えば返し、空・不正は None。"""
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v if _CRID_RE.match(v) else None


def find_dir_by_client_request_id(crid: str) -> tuple[str, Path] | None:
    """同じ鍵で既に控えを作っていれば (retake_id, dir) を返す(応答が分からず再送した時に控えを増やさぬ)。"""
    if not crid or not REFS_ROOT.is_dir():
        return None
    for d in sorted((p for p in REFS_ROOT.iterdir() if p.is_dir() and p.name.startswith("r_")), reverse=True):
        mp = d / "meta.json"
        if not mp.is_file():
            continue
        try:
            if _json.loads(mp.read_text(encoding="utf-8")).get("client_request_id") == crid:
                return d.name, d
        except Exception:
            continue
    return None


def build_calendar_body_v2(body: dict, paints: list[dict | None] | None, client_request_id: str) -> dict:
    """Calendar の新しい受け(RetakeCreate)の名だけで組む。旧名(direction・due_date・comments・markers・
    retake_id・ref_*)は送らぬ。assigned_to は送らぬ(Calendar が task の担当から補う=R12)。
    asset_id も送らぬ(受けの有無が未確認で、未知キーは 422 になる恐れ)。"""
    out: dict = {}
    shot_int = to_int(body.get("shot_id"))
    if shot_missing(shot_int):   # 呼び出し側(post_retakes)が送る前に止める。ここへ来たら組み立てを拒む
        raise ValueError("shot_id が実在の整数ではないため v2 の本体は組めません")
    out["shot_id"] = shot_int
    task_int = to_int(body.get("task_id"))
    if task_int is not None:
        out["task_id"] = task_int
    out["overall_comment"] = (body.get("direction") or "")
    out["priority"] = body.get("priority") or "high"
    due = body.get("due_date")
    if due:
        out["deadline"] = due
    timecodes = []
    seen = set()
    for i, c in enumerate(body.get("comments") or []):
        if not isinstance(c, dict):
            continue
        tc = {"timecode": c.get("tc", ""), "comment": c.get("text", "")}
        p = paints[i] if paints and i < len(paints) else None
        if p:
            tc["paint_image"] = p["b64"]
            tc["paint_mime"] = p["mime"]
        timecodes.append(tc)
        seen.add(c.get("tc", ""))
    for m in body.get("markers") or []:   # 契約: markers は timecodes の行になる(コメントの無い印も落とさぬ)
        if isinstance(m, str) and m and m not in seen:
            timecodes.append({"timecode": m, "comment": ""})
            seen.add(m)
    out["timecodes"] = timecodes
    ref = (body.get("reference_url") or "").strip()
    if ref:
        out["reference_url"] = ref
    if SOURCE_VALUE:
        out["source"] = SOURCE_VALUE
    out["client_request_id"] = client_request_id
    return out


CALENDAR_CONFLICT_DETAIL = ("同じ発令番号で、内容の違う発令がすでに Calendar にあります。"
                            "内容を直して送り直した時に出ます。入力は残してあります。画面の指示どおり新しい発令として送り直してください。"
                            "前の内容の発令が Calendar に残っております。不要なら Calendar 側で閉じてください")


def mark_calendar_rejected(ref_dir, status: int, text: str = "") -> str | None:
    """再利用した置き場の meta.json に『Calendar に拒まれた』印を足す(控えの内容と Calendar の行が
    食い違う事を残す)。次の送信で meta.json は書き直されるので、印は直近が拒まれた時だけ残る。
    失敗は握りつぶさず理由の文字列で返す。"""
    try:
        mp = Path(ref_dir) / "meta.json"
        meta = _json.loads(mp.read_text(encoding="utf-8"))
        meta["calendar_rejected"] = {"status": status, "detail": (text or "")[:200],
                                     "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                     "note": "この控えの内容は Calendar に拒まれた。Calendar の行は前の送信の内容"}
        mp.write_text(_json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return None
    except Exception as e:
        return f"{type(e).__name__}: {str(e)[:120]}"


def keep_first_sent_meta(ref_dir) -> None:
    """再利用の置き場で meta.json を書き直す前に、最初に送った内容を meta.first_sent.json へ一度だけ残す。"""
    try:
        mp = Path(ref_dir) / "meta.json"
        fp = Path(ref_dir) / "meta.first_sent.json"
        if mp.is_file() and not fp.exists():
            fp.write_text(mp.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception:
        pass


def calendar_status(exc: Exception) -> int | None:
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None) if resp is not None else None


CALENDAR_UNKNOWN_DETAIL_V2 = ("Calendar の応答がありませんでした。発令が届いている事があります。"
                              "もう一度送っても同じ発令番号で送られるため、二重にはなりません")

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
        return CALENDAR_UNKNOWN_DETAIL_V2 if schema_is_v2() else CALENDAR_UNKNOWN_DETAIL
    resp = getattr(exc, "response", None)
    if resp is not None and schema_is_v2() and getattr(resp, "status_code", None) == 409:
        try:
            text = (resp.text or "")[:200]
        except Exception:
            text = ""
        return f"{CALENDAR_CONFLICT_DETAIL}(Calendar の返答: {text})" if text else CALENDAR_CONFLICT_DETAIL
    if resp is not None:
        try:
            text = (resp.text or "")[:200]
        except Exception:
            text = ""
        return f"Calendar が HTTP {getattr(resp, 'status_code', '?')} を返しました: {text}".rstrip(": ")
    return f"Calendar へ届きませんでした({type(exc).__name__}: {str(exc)[:120]})"
