"""只看错题 + 全选一次录入 + 卡上只留一个勾选框（2026-12-05 19:32/19:34 Tristan 定）。

- 识别结果区（本批视图）加“只看错题”开关：打开只显示批复“做错了”的卡，
  正确/没做/待判断的隐藏，关掉恢复全部；只隐藏、不改勾选、不改顺序、不改入库。
- 全选框：点一下全选本批全部可录入的题，再点一下恢复默认（只留错题），
  不是全清空；录入仍走 confirmSelected 一次调 /api/questions/batch-confirm
  全部入库，不分批、不逐张确认。
- 同一张卡上两个勾选框是重复的：上面“选这道题”只往一个没人消费的集合里
  记 id（批量删除已撤、录入只认录入框），点了什么用都没有；只留下面
  “录入这道题”一个框，旧框及配套状态/函数全撤。管理页的批量勾选是另一套、
  真的能批量删，留着不动。
- 文案“草稿，确认后才进复习”已过期：待确认已取消，点录入直接入库。
- “取消录入”按钮（2026-12-05 19:36 Tristan 定）：放弃这批识别结果，
  回到错题录入首页，本批未入库的卡一次批量硬删，不入库、不留卡。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("\nfunction ", i + 1)
    k = HTML.find("\nasync function ", i + 1)
    ends = [x for x in (j, k) if x >= 0]
    return HTML[i:min(ends)] if ends else HTML[i:]


def test_only_wrong_toggle_present_with_new_names():
    """只看错题是本批视图的新控件，不复用已撤的旧学科页工具条 id/函数名。"""
    assert "只看错题" in HTML
    assert 'id="batch-only-wrong"' in HTML
    assert "toggleBatchOnlyWrong" in HTML
    assert 'id="only-wrong"' not in HTML
    assert "toggleOnlyWrong" not in HTML
    assert "visibleQs" not in HTML
    assert "isWrongPred" not in HTML


def test_only_wrong_hides_via_container_class():
    """显隐走容器 class + 卡片 data-batch-wrong：重渲染/就地替换后依然生效，
    不靠逐张改 style、不动勾选状态。"""
    assert '#subject-list.batch-only-wrong .card[data-batch-wrong="0"]{display:none}' in HTML
    fn = _fn("toggleBatchOnlyWrong")
    assert "batchOnlyWrong" in fn
    assert "classList.toggle('batch-only-wrong'" in fn
    # 草稿卡/题库卡根节点带 data-batch-wrong（_fn 按下一个 function 切片，
    # draftCard 里嵌了一个同名层级的函数声明，切出来不全，这里直接验字面片段）
    assert 'id="draft-${id}" data-batch-wrong=' in HTML
    assert 'data-batch-wrong="${(q.is_wrong===true||q.is_wrong===1)?\'1\':\'0\'}"' in HTML
    # 新一批识别开始时开关清掉，不带到下一批
    assert "batchOnlyWrong=false" in _fn("setBatchView")


def test_select_all_restores_wrong_only_default():
    """全选再点一下恢复默认（只留错题），不是全清空；默认仍是错题打钩。"""
    fn = _fn("toggleBatchAll")
    assert ".draft-check:not(:disabled)" in fn
    assert "dataset.batchWrong==='1'" in fn
    bar = _fn("renderSubjectList")
    assert 'id="batch-select-all"' in bar
    assert "做错的默认勾选，全对/没做/待判断的默认不勾选" in bar
    assert "再点一下只留错题" in bar


def test_confirm_selected_still_single_batch_request():
    """全选后点录入：一次调批量接口全部入库，不分批、不逐张确认。"""
    fn = _fn("confirmSelected")
    assert "api('/api/questions/batch-confirm'" in fn
    assert "await api(`/api/questions/${q.id}/confirm" not in fn
    assert "confirmAllUnconfirmed" not in fn


def test_single_checkbox_per_recognition_card():
    """卡上只留“录入这道题”一个勾选框；旧“选这道题”框及配套状态/函数全撤；
    管理页批量勾选是另一套，留着。"""
    assert "batch-cb" not in HTML
    assert "batchSel" not in HTML
    assert "function toggleBatch(" not in HTML
    assert "录入这道题" in HTML
    assert "选这道题" in HTML  # 只剩管理页批量删那一套
    assert "mgBatchDelete" in HTML
    # 过期文案：待确认已取消，点录入直接入库
    assert "草稿，确认后才进复习" not in HTML
    assert "草稿，录入直接入库" in HTML


def test_cancel_entry_button_present():
    """取消录入按钮挂在本批视图的操作条上，和录入按钮并排。"""
    bar = _fn("renderSubjectList")
    assert "取消录入" in bar and "cancelBatchEntry" in bar


def test_cancel_entry_deletes_batch_without_confirming():
    """点取消录入：只删本批未入库的卡（一次批量硬删，不调入库接口），
    删前确认一次写清数量，删完清掉本批视图、回错题录入首页。"""
    fn = _fn("cancelBatchEntry")
    assert "api('/api/questions/batch-delete'" in fn
    assert "batch-confirm" not in fn
    assert "isUnconfirmed" in fn  # 已入库的卡不在未确认里，不动
    assert "confirm(" in fn
    assert "clearBatchView" in fn
    assert "show('home')" in fn


def test_switches_on_top_of_batch_view():
    """2026-12-05 20:43 Tristan 定：只看错题/全选放识别区最上方（识别概况
    下方、题卡列表上方、录入/取消按钮上方），一眼就能看到；原先在题卡
    列表最底部的操作卡里，要翻过全部题卡才看得到。说明文字移到列表下方。"""
    bar = _fn("renderSubjectList")
    assert 'id="batch-only-wrong"' in bar and 'id="batch-select-all"' in bar
    assert bar.index('id="batch-only-wrong"') < bar.index('id="batch-select-all"')
    assert bar.index('id="batch-select-all"') < bar.index('id="btn-confirm-selected"')
    # 开关+按钮的操作条拼在题卡前面，说明文字拼在题卡后面（运行时拼接顺序：
    # box.innerHTML = 操作条 + 题卡 + 说明；note 变量定义在前不影响拼接顺序）
    assert bar.index('id="batch-controls"') < bar.index('draftCard(q,i)')
    assert "做错的默认勾选" in bar
    assert bar.index('box.innerHTML=bar+qs.map') < bar.index('+note;')


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout
