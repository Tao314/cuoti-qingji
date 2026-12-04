"""手机端响应式：390px 视口下侧边栏不溢出、导航横滑不切字。

根因（2026-12-02 Tristan 真机报）：旧 720px 媒体查询里 nav 是 flex 横排，
但 #subject-nav 是块级 div，学科链接仍竖排堆叠，首页链接被拉伸成高块；
孩子档案/当前用户各占一行堆在绿区。修法：断点改 768px，档案/用户并排一行。
2026-12-04：科目收进“科目”下拉（#subject-nav 是 fixed 定位的下拉菜单，
不再是 nav 里的直接 flex 项），顶栏只留主入口。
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


def test_mobile_nav_is_one_horizontal_scroll_row():
    _, css = _css()
    block = _mobile_block(css)
    assert "aside nav{display:flex" in block.replace(" ", "").replace("\n", "") or \
        re.search(r"aside nav\{[^}]*display:flex", block)
    assert "overflow-x:auto" in block
    assert "#subject-nav{display:contents}" not in block.replace(" ", "")
    assert "white-space:nowrap" in block
    assert "flex:0 0 auto" in block


def test_mobile_profile_and_user_share_one_row():
    html, css = _css()
    assert 'class="aside-meta"' in html, "profile/user must be wrapped in .aside-meta"
    block = _mobile_block(css)
    assert ".aside-meta{display:flex" in block.replace(" ", "")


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
    """科目下拉：导航里只有一个“科目”入口（subject-drop-btn），学科链接收进
    #subject-nav 下拉菜单（fixed 定位，不被横滑导航裁掉）；菜单里的链接仍是
    showSubject 动态生成，不写死科目。"""
    html, css = _css()
    assert 'id="subject-drop-btn"' in html
    assert 'toggleSubjectDrop' in html
    assert 'id="subject-nav" class="nav-drop-menu"' in html
    assert ".nav-drop-menu{position:fixed" in css.replace(" ", "")
    assert "showSubject(" in html
