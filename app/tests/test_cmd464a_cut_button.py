"""project_detail の「カット追跡」はパンくずと同じ行の右端 — subtask_464a (cmd_464)"""
import os
import re

PATH = os.path.join(os.path.dirname(__file__), "..", "templates", "project_detail.html")


def _html():
    with open(PATH, encoding="utf-8") as f:
        return f.read()


def test_button_shares_the_breadcrumb_row():
    assert re.search(r'<div class="flow-root mb-4">\s*<a id="btn-cut-view"[^>]*>[^<]*</a>\s*<nav ', _html())


def test_header_has_no_row_for_the_button():
    header = _html().split("<!-- Header -->")[1].split("<!-- Project Summary Card")[0]
    assert "btn-cut-view" not in header


def test_button_floats_right_and_does_not_wrap():
    button = re.search(r'<a id="btn-cut-view"[^>]*>', _html()).group(0)
    assert "float-right" in button and "whitespace-nowrap" in button
