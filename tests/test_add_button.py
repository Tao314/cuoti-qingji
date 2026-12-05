"""“＋ 添加错题”绿按钮已删（2026-12-04 Tristan 定）。

只留两个录入入口（2026-12-05 Tristan 定）：上传图片、拍照录入（拍照只移动端）。
按钮本身删掉，上传/切题流程保留（upload()、切题卡片、人工框选不动）。
录入入口仍只在学科页出现：showSubject() 显示，show()（首页/工具区/家长区）隐藏。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("{", i)
    depth, k = 0, j
    while k < len(HTML):
        if HTML[k] == "{":
            depth += 1
        elif HTML[k] == "}":
            depth -= 1
            if depth == 0:
                return HTML[j + 1:k]
        k += 1
    raise AssertionError(f"函数 {name} 大括号不配对")


def test_add_button_removed_two_entries_remain():
    assert "＋ 添加错题" not in HTML, "绿大按钮已删"
    assert 'id="btn-add"' not in HTML
    assert 'id="btn-add-hint"' not in HTML
    for frag in ("btn-upload", "btn-camera", "上传图片", "拍照录入"):
        assert frag in HTML, f"missing entry: {frag}"
    for frag in ("btn-direct-entry", "btn-paper-entry", "btn-text-entry"):
        assert frag not in HTML, f"removed entry still present: {frag}"


def test_show_subject_shows_entries():
    # 2026-12-05 17:26 最终定：录入只在首页错题录入页，学科页不再有录入入口
    body = _fn("showSubject")
    assert "setAddBtn(false)" in body, "进学科页要隐藏录入入口，录入回首页"


def test_show_hides_entries_for_home_tools_and_settings():
    body = _fn("show")
    assert "setAddBtn(false)" in body, \
        "show() 管首页/工具区/家长区各页，必须隐藏录入入口"
    # show() 里不能有显示入口的调用：首页、重练、分析、变式、计划、待审校、设置都不留
    assert "setAddBtn(true)" not in body


def test_set_add_btn_toggles_entries_display():
    body = _fn("setAddBtn")
    for frag in ("btn-upload", "btn-camera"):
        assert frag in body, f"setAddBtn 必须管 {frag}"
    assert "style.display" in body, "setAddBtn 必须按开关改按钮的 display"
    assert "btn-add" not in body, "绿按钮已删，setAddBtn 不应再管它"


def test_single_question_upload_hint():
    # Tristan（2026-12-03 20:26）定：恢复切图。提示
    # “一张图可含多道题，AI 先切题再逐题识别”留在上传进行中卡片里；
    # 提示只引导、不拒收，多文件仍逐个上传。
    assert "一张图可含多道题，AI 先切题再逐题识别" in HTML
    assert "每次只传一道题" not in HTML and "一张图一道题" not in HTML
    body = _fn("upload")
    assert "一张图可含多道题" in body, "上传进行中的提示也要写先切题"
    # 2026-12-04 修串行卡顿：多文件两路并行传（上限 2），不拒收；提示只是引导
    assert "Promise.all([uploadOne(),uploadOne()])" in body, \
        "多文件仍不拒收，改两路并行上传"
