"""cmd_462: カットを『ショット(SEQ)+カット番号』の組で見分ける共通の判定。

Calendar の task は `seqID`(ショット)と `shotID`(カット番号の文字列)を持つ。`shotID` だけで引くと
s58 の c011A と s57B の c011A が混ざるので、カットの引き当ては必ずここを通す。

順: ① shot_id が案件の表にあり番号も食い違わぬ → それ
    ② (SEQ, カット番号) の一致(大小文字・前後の空白・区切りの有無を均す)
    ③ SEQ が無い/当てにならぬ時は、番号が案件内で 1 つだけならそれ(旧データ・他案件は今のまま)
    ④ 決められぬ時は寄せずに「ショット不明」(AMBIGUOUS)
"""
import re
import unicodedata

OK = "ok"                 # 1 つに決まった
AMBIGUOUS = "ambiguous"   # どのショットか判らぬ
MISSING = "missing"       # 表に無いカット

# s58_c011A / s58c011A / s57B-c011A / s57Bc011A
_JOINED = re.compile(r"(s\d+[a-z]*?)[\s_\-/]*(c\d+[a-z]*)")
# c021 [s62_c021]
_BRACKET = re.compile(r".*\[([^\[\]]+)\]")
_SHOT_SEQ = re.compile(r"s\d+[a-z]*")


def _norm(v) -> str:
    return unicodedata.normalize("NFKC", str(v or "")).strip().casefold()


def seq_key(v) -> str:
    """SEQ の綴りの揺れ(SEQ001SEQ001 のような重複・区切り)を均す。s57 と s57B は別のまま。"""
    v = _norm(v)
    half = len(v) // 2
    if half > 0 and v[:half] == v[half:]:
        v = v[:half]
    return re.sub(r"[\s_\-]+", "", v)


def split_code(code) -> tuple:
    """カット番号の文字列を (中に書かれた SEQ, 番号) に分ける。SEQ が書かれておらねば ("", 番号)。"""
    v = _norm(code)
    bracket = _BRACKET.fullmatch(v)
    for candidate in ((bracket.group(1).strip(), v) if bracket else (v,)):
        m = _JOINED.fullmatch(candidate)
        if m:
            return m.group(1), m.group(2)
    return "", v


def _shot_id_of(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _attr(shot, *names):
    for name in names:
        value = shot.get(name) if isinstance(shot, dict) else getattr(shot, name, None)
        if isinstance(value, (str, int)) and value != "":
            return value
    return None


class ShotIndex:
    """案件のショット表。task やカットがどの shot を指すかを解く。"""

    def __init__(self, shots):
        self.by_id: dict = {}
        self.by_cut: dict = {}
        self.known_seqs: set = set()
        for shot in shots or []:
            sid = _shot_id_of(_attr(shot, "shot_id", "id"))
            code = _attr(shot, "shot_code", "name")
            seq = str(_attr(shot, "seq_code") or "")
            hint, cut = split_code(code)
            entry = {
                "id": sid,
                "seq_code": seq,
                "seq_key": seq_key(seq) or seq_key(hint),
                "cut": cut,
                "status": _attr(shot, "status") or "",
            }
            if entry["seq_key"]:
                self.known_seqs.add(entry["seq_key"])
            if sid is not None:
                self.by_id[sid] = entry
            if cut:
                self.by_cut.setdefault(cut, []).append(entry)

    def collides(self, code) -> bool:
        """同じ番号のカットが案件内に 2 つ以上あるか。"""
        return len(self.by_cut.get(split_code(code)[1], [])) > 1

    def resolve(self, shot_id=None, code=None, seq=None) -> tuple:
        """(entry | None, OK | AMBIGUOUS | MISSING)。"""
        hint, cut = split_code(code)
        own = self.by_id.get(_shot_id_of(shot_id))
        if own is not None and (not cut or own["cut"] == cut):
            return own, OK
        candidates = self.by_cut.get(cut, []) if cut else []
        if not candidates:
            return None, MISSING
        wanted = seq_key(hint) or seq_key(seq)
        if wanted:
            matched = [e for e in candidates if e["seq_key"] == wanted]
            if len(matched) == 1:
                return matched[0], OK
            if matched:
                return None, AMBIGUOUS
        if len(candidates) > 1:
            return None, AMBIGUOUS
        only = candidates[0]
        # 番号は 1 つだけだが、はっきり別のショットを名指ししている時は寄せない。
        # (seqID に案件名が入る例があるので、ショットの名に見えぬ値は当てにしない)
        if wanted and only["seq_key"] and (
                hint or wanted in self.known_seqs or _SHOT_SEQ.fullmatch(wanted)):
            return None, AMBIGUOUS
        return only, OK

    def resolve_task(self, task: dict) -> tuple:
        return self.resolve(task.get("shot_id"), task.get("shotID"), task.get("seqID"))


def tasks_of_cut(tasks: list, shots: list, shot_id=None, code=None, seq=None) -> list:
    """案件の全 task から、指定のカットの task だけを与えられた順で返す。判らぬ物は含めない。"""
    index = ShotIndex(shots)
    tasks = [t for t in (tasks or []) if isinstance(t, dict)]
    sid = _shot_id_of(shot_id)
    target, _ = index.resolve(shot_id, code, seq)

    if target is not None and target["id"] is not None:
        out = []
        for t in tasks:
            entry, _ = index.resolve_task(t)
            if entry is not None and entry["id"] == target["id"]:
                out.append(t)
        return out

    # 表に無いカット・表が取れぬ時: task 同士の (SEQ, 番号) で見る
    hint, cut = split_code(code)
    wanted = seq_key(hint) or seq_key(seq)
    same_cut = []
    for t in tasks:
        t_hint, t_cut = split_code(t.get("shotID"))
        if cut and t_cut == cut:
            same_cut.append((seq_key(t_hint) or seq_key(t.get("seqID")), t))

    def _is_own(t):
        return bool(sid) and _shot_id_of(t.get("shot_id")) == sid

    if wanted:
        return [t for key, t in same_cut if _is_own(t) or key == wanted]
    if len({key for key, _ in same_cut if key}) > 1:
        return [t for _, t in same_cut if _is_own(t)]
    return [t for _, t in same_cut]
