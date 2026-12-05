"""手机端响应式：390px 视口下侧边栏不溢出、导航横滑不切字。

根因（2026-12-02 Tristan 真机报）：旧 720px 媒体查询里 nav 是 flex 横排，
但 #subject-nav 是块级 div，学科链接仍竖排堆叠，首页链接被拉伸成高块；
孩子档案/当前用户各占一行堆在绿区。修法：断点改 768px，档案/用户并排一行。
2026-12-04：科目收进“科目”下拉（#subject-nav 是 fixed 定位的下拉菜单，
不再是 nav 里的直接 flex 项），顶栏只留主入口。
2026-12-04：顶栏第一排标题左、用户名+登出右端居中对齐；孩子档案选择器
进导航行、放在科目▾左侧（.aside-meta 已删）。
2026-12-04 一期：科目▾退出全局导航（JS 保留供学科页内部用），手机端取消
常驻侧栏改底部固定导航（总览 / 错题重练 / 管理中心），孩子选择放顶栏。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))


def _css():
    html = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()
    m = re.search(r"<style>(.*?)</style>", html, re.S)
    assert m, "no <style> block"
    return html, m.group(1)


def _mobile_block(css):
    i = css.find("@media(max-width:768px)")
    assert i >= 0, "missing @media(max-width:768px)"
    return css[i:]  # 媒体查询在 <style> 末尾


def test_mobile_breakpoint_is_768():
    _, css = _css()
    assert "@media(max-width:768px)" in css
    assert "@media(max-width:720px)" not in css, "old 720px breakpoint left behind"


def test_mobile_nav_is_top_sidebar_not_bottom_bar():
    """2026-12-04 一期改主意：底部导航撤掉，手机端恢复一期之前的顶部导航——
    侧栏在顶部显示、横向滚动；HTML/CSS 里不再有底部导航。"""
    html, css = _css()
    assert "bottom-nav" not in html
    assert "bottom-nav" not in css
    block = _mobile_block(css)
    compact = block.replace(" ", "").replace("\n", "")
    assert "aside{display:none}" not in compact
    assert "aside{width:100%;height:auto;position:static" in compact
    assert "main{padding:12px;" in compact
    # 切页时侧栏高亮跟着走（show 里同步 .on）
    assert "querySelectorAll('aside a')" in html


def test_topbar_first_row_user_right_aligned():
    """顶栏第一排（2026-12-04）：标题在左、用户名+登出在右端，上下居中对齐。
    2026-12-04 一期改主意：底部导航撤掉，孩子选择回到侧栏导航里（点得开，
    菜单不再被 display:none 的祖先藏住）。"""
    html, css = _css()
    assert 'class="aside-head"' in html
    assert 'class="aside-user"' in html
    compact = css.replace(" ", "").replace("\n", "")
    assert ".aside-head{display:flex;align-items:center;justify-content:space-between" in compact
    # 用户名+登出在 .aside-head 内（标题同一排、右端），不在导航/页面主体里
    head = html.split('class="aside-head"')[1].split("</nav>")[0]
    assert 'id="me-name"' in head and "logout()" in head
    # 孩子选择器在首页错题录入页（原生 select，2026-12-05 17:26 最终定），
    # 不在侧栏 nav 里
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="profile-btn"' not in nav
    assert 'id="entry-profile"' in html
    assert '<select id="profile"' not in html
    assert 'select#profile' not in css
    # 学科 ▾ 在导航里了（2026-12-04 18:32：照孩子下拉同一套做法），紧挨着孩子选择
    # 2026-12-05 Tristan 定：主菜单去掉学科，侧栏不再有「学科 ▾」按钮；
    # 学科页本身保留，从首页各科卡片进。
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    # 没有顶栏孩子按钮了（底部导航撤掉时一起撤掉），孩子选择只在侧栏
    assert 'id="mobile-profile-btn"' not in html
    # 孩子菜单和科目菜单同一套 .nav-drop-menu
    assert 'id="profile-nav" class="nav-drop-menu"' in html
    assert "toggleProfileDrop" in html and "selectProfile" in html


def test_mobile_grids_and_no_horizontal_overflow():
    _, css = _css()
    block = _mobile_block(css)
    compact = block.replace(" ", "")
    assert ".grid4{grid-template-columns:repeat(2,1fr)}" in compact
    assert ".grid2{grid-template-columns:1fr}" in compact
    assert "overflow-x:hidden" in block
    assert "button.add" not in compact  # 绿大按钮已删（2026-12-04），不留它的样式
    assert ".topbar>div{flex-wrap:wrap" in compact  # 顶栏入口按钮换行，不横向溢出


def test_desktop_sidebar_unchanged():
    _, css = _css()
    desktop = css.split("@media")[0]
    assert "aside{width:216px" in desktop.replace(" ", "")
    assert "height:100vh" in desktop


def test_subject_dropdown_menu():
    """2026-12-05 Tristan 定：主菜单去掉学科——侧栏不再有「学科 ▾」按钮；
    学科页本身保留，从首页各科卡片进。科目下拉 JS（toggleSubjectDrop /
    renderSubjectNav / loadSubject / showSubject）和 #subject-nav 菜单容器
    留着，供学科页内部调用，不删死。"""
    html, css = _css()
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    assert "学科 ▾" not in nav
    assert 'onclick="toggleSubjectDrop(event)"' not in nav
    for fn in ("function toggleSubjectDrop", "function renderSubjectNav",
               "function loadSubject", "function showSubject"):
        assert fn in html, fn
    assert 'id="subject-nav" class="nav-drop-menu"' in html
    assert 'id="profile-nav" class="nav-drop-menu"' in html
    assert ".nav-drop-menu{position:fixed" in css.replace(" ", "")
    # 首页是错题录入页，不再有各科卡片；学科页从内部调用进
    assert "showSubject('" in html
    assert "subject-cards" not in html


def test_title_goes_home_no_home_nav_link():
    """2026-12-04 Tristan 定：点标题回首页；用户名边上不带「管理员」字样。
    2026-12-05 17:26 Tristan 最终定：主菜单第一项就是错题录入（home 入口），
    点标题「学霸错题本」回错题录入页；标题在手机端顶栏里也一样点得进。"""
    html, css = _css()
    assert 'data-page="home"' in html.split("<nav>")[1].split("</nav>")[0]  # 错题录入是主菜单第一项
    assert "学习总览" not in html.split("<nav>")[1].split("</nav>")[0]
    assert "show('home')" in html  # 标题 onclick 回首页
    assert 'onclick="show(\'home\')"' in html
    assert "学霸错题本" in html
    assert ".aside-head h1{margin:0;cursor:pointer}" in css
    assert "$('me-name').textContent=me.username;" in html
    assert "me.username+'（'" not in html


def test_subject_entry_buttons_same_row_and_ghost_sm():
    """2026-12-04 Tristan 定：学科页四个录入按钮和学科名同一排（学科名左、
    按钮右、上下居中），手机端放不下自动换行不溢出；按钮按全站统一规范走
    次按钮 ghost 样式，两个同尺寸（.sm 32px，密集行小按钮）、同圆角、
    同字号、同间距，不再是浅灰大块。"""
    html, css = _css()
    compact = css.replace(" ", "")
    # 顶栏同一行：学科名左、按钮组右、上下居中、可换行
    assert ".topbar{display:flex" in compact
    assert "align-items:center" in compact
    assert "justify-content:space-between" in compact
    assert ".topbar-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end}" in compact
    assert 'class="topbar-actions"' in html
    # 两个按钮都在顶栏按钮组里、统一 ghost sm（2026-12-05 只留上传图片、拍照）
    for bid in ("btn-upload", "btn-camera"):
        assert f'class="ghost sm" id="{bid}"' in html
    assert html.count('class="ghost sm" id="btn-') == 2
    # 手机端按钮组可换行，不横向溢出
    assert ".topbar>div{flex-wrap:wrap" in compact
