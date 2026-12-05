"""界面一期（2026-12-04 Tristan 定，按 ChatGPT 评审方案第一期）：

1. 侧栏重构：桌面端保留左侧深绿侧栏，顶部标题（点回首页）；
   2026-12-05 17:26 Tristan 最终定：主菜单只留四项——错题录入、错题重做、
   错题管理、设置中心，不分组。登录后首页就是错题录入，孩子选择在录入页
   里选，不在菜单里。科目▾退出全局导航，学科页本身保留；科目下拉
   JS 不删，学科页内部筛选还要用。
2. 手机底部导航：手机端取消常驻侧栏，改底部固定导航，最多 4 个入口
   （总览 / 错题重做 / 设置中心），孩子选择放录入页；主区底部留安全间距。
3. 设置中心分区：系统设置二级菜单按四个区排——孩子与学习档案、学习规则
   与分类、AI 与识别配置、系统与账户；只改分区和顺序，不改功能、不改权限。
前端静态检查（与 test_mobile.py 同类做法）；后端逻辑不动。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _css():
    m = re.search(r"<style>(.*?)</style>", HTML, re.S)
    assert m, "no <style> block"
    return m.group(1)


def _mobile_block(css):
    i = css.find("@media(max-width:768px)")
    assert i >= 0, "missing @media(max-width:768px)"
    return css[i:]


def _aside_nav():
    return HTML.split("<nav>")[1].split("</nav>")[0]


def _settings_menu():
    i = HTML.index('id="settings-menu"')
    return HTML[i:HTML.index('id="settings-back"')]


# ---------- 1. 侧栏重构 ----------

def test_sidebar_groups_and_entries():
    """主菜单只留四项不分组：错题录入、错题重做、错题管理、设置中心；
    孩子选择在录入页，不在菜单里；标题点回首页（即错题录入页）；
    科目▾、学习总览不在导航里。2026-12-05 17:26 Tristan 最终定。"""
    nav = _aside_nav()
    assert 'data-page="home"' in nav and "错题录入" in nav
    assert 'data-page="review"' in nav and "错题重做" in nav
    assert 'data-page="manage"' in nav and "错题管理" in nav
    assert 'data-page="settings"' in nav and "设置中心" in nav
    assert nav.index("错题录入") < nav.index("错题重做")
    assert nav.index("错题重做") < nav.index("错题管理")
    assert nav.index("错题管理") < nav.index("设置中心")
    assert 'class="sub"' not in nav  # 不分组
    assert 'id="profile-btn"' not in nav and "孩子 ▾" not in nav
    assert "学习总览" not in nav
    assert "管理中心" not in nav and "系统设置" not in nav
    # 2026-12-05 Tristan 定：主菜单去掉学科，侧栏不再有「学科 ▾」按钮。
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    assert "学科 ▾" not in nav
    assert "工具" not in nav and "家长" not in nav  # 旧分组名已换掉


def test_desktop_sidebar_kept():
    """桌面端仍是左侧深绿侧栏（216px、100vh、深绿底），只改分组不改外观。"""
    css = _css()
    desktop = css.split("@media")[0]
    compact = desktop.replace(" ", "")
    assert "aside{width:216px" in compact
    assert "background:#14532d" in compact
    assert "height:100vh" in desktop


def test_subject_js_kept_for_in_page_filter():
    """科目下拉 JS 不删死：toggleSubjectDrop / renderSubjectNav / loadSubject /
    showSubject 都在，学科页内部筛选还要用；学科页 section 也在。"""
    for fn in ("function toggleSubjectDrop", "function renderSubjectNav",
               "function loadSubject", "function showSubject",
               "function closeSubjectDrop"):
        assert fn in HTML, fn
    assert 'id="sec-subject"' in HTML
    assert 'id="subject-nav" class="nav-drop-menu"' in HTML


def test_home_is_entry_page():
    """首页就是错题录入页：选孩子、选科目，两个按钮——选择图片录入错题、
    拍照录入错题；预览区、结果区都在首页。2026-12-05 17:26 Tristan 最终定。"""
    home = HTML.split('id="sec-home"')[1].split('id="sec-subject"')[0]
    assert 'id="entry-profile"' in home and 'id="entry-subject"' in home
    assert "选择图片录入错题" in home and "拍照录入错题" in home
    assert 'id="entry-preview"' in home and 'id="entry-results"' in home
    assert 'id="batch-summary"' in home and 'id="subject-list"' in home
    js = HTML[HTML.index("async function loadHome()"):]
    js = js[:js.index("function ", 10)]
    assert "entry-profile" in js and "entry-subject" in js
    assert "subject-cards" not in HTML and "home-due" not in HTML


# ---------- 2. 手机顶部导航（2026-12-04 一期改主意：底部导航撤掉） ----------

def test_mobile_no_bottom_nav():
    """底部导航已撤掉：HTML 里没有 #bottom-nav，CSS 里也没有相关规则。"""
    assert "bottom-nav" not in HTML
    assert "bottom-nav" not in _css()


def test_mobile_sidebar_visible_top_nav():
    """手机端恢复一期之前的顶部导航：侧栏在顶部显示（横向滚动）、主区正常
    padding、不留底部导航的空位；主菜单四项和设置中心分区保留不动。"""
    css = _css()
    block = _mobile_block(css)
    compact = block.replace(" ", "").replace("\n", "")
    assert "aside{display:none}" not in compact
    assert "aside{width:100%;height:auto;position:static" in compact
    assert "asidenav{display:flex" in compact
    assert "main{padding:12px;" in compact
    # 主菜单四项还在：错题录入、错题重做、错题管理、设置中心
    assert "错题录入" in HTML and "错题重做" in HTML and "错题管理" in HTML and "设置中心" in HTML
    assert "学习总览" not in _aside_nav()


def test_entry_page_child_selector():
    """孩子选择在录入页（2026-12-05 17:26 最终定）：首页有孩子选择框，
    切孩子走 selectEntryProfile；侧栏导航里不再有孩子下拉按钮；
    科目下拉 JS 留着供内部调用。"""
    css = _css()
    block = _mobile_block(css)
    assert "aside{display:none}" not in block.replace(" ", "")
    nav = HTML.split("<nav>")[1].split("</nav>")[0]
    assert 'id="profile-btn"' not in nav
    assert 'id="entry-profile"' in HTML and "selectEntryProfile" in HTML
    assert "renderProfileNav" in HTML and "selectProfile" in HTML
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav


# ---------- 3. 设置中心分区 ----------

def test_settings_menu_four_groups_in_order():
    """四个区按顺序排：孩子与学习档案 → 学习规则与分类 → AI 与识别配置 →
    系统与账户；每区内容对得上。"""
    menu = _settings_menu()
    groups = ["孩子与学习档案", "学习规则与分类", "AI 与识别配置", "系统与账户"]
    for g in groups:
        assert g in menu, g
    for a, b in zip(groups, groups[1:]):
        assert menu.index(a) < menu.index(b), (a, b)
    assert menu.index("孩子与学习档案") < menu.index("孩子管理")
    assert menu.index("学习规则与分类") < menu.index("错因分类")
    assert menu.index("错因分类") < menu.index("知识点库")
    assert menu.index("知识点库") < menu.index("AI 与识别配置")
    assert menu.index("AI 与识别配置") < menu.index("LLM 设置")
    assert menu.index("LLM 设置") < menu.index("提示词设置")
    assert menu.index("提示词设置") < menu.index("测试端口")
    assert menu.index("测试端口") < menu.index("系统与账户")
    # 2026-12-05 23:01 Tristan 定：设置中心错题管理入口已撤（主菜单是唯一入口）
    assert "错题管理" not in menu
    assert menu.index("系统与账户") < menu.index("用户管理")
    assert menu.index("用户管理") < menu.index("版本")


def test_settings_menu_group_items_unchanged():
    """只改分区和顺序：入口目标、默认显隐都不变；
    回收站入口已取消（2026-12-05 17:30 Tristan 定）。
    错题管理入口已撤（2026-12-05 23:01 Tristan 定：主菜单是唯一入口）。
    用户管理 / 测试端口两项不分权限（2026-12-05 18:19 定），默认显示。"""
    menu = _settings_menu()
    for key in ("showSettingsPage('llm')", "showSettingsPage('prompts')",
                "showSettingsPage('kids')", "showSettingsPage('error-types')",
                "showSettingsPage('knowledge-points')", "showSettingsPage('users')",
                "showSettingsPage('test')", "showSettingsPage('version')"):
        assert key in menu, key
    assert "show('manage')" not in menu
    assert "错题管理" not in menu
    assert "show('trash')" not in menu and "回收站" not in menu
    # 用户管理 / 测试端口不分权限，默认显示
    for mid in ("settings-menu-users", "settings-menu-test"):
        i = HTML.index(f'id="{mid}"')
        assert 'style="display:none"' not in HTML[i:i + 80], mid
    # 分区标题是展示用的 h4，不带入口、不改 SETTINGS_PAGES
    assert 'class="settings-group"' in menu
    assert "settings-group" in _css()
