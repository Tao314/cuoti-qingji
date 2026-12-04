"""设置二级菜单 · 用户管理入口（2026-12-04 Tristan 定）。

- 设置二级菜单加「用户管理」一项，点开是现有的用户管理功能（建账号、
  改密码、停用/启用）；卡片 HTML 曾被删干净、只剩 JS 函数（loadUsers /
  addUser / setUserPass / toggleUser），本次把卡片按 JS 用的 id 补回来。
- 权限不变：只给管理员看、只给管理员用；普通账号看不到菜单项、进不了
  子页（showSettingsPage 里拦），后端接口同样只认管理员（403，见
  tests/test_auth.py）。后端逻辑、权限规则一律不动。
前端静态检查（与 test_settings_submenu_profile_memory.py 同类做法）。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _script():
    m = re.search(r"<script>([\s\S]*)</script>", HTML)
    assert m, "no <script> block"
    return m.group(1)


def test_users_menu_item_in_settings_menu():
    """菜单里有「用户管理」一项，默认隐藏（只给管理员看）。"""
    i = HTML.index('id="settings-menu"')
    menu = HTML[i:HTML.index('id="settings-back"')]  # 分组标题拉长了菜单，按返回按钮切
    assert "用户管理" in menu
    assert "showSettingsPage('users')" in menu
    j = HTML.index('id="settings-menu-users"')
    assert 'style="display:none"' in HTML[j:j + 80]
    # 菜单顺序（一期分区：系统与账户区里 回收站 → 错题管理 → 用户管理 → 版本；
    # 知识点库在学习规则与分类区，仍在用户管理之前）
    assert menu.index("showSettingsPage('knowledge-points')") < menu.index("showSettingsPage('users')")
    assert menu.index("show('trash')") < menu.index("showSettingsPage('users')")


def test_users_card_exists_and_hidden_until_entered():
    """用户管理子页卡片存在、默认隐藏，表单 id 与现有的 JS 函数一致。"""
    i = HTML.index('id="settings-card-users"')
    assert 'style="display:none"' in HTML[i:i + 120]
    card = HTML[i:i + 1200]
    for fid in ('id="users-list"', 'id="u-name"', 'id="u-pass"',
                'id="u-role"', 'id="btn-add-user"'):
        assert fid in card, fid
    assert "addUser()" in card
    assert 'value="user"' in card and 'value="admin"' in card
    # 注册进二级菜单的页面表，进子页才显示
    js = _script()
    assert "users:'settings-card-users'" in js


def test_users_entry_admin_only():
    """只给管理员：菜单显隐按 ME.role==='admin' 放开，子页入口同样拦。"""
    js = _script()
    assert "settingsUsersVisible" in js
    i = js.index("async function loadSettings()")
    body = js[i:i + 2500]
    assert "settingsUsersVisible=!!(window.ME&&window.ME.role==='admin')" in body
    assert "settings-menu-users" in body
    # 普通账号在子页里也被拦回菜单
    assert "if(key==='users'&&!settingsUsersVisible) return;" in js
    assert "if(settingsPage==='users'&&!settingsUsersVisible) showSettingsMenu();" in js
    # 回菜单时用户管理菜单项跟着显隐
    i = js.index("function showSettingsMenu()")
    assert "settings-menu-users" in js[i:i + 800]


def test_users_page_loads_user_list():
    """点进用户管理子页就拉用户列表（现有的 loadUsers，调 /api/admin/users）。"""
    js = _script()
    i = js.index("function showSettingsPage(key)")
    body = js[i:i + 900]
    assert "if(key==='users') loadUsers();" in body
    assert "async function loadUsers(){ const us=await api('/api/admin/users');" in js
