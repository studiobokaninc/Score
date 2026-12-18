"""cmd_432: 案件ページ(project_detail)と QC 画面(qc_viewer)の動画プレイヤーの
操作部の黒いグラデーション背景を透明にする(cmd_422 のリテイク画面と同じ扱い)。
- 透明化の CSS(疑似要素 2 つ)が両テンプレートに在る
- 動画の controls(ボタン・シークバー)・位置・大きさの class は残る
- cmd_422 のリテイク画面と同一の宣言である(揃っている)
実ブラウザでの見た目は静的な試験では確かめられぬ(未確認)。"""
import re
from pathlib import Path

_T = Path(__file__).parent.parent / "templates"
PD = (_T / "project_detail.html").read_text(encoding="utf-8")
QC = (_T / "qc_viewer.html").read_text(encoding="utf-8")
RV = (_T / "retake_view.html").read_text(encoding="utf-8")

_PANEL = re.compile(r"video::-webkit-media-controls-panel\s*\{[^}]*\}")
_ENCL = re.compile(r"video::-webkit-media-controls-enclosure\s*\{[^}]*\}")


def _rule(rx, html):
    m = rx.search(html)
    assert m, "透明化の宣言が無い"
    return m.group(0)


def test_project_detail_gradient_removed():
    for rx in (_PANEL, _ENCL):
        r = _rule(rx, PD)
        assert "background-image: none !important" in r
        assert "background-color: transparent !important" in r


def test_qc_viewer_gradient_removed():
    for rx in (_PANEL, _ENCL):
        r = _rule(rx, QC)
        assert "background-image: none !important" in r
        assert "background-color: transparent !important" in r


def test_same_declaration_as_retake_view():
    for rx in (_PANEL, _ENCL):
        assert _rule(rx, PD) == _rule(rx, RV)
        assert _rule(rx, QC) == _rule(rx, RV)


def test_controls_ui_remains_project_detail():
    # 動画は JS で作る: controls 有効・loop・大きさの class は従来のまま
    assert "el.controls = true; el.loop = true;" in PD
    assert "el.className = 'max-w-full max-h-[60vh]';" in PD


def test_controls_ui_remains_qc_viewer():
    # すべての <video ...> 配置(静的・JS 文字列)で controls が残る(サムネ用の muted は対象外)
    tags = re.findall(r"<video\b[^>]*>", QC)
    players = [t for t in tags if "muted" not in t]
    assert len(players) >= 6
    assert all(re.search(r"\bcontrols\b", t) for t in players)
    assert 'class="max-w-full max-h-[60vh]"' in QC
    assert 'class="max-w-full max-h-full"' in QC
