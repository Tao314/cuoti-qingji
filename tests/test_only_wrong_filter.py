"""学科页筛选已撤（2026-12-05 Tristan 定：学科页不展示已入库的错题卡）。

“仅显示 AI 预判的错题”复选框是旧学科页错题列表上方的工具条，
随已入库卡列表一起撤掉：学科页平时不列任何卡，只呈现本次录入的新卡
（本批视图），已入库的卡去错题库看。筛选逻辑本身没地方用，
相关函数（visibleQs / toggleOnlyWrong / updateBatchBar /
toggleBatchAll / confirmAllUnconfirmed / clearUnconfirmed）一并删除；
确认/删除仍走原接口（本批视图的卡 + 管理页）。

注意：2026-12-05 19:32 Tristan 另定——识别结果区（本批视图）要加“只看错题”，
那是新控件（id="batch-only-wrong" / toggleBatchOnlyWrong，见
tests/test_batch_only_wrong.py），不是这里撤掉的旧学科页工具条；
旧 id/函数名仍不得出现。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def test_only_wrong_filter_removed_with_subject_list():
    """旧筛选工具条不在了：复选框、全选、一键全部录入、清空未确认、批量删除按钮全撤。"""
    assert "仅显示 AI 预判的错题" not in HTML
    assert 'id="only-wrong"' not in HTML
    assert 'id="batch-all"' not in HTML
    assert 'id="batch-del-btn"' not in HTML
    assert 'id="btn-confirm-all-unconfirmed"' not in HTML
    assert 'id="btn-clear-unconfirmed"' not in HTML
    assert "toggleOnlyWrong" not in HTML
    assert "visibleQs" not in HTML
    assert "updateBatchBar" not in HTML
    assert "toggleBatchAll" in HTML  # 录入页全选框（2026-12-05 最终定）：本批卡全选录入
    assert "confirmAllUnconfirmed" not in HTML
    assert "clearUnconfirmed" not in HTML
    assert "isWrongPred" not in HTML
    assert "batchDelete" not in HTML


def test_confirm_delete_logic_unchanged():
    """确认/删除仍走原接口：本批视图的卡上确认只走 confirmSelected →
    批量确认直接入库（2026-12-05 17:37：逐张确认按钮已去掉），删除走
    单删接口直接删；管理页批量删还在。"""
    assert "confirmSelected" in HTML
    assert "confirmFromCard" not in HTML
    assert "delDraft" in HTML and "delQ" in HTML
    assert "api('/api/questions/batch-confirm'" in HTML
    assert "mgBatchDelete" in HTML
    assert "删后无法恢复" in HTML


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
