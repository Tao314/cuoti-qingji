"""主菜单四项（2026-12-05 15:08 Tristan 定）：孩子、错题重练、错题管理、
设置中心；不分组，其他项（学科、学习总览等）全部去掉。

孩子 ▾ 在顶部（孩子切换）；错题重练是复习入口；错题管理是已有的
sec-manage（P0）：总览 + 搜/筛/排 + 批量改 + 统计，按学科/孩子筛选、
查看、编辑、删除直接删；删除不分权限（2026-12-05 18:19 Tristan 定），
后端 DELETE /api/questions/{id} 与 batch-delete 都是 current_user，
普通用户也能删的覆盖在 test_auth.py。学科 ▾ 不在主菜单里，学科页
本身保留，只从首页「各科统计」卡片行进，学科页是唯一录入入口；
#subject-nav 菜单容器与科目下拉 JS 留着供内部调用。

前端静态检查；后端逻辑不动。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _aside_nav():
    return HTML.split("<nav>")[1].split("</nav>")[0]


def test_manage_in_main_menu_before_settings():
    """主菜单四项不分组，顺序：错题录入 → 错题重做 → 错题管理 → 设置中心；
    错题管理点进错题管理页。"""
    nav = _aside_nav()
    assert 'data-page="home"' in nav and "错题录入" in nav  # 孩子选择在录入页，不在菜单里
    assert 'data-page="review"' in nav and "错题重做" in nav
    assert 'data-page="manage"' in nav
    assert "错题管理" in nav
    assert 'onclick="show(\'manage\')"' in nav
    assert 'data-page="settings"' in nav and "设置中心" in nav
    assert nav.index("错题录入") < nav.index("错题重做")
    assert nav.index("错题重做") < nav.index("错题管理")
    assert nav.index("错题管理") < nav.index("设置中心")
    # 不分组、不放别的项
    assert 'class="sub"' not in nav and "学习总览" not in nav
    assert "管理中心" not in nav and "学科 ▾" not in nav
    assert 'data-page="home"' in nav  # 错题录入是主菜单第一项
    assert 'data-page="trash"' not in nav
    # 标题与 show() 的标题表一致，点进去标题是“错题管理”
    assert "manage:'错题管理'" in HTML.replace(" ", "")
    assert "settings:'设置中心'" in HTML.replace(" ", "")
    assert "if(s==='manage')loadManage()" in HTML


def test_subject_dropdown_out_of_main_menu():
    """主菜单去掉学科：侧栏不再有「学科 ▾」按钮；学科页保留，录入在首页做；
    #subject-nav 容器与科目下拉 JS 留着供内部调用，不删死。"""
    nav = _aside_nav()
    assert 'id="subject-drop-btn"' not in nav
    assert 'id="subject-drop"' not in nav
    assert "学科 ▾" not in nav
    assert 'onclick="toggleSubjectDrop(event)"' not in nav
    assert 'id="subject-nav" class="nav-drop-menu"' in HTML
    for fn in ("function toggleSubjectDrop", "function renderSubjectNav",
               "function loadSubject", "function showSubject"):
        assert fn in HTML, fn
    assert "showSubject('" in HTML
    assert 'id="entry-subject"' in HTML  # 科目在录入页选


def test_manage_page_has_filters_view_edit_delete():
    """错题管理页齐全：学科筛选、搜索、排序、批量改、批量删除直接删、
    详情/编辑；只含已确认题，草稿回学科页处理（P0 原有口径）。"""
    assert 'id="sec-manage"' in HTML
    assert 'id="mg-subj"' in HTML  # 学科筛选
    assert 'id="mg-q"' in HTML  # 搜索
    assert 'id="mg-sort"' in HTML  # 排序
    assert 'id="mg-list"' in HTML
    # 详情是单独页，不再嵌在管理页列表下方（2026-12-05 Tristan 定）
    assert 'id="mg-detail"' not in HTML
    assert 'id="sec-manage-detail"' in HTML
    assert 'id="mg-detail-page"' in HTML
    assert "mgBackToList" in HTML and "返回错题管理" in HTML
    assert "mgBatchDelete" in HTML and "批量删除" in HTML
    assert "mgBatchApply" in HTML and "批量应用" in HTML
    assert "function loadManage" in HTML
    assert "function mgDelQ" in HTML
    assert "function mgShowDetail" in HTML or "mgShowDetail" in HTML
    # 删除走管理员接口：单删 DELETE /api/questions/{id}、批量删 batch-delete
    assert "`/api/questions/${id}?profile=${pid}`" in HTML
    assert "/api/questions/batch-delete" in HTML


def test_manage_page_counts_and_stats():
    """错题管理页总览（2026-12-05 22:58/23:11 Tristan 定：三张大统计卡、
    “基础统计”卡都已撤）：统计信息只留复习状态那一组（mg-status-line）和
    “共 X 道”那一行（mg-total-note）；大卡、mgOpenCard、“正在看”、
    基础统计都已去掉。"""
    assert 'id="mg-total"' not in HTML
    assert 'id="mg-pending-confirm"' not in HTML
    assert 'id="mg-due"' not in HTML
    assert 'id="mg-mastered"' not in HTML
    assert "mgOpenCard" not in HTML
    assert 'id="mg-profile-note"' not in HTML
    assert "正在看：" not in HTML
    assert 'id="mg-total-note"' in HTML
    assert 'id="mg-status-line"' in HTML
    assert 'id="mg-stats"' not in HTML
    assert "基础统计" not in HTML
    assert "loadManageStats" not in HTML
