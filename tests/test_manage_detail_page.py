"""错题详情单独页（2026-12-05 Tristan 定）：管理页点卡片“详情”后进入单独的
详情页，只显示这一张卡的全部内容，不再和其他卡片排在同一页；详情页顶部有
“返回”按钮，点后回到管理页列表（打开前的位置/筛选状态）。

只做静态断言：结构（独立 section、不在 sec-manage 内）、进详情（隐藏列表
页、显示详情页、记返回状态）、返回（恢复筛选+滚动位置、只重拉列表）、
编辑取消回详情、切页时详情页被藏起。"""
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text(encoding="utf-8")


def _section(html, sec_id):
    start = html.index(f'id="{sec_id}"')
    end = html.index("</section>", start)
    return html[start:end]


def test_detail_is_own_section_not_inside_manage():
    assert 'id="sec-manage-detail"' in HTML
    assert 'id="mg-detail-page"' in HTML
    # 详情容器不在管理页 section 内：列表页只剩列表
    assert "mg-detail-page" not in _section(HTML, "sec-manage")
    assert 'id="mg-detail"' not in HTML  # 旧的列表内嵌详情容器已撤


def test_detail_page_has_back_button():
    sec = _section(HTML, "sec-manage-detail")
    assert "mgBackToList()" in sec
    assert "返回错题管理" in sec
    assert "function mgBackToList" in HTML


def test_show_detail_hides_list_and_shows_only_detail():
    fn = HTML[HTML.index("async function mgShowDetail"):HTML.index("async function mgSaveQuick")]
    assert "$('mg-detail-page')" in fn
    assert "setSec('sec-manage','none')" in fn
    assert "setSec('sec-manage-detail','block')" in fn
    assert "mgSaveReturnState()" in fn  # 进详情前记返回状态
    # 详情内容齐全：题目/错解/正确答案/错因/复习记录/编辑留痕
    for frag in ("ansPair(d)", "errLine(d)", "复习记录", "编辑留痕"):
        assert frag in fn, frag


def test_back_restores_filters_and_scroll_position():
    fn = HTML[HTML.index("function mgBackToList"):HTML.index("async function mgShowDetail")]
    assert "setSec('sec-manage-detail','none')" in fn
    assert "setSec('sec-manage','block')" in fn
    # 恢复打开前的筛选：搜索/学科/难度/状态/错因/排序/孩子
    for frag in ("st.q", "st.subj", "st.difficulty", "st.status", "st.error",
                 "st.sort", "st.profile"):
        assert frag in fn, frag
    assert "st.scrollY" in fn
    # 有返回状态时只重拉列表，不走 loadManage()（它会重建筛选下拉、丢掉已选
    # 学科）；恢复滚动位置在列表重拉完之后
    assert "loadManageList().then(()=>window.scrollTo(0,st.scrollY||0))" in fn


def test_return_state_saved_once_not_overwritten_on_detail():
    fn = HTML[HTML.index("async function mgShowDetail"):HTML.index("async function mgSaveQuick")]
    # 已在详情页（保存后重进）不覆盖返回状态，否则返回位置被刷成详情页顶
    assert "det.style.display==='none'" in fn


def test_edit_cancel_from_detail_returns_to_detail():
    assert "return 'manage-detail'" in HTML  # visibleSection 认详情页
    assert "if(r==='manage-detail'){ mgShowDetail(mgDetailId); return; }" in HTML


def test_switching_pages_hides_detail_section():
    # show()/showSubject() 切页时都藏起详情页，不让它残留
    assert HTML.count("setSec('sec-manage-detail','none')") >= 2
