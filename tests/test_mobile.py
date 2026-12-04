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


def test_mobile_nav_is_bottom_bar_not_sidebar():
    """2026-12-04 一期：手机端取消常驻侧栏，改底部固定导航（最多 4 个入口，
    这里 3 个：总览 / 错题重练 / 管理中心）；主区底部留出安全间距，别挡内容。"""
    _, css = _css()
    block = _mobile_block(css)
    compact = block.replace(" ", "").replace("\n", "")
    assert "aside{display:none}" in compact
    assert "#bottom-nav{display:flex" in compact
    assert "position:fixed" in block
    assert "bottom:0" in compact
    # 主区底部留空 ≥ 底部导航高度，不挡内容和按钮
    assert "main{padding:12px12px84px" in compact
    # 底部导航最多 4 个入口
    html, _ = _css()
    i = html.index('id="bottom-nav"')
    nav = html[i:html.index("</nav>", i)]
    assert nav.count("<a ") <= 4
    assert nav.count("<a ") == 3
    for page in ('show(\'home\')', 'show(\'review\')', 'show(\'settings\')'):
        assert page in nav, page
    # 桌面端底部导航不显示
    desktop = css.split("@media")[0]
    assert "#bottom-nav{display:none}" in desktop.replace(" ", "")
    # 切页时底部导航高亮跟着走（show 里同步 .on）
    assert "querySelectorAll('#bottom-nav a')" in html


def test_topbar_first_row_user_right_aligned():
    """顶栏第一排（2026-12-04）：标题在左、用户名+登出在右端，上下居中对齐。
    2026-12-04 一期：孩子档案选择器仍在侧栏导航顶部；科目▾退出全局导航，
    手机端孩子选择放顶栏（#mobile-profile-btn，桌面端隐藏）。"""
    html, css = _css()
    assert 'class="aside-head"' in html
    assert 'class="aside-user"' in html
    compact = css.replace(" ", "").replace("\n", "")
    assert ".aside-head{display:flex;align-items:center;justify-content:space-between" in compact
    # 用户名+登出在 .aside-head 内（标题同一排、右端），不在导航/页面主体里
    head = html.split('class="aside-head"')[1].split("</nav>")[0]
    assert 'id="me-name"' in head and "logout()" in head
    # 孩子选择器在侧栏 nav 内（自定义下拉 a 按钮 + fixed 菜单），不再是原生 select
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="profile-btn"' in nav
    assert '<select id="profile"' not in html
    assert 'select#profile' not in css
    # 科目▾不在导航里了（退出全局导航），但菜单容器和 JS 函数留着供学科页内部用
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    # 手机端孩子选择放顶栏：按钮在顶栏按钮组里，桌面端隐藏、手机端才显示
    assert 'id="mobile-profile-btn"' in html
    assert 'class="topbar-actions"' in html
    tb = html.split('class="topbar-actions"')[1].split("</div>")[0]
    assert 'id="mobile-profile-btn"' in tb
    assert "#mobile-profile-btn{display:none}" in css.replace(" ", "")
    block = _mobile_block(css)
    assert "#mobile-profile-btn{display:inline-flex}" in block.replace(" ", "")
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
    """科目下拉（2026-12-04 一期）：科目▾退出全局导航，导航里不再有科目入口；
    但下拉的 JS 一个不删（toggleSubjectDrop / renderSubjectNav / loadSubject /
    showSubject 都留着），学科页内部筛选还要用；学科页改从首页学科卡片进。"""
    html, css = _css()
    nav = html.split("<nav>")[1].split("</nav>")[0]
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    for fn in ("function toggleSubjectDrop", "function renderSubjectNav",
               "function loadSubject", "function showSubject"):
        assert fn in html, fn
    assert 'id="subject-nav" class="nav-drop-menu"' in html
    assert ".nav-drop-menu{position:fixed" in css.replace(" ", "")
    # 首页各科卡片点得进学科页
    assert "showSubject('" in html
    assert "subject-cards" in html


def test_title_goes_home_no_home_nav_link():
    """2026-12-04 Tristan 定：点标题回首页；用户名边上不带「管理员」字样。
    2026-12-04 一期：侧栏学习分组里加「学习总览」（首页）入口，标题回首页保留。"""
    html, css = _css()
    assert 'data-page="home"' in html  # 一期侧栏学习分组：学习总览
    assert "show('home')" in html  # 标题 onclick 回首页
    assert 'onclick="show(\'home\')"' in html
    assert ".aside-head h1{margin:0;cursor:pointer}" in css
    assert "$('me-name').textContent=me.username;" in html
    assert "me.username+'（'" not in html


def test_subject_entry_buttons_same_row_and_ghost_sm():
    """2026-12-04 Tristan 定：学科页四个录入按钮和学科名同一排（学科名左、
    按钮右、上下居中），手机端放不下自动换行不溢出；按钮按全站统一规范走
    次按钮 ghost 样式，四个同尺寸（.sm 32px，密集行小按钮）、同圆角、
    同字号、同间距，不再是浅灰大块。"""
    html, css = _css()
    compact = css.replace(" ", "")
    # 顶栏同一行：学科名左、按钮组右、上下居中、可换行
    assert ".topbar{display:flex" in compact
    assert "align-items:center" in compact
    assert "justify-content:space-between" in compact
    assert ".topbar-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end}" in compact
    assert 'class="topbar-actions"' in html
    # 四个按钮都在顶栏按钮组里、统一 ghost sm
    for bid in ("btn-direct-entry", "btn-paper-entry", "btn-text-entry", "btn-camera"):
        assert f'class="ghost sm" id="{bid}"' in html
    assert html.count('class="ghost sm" id="btn-') == 4
    # 手机端按钮组可换行，不横向溢出
    assert ".topbar>div{flex-wrap:wrap" in compact
