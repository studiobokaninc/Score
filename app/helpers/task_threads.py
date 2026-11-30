"""cmd_156 (2026-07-31・殿御命): スレッドの単位を『宛先の組み合わせ』から『タスク』へ
改める。1 task_id につき 1 thread_id を Score 自身のDB(task_threads テーブル)で
正本管理し、宛先の顔ぶれが異なっても同一タスクの会話は同一スレッドに集約する。
外部Calendar API(post_dm_thread)がtask_id単位で重複排除しているかは不明/検証不能
(Score repoの管轄外)のため、Score側で信頼できる索引を持つ。
★DBアクセスは全てtry/exceptで保護する(既存のQcDelegation書込パターン踏襲・
bff_write.py参照)。このテーブルへの読み書き失敗が、通知送信という既存の重要機能
(cmd_149/151)を巻き込んで500にしてはならない — 失敗時は「これまで通り毎回
post_dm_threadする」旧動作にfallbackする。"""
import json
import sys
from datetime import datetime
from pathlib import Path

from app.database import SessionLocal
from app.models import TaskThread

# cmd_279丁 (2026-09-30・QC279D-1(二)是正): 衝突スキップの可視化ログ置き場。
# score.db(SQLite)へ新規テーブルを足す案は退けた — 現況、このdev機の score.db が
# root所有で非root(通常の起動ユーザー)から書込不可であることを実機確認した
# (uploads/ が root所有で書込不可だった旨と同種・app.gitignore の asset_uploads/
# 註記(subtask_258a)参照)。Base.metadata.create_all は app.main import時に毎回
# 走るため、新規テーブルを1つ足しただけで score.db を触るあらゆる試験が
# 一斉に壊れる(実機確認済)。DBへ触れぬ単純な追記専用ファイルで代替する。
_COLLISION_LOG_PATH = Path(__file__).resolve().parent.parent / "data" / "task_thread_collision_log.jsonl"


def build_thread_title(proj_name, seq_code, shot_code, task_type, task_id=None) -> str:
    """project-shot-cut-task-Thread 形式のタイトルを構成する (cmd_156②)。
    ★構成要素が欠けている場合、その要素は単に詰めて省く(捏造値で埋めない)。
    全要素が欠けている場合のみ task_id ベースの最低限の識別名にfallbackする。"""
    parts = [p for p in (proj_name, seq_code, shot_code, task_type) if p]
    if not parts:
        return f"task{task_id}-Thread" if task_id else "Thread"
    return "-".join(str(p) for p in parts) + "-Thread"


def build_task_thread_label(shot_code, task_name) -> str:
    """cmd_391 (2026-11-30・殿御下命): タスク画面の『💬 …task thread』ボタンの文字
    (shot_detail.html の _thread_label)と、開いた先のスレッド表題を同じ文字にそろえる
    ための唯一の組み立て。『{ショット略称} {タスク名} task thread』。
    ★要素が欠けた(空・空白のみ)場合は単に詰めて省く(捏造値で埋めない・build_thread_title
    と同じ方針)。『(他N件のtaskと共用)』の注記は含めぬ(共用threadの表題は1つで、
    注記は画面の釦だけに付く)。"""
    parts = [str(p).strip() for p in (shot_code, task_name) if p is not None and str(p).strip()]
    return " ".join(parts + ["task thread"])


_AUTO_TITLE_SUFFIXES = ("-Thread", " task thread")


def is_auto_generated_title(title) -> bool:
    """cmd_391: 表題が『Score が自動で付けた形(または空)』か。自己修復(refresh_task_thread_title)が
    上書きしてよいのはこの形だけで、人が付けた表題は決して上書きしない。
    自動の形 = 空/空白のみ・build_thread_title の旧形式(『…-Thread』『task123-Thread』『Thread』)・
    build_task_thread_label の新形式(『… task thread』)。"""
    if title is None:
        return True
    t = str(title).strip()
    if not t or t == "Thread":
        return True
    return t.endswith(_AUTO_TITLE_SUFFIXES)


def refresh_task_thread_title(task_id, new_title) -> bool:
    """cmd_391 案2(自己修復): このtaskの台帳(task_threads)の行の表題が『空』または『自動生成の形』
    のとき、new_title へ更新する。task ページを開く度に呼ばれる想定(冪等)。
    ・人が付けた表題(自動の形でも空でもない)は上書きしない。
    ・衝突の門番: このthread_idを別taskの行も使っている(共用thread)なら、表題は1つで
      どのtaskの名も代表せぬため更新せず見送る(_set_task_thread と同じ門番)。
    ・行が無い/DB失敗は何もしない(fail-soft・ページ表示を巻き込まぬ)。
    更新したら True。"""
    if task_id is None or not new_title or not str(new_title).strip():
        return False
    try:
        db = SessionLocal()
        try:
            row = db.query(TaskThread).filter(TaskThread.task_id == str(task_id)).first()
            if row is None:
                return False
            if row.title == new_title:
                return False
            if not is_auto_generated_title(row.title):
                return False
            dup = db.query(TaskThread).filter(
                TaskThread.thread_id == str(row.thread_id),
                TaskThread.task_id != str(task_id),
            ).first()
            if dup:
                print(
                    f"[task_threads] refresh_task_thread_title skip: thread_id={row.thread_id} "
                    f"shared with task_id={dup.task_id} (task_id={task_id} title not updated)",
                    file=sys.stderr,
                )
                return False
            row.title = new_title
            row.updated_at = datetime.utcnow()
            db.commit()
            return True
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] refresh_task_thread_title skip: {e}", file=sys.stderr)
        return False


def get_task_thread_id(task_id) -> str | None:
    """このtaskに既存のthreadがあればthread_idを返す。無ければ(または取得失敗時)None。"""
    if task_id is None:
        return None
    try:
        db = SessionLocal()
        try:
            row = db.query(TaskThread).filter(TaskThread.task_id == str(task_id)).first()
            return row.thread_id if row else None
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] get_task_thread_id skip: {e}", file=sys.stderr)
        return None


def get_task_thread_title(task_id) -> str | None:
    if task_id is None:
        return None
    try:
        db = SessionLocal()
        try:
            row = db.query(TaskThread).filter(TaskThread.task_id == str(task_id)).first()
            return row.title if row else None
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] get_task_thread_title skip: {e}", file=sys.stderr)
        return None


def get_all_task_threads() -> dict:
    """thread_id → title の辞書を返す(messages.html一覧描画で一括参照する用)。
    取得失敗時は空dict(全threadが従来通り宛先名表示にfallbackするだけで安全)。"""
    try:
        db = SessionLocal()
        try:
            rows = db.query(TaskThread).all()
            return {row.thread_id: row.title for row in rows if row.title}
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] get_all_task_threads skip: {e}", file=sys.stderr)
        return {}


def _log_collision_skip(task_id, thread_id, bound_task_id) -> None:
    """QC279D-1(二) (cmd_279丁・2026-09-30): 書込スキップがstderrへ出るだけでは
    「どれだけ混じっておるか」を誰も数えられない。追記専用のJSONLファイルへ
    1件1行で残す(集計は get_task_thread_collision_stats 参照)。この可視化記録
    自体の失敗が本来のスキップ判断(=フォールバック継続)を妨げてはならない
    ため、fail-softする。"""
    try:
        _COLLISION_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.utcnow().isoformat(),
            "task_id": str(task_id),
            "thread_id": str(thread_id),
            "bound_task_id": str(bound_task_id),
        }
        with _COLLISION_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[task_threads] collision log write failed: {e}", file=sys.stderr)


def get_task_thread_collision_stats() -> dict | None:
    """QC279D-1(二): 見える化用ヘルパー。累計件数と対象task_id一覧を返す。
    ログファイルが未生成(=スキップ0件)の場合は0件として返す。読み取り自体が
    失敗した場合のみNoneを返す(『0件』と『集計不能』を取り違えぬよう区別する)。
    ★件数をどこかへ言上する前に、この帳面が試験由来の噪(isolated_collision_log
    未使用の試験が本物のファイルへ書き込んでしまった記録)を含んでいないことを
    一度確かめよ(cmd_279丁2・2026-09-30の教訓。過去の混入分は
    task_thread_collision_log_test_noise_20260930.jsonl へ退避済み)。"""
    if not _COLLISION_LOG_PATH.exists():
        return {"count": 0, "task_ids": []}
    try:
        task_ids = set()
        count = 0
        with _COLLISION_LOG_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                count += 1
                task_ids.add(record["task_id"])
        return {"count": count, "task_ids": sorted(task_ids)}
    except Exception as e:
        print(f"[task_threads] get_task_thread_collision_stats skip: {e}", file=sys.stderr)
        return None


def get_all_thread_sharing() -> dict:
    """cmd_325a (2026-10-15): thread_id(str) → そのthreadを共用する task_id(str)の昇順リスト。
    2件以上のtaskが同じthreadを使う場合のみ返す。外部Calendar(post_dm_thread)は参加者の
    顔ぶれが同じなら別taskでも同じthreadを返すため、1task=1threadの前提は成り立たず、
    『タスクのthreadを開いたら他タスクの会話も載っている』状態になる。共用の事実は
    ①task_threads の行 ②cmd_279の門番が保存を見送った記録(JSONL)の両方から拾う
    (門番に弾かれたtaskは行が無いが、画面は返ってきた共用threadを開くため)。
    取得失敗時は空dict(=共用の注記が出ないだけで画面は従来通り)。"""
    by_thread: dict = {}
    try:
        db = SessionLocal()
        try:
            for row in db.query(TaskThread).all():
                by_thread.setdefault(str(row.thread_id), set()).add(str(row.task_id))
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] get_all_thread_sharing db skip: {e}", file=sys.stderr)
    try:
        if _COLLISION_LOG_PATH.exists():
            with _COLLISION_LOG_PATH.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    ids = by_thread.setdefault(str(rec["thread_id"]), set())
                    ids.add(str(rec["task_id"]))
                    ids.add(str(rec["bound_task_id"]))
    except Exception as e:
        print(f"[task_threads] get_all_thread_sharing log skip: {e}", file=sys.stderr)

    def _key(x):
        return (0, int(x), x) if x.isdigit() else (1, 0, x)

    return {tid: sorted(ids, key=_key) for tid, ids in by_thread.items() if len(ids) > 1}


def get_thread_sharing(thread_id) -> list:
    """thread_id を共用する task_id の一覧(共用でなければ空list)。"""
    if thread_id is None:
        return []
    return get_all_thread_sharing().get(str(thread_id), [])


def _set_task_thread(task_id, thread_id, title=None) -> None:
    try:
        db = SessionLocal()
        try:
            # cmd_279乙/丁 (2026-09-30): 外部Calendar API(post_dm_thread)がtask_id単位で
            # 重複排除している保証はない(本ファイル冒頭docstring参照)。参加者
            # (participant_ids)の顔ぶれが同一な別taskへ、外部側が既存threadを使い
            # 回して返す実例を確認済(dev DB: thread_id=10000007がtask_id 3255/
            # 3256/3282/3327の4件に跨っていた)。この thread_id が既に「別の」
            # task_id で使用済みなら、正本表へこのtask専用のthreadとして書き込む
            # こと自体が「無関係な案件が一本のスレッドを分け合う」新規発生を生む
            # ため、新規行はもちろん既存行の上書きでも同じ門番を通し、
            # 書き込まずスキップする(通知送信自体は継続・次回も毎回
            # post_dm_thread する旧動作にfallbackするだけで安全)。ADV279D-2:
            # 従前はこの門番が新規行の作成時にしか掛かっておらず、既存行の
            # 更新経路だけが素通りしていたため、両経路とも同じチェックを
            # 通すよう揃えた。
            dup = db.query(TaskThread).filter(
                TaskThread.thread_id == str(thread_id),
                TaskThread.task_id != str(task_id),
            ).first()
            if dup:
                print(
                    f"[task_threads] _set_task_thread skip: thread_id={thread_id} "
                    f"already bound to task_id={dup.task_id} (task_id={task_id} not persisted)",
                    file=sys.stderr,
                )
                _log_collision_skip(task_id, thread_id, dup.task_id)
                return
            row = db.query(TaskThread).filter(TaskThread.task_id == str(task_id)).first()
            if row:
                row.thread_id = str(thread_id)
                if title and not row.title:
                    row.title = title
                row.updated_at = datetime.utcnow()
            else:
                row = TaskThread(task_id=str(task_id), thread_id=str(thread_id), title=title)
                db.add(row)
            db.commit()
        finally:
            db.close()
    except Exception as e:
        print(f"[task_threads] _set_task_thread skip: {e}", file=sys.stderr)


class _SkipEnsure(Exception):
    pass


def get_or_create_task_thread(client, actor_id, task_id, participant_ids, title=None, ensure_assignee=True, known_task=None) -> str | None:
    """このtaskの正本スレッドを返す。既存なければ外部Calendar APIへpost_dm_threadで新規作成し、
    Score側のtask_threadsに記録する。task_id が None (task非紐付の一般DM等) の場合、または
    Score側DBの読み書きに失敗した場合は、毎回 post_dm_thread する旧動作にfallbackする
    (このヘルパーの不調で通知送信自体が止まってはならないため)。"""
    if task_id is None or not hasattr(client, "post_dm_thread") or len(participant_ids) < 2:
        return None
    existing = get_task_thread_id(task_id)
    if existing:
        # DB には str で保存しているが、呼び出し側(_notify_thread)は int(thread_id) を
        # 前提にしている箇所があるため、数値ならint化して返し既存呼出元との型不整合を防ぐ。
        try:
            return int(existing)
        except (TypeError, ValueError):
            return existing
    # cmd_393: Calendar は担当者を自動で参加者に入れず、既存スレッドの参加者差分も反映せぬ。
    # ゆえに作成時に担当者を必ず含める(呼出元が漏らしていても、ここで補う)。取れぬ時は黙って捨てずログへ。
    # ensure_assignee=False は、呼出元が _resolve_notify_participants(担当を既に解決済み)の結果を渡す時(get_task 二重呼出を避ける)。
    try:
        if not ensure_assignee:
            raise _SkipEnsure()
        from app.helpers.thread_participants import extract_assignee_ids
        # known_task: 呼出元が既に get_task した結果(二重呼出を避ける)。
        _tr = known_task if isinstance(known_task, dict) else (client.get_task(int(task_id), actor_user_id=actor_id) if hasattr(client, "get_task") else {})
        _missing = extract_assignee_ids(_tr) - {int(p) for p in participant_ids}
        if _missing:
            participant_ids = sorted({int(p) for p in participant_ids} | _missing)
    except _SkipEnsure:
        pass
    except Exception as _e:
        print(f"[task_threads] assignee lookup failed task={task_id} exc={type(_e).__name__} (thread created without it)", file=sys.stderr)
    thread_resp = client.post_dm_thread(participant_ids=participant_ids, task_id=task_id, actor_user_id=actor_id)
    thread_id = thread_resp.get("thread_id") or thread_resp.get("id")
    if thread_id:
        _set_task_thread(task_id, thread_id, title=title)
    return thread_id
