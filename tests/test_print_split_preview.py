"""分开打印 + 打印预览（2026-12-05 21:46 Tristan 定）。

- 打印分两份：题目版只印题目（题干 + 选项 + 题目配图/配图文字），不带答案；
  答案版只印答案（正确答案 + 解析 + 题目知识点 + 正确步骤），按题号与题目版一一对应，
  不含题干全文、不含孩子错解；单题原图含手写解答，两份都不印。
- 管理页两个打印按钮（“打印题目”“打印答案”）；没勾选印当前筛选列表，
  勾选了只印选中的；空列表点打印先提示，不出空白预览。
- 点打印先出预览：预览里题目和答案也是分开的，预览题目就是只印题目的
  样子，预览答案就是只印答案的样子；预览显示哪些题、多少道、约多少页，
  两个预览之间可直接切换；只有点预览里的“确认打印”才真正调 window.print。
- 排版 A4、一题一卡、分页不截断（break-inside:avoid）；LaTeX 先经 tex()
  走 KaTeX 渲染再打印，预览与打印共用同一套 .print-card；浏览器打印
  （window.print + 打印样式），不另做 PDF 导出。
"""
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("\nfunction ", i + 1)
    k = HTML.find("\nasync function ", i + 1)
    ends = [x for x in (j, k) if x >= 0]
    return HTML[i:min(ends)] if ends else HTML[i:]


def test_print_buttons_on_manage_page():
    """管理页有两个打印按钮，分别进题目/答案预览；旁边写清勾选规则。"""
    assert "onclick=\"openPrintPreview('questions')\">打印题目</button>" in HTML
    assert "onclick=\"openPrintPreview('answers')\">打印答案</button>" in HTML
    assert "没勾选就印当前列表；勾选了只印选中的" in HTML


def test_print_source_selected_or_current_list():
    """打印范围：勾选了只印选中的，没勾选印当前筛选列表。"""
    fn = _fn("mgPrintSource")
    assert "mgSel" in fn
    assert "mgQs" in fn
    assert "已选" in fn and "当前列表" in fn


def test_questions_sheet_has_no_answers():
    """题目版：题干 + 选项 + 配图，不含孩子错解/正确答案/解析/步骤/错因。"""
    fn = _fn("printCardHtml")
    qpart = fn[fn.index("if(kind==='questions')"):fn.index("const steps=")]
    assert "_sp.stem" in qpart  # 题干经 splitStemOptions 拆掉内嵌选项后显示
    assert "_sp.opts" in qpart  # 选项另起一段、每项一行
    assert "correct_answer" not in qpart
    assert "student_answer" not in qpart
    assert "explanation" not in qpart
    assert "solution_steps" not in qpart
    assert "error_reason" not in qpart
    assert "original_image" not in qpart  # 单题原图含手写解答，不印


def test_answers_sheet_has_no_question_text():
    """答案版：正确答案 + 解析 + 题目知识点 + 步骤，按题号对应；不含题干全文、不含错解。"""
    fn = _fn("printCardHtml")
    apart = fn[fn.index("const steps="):]
    assert "correct_answer" in apart
    assert "explanation" in apart
    assert "topic_knowledge_points" in apart
    assert "solution_steps" in apart
    assert "question_text" not in apart
    assert "student_answer" not in apart


def test_preview_before_print():
    """点打印先出预览、不直接打印；只有确认打印才调 window.print。"""
    assert 'id="print-preview"' in HTML
    assert 'id="print-preview-body"' in HTML
    assert 'id="print-preview-info"' in HTML
    assert 'id="print-sheet"' in HTML
    prev = _fn("openPrintPreview")
    assert "window.print" not in prev
    assert "print-preview-body" in prev
    assert "tex(body)" in prev
    assert "style.display='block'" in prev or 'style.display="block"' in prev
    # 预览标题分题目/答案；预览里可直接切换另一份，不用关掉重进
    assert "打印预览 · 题目" in prev and "打印预览 · 答案" in prev
    assert "onclick=\"openPrintPreview('questions')\">预览题目</button>" in HTML
    assert "onclick=\"openPrintPreview('answers')\">预览答案</button>" in HTML
    # 预览显示哪些题、多少道、约多少页
    assert "约" in prev and "页" in prev
    assert "A4" in prev
    conf = _fn("confirmPrint")
    assert "window.print()" in conf
    assert "print-sheet" in conf
    assert "closePrintPreview()" in conf
    # 空列表不弹空白预览，先提示
    assert "没有可打印的题" in prev


def test_preview_renders_math_like_print():
    """预览与打印共用同一套 .print-card、同一份 HTML：预览看到的就是
    印出来的样子；公式先经 tex() 渲染再进预览/打印。"""
    assert "printSheetHtml(kind,src.qs)" in _fn("openPrintPreview")
    assert "printSheetHtml(printKind,printQsCache)" in _fn("confirmPrint")
    assert "tex(sheet)" in _fn("confirmPrint")


def test_print_css_a4_one_card_no_split():
    """A4、@page、一题一卡、分页不截断；平时打印容器不占页面，打印时
    只显示打印容器、侧栏与主界面都隐藏。"""
    assert "@media print" in HTML
    assert "@page{size:A4" in HTML
    assert "break-inside:avoid" in HTML
    assert "page-break-inside:avoid" in HTML
    assert "#print-sheet{display:none" in HTML
    assert "aside,main,#print-preview{display:none!important}" in HTML
    assert "#print-sheet{display:block!important}" in HTML
    # 印完清掉打印容器，不留旧内容
    assert "afterprint" in HTML


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout
