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
    # 入口在家长区：待审校之后、系统设置之前
    assert SRC.index('data-page="reviewq"') < SRC.index('data-page="trash"') \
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


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
