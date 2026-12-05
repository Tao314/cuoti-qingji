"""录入完成后只展示本批新卡（2026-12-05 Tristan 定，合并批）。

同一批录入完成后的呈现（卡片列表 + 顶部总览）只显示这次新识别建的卡，
不显示库里原本已经入库的旧卡；总览统计也只算这批新卡。学科页平时不列
任何已入库卡（去错题库/管理页看），顺序按 AI 原样顺序。

实现约定（前端状态）：
- `lastBatchIds`：本次录入新建的卡 id，按 AI 返回顺序；为 null 时是无本批视图。
- 三条录入线完成时都要记下这批 id：切题上传 upload()、单题直接录入
  directEntryUpload()、整页异步 paperEntryUploadAsync()（轮询 success 时
  取 st.question_ids）；手动框选/手动录入也一样（cropNewSave、
  directFromSource、manualAdd、retryFailedUpload）。
- loadSubject 拉回全量后，renderSubjectList 若 lastBatchIds 非空，只渲染
  其中能找到的卡、按 lastBatchIds 的顺序；否则只显示去错题库的提示。
- 批量呈现顶部有总览行（本次新建 N 张：做错了 X 张、正确 Y 张、没做 Z 张，
  待判断算没做）+“去错题库查看全部”按钮，点后进管理页。
- 确认/删除一张卡、切学科、切孩子档案时清掉本批视图。
"""

import os

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def test_batch_state_variable_exists():
    """前端有 lastBatchIds 状态：null=无本批视图，非空=本批视图。"""
    html = _html()
    assert "lastBatchIds" in html
    assert "let lastBatchIds=null" in html
    assert "function setBatchView" in html
    assert "function clearBatchView" in html


def test_entry_lines_record_batch_ids():
    """三条录入线完成时都记下本批新建卡 id（再调 showSubject 渲染）。"""
    html = _html()
    # 切题上传：drafts 是这批新建的卡
    up = html.split("async function upload()")[1].split("async function directEntryUpload")[0]
    assert "setBatchView(drafts.map" in up
    # 单题直接录入：items 是这批新建的卡
    seg = html.split("async function directEntryUpload")[1].split("async function paperEntryUploadAsync")[0]
    assert "setBatchView(items.map" in seg
    # 整页异步：轮询 success 时取 st.question_ids
    seg2 = html.split("async function paperEntryUploadAsync")[1].split("function showEntryPreview")[0]
    assert "question_ids" in seg2
    assert "setBatchView(st.question_ids)" in seg2


def test_load_subject_renders_batch_only_in_batch_order():
    """loadSubject 在本批视图下只渲染本批卡、按 lastBatchIds 的顺序。"""
    html = _html()
    lst = html.split("function renderSubjectList()")[1].split("function qStatusLabel")[0]
    assert "lastBatchIds" in lst
    # 按本批 id 顺序取卡（不是服务端返回的倒序）
    assert "lastBatchIds.map(id=>subjectQs.find" in lst
    # 没有本批视图时只显示去错题库的提示，不渲染已入库卡
    assert "去错题库查看全部" in lst
    assert "错题列表" not in html.split('id="sec-subject"')[1].split('id="edit-card"')[0]


def test_batch_summary_counts_only_batch():
    """本批视图顶部有识别概况行：总计识别 N 题，做错了/正确/没做/题库内有相同题目各几道，只算本批。"""
    html = _html()
    assert "本次识别概况" in html
    assert "题库内有相同题目" in html
    assert "做错了" in html
    assert "正确" in html
    assert "没做" in html
    assert "待判断算没做" in html
    assert "去错题库查看全部" in html
    # 总览由 batchSummaryHtml 算，只接本批 qs
    assert "function batchSummaryHtml(qs)" in html


def test_batch_view_cleared_on_confirm_delete_or_switch():
    """确认/删除卡、切学科时清掉本批视图。"""
    html = _html()
    assert html.count("clearBatchView()") >= 5
    # 确认勾选后清掉
    assert "clearBatchView(); loadHome(); loadSubject(curSubject);" in html
    # 切到别的学科时清掉
    assert "lastBatchSubject!==sub" in html


def _fn_body(html, name):
    """按大括号配对取函数体（loadHome/loadManage 各自独立，不跨函数）。"""
    i = html.find("async function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = html.find("{", i)
    depth, k = 0, j
    while k < len(html):
        if html[k] == "{":
            depth += 1
        elif html[k] == "}":
            depth -= 1
            if depth == 0:
                return html[j + 1:k]
        k += 1
    raise AssertionError(f"函数 {name} 大括号不配对")


def test_manage_and_home_lists_untouched_by_batch_view():
    """管理页/首页列表不走本批视图（只改录入完成后的学科页呈现）。"""
    html = _html()
    assert "lastBatchIds" not in _fn_body(html, "loadManage")
    assert "lastBatchIds" not in _fn_body(html, "loadHome")
