"""“＋ 添加错题”按钮只在学科页出现。

Tristan（2026-12-02 22:38）真机报：工具区（错题重练、错题分析、举一反三、
学习计划、待审校）和家长区（系统设置）页面右上角都有“＋ 添加错题”按钮，
这个没用。随后明确：按钮只在学科区出现——首页右上角的也去掉，学科页是
唯一入口（一个功能只有一个入口）。

根因：顶栏只有一个全局按钮，所有页面共用，之前没有任何页面切换逻辑管它。
修法：按钮初始隐藏；showSubject() 显示，show()（首页/工具区/家长区）隐藏。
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


def test_only_one_add_button_and_hidden_by_default():
    assert HTML.count('id="btn-add"') == 1, "添加按钮全站只能有一个"
    m = re.search(r'<button[^>]*id="btn-add"[^>]*>', HTML)
    assert m and 'display:none' in m.group(0), \
        "按钮初始必须是隐藏的（首页是默认页，首页不留添加按钮）"


def test_show_subject_shows_add_button():
    body = _fn("showSubject")
    assert "setAddBtn(true)" in body, "进学科页要显示添加按钮"


def test_show_hides_add_button_for_home_tools_and_settings():
    body = _fn("show")
    assert "setAddBtn(false)" in body, \
        "show() 管首页/工具区/家长区各页，必须隐藏添加按钮"
    # show() 里不能有显示按钮的调用：首页、重练、分析、变式、计划、待审校、设置都不留
    assert "setAddBtn(true)" not in body


def test_set_add_btn_toggles_display():
    body = _fn("setAddBtn")
    assert "btn-add" in body and "style.display" in body, \
        "setAddBtn 必须按开关改按钮的 display"


def test_single_question_upload_hint():
    # Tristan（2026-12-03 20:26）定：恢复切图。提示改成
    # “一张图可含多道题，AI 先切题再逐题识别”，按钮旁、空列表引导、上传进行中
    # 卡片三处统一；提示只引导、不拒收，多文件仍逐个上传。
    assert "一张图可含多道题，AI 先切题再逐题识别" in HTML
    assert "每次只传一道题" not in HTML and "一张图一道题" not in HTML
    m = re.search(r'<span[^>]*id="btn-add-hint"[^>]*>(.*?)</span>', HTML)
    assert m and "一张图可含多道题，AI 先切题再逐题识别" in m.group(1), \
        "学科页添加按钮旁的提示必须写一张图可含多道题、先切题"
    body = _fn("upload")
    assert "一张图可含多道题" in body, "上传进行中的提示也要写先切题"
    # 2026-12-04 修串行卡顿：多文件两路并行传（上限 2），不拒收；提示只是引导
    assert "Promise.all([uploadOne(),uploadOne()])" in body, \
        "多文件仍不拒收，改两路并行上传"
