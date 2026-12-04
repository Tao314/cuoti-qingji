"""学科页筛选：仅显示 AI 预判的错题（2026-12-03 Tristan 定）。

- 学科页错题列表上方复选框“仅显示 AI 预判的错题”，默认不勾；
  勾选后只显示 is_wrong=1 的题（做错的未确认草稿 + 已确认错题）。
- 只影响当前页显示：不改数据、不改确认/删除逻辑（后端不动）。
- 全选、一键全部录入、清空未确认的计数跟筛选走。
- 真实过滤行为由 tests/frontend_smoke.js 第 9 步跑 DOM 验证。
"""
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("{", i)
    depth, k = 0, j
    while k < len(HTML):
        if HTML[k] == "{":
            depth += 1
        elif HTML[k] == "}":
            depth -= 1
            if depth == 0:
                return HTML[j + 1:k]
        k += 1
    raise AssertionError(f"函数 {name} 大括号不配对")


def test_checkbox_exists_and_defaults_off():
    m = re.search(r'<input[^>]*id="only-wrong"[^>]*>', HTML)
    assert m, "找不到 #only-wrong 复选框"
    assert "checked" not in m.group(0), "默认必须不勾选"
    assert "仅显示 AI 预判的错题" in HTML
    # 复选框在错题列表上方工具条里，全选之前
    assert HTML.index('id="only-wrong"') < HTML.index('id="batch-all"')
    assert HTML.index('id="only-wrong"') < HTML.index('id="subject-list"')
    assert "toggleOnlyWrong(this)" in HTML


def test_visible_list_filters_on_is_wrong():
    assert "function isWrongPred(q)" in HTML
    assert "q.is_wrong===true || q.is_wrong===1" in HTML  # 只有 AI 明确判错才算；待判断不算
    assert "onlyWrong?(subjectQs||[]).filter(isWrongPred):(subjectQs||[])" in _fn("visibleQs")
    lst = _fn("renderSubjectList")
    assert "visibleQs()" in lst
    assert "暂无 AI 预判做错的" in lst
    assert "renderSubjectList()" in _fn("loadSubject")


def test_toggle_clears_selection_and_rerenders():
    body = _fn("toggleOnlyWrong")
    assert "onlyWrong=!!cb.checked" in body
    assert "batchSel.clear()" in body
    assert "renderSubjectList()" in body
    assert "updateBatchBar()" in body


def test_batch_counts_follow_filter():
    assert "const vis=visibleQs()" in _fn("updateBatchBar")
    assert "visibleQs().forEach" in _fn("toggleBatchAll")
    assert "visibleQs().filter(isUnconfirmed)" in _fn("confirmAllUnconfirmed")
    assert "visibleQs().filter(isUnconfirmed)" in _fn("clearUnconfirmed")


def test_confirm_delete_logic_unchanged():
    # 确认/删除仍走原接口，筛选只决定取哪几道题，不改单题逻辑；
    # 2026-12-04 修串行卡顿：一键全部录入一次调批量确认接口
    assert "api('/api/questions/batch-confirm'" in _fn("confirmAllUnconfirmed")
    assert "api('/api/questions/batch-delete'" in _fn("clearUnconfirmed")
    assert "onlyWrong" not in _fn("confirmFromCard")
    assert "onlyWrong" not in _fn("delQ")
    assert "onlyWrong" not in _fn("batchDelete")


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
