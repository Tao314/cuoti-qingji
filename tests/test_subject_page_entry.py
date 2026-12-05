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
    """侧栏学科入口是一个「学科 ▾」下拉（2026-12-04 18:32 Tristan 定，照孩子
    下拉同一套做法：a 按钮 + fixed 菜单 #subject-nav），点开列各科，点一科
    进学科页；不再是每科一行。2026-12-04 18:33：学科 ▾ 紧挨着孩子选择放。"""
    html = _html()
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="subject-drop-btn"' in nav
    assert "学科 ▾" in nav
    assert 'onclick="toggleSubjectDrop(event)"' in nav
    assert 'id="subject-nav-list"' not in nav
    assert '<div class="sub">学科</div>' not in nav
    # 学科 ▾ 紧挨着孩子选择：两者之间没有别的入口/分组标题
    # （between 末尾的 1 个 <a 是学科按钮自己的开头）
    between = nav.split('id="profile-btn"')[1].split('id="subject-drop-btn"')[0]
    assert between.count("<a") == 1 and 'class="sub"' not in between
    # renderSubjectNav 只写 fixed 菜单，不再写行内列表
    seg = html.split("function renderSubjectNav")[1][:400]
    assert "subject-nav-list" not in seg
    assert "$('subject-nav').innerHTML" in seg


def test_home_subject_cards_have_enter_affordance():
    """首页各科卡片行带“进入 ›”，标题说明点一行进学科页。"""
    html = _html()
    assert "点一行进学科页" in html
    assert "进入 ›" in html
    assert "showSubject('" in html
    assert 'id="subject-cards"' in html


def test_load_home_survives_stats_or_today_failure():
    """stats 或 today 任一挂了，入口卡片也不能丢：分开 catch，按 curSubjects 列。"""
    html = _html()
    seg = html.split("async function loadHome")[1].split("async function loadSubject")[0]
    assert ".catch(()=>null)" in seg or "catch(()=>null)" in seg
    assert "curSubjects.map" in seg
    assert "Promise.all([api(`/api/stats" in seg
    # 不再是裸 Promise.all：一个挂了就全丢
    assert "Promise.all([api(`/api/stats?profile=${pid}`),api(`/api/today?profile=${pid}`)])" not in seg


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
