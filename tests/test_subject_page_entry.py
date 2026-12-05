"""学科页入口（2026-12-04 Tristan 报“学科页也没了”）。

根因：一期撤掉导航科目▾后，学科页唯一入口是首页“各科统计”里的统计行——
行上没有任何可点的样子，手机上 title 也看不见，等于没入口；且 loadHome 用
Promise.all([stats, today])，任一接口挂了卡片就停在“加载中…”，入口一起丢。
修法：① 侧栏加回“学科”分组，每科一行直接进学科页（不是下拉）；
② 首页卡片行加“进入 ›”，标题注明“点一行进学科页”；
③ loadHome 里 stats/today 分开 catch，卡片按孩子自己的学科（curSubjects）
列，stats 没回来也照样能进。
"""
import os

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def test_sidebar_has_subject_group_entries():
    """2026-12-05 Tristan 定：主菜单去掉学科，侧栏不再有「学科 ▾」下拉；
    学科页本身保留，唯一入口是首页「各科统计」卡片行（点一行进学科页）。
    renderSubjectNav 只写 fixed 菜单，不再写行内列表。"""
    html = _html()
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    assert "学科 ▾" not in nav
    assert 'onclick="toggleSubjectDrop(event)"' not in nav
    assert 'id="subject-nav-list"' not in nav
    assert '<div class="sub">学科</div>' not in nav
    # renderSubjectNav 只写 fixed 菜单，不再写行内列表
    seg = html.split("function renderSubjectNav")[1][:400]
    assert "subject-nav-list" not in seg
    assert "$('subject-nav').innerHTML" in seg


def test_home_subject_cards_have_enter_affordance():
    """2026-12-05 17:26 最终定：首页就是错题录入页，不再有各科卡片；
    录入入口是选孩子/选科目 + 选择图片录入错题/拍照录入错题两个按钮。"""
    html = _html()
    assert 'id="subject-cards"' not in html
    assert 'id="entry-profile"' in html
    assert 'id="entry-subject"' in html
    assert "选择图片录入错题" in html
    assert "拍照录入错题" in html


def test_load_home_survives_stats_or_today_failure():
    """2026-12-05 17:26 最终定：首页就是错题录入页，不拉 stats/today，
    统计失败不可能把录入入口带走；只填孩子/科目选择框和本次识别展示头。"""
    html = _html()
    seg = html.split("async function loadHome")[1].split("async function loadSubject")[0]
    assert "/api/stats" not in seg and "/api/today" not in seg
    assert "entry-profile" in seg and "entry-subject" in seg


def test_subject_page_section_intact():
    """学科页本身完整：学科统计、录入按钮、题卡列表都在。"""
    html = _html()
    assert 'id="sec-subject"' in html
    assert 'id="subject-list"' in html
    assert 'id="btn-upload"' in html
    assert 'id="btn-camera"' in html
    assert 'id="btn-direct-entry"' not in html
    assert 'id="btn-paper-entry"' not in html
    assert 'id="btn-text-entry"' not in html
    assert "function showSubject" in html
    assert "function loadSubject" in html
