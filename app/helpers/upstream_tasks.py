"""cmd_395: 『アップストリーム工程』の組み立て規則を 1 箇所に持つ共有ヘルパ。

タスク画面 (/task/{id}) とカット画面 (/shot/{id}) が同じ関数を呼ぶ。
規則: 案件の全タスクを取る → 同じ shotID(shot_code 文字列)だけ抜く → dependsOn の Kahn 整列
      → name つきの簡易オブジェクトへ。
循環依存で整列から漏れた task は、取得順のまま末尾へ足して欠落させぬ(cmd_395 項3)。
"""
from collections import deque
from typing import Any

from app.helpers.shot_key import tasks_of_cut


def _to_wrapper(t: dict) -> Any:
    """Calendar の task dict → テンプレが読む簡易オブジェクト(name つき)。"""
    return type("_TT", (), {
        "task_id": t.get("id"),
        "shot_id": t.get("shot_id") or 0,
        "type": t.get("type", ""),
        "status": t.get("status", ""),
        "assignee_id": t.get("assigned_to") or 0,
        "name": t.get("name", ""),
        "status_color": t.get("status_color"),
        "status_label": t.get("status_label"),
        "status_category": t.get("status_category"),
    })()


def sort_same_shot_tasks(same_shot_tasks: list[dict]) -> list[dict]:
    """同一ショットの task dict を dependsOn の依存順(依存の無い工程が先)に並べる。
    同順位は与えられた順。他ショットを指す dependsOn は無視。循環で漏れた分は末尾に足す。"""
    by_id = {str(t.get("id")): t for t in same_shot_tasks}
    in_degree = {tid: 0 for tid in by_id}
    for tid, t in by_id.items():
        for dep in (t.get("dependsOn") or []):
            if str(dep) in by_id:
                in_degree[tid] += 1
    queue = deque([tid for tid, d in in_degree.items() if d == 0])
    sorted_ids: list[str] = []
    while queue:
        tid = queue.popleft()
        sorted_ids.append(tid)
        for other_tid, t in by_id.items():
            if str(tid) in [str(x) for x in (t.get("dependsOn") or [])]:
                in_degree[other_tid] -= 1
                if in_degree[other_tid] == 0:
                    queue.append(other_tid)
    # 循環依存で入次数が 0 にならなかった task: 落とさず取得順で末尾へ
    placed = set(sorted_ids)
    sorted_ids.extend(tid for tid in by_id if tid not in placed)
    return [by_id[tid] for tid in sorted_ids]


def build_upstream_tasks(client, project_id, shot_code, actor_user_id=None,
                         shot_id=None, seq_code=None) -> list:
    """案件の全 task から同じカット(SEQ+番号・cmd_462)の工程を依存順・name つきで返す。
    project_id / shot_code が取れぬ・該当 0 件なら [] (呼出側が従来のフォールバックへ落とす)。
    Calendar 呼出の例外はそのまま上げる(呼出側が従来どおり捕捉して落とす)。"""
    if not project_id or not shot_code or not hasattr(client, "get_tasks_by_project"):
        return []
    all_proj_tasks = client.get_tasks_by_project(project_id, actor_user_id=actor_user_id) or []
    try:
        shots = list(client.get_shots(project_id, actor_user_id=actor_user_id) or [])
    except Exception:
        shots = []   # 表が取れぬ時は task 側の (SEQ, 番号) だけで見る
    same_shot = tasks_of_cut(all_proj_tasks, shots, shot_id=shot_id, code=shot_code, seq=seq_code)
    return [_to_wrapper(t) for t in sort_same_shot_tasks(same_shot)]
