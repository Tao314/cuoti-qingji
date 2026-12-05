"""学科页不展示错题卡（2026-12-05 Tristan 最终定）。

学科页只留：学科统计（该科错题/待复习/已掌握/掌握率）、今日复习提醒、
去错题录入/错题管理的链接。录入在首页错题录入页做，本次识别的卡
（顶部识别概况 + 这次新识别的卡，按 AI 原样顺序）也在首页展示；
已入库的错题卡一律不在学科页列出，去错题管理查看。
"""
import os

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _sec():
    html = _html()
    return html.split('id="sec-subject"')[1].split('id="edit-card"')[0]


def test_subject_page_keeps_stats_reminder_and_entry():
    """学科页留下的东西：统计、复习提醒、去错题录入/错题管理的链接；
    本次录入呈现区在首页（错题录入页），不在学科页。"""
    html = _html()
    sec = _sec()
    assert 'id="m-total"' in sec and 'id="m-due"' in sec
    assert 'id="m-mastered"' in sec and 'id="m-rate"' in sec
    assert 'id="m-remind"' in sec
    assert 'id="btn-upload"' in html and 'id="btn-camera"' in html
    assert 'id="subject-feedback"' not in sec
    assert 'id="subject-list"' not in sec
    assert 'id="batch-summary"' not in sec
    home = html.split('id="sec-home"')[1].split('id="sec-subject"')[0]
    assert 'id="subject-feedback"' in home
    assert 'id="subject-list"' in home
    assert 'id="batch-summary"' in home
    assert "去错题录入" in sec and "去错题管理" in sec


def test_subject_page_shows_no_stored_card_list():
    """学科页没有已入库卡列表：没有“错题列表”标题，没有全选/一键全部录入/
    清空未确认/批量删除工具栏；没有本批视图时只显示去错题库的提示。"""
    sec = _sec()
    html = _html()
    assert "错题列表" not in sec
    assert 'id="only-wrong"' not in html
    assert 'id="batch-all"' not in html
    assert 'id="btn-confirm-all-unconfirmed"' not in html
    assert 'id="btn-clear-unconfirmed"' not in html
    assert 'id="batch-del-btn"' not in html
    # 无本批视图的提示在 renderSubjectList 里
    lst = html.split("function renderSubjectList()")[1].split("function qStatusLabel")[0]
    assert "去错题库查看全部" in lst
    assert "show('manage')" in lst


def test_stored_cards_go_to_manage_page():
    """已入库的卡去错题库看：管理页还在（总览 + 列表），本批视图的
    “去错题库查看全部”进的就是它；2026-12-05 17:37：待确认入口已取消。"""
    html = _html()
    assert 'id="sec-manage"' in html
    assert 'id="mg-list"' in html
    assert "mgOpenCard('total')" in html
    assert "mgOpenCard('pending')" not in html
    assert "function loadManage" in html
    assert "去错题库查看全部" in html


def test_batch_view_still_renders_new_cards_in_ai_order():
    """录入后的新卡呈现没被一起撤掉：本批视图按 lastBatchIds 顺序渲染，
    顶部有识别概况（总计识别 N 题、做错了/正确/没做/题库内相同题目）。"""
    html = _html()
    assert "lastBatchIds" in html
    assert "function setBatchView" in html
    assert "function batchSummaryHtml" in html
    assert "本次识别概况" in html
    lst = html.split("function renderSubjectList()")[1].split("function qStatusLabel")[0]
    assert "lastBatchIds.map(id=>subjectQs.find" in lst
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in lst
