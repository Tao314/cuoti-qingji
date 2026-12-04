"""界面一期（2026-12-04 Tristan 定，按 ChatGPT 评审方案第一期）：

1. 侧栏重构：桌面端保留左侧深绿侧栏，按分组排——顶部标题（点回首页）+
   孩子选择；学习分组：错题重练；管理分组：管理中心
   （系统设置入口）。2026-12-04 Tristan 定：学习总览入口不要，侧栏不放，
   点标题「学霸错题本」进总览页（总览页本身保留）。科目▾退出全局导航，学科改各页内筛选，学科页本身保留、
   从首页学科卡片进；科目下拉 JS 不删，学科页内部筛选还要用。
2. 手机底部导航：手机端取消常驻侧栏，改底部固定导航，最多 4 个入口
   （总览 / 错题重练 / 管理中心），孩子选择放顶栏；主区底部留安全间距。
3. 管理中心分区：系统设置二级菜单按四个区排——孩子与学习档案、学习规则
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
    """侧栏分组：学习（错题重练）、管理（管理中心）；孩子选择在顶部；
    标题点回首页；科目▾不在导航里。2026-12-04 Tristan 定：学习总览入口
    不要，侧栏不放，点标题进总览页。"""
    nav = _aside_nav()
    assert 'id="profile-btn"' in nav  # 孩子选择保留在侧栏顶部
    assert nav.index('id="profile-btn"') < nav.index("学习")
    assert "学习" in nav and "管理" in nav
    assert nav.index("学习") < nav.index("错题重练")
    assert nav.index("错题重练") < nav.index("管理")
    assert nav.index("管理") < nav.index("管理中心")
    assert 'data-page="home"' not in nav and "学习总览" not in nav
    assert 'data-page="review"' in nav and "错题重练" in nav
    assert 'data-page="settings"' in nav and "管理中心" in nav
    assert "系统设置" not in nav  # 入口改叫管理中心
    assert 'id="subject-drop-btn"' in nav  # 学科 ▾ 下拉，紧挨着孩子选择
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


def test_home_subject_cards_enter_subject_page():
    """学科页从首页学科卡片进：各科卡片可点，点进对应学科页。"""
    js = HTML[HTML.index("async function loadHome()"):]
    js = js[:js.index("async function", 10)]
    assert "showSubject(" in js
    assert "subject-cards" in HTML
    assert 'onclick="showSubject(' in HTML


# ---------- 2. 手机顶部导航（2026-12-04 一期改主意：底部导航撤掉） ----------

def test_mobile_no_bottom_nav():
    """底部导航已撤掉：HTML 里没有 #bottom-nav，CSS 里也没有相关规则。"""
    assert "bottom-nav" not in HTML
    assert "bottom-nav" not in _css()


def test_mobile_sidebar_visible_top_nav():
    """手机端恢复一期之前的顶部导航：侧栏在顶部显示（横向滚动）、主区正常
    padding、不留底部导航的空位；侧栏分组和管理中心分区保留不动。"""
    css = _css()
    block = _mobile_block(css)
    compact = block.replace(" ", "").replace("\n", "")
    assert "aside{display:none}" not in compact
    assert "aside{width:100%;height:auto;position:static" in compact
    assert "asidenav{display:flex" in compact
    assert "main{padding:12px;" in compact
    # 侧栏分组还在：学习组/管理组（学习总览入口已撤，点标题进总览页）
    assert "错题重练" in HTML and "管理中心" in HTML
    assert "学习总览" not in _aside_nav()


def test_mobile_profile_dropdown_not_hidden():
    """孩子下拉点得开（2026-12-04 bug）：菜单 #profile-nav 在侧栏里，手机端
    侧栏不再 display:none，所以 fixed 菜单不会被祖先藏住；按钮在侧栏导航里，
    点开调 toggleProfileDrop，菜单里有孩子可切换。"""
    css = _css()
    block = _mobile_block(css)
    assert "aside{display:none}" not in block.replace(" ", "")
    nav = HTML.split("<nav>")[1].split("</nav>")[0]
    assert 'id="profile-btn"' in nav
    assert "toggleProfileDrop" in nav
    assert 'id="profile-nav" class="nav-drop-menu"' in HTML
    assert "renderProfileNav" in HTML and "selectProfile" in HTML
    # 学科下拉也在导航里，照孩子下拉同一套做法，紧挨着孩子选择
    assert 'id="subject-drop-btn"' in nav
    assert 'id="subject-drop"' in nav
    assert nav.index('id="profile-btn"') < nav.index('id="subject-drop-btn"')


# ---------- 3. 管理中心分区 ----------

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
    assert menu.index("系统与账户") < menu.index("回收站")
    assert menu.index("回收站") < menu.index("错题管理")
    assert menu.index("错题管理") < menu.index("用户管理")
    assert menu.index("用户管理") < menu.index("版本")


def test_settings_menu_group_items_unchanged():
    """只改分区和顺序：十个入口一个不少，入口目标、默认显隐、权限都不变。"""
    menu = _settings_menu()
    for key in ("showSettingsPage('llm')", "showSettingsPage('prompts')",
                "showSettingsPage('kids')", "showSettingsPage('error-types')",
                "showSettingsPage('knowledge-points')", "showSettingsPage('users')",
                "showSettingsPage('test')", "showSettingsPage('version')",
                "show('trash')", "show('manage')"):
        assert key in menu, key
    # 管理员才可见的三项仍默认隐藏
    for mid in ("settings-menu-users", "settings-menu-trash", "settings-menu-test"):
        i = HTML.index(f'id="{mid}"')
        assert 'style="display:none"' in HTML[i:i + 80], mid
    # 分区标题是展示用的 h4，不带入口、不改 SETTINGS_PAGES
    assert 'class="settings-group"' in menu
    assert "settings-group" in _css()
