"""cmd_446: パンくずのホバー一覧の【幅】と【先読み】(共通部品 breadcrumb-hover.js の配線)・権限が不変なこと。

実 DB・実 .env・実 Calendar には触れない。先読みの動き(二重に取らぬ・失敗時の取り直し)の実機の確かめは
実ブラウザの検証(別記)で行い、ここでは部品の作りが仕様どおりであることを固定する。
"""
import os
import re
from pathlib import Path

os.environ.setdefault("JWT_SECRET", "test_secret_key_32bytes_minimum!")

APP_DIR = Path(__file__).resolve().parent.parent
JS = (APP_DIR / "static" / "breadcrumb-hover.js").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    m = re.search(r"'" + re.escape(selector) + r"\{([^}]*)\}", JS)
    assert m, selector
    return m.group(1)


class TestWidth:
    def test_panel_width_follows_the_crumb(self):
        r = _rule(".bc-panel")
        assert "width:100%" in r                      # 段(wrap=段の幅)に合わせる
        assert "max-width:22rem" not in r and "min-width:12rem" not in r   # 旧: 12〜22rem の広い幅
        assert "min-width:7.5rem" in r                  # 極端に狭い段でも押せる下限

    def test_long_names_are_ellipsised_not_overflowing(self):
        item = _rule(".bc-item")
        assert "text-overflow:ellipsis" in item and "overflow:hidden" in item and "max-width:100%" in item
        assert "a.title = it.label" in JS             # 省略されても全文は title で見える

    def test_current_marker_and_keyboard_kept(self):
        assert 'aria-current' in JS and "ArrowDown" in JS and "Escape" in JS and "touchedRecently" in JS


class TestPrefetchWiring:
    def test_prefetch_after_page_load_and_when_idle(self):
        assert "requestIdleCallback" in JS
        assert "addEventListener('load'" in JS and "readyState === 'complete'" in JS

    def test_one_at_a_time_in_order(self):
        # 同時 1 件(prefetchBusy)・順に(キュー)・間に小休止
        assert "prefetchBusy" in JS and "prefetchQ.shift()" in JS and "PREFETCH_GAP" in JS

    def test_prefetch_and_hover_share_one_request(self):
        # どちらも load(el) を通る=同じ Promise を共有し二重に取らぬ。fetch は 1 箇所のまま
        assert JS.count("fetch(") == 1
        assert "if (!cache[key])" in JS
        pump = JS[JS.index("function pump()"):JS.index("function startPreload")]
        assert "load(el)" in pump

    def test_failure_is_forgotten_so_hover_retries(self):
        assert "delete cache[key]" in JS

    def test_prefetch_does_not_block_first_paint(self):
        # init は即座に fetch せず、load 後の手すきまで待つ
        init = JS[JS.index("function init()"):]
        assert "startPreload" in init and "fetch(" not in init

    def test_save_data_respected_and_no_innerhtml(self):
        assert "saveData" in JS
        assert "innerHTML" not in JS

    def test_cache_buster_bumped(self):
        part = (APP_DIR / "templates" / "_breadcrumb_hover.html").read_text(encoding="utf-8")
        assert "breadcrumb-hover.js?v=cmd446" in part and part.count("breadcrumb-hover.js") == 1


class TestPermissionUnchanged:
    def test_server_gate_untouched(self):
        src = (APP_DIR / "routers" / "pages_breadcrumb.py").read_text(encoding="utf-8")
        assert "_actor_can_see_project" in src and 'status_code=403' in src
        assert "Depends(get_actor_id)" in src
        assert JS.count("credentials: 'include'") == 1   # 先読みも同じ資格(cookie)で、サーバ側の絞りを通る
