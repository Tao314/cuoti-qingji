"""错题编辑取消按钮（2026-12-05 21:27 Tristan 报：点取消没反应）。

根因：取消按钮的内联 handler 写的是
  document.getElementById('edit-card')?.style.display='none'
可选链 ?. 不能出现在赋值左边，点一次抛一次 SyntaxError，编辑卡关不掉。
修法：走命名函数 cancelEdit()：关卡、清编辑状态、清空输入框（放弃未保存
的修改）、回到打开编辑前所在的展示页（管理页进来的回管理页）。

顺带：错因分类的取消能关但不丢弃未保存的改动（再打开还是改过的值），
toggleErrorTypeEdit 打开时快照、关闭时恢复；其他取消入口（草稿卡、
孩子编辑、录入预览、取消录入）都调命名函数且能关，未动。
"""
import os
import re
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _extract_fn(html, name):
    """按花括号配对抽出 function name(){...} 的完整源码。"""
    start = html.index("function %s(" % name)
    i = html.index("{", start)
    depth = 0
    for j in range(i, len(html)):
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
            if depth == 0:
                return html[start:j + 1]
    raise AssertionError("unbalanced braces in %s" % name)


def test_cancel_button_calls_cancel_edit():
    html = _html()
    assert 'onclick="cancelEdit()">取消</button>' in html
    assert "getElementById('edit-card')?.style.display='none'" not in html
    assert "function cancelEdit()" in html


def test_cancel_edit_closes_discards_and_returns():
    html = _html()
    fn = _extract_fn(html, "cancelEdit")
    assert "style.display='none'" in fn
    assert "editId=null" in fn and "editProfile=null" in fn
    assert "e-q" in fn and "e-kp" in fn  # 输入框清空，放弃未保存的修改
    assert "editReturn" in fn and "show(r)" in fn  # 回打开前那页


def test_open_edit_records_return_page():
    html = _html()
    assert "editReturn=visibleSection()" in html


def test_no_optional_chain_on_assignment_lhs():
    """全站扫描：?. 后面再跟 = 赋值就是 SyntaxError，一个都不能留。"""
    html = _html()
    bad = re.findall(r"\?\.[\w$\-]+(?:\.[\w$\-]+)*\s*=(?!=|>)", html)
    assert not bad, bad


def test_other_cancel_entries_untouched():
    """其他取消入口仍在、仍调命名函数：草稿卡、孩子编辑、录入预览、取消录入。"""
    html = _html()
    for frag in ("function cancelDraftEdit(id)", "function cancelKidEdit()",
                 "function cancelEntryPreview()", "function cancelBatchEntry()",
                 'onclick="cancelDraftEdit(${id})"',
                 'onclick="cancelKidEdit()"',
                 'onclick="cancelEntryPreview()"',
                 'onclick="cancelBatchEntry()"'):
        assert frag in html, frag


def test_error_type_cancel_restores_unsaved_edits():
    """错因分类取消：关掉后输入框恢复打开前的值，不留未保存的改动。"""
    html = _html()
    assert "etEditSnap" in html
    fn = _extract_fn(html, "toggleErrorTypeEdit")
    assert "etEditSnap[id]" in fn


def test_cancel_edit_runs_in_node():
    """实跑抽出的 cancelEdit / toggleErrorTypeEdit 真函数（最小 DOM stub）。"""
    html = _html()
    harness = """
const fs = require('fs');
const assert = require('assert');
const src = fs.readFileSync(process.argv[2], 'utf8');
const cancelSrc = src.split('###')[0];
const toggleSrc = src.split('###')[1];
let editId = 7, editProfile = 3, editReturn = 'manage';
let etEditSnap = {};
const els = {};
function mk() { return { style: { display: 'block' }, value: 'orig', innerHTML: '<x>kp</x>', textContent: '' }; }
globalThis.$ = (id) => els[id] || (els[id] = mk());
let shown = null;
globalThis.show = (s) => { shown = s; };
eval(cancelSrc);
// 从管理页进来：取消关卡、清状态、清空输入、回管理页
els['edit-card'] = mk(); els['e-q'] = mk(); els['e-q'].value = '改过的题干';
els['e-kp'] = mk();
cancelEdit();
assert.strictEqual(els['edit-card'].style.display, 'none');
assert.strictEqual(editId, null);
assert.strictEqual(editProfile, null);
assert.strictEqual(els['e-q'].value, '');
assert.strictEqual(els['e-kp'].innerHTML, '');
assert.strictEqual(shown, 'manage');
// 从学科页进来：取消只关卡，不跳页
editId = 7; editProfile = 3; editReturn = 'subject'; shown = null;
els['edit-card'] = mk();
cancelEdit();
assert.strictEqual(els['edit-card'].style.display, 'none');
assert.strictEqual(shown, null);
// 错因分类：打开快照、改动、取消后恢复原值
eval(toggleSrc);
els['et-edit-5'] = mk(); els['et-edit-5'].style.display = 'none';
els['et-name-5'] = mk(); els['et-name-5'].value = '审题错误';
els['et-desc-5'] = mk(); els['et-desc-5'].value = '没看清题';
els['et-ex-5'] = mk(); els['et-ex-5'].value = '案例';
els['et-edit-btn-5'] = mk(); els['et-del-5'] = mk();
toggleErrorTypeEdit(5);
assert.strictEqual(els['et-edit-5'].style.display, 'block');
els['et-name-5'].value = '改过的名字';
toggleErrorTypeEdit(5);
assert.strictEqual(els['et-edit-5'].style.display, 'none');
assert.strictEqual(els['et-name-5'].value, '审题错误');
console.log('CANCEL_EDIT_NODE_OK');
"""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "fns.js")
        with open(src, "w", encoding="utf-8") as f:
            f.write(_extract_fn(html, "cancelEdit"))
            f.write("\n###\n")
            f.write(_extract_fn(html, "toggleErrorTypeEdit"))
        js = os.path.join(d, "harness.js")
        with open(js, "w", encoding="utf-8") as f:
            f.write(harness)
        r = subprocess.run(["node", js, src], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CANCEL_EDIT_NODE_OK" in r.stdout
