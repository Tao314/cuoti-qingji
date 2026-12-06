"""重做页题卡按钮分行 + 到期概念去掉 + 复习历史卡片去掉
（2026-12-05 23:39/23:41/23:43/23:44/23:45/23:46 Tristan 定）。

- 题卡按钮分三行：上行查看（错误答案以及错误原因/正确答案/题目解析/
  题目知识点）、中行判定（做对/做错）、下行翻卡（上一题/下一题/退出）；
  判定不和查看/翻卡混在一起。
- 查看按钮点开看对照、不算答题：错解、正确答案、题目解析、题目知识点按需取整题；
  “错误答案以及错误原因”点开同时显示错误答案和错误原因，做对的卡没有错因、
  只显示错误答案（不显示“待判断”占位）。
- 2026-12-06 15:43 Tristan 定：“提示”按钮去掉，看正确答案不再记用过提示，
  做对就进档。
- 上一题/下一题只在栈里翻卡；没判完、且已是最后一张时下一题灰掉。
- 到期概念去掉：重做页不再有“今日复习”“全部到期题”“待复习（到期）”、
  “结束今日复习”、P1 逾期/P3 即将到期；阶段/下次复习日数据在后端留着不动。
- 选择区分两行：第一行孩子+科目，第二行随机做/按录入先后顺序做+本次做几道。
- 点按钮后直接出题卡：选择区收起、题卡出现，不多一步确认/中间页。
- 复习历史卡片去掉（只去前端展示，数据/接口留着）。
"""
import re
from pathlib import Path

HTML = (Path(__file__).parent.parent / "static" / "index.html").read_text(encoding="utf-8")
SEC = HTML.split('id="sec-review"')[1].split('id="sec-manage"')[0]


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("\nfunction ", i + 1)
    k = HTML.find("\nasync function ", i + 1)
    ends = [x for x in (j, k) if x >= 0]
    return HTML[i:min(ends)] if ends else HTML[i:]


def test_picker_two_rows():
    """选择区分两行：第一行孩子+科目，第二行两个按钮+本次做几道。"""
    pk = HTML.split('id="review-picker"')[1].split('id="round"')[0]
    rows = re.findall(r"<div style=\"display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0\">(.*?)</div>",
                      pk, re.S)
    assert len(rows) == 2, rows
    assert "review-profile" in rows[0] and "review-subj" in rows[0]
    assert "随机做" not in rows[0] and "按录入先后顺序做" not in rows[0]
    assert "btn-review-random" in rows[1] and "btn-review-subject" in rows[1]
    assert "按录入先后顺序做" in rows[1] and "review-count" in rows[1]


def test_question_card_three_button_rows():
    """题卡三行按钮：查看行/判定行/翻卡行，七个按钮齐全、判定单独一行。"""
    q = _fn("renderReviewQuestion")
    assert 'id="review-view-row"' in q
    assert 'id="review-judge-row"' in q
    assert 'id="review-nav-row"' in q
    for label in ("错误答案以及错误原因", "正确答案", "题目解析", "题目知识点",
                  "做对 ✓", "做错 ✗", "上一题", "下一题", "退出"):
        assert label in q, label
    assert "提示" not in q and "reviewHint" not in q
    view = q.index('id="review-view-row"')
    judge = q.index('id="review-judge-row"')
    nav = q.index('id="review-nav-row"')
    assert view < judge < nav
    assert q.index("错误答案以及错误原因") < judge and q.index("正确答案") < judge
    assert q.index("题目解析") < judge and q.index("题目知识点") < judge
    assert q.index("做对 ✓") > judge and q.index("做对 ✓") < nav
    assert q.index("上一题") > nav
    # 判完：判定行、查看行藏起来，翻卡行留着；结果里不再另起一个下一题按钮
    r = _fn("renderReviewResult")
    assert "$('review-judge-row')" in r and "$('review-view-row')" in r
    assert "fetchNextReview()" not in r


def test_view_buttons_fetch_on_demand():
    """查看按需取整题：提交前题干接口只给题干，点查看才调 /api/questions/{id}；
    四个查看按钮（错误答案以及错误原因/正确答案/题目解析/题目知识点）都不调
    /api/review/hint——看正确答案不再记用过提示，做对就进档。"""
    for fn in ("reviewShowWrong", "reviewShowAnswer", "reviewShowExplanation",
               "reviewShowKnowledge"):
        b = _fn(fn)
        assert "reviewFullQuestion(id,btn)" in b, fn
        assert "/api/review/hint" not in b, fn
    assert "reviewHint" not in HTML and "/api/review/hint" not in HTML
    # 取整题只在一处：提交前题干接口只给题干，点查看才调 /api/questions/{id}
    f = _fn("reviewFullQuestion")
    assert "/api/questions/${id}?profile=${pid}" in f
    # 出题渲染本身仍不含答案字段（提交前只见题干）
    q = _fn("renderReviewQuestion")
    assert "ansPair" not in q
    assert "correct_answer" not in q and "student_answer" not in q
    # “错误答案以及错误原因”展开同时显示错因：做对的卡/没错因文字的待判断卡
    # 不显示错因部分（不拼“待判断”占位）
    v = _fn("reviewRenderView")
    assert "reviewErrLine(q)" in v
    assert "题目解析" in v and "题目知识点" in v
    e = _fn("reviewErrLine")
    assert "isCorrectCard(q)" in e and "待判断" in e
    r = _fn("renderReviewResult")
    assert "提示后答对" not in r and "独立答对" in r


def test_view_wrong_shows_reason_and_correct_card_hides_it():
    """“错误答案以及错误原因”展开：错因行只在有实在错因时出现。"""
    e = _fn("reviewErrLine")
    assert "if(!r&&!tp) return '';" in e  # 没错因文字、类型也不是实指就不显示


def test_prev_next_stack_navigation():
    """上一题/下一题走栈：没判完且已是最后一张时下一题灰掉；判完才能往下取题。"""
    assert "let reviewStack=[], reviewStackIdx=-1" in HTML
    assert "function reviewPrev()" in HTML and "function reviewNext()" in HTML
    assert "function reviewShowEntry(en)" in HTML
    assert "function reviewUpdateNav()" in HTML
    nav = _fn("reviewUpdateNav")
    assert "reviewStackIdx<=0" in nav  # 第一张时上一题灰掉
    assert "reviewStackIdx<reviewStack.length-1" in nav
    nxt = _fn("reviewNext")
    assert "fetchNextReview()" in nxt
    # 取下一题时进栈；提交后把结果记进栈项；再练一轮/重开清栈
    assert "reviewStack.push(" in _fn("fetchNextReview")
    assert "en.res=res" in _fn("submitReview")
    assert "reviewStack=[]" in _fn("startReview")
    assert "reviewStack=[]" in _fn("startPracticeRound")


def test_no_due_concept_on_review_page():
    """重做页不再有到期概念：标题、待复习数、全部到期题、结束按钮、逾期文案都不留。"""
    for s in ("今日复习", "全部到期题", "review-meta", "review-history",
              "btn-review-finish", "结束今日复习", "REVIEW_PRIO", "P1 逾期",
              "P3 即将到期", "loadReviewHistory", "total_due"):
        assert s not in SEC, s
    assert "默认全部" in SEC
    assert "都做完了" in HTML


def test_no_history_card_only_backend_stays():
    """复习历史卡片去掉：前端不留卡片和 loader；后端接口/数据不动。"""
    assert 'id="review-history"' not in HTML
    assert "loadReviewHistory" not in HTML
    src = (Path(__file__).parent.parent / "app.py").read_text(encoding="utf-8")
    assert '/api/review/history' in src


def test_start_hides_picker_and_shows_card_directly():
    """点按钮后直接出题卡：先收选择区、写“正在出题”，接口回来出题卡，不多一步。"""
    s = _fn("startReview")
    assert "reviewSetButtons('active')" in s
    assert "正在出题" in s
    assert s.index("reviewSetButtons('active')") < s.index("/api/review/start")
    # 失败不卡死：选择区放回来
    assert "reviewSetButtons('ready')" in s
    # 做完后选择区回来（done 不再藏选择区），能直接再开一局
    assert "reviewSetButtons('done')" in _fn("renderReviewDone")
    assert "state==='active'?'none':''" in _fn("reviewSetButtons")
