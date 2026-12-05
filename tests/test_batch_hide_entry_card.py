"""识别结果出来后顶部“错题录入”卡片隐藏（2026-12-05 19:40 Tristan 定）。

- 本批新卡展示区出现时（renderSubjectList 真渲染出本批卡），页面顶部
  那张“错题录入”卡片（孩子/科目选择 + 选择图片/拍照两个按钮 + 提示
  文字）隐藏；只留本批识别概况、只看错题开关、全选+录入/取消录入
  按钮、题卡列表。
- 点取消录入或录入完成回到录入首页时，错题录入卡片再出现。
- 预览/识别进度/报错反馈时卡片留着（只认本批新卡展示区，不认
  _showEntryResults 展开的反馈区），用户还能重选图。
- 录入卡本身不动：孩子/科目选择框、两个录入按钮、提示文字都在，
  只是显隐；上一批的只看错题/全选/去重勾选/取消录入都不动。
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("\nfunction ", i + 1)
    k = HTML.find("\nasync function ", i + 1)
    ends = [x for x in (j, k) if x >= 0]
    return HTML[i:min(ends)] if ends else HTML[i:]


def test_entry_card_has_id_and_content_unchanged():
    """顶部录入卡有 id 供显隐控制；孩子/科目选择、两个录入按钮、提示文字都在，只是藏起来不是删掉。"""
    assert 'id="entry-card"' in HTML
    card = HTML.split('id="entry-card"')[1].split('id="entry-preview"')[0]
    assert "选择图片录入错题" in card
    assert "拍照录入错题" in card
    assert 'id="entry-profile"' in card
    assert 'id="entry-subject"' in card
    assert "先选孩子和科目" in card


def test_visibility_helper_derives_from_batch_view():
    """updateEntryCardVisibility：不传参时按本批视图推导（有本批=藏，无本批=显）；显式传参直接按传的来。"""
    fn = _fn("updateEntryCardVisibility")
    assert "$('entry-card')" in fn
    assert "lastBatchIds" in fn
    assert "style.display" in fn
    assert "'none'" in fn and "'block'" in fn


def test_batch_rendered_hides_entry_card():
    """本批卡真渲染出来时藏卡；没本批卡可渲染时显卡。"""
    bar = _fn("renderSubjectList")
    assert "updateEntryCardVisibility(false)" in bar
    assert "updateEntryCardVisibility(true)" in bar


def test_load_home_restores_visibility_by_batch_view():
    """回首页（loadHome）时按本批视图推导显隐：取消/录入完成已清本批视图→显卡；带着本批结果回首页→仍藏卡。"""
    fn = _fn("loadHome")
    assert "updateEntryCardVisibility()" in fn


def test_feedback_only_keeps_entry_card():
    """预览/识别进度/报错只展开反馈区（_showEntryResults），不碰录入卡显隐：卡片留着，用户还能重选图。"""
    fn = _fn("_showEntryResults")
    assert "entry-card" not in fn
    assert "updateEntryCardVisibility" not in fn


def test_cancel_and_confirm_return_home_with_card_back():
    """取消录入 / 录入完成都清本批视图、回错题录入首页（loadHome 会把卡显回来）。"""
    cancel = _fn("cancelBatchEntry")
    assert "clearBatchView" in cancel
    assert "show('home')" in cancel
    assert "loadHome()" in cancel
    confirm = _fn("confirmSelected")
    assert "clearBatchView" in confirm
    assert "loadHome()" in confirm


def test_previous_batch_controls_untouched():
    """上一批的控件不动：只看错题开关、全选、取消录入、录入勾选的题。"""
    assert "只看错题" in HTML
    assert 'id="batch-select-all"' in HTML
    assert "取消录入" in HTML
    assert "录入这道题" in HTML


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout
