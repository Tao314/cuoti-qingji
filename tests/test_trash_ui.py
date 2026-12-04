"""回收站前端入口：家长区导航里唯一一个“回收站”入口（仅管理员可见），
点开列出已删的题（题干、学科、删除时间、删除前状态），每道题有
“恢复”和“彻底删除”两个按钮，彻底删除前确认一次；只接现有后端接口，
不改后端删除/恢复逻辑、不改权限。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

HTML = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                    "static", "index.html")
SRC = open(HTML, encoding="utf-8").read()


def test_trash_nav_entry_single_and_admin_only():
    # 入口只有一个：导航里仅一处 data-page="trash"
    assert SRC.count('data-page="trash"') == 1
    assert 'id="nav-trash"' in SRC
    # 默认隐藏，只有管理员才显示（loadMe 的 admin 分支里放开）
    assert 'id="nav-trash" style="display:none"' in SRC
    assert "if(nt) nt.style.display=''" in SRC
    # 入口在家长区：错题重练之后、系统设置之前（待审校页已删，未确认题改在学科页处理）
    assert SRC.index('data-page="review"') < SRC.index('data-page="trash"') \
        < SRC.index('data-page="settings"')


def test_trash_section_shows_fields_and_two_buttons():
    assert 'id="sec-trash"' in SRC
    assert 'id="trash-list"' in SRC and 'id="trash-count"' in SRC
    assert 'trash:\'回收站\'' in SRC  # show('trash') 能切页
    assert "loadTrash()" in SRC
    # 每项显示题干、学科、删除时间、删除前状态
    assert "q.deleted_at" in SRC and "q.prev_review_status" in SRC
    assert "q.question_text" in SRC and "q.subject" in SRC
    # 每道题“恢复”和“彻底删除”两个按钮
    assert "restoreTrash(" in SRC and "purgeTrash(" in SRC
    assert ">恢复</button>" in SRC and ">彻底删除</button>" in SRC


def test_trash_ui_wires_real_backend_endpoints():
    """按 app.py 实际接口接线：GET /api/admin/trash?profile=、
    POST /api/admin/trash/{qid}/restore、POST /api/admin/trash/{qid}/purge。"""
    assert "api(`/api/admin/trash?profile=${pid}`)" in SRC
    assert "api(`/api/admin/trash/${id}/restore`,{method:'POST'})" in SRC
    assert "api(`/api/admin/trash/${id}/purge`,{method:'POST'})" in SRC
    # 彻底删除前确认一次
    assert "confirm('确定彻底删除这道题？删后无法恢复。')" in SRC
    # 恢复/彻底删除后刷新回收站列表
    assert SRC.count("loadTrash();") >= 2


def test_trash_batch_select_and_purge():
    # 批量选择：全选框 + 已选计数 + 批量彻底删除按钮，每道题一个勾选框
    assert 'id="trash-batch-all"' in SRC
    assert 'id="trash-batch-count"' in SRC
    assert 'id="trash-batch-purge-btn"' in SRC
    assert 'class="trash-batch-cb"' in SRC
    assert "toggleTrashBatch(" in SRC and "toggleTrashBatchAll(" in SRC
    assert "batchPurgeTrash(" in SRC and ">批量彻底删除</button>" in SRC
    # 批量彻底删除先确认一次，确认后一次调批量接口（2026-12-04 修卡死：以前逐个
    # 串行调单删接口，117 道 = 117 次请求，页面卡约半分钟）
    assert "confirm(`确定彻底删除选中的 ${ids.length} 道题吗？删后无法恢复。`)" in SRC
    assert "api('/api/admin/trash/purge-batch'" in SRC
    assert "正在删除…" in SRC
    assert SRC.count("api('/api/admin/trash/purge-batch'") >= 2  # 批量 + 清空各一次
    assert SRC.count("loadTrash();") >= 2


def test_trash_clear_all():
    # 清空回收站按钮 + 确认一次（说清数量、不可恢复），一次调批量接口删全部
    assert 'id="trash-clear-btn"' in SRC
    assert "clearTrash(" in SRC and ">清空回收站</button>" in SRC
    assert "confirm(`确定清空回收站吗？当前共 ${n} 道题，全部彻底删除，不可恢复。`)" in SRC
    assert "api('/api/admin/trash/purge-batch'" in SRC
    assert "正在清空…" in SRC
    assert "for(const q of [...trashQs])" not in SRC  # 不再逐个串行调单删接口


def test_trash_buttons_always_visible_disabled_when_empty():
    # 2026-12-03：清空/批量彻底删除一直显示，不再 display:none 藏起来；
    # 为空/没选题时用 disabled 灰掉、点不了，有题/选了题才能点。
    assert 'id="trash-batch-purge-btn" disabled' in SRC
    assert 'id="trash-clear-btn" disabled' in SRC
    assert 'id="trash-batch-purge-btn" style="display:none' not in SRC
    assert 'id="trash-clear-btn" style="display:none' not in SRC
    # updateTrashBatchBar 按状态算 disabled，不再改 display
    assert "b.disabled=n===0" in SRC
    assert "cl.disabled=trashQs.length===0" in SRC
    assert "trash-batch-purge-btn'); if(b){ b.style.display" not in SRC
    assert "trash-clear-btn'); if(cl) cl.style.display" not in SRC


def test_trash_page_hides_shared_drafts():
    # 2026-12-03 修草稿跨学科泄露：全局 #draft 已删，草稿只由 loadSubject
    # 按当前学科渲染进学科页错题列表；回收站 section 里没有任何草稿渲染，
    # 各页只显示自己该显示的题。
    assert 'id="draft"' not in SRC and "loadDrafts" not in SRC
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in SRC
    assert SRC.index('id="sec-subject"') < SRC.index('id="subject-feedback"') < SRC.index('id="subject-list"')
    assert SRC.index('id="sec-trash"') < SRC.index('id="trash-list"')


def test_trash_purge_and_clear_reapply_disabled_after_withbtn():
    # withBtn finally 会把 disabled 改回 false，删完/清空完必须等 loadTrash
    # 刷新后再按最新状态重算一次 disabled，否则空回收站按钮会被误点亮。
    assert "await loadTrash(); });\n  updateTrashBatchBar(); }" in SRC
    assert SRC.count("updateTrashBatchBar(); }") >= 2


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
