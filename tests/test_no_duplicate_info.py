"""信息不要重复显示（2026-12-05 23:24 Tristan 定，原则）：

错题系统里任何信息只显示一次——页面标题、孩子名字/科目、统计数字、
提示文字，同一信息不许在同一页出现两次以上。
"""
import re
from pathlib import Path

HTML = (Path(__file__).parent.parent / "static" / "index.html").read_text(encoding="utf-8")


def test_page_big_title_removed_nav_keeps_name():
    """页面大标题去掉，只留导航栏里的名字；学科页例外——学科名只在标题里出现一次。"""
    nav = HTML.split("<nav>")[1].split("</nav>")[0]
    for item in ("错题录入", "错题重做", "错题管理", "设置中心"):
        assert item in nav, item
    # 主页面不再设大标题；学科页仍用标题显示学科名（导航里没有学科页）
    assert "setTitle('')" in HTML
    assert "setTitle(sub)" in HTML
    assert "setTitle('错题管理')" not in HTML
    assert "setTitle('错题详情')" not in HTML
    # 初始顶栏隐藏、标题为空，不留“首页总览”这种旧文案
    assert "首页总览" not in HTML
    assert '<h2 id="page-title"></h2>' in HTML


def test_entry_card_has_no_repeated_title():
    """录入卡片里的“错题录入”标题去掉（导航栏里已有）。"""
    card = HTML.split('id="entry-card"')[1].split('id="entry-preview"')[0]
    assert "错题录入</h3>" not in card


def test_preview_card_has_no_repeated_child_subject():
    """预览卡里不再有“孩子 · 科目”标题行（上方选择框里已有）。"""
    seg = HTML.split("function showEntryPreview")[1].split("function cancelEntryPreview")[0]
    assert "${esc(entryChildName())} · ${esc(curSubject)}" not in seg


def test_review_meta_cleared_when_round_ends():
    """2026-12-05 23:41 到期概念去掉：标题旁的 review-meta（已完成/待复习道数）
    整个去掉，不再清它——结束语里只写本次的完成数。"""
    assert 'id="review-meta"' not in HTML
    assert "$('review-meta')" not in HTML


def test_subject_remind_has_no_repeated_due_count():
    """学科页“今日复习提醒”不再重复统计卡里的待复习道数，只留提醒本身。"""
    m = re.search(r"\$\('m-remind'\)\.textContent=.*?\n", HTML)
    assert m, "m-remind assignment missing"
    assert "${bs.due}" not in m.group(0)  # 道数只在统计卡里，提醒句不再插数字


def test_detail_page_keeps_its_own_heading():
    """详情页自己的标题（详情 · 第 N 题）+ 返回按钮留着，那是详情页唯一的标题。"""
    assert "详情 · 第 ${d.id} 题" in HTML
    assert "← 返回错题管理" in HTML
