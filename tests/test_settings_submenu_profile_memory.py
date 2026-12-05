"""设置二级菜单 + 孩子档案记忆（2026-12-04 Tristan 定）。

- 设置页先列菜单项（LLM / 提示词 / 孩子管理 / 测试端口 / 版本），点一项再进
  该项子页，返回回菜单；后端 API 不动，只改前端组织方式。
- 孩子档案记住上次选的孩子：存在浏览器 localStorage，下次打开直接就是他；
  选中的孩子不存在了再回默认第一个。
前端静态检查（与 test_mobile.py / test_phase2.py 同类做法）。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _script():
    m = re.search(r"<script>([\s\S]*)</script>", HTML)
    assert m, "no <script> block"
    return m.group(1)


def test_settings_menu_lists_all_sections():
    """菜单列出全部设置项：LLM、提示词、孩子管理、测试端口、版本，各一项入口。"""
    i = HTML.index('id="settings-menu"')
    menu = HTML[i:HTML.index('id="settings-back"')]  # 分组标题拉长了菜单，按返回按钮切，不按固定长度切
    for key in ("showSettingsPage('llm')", "showSettingsPage('prompts')",
                "showSettingsPage('kids')", "showSettingsPage('test')",
                "showSettingsPage('version')"):
        assert key in menu, key
    assert "LLM" in menu and "提示词" in menu and "孩子管理" in menu
    assert "测试端口" in menu and "版本" in menu


def test_settings_detail_cards_hidden_until_entered():
    """各子页卡片默认隐藏（display:none），只有进菜单点一项才显示；返回按钮存在。"""
    for cid in ("settings-card-llm", "settings-card-prompts", "kids-card",
                "test-panel-card", "settings-card-version"):
        i = HTML.index(f'id="{cid}"')
        assert 'style="display:none"' in HTML[i:i + 120], cid
    assert 'id="settings-back"' in HTML
    assert "showSettingsMenu()" in HTML
    # 测试端口菜单项默认显示（不分权限，2026-12-05 18:19 定）
    i = HTML.index('id="settings-menu-test"')
    assert 'style="display:none"' not in HTML[i:i + 80]


def test_settings_entry_shows_menu_and_save_stays_on_page():
    """进设置页先回菜单（show 里调 showSettingsMenu）；保存设置后留在当前子页
    （saveSettings 只调 loadSettings 刷新数据，不调 showSettingsMenu）。"""
    js = _script()
    assert "showSettingsMenu(); loadSettings();" in js
    assert "function showSettingsMenu()" in js
    assert "function showSettingsPage(key)" in js
    # loadSettings 里不再直接改 test-panel-card 的显隐（显隐归菜单管），
    # 也不再按角色控制测试端口显隐（不分权限，2026-12-05 18:19 定）
    i = js.index("async function loadSettings()")
    body = js[i:i + 1500]
    assert "settingsTestVisible" not in body
    assert "test-panel-card'); if(tp) tp.style.display" not in body


def test_profile_remembered_in_local_storage():
    """上次选的孩子存在 localStorage（key wq-profile）；loadProfiles 优先恢复它，
    不存在才回默认第一个；换孩子（loadAll / 文本录入切档案）后记住新的。"""
    js = _script()
    assert "localStorage.getItem('wq-profile')" in js
    assert "localStorage.setItem('wq-profile'" in js
    assert "function savedPid()" in js and "function savePid()" in js
    i = js.index("async function loadProfiles()")
    body = js[i:i + 1200]
    assert "savedPid()" in body
    assert "profiles[0].id" in body  # 回落默认第一个
    i = js.index("async function loadAll()")
    assert "savePid()" in js[i:i + 200]
    # localStorage 不可用（隐私模式 / Node 冒烟）时不抛错
    assert "typeof localStorage==='undefined'" in js
