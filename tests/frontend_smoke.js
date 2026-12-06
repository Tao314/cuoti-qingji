// 前端冒烟：用最小 DOM stub 跑 static/index.html 里的 <script>，
// 验证 show/showSubject 不抛 null 错、多图上传逐张处理、逐题勾选开关确认按钮。
// 用法：node tests/frontend_smoke.js static/index.html
const fs = require('fs');
const vm = require('vm');

const html = fs.readFileSync(process.argv[2], 'utf8');
const m = html.match(/<script>([\s\S]*)<\/script>/);
if (!m) { console.error('no script found'); process.exit(1); }

// ---- 最小 DOM stub ----
const els = new Map();
function makeEl(id) {
  const el = {
    id, style: {}, _html: '', textContent: '', value: '数学',
    disabled: false, checked: true, files: [], dataset: {},
    classList: { toggle() {}, add() {}, remove() {} },
    options: [],
    querySelector() { return null; },
    scrollIntoView() {}, focus() {}, click() {},
    remove() { el._removed = true; },
    insertAdjacentHTML(_pos, s) { el._html += s; },
    querySelectorAll() { return []; },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return el._html; },
    set(v) { el._html = String(v); },
  });
  return el;
}
globalThis.__checked = [];
globalThis.__confirmCalls = [];
globalThis.__batchConfirmCalls = [];
globalThis.__pageHtml = html; // 冒烟断言里查原始页面结构用（vm 里读不到模块级 const html）
globalThis.document = {
  getElementById(id) { if (!els.has(id)) els.set(id, makeEl(id)); return els.get(id); },
  querySelectorAll(sel) {
    if (sel === '.draft-check:checked') return globalThis.__checked;
    return [];
  },
  createElement() { return makeEl('x'); },
  body: makeEl('body'),
};
globalThis.window = globalThis;
globalThis.sessionStorage = { _s: {}, getItem(k) { return this._s[k] ?? null; }, setItem(k, v) { this._s[k] = String(v); }, removeItem(k) { delete this._s[k]; } };
globalThis.location = { href: '' };
globalThis.scrollTo = () => {};
globalThis.alert = () => {};
globalThis.confirm = () => true;

// ---- fetch stub：按 URL 返回最小可用数据 ----
// 草稿并进学科页错题列表（2026-12-03）：/api/questions? 按 subject 返回，
// 科学返回空（复现 Tristan 报的科学页 0 道题），其他科返回 1 道数学草稿。
const draftQ = { id: 101, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
  question_text: '测试题 2(x+3)=14', student_answer: 'x=5', correct_answer: 'x=4', is_wrong: true,
  options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
  observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
  created_at: '2026-12-03' };
const keepQ = { id: 102, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
  question_text: '未勾选题 3+3=6', student_answer: '6', correct_answer: '6', is_wrong: false,
  options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
  observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
  created_at: '2026-12-03' };
let uploadCalls = 0;
globalThis.fetch = async (url, opts) => {
  const u = String(url);
  const ok = (data) => ({ status: 200, ok: true, json: async () => data });
  const err = (status, detail) => ({ status, ok: false, json: async () => ({ detail }) });
  if (u.includes('/api/questions/batch-confirm')) {
    let ids = []; try { ids = (JSON.parse((opts && opts.body) || '{}').items || []).map((x) => x.id); } catch (e) {}
    globalThis.__batchConfirmCalls.push(ids);
    return ok({ confirmed: ids, failed: [], confirm_hints: [], duplicate_warnings: [] });
  }
  if (u.includes('/api/questions/upload')) {
    uploadCalls += 1;
    if (uploadCalls === 2) return err(500, '识别服务挂了');
    return ok({ id: 100 + uploadCalls, recognition_status: 'failed', question_text: '',
      student_answer: '', correct_answer: '', observed_error: '', error_reason: '',
      knowledge_points: [], solution_steps: [], original_image: '1/x.jpg' });
  }
  const cm = u.match(/\/api\/questions\/(\d+)\/confirm/);
  if (cm) { globalThis.__confirmCalls.push(+cm[1]); return ok({ id: +cm[1], recognition_status: 'confirmed' }); }
  if (u.includes('/api/profiles?include_inactive')) return ok([{ id: 1, name: '初三孩子', grade: '初三', subjects: ['数学', '语文', '英语', '科学'], active: true }]);
  if (u.includes('/api/profiles')) return ok([{ id: 1, name: '初三孩子', grade: '初三', subjects: ['数学', '语文', '英语', '科学'], active: true }]);
  if (u.includes('/api/subjects')) return ok({ subjects: ['数学', '语文', '英语', '科学'] });
  if (u.includes('/api/stats')) return ok({ total: 0, mastered: 0, streak: 0, mastery_rate: 0, due: 0, by_subject: [], week: [], week_total: 0 });
  if (u.includes('/api/today')) return ok({ total_due: 0, questions: [] });
  if (u.includes('/api/weak-points')) return ok([]);
  if (u.includes('/api/weekly')) return ok({ new_count: 0, review_count: 0, correct_rate: 0, weak_top3: [], streak: 0, week_start: '2026-12-01', week_end: '2026-12-07' });
  if (u.includes('/api/auth/me')) return ok({ username: 'admin', role: 'admin' });
  if (u.includes('/api/admin/users')) return ok([]);
  if (u.includes('/api/knowledge-points/library')) return ok([]);
  if (u.includes('/api/admin/review-queue')) return ok([]);
  if (u.includes('/api/prompts')) return ok({ output_format_version: 1, stages: [
    { prompt_key: 'paper', prompt_name: '整页识别', task_instruction: '建卡提示词原文', default_instruction: '建卡提示词原文', format_prompt: '', version: 1, is_custom: false }] });
  if (u.match(/\/api\/questions\/402/)) return ok({ id: 402, subject: '数学', question_text: '第二题',
    student_answer: 'x=5', correct_answer: 'x=4', is_wrong: true, error_reason: '去括号漏乘 3',
    error_type: '计算失误', error_type_secondary: '', explanation: '移项要变号',
    topic_knowledge_points: ['一元一次方程'], solution_steps: [] });
  if (u.includes('/api/questions?')) {
    if (u.includes('subject=%E7%A7%91%E5%AD%A6')) return ok([]);
    return ok([draftQ, keepQ]);
  }
  if (u.includes('/api/questions/') && u.includes('/qa')) return ok([]);
  return ok({});
};

const testCode = `
;(async()=>{
  function assert(c,msg){ if(!c) throw new Error('assert failed: '+msg); }
  await new Promise(r=>setTimeout(r,100));
  // 1. show/showSubject：所有页 + 所有科目都不抛 null 错
  for(const s of Object.keys(TITLES)) show(s);
  showSubject('语文'); showSubject('英语'); showSubject('不存在的科目');
  // 2. 多图上传：2 张，1 张成功 1 张失败
  const photo=document.getElementById('photo');
  photo.files=[new File(['x'],'a.jpg',{type:'image/jpeg'}), new File(['y'],'b.jpg',{type:'image/jpeg'})];
  await upload();
  await new Promise(r=>setTimeout(r,100));  // showSubject→loadSubject 是异步的，等列表渲染完再断言
  const listHtml=document.getElementById('subject-list').innerHTML;
  assert(listHtml.includes('draft-check'), 'draft card missing checkbox');
  assert(listHtml.includes('录入勾选的题'), 'missing confirm-selected button');
  const fbHtml=document.getElementById('subject-feedback').innerHTML;
  assert(fbHtml.includes('上传失败'), 'missing failure card for 2nd file');
  // 3. 勾选开关确认按钮
  globalThis.__checked=[{dataset:{qid:101}}];
  updateConfirmBtn();
  assert(document.getElementById('btn-confirm-selected').disabled===false, 'confirm btn should enable when 1 checked');
  globalThis.__checked=[];
  updateConfirmBtn();
  assert(document.getElementById('btn-confirm-selected').disabled===true, 'confirm btn should disable when 0 checked');
  // 4. 只确认勾选的题：一次调批量确认接口（2026-12-04 修串行卡顿）
  // 草稿 101 没有选项：选项框留空，空选项不拦确认（stub 元素默认值是 '数学'，
  // 不清掉会被选项编号检查当成一行缺编号的选项拦住）。
  document.getElementById('d-opt-101').value='';
  globalThis.__checked=[{dataset:{qid:101}}];
  await confirmSelected();
  assert(JSON.stringify(globalThis.__batchConfirmCalls)==='[[101]]', 'confirmSelected should call batch-confirm once with [101], got '+JSON.stringify(globalThis.__batchConfirmCalls));
  assert(JSON.stringify(globalThis.__confirmCalls)==='[]', 'confirmSelected must not call single confirm per question, got '+JSON.stringify(globalThis.__confirmCalls));
  // 4b. 选项缺编号不再拦录入（2026-12-05 17:37 Tristan 定：错题卡不需要
  // 待确认，确认入库关口都去掉，录入直接入库，缺的进库后在错题管理里补）。
  document.getElementById('d-opt-101').value='吸气1次\\n呼气1次';
  globalThis.__batchConfirmCalls=[];
  await confirmSelected();
  assert(JSON.stringify(globalThis.__batchConfirmCalls)==='[[101]]', 'confirmSelected should batch-confirm even when options lack letters, got '+JSON.stringify(globalThis.__batchConfirmCalls));
  document.getElementById('d-opt-101').value='';
  // 4c. 单题“录入”按钮（2026-12-06 23:58 Tristan 定）：只录当前一道，
  // 走同一批 batch-confirm（单条 items），不调单条 /confirm；成功反馈
  // “已入库 1 道”，该卡消失、其余卡留着；“编辑”入口还在卡上。
  globalThis.__batchConfirmCalls = [];
  globalThis.__confirmCalls = [];
  setBatchView([101, 102]);
  await new Promise(r=>setTimeout(r,100));
  const listBefore=document.getElementById('subject-list').innerHTML;
  assert(listBefore.includes('draft-check'), 'batch view should show cards before single entry');
  assert(listBefore.includes('confirmSingle(101,this)') && listBefore.includes('>录入</button>'), 'draft card should have single entry button');
  assert(listBefore.includes('id="draft-edit-btn-101"') && listBefore.includes('>编辑</button>'), 'draft card should keep edit button beside entry button');
  await confirmSingle(101, document.getElementById('draft-single-btn-101'));
  await new Promise(r=>setTimeout(r,100));
  assert(JSON.stringify(globalThis.__batchConfirmCalls)==='[[101]]', 'confirmSingle should batch-confirm once with [101], got '+JSON.stringify(globalThis.__batchConfirmCalls));
  assert(JSON.stringify(globalThis.__confirmCalls)==='[]', 'confirmSingle must not call single confirm, got '+JSON.stringify(globalThis.__confirmCalls));
  assert(document.getElementById('draft-101')._removed===true, 'entered card should be removed from view');
  assert(document.getElementById('draft-102')._removed!==true, 'other card should stay');
  assert(document.getElementById('subject-feedback').innerHTML.includes('已入库 1 道'), 'single entry should give feedback');
  const listAfter=document.getElementById('subject-list').innerHTML;
  assert(listAfter.includes('未勾选题'), 'remaining card should stay in batch view, got '+listAfter);
  assert(!listAfter.includes('测试题'), 'entered card should be gone from batch view');
  // 5. 提示词设置：2026-12-06 单提示词，只留建卡一套（整页识别），
  // 一段可编辑提示词、无输出格式块，有保存/恢复默认
  await loadPrompts();
  const ph=document.getElementById('prompts-list').innerHTML;
  assert(ph.includes('prompt-paper'), 'prompt textarea missing for paper');
  assert(!ph.includes('prompt-vision') && !ph.includes('prompt-analyze'), 'only paper prompt should be in settings');
  assert(ph.includes('提示词（可改）'), 'single prompt label missing');
  assert(!ph.includes('输出格式') && !ph.includes('任务说明'), 'two-segment labels must be gone');
  assert(ph.includes("savePrompt('paper'"), 'prompt save button missing');
  assert(ph.includes("restorePrompt('paper'"), 'prompt restore button missing');
  assert(ph.includes("savePrompt('paper'"), 'prompt save button missing');
  assert(ph.includes("restorePrompt('paper'"), 'prompt restore button missing');
  // 6. 切到无题学科：不出现别科草稿，只显示去错题库的提示；再进一次本批视图恢复
  showSubject('科学');
  await new Promise(r=>setTimeout(r,100));
  const sciList=document.getElementById('subject-list').innerHTML;
  assert(sciList.includes('去错题库查看全部'), 'science list should point to manage page, got '+sciList);
  assert(!sciList.includes('draft-check'), 'science list must not show other subjects drafts');
  assert(!sciList.includes('测试题'), 'science list must not show other subjects questions');
  showSubject('数学');
  await new Promise(r=>setTimeout(r,100));
  setBatchView([101]);
  await new Promise(r=>setTimeout(r,100));
  assert(document.getElementById('subject-list').innerHTML.includes('draft-check'), 'batch view should show new cards after setBatchView');
  assert(document.getElementById('batch-summary').innerHTML.includes('总计识别 1 题'), 'batch summary should count new cards, got '+document.getElementById('batch-summary').innerHTML);
  assert(document.getElementById('batch-summary').innerHTML.includes('做错了 1 张'), 'batch summary should count wrong cards');
  // 6b 已删：2026-12-05 学科页撤掉一键全部录入工具栏，批量确认只走
  // 本批视图的“确认勾选的题”（confirmSelected，第 4 步已覆盖）。
  // 7. 档案切换后重练科目不带旧档案的学科：sessionStorage 里存着旧档案的“物理”，
  // 新档案学科里没有物理时应重置为全部，不拿旧学科去取题
  sessionStorage.setItem('wq-review-subject', '物理');
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => { const u = String(url);
    if (u.includes('/api/review/session')) return { status: 200, ok: true, json: async () => ({ session: { id: 7, status: 'active' } }) };
    return origFetch(url); };
  await loadReview();
  await new Promise(r=>setTimeout(r,100));
  globalThis.fetch = origFetch;
  assert(reviewSubject === '', 'stale review subject should reset when not in current profile subjects, got ' + reviewSubject);
  assert(sessionStorage.getItem('wq-review-subject') === null, 'stale review subject should be cleared from sessionStorage');
  assert(document.getElementById('review-subj').value === '', 'review subject picker should reset to all subjects');
  // 8. 孩子管理入口恢复：进设置页即拉孩子列表，新增/编辑/停用/删除的入口都在
  show('settings');
  await new Promise(r=>setTimeout(r,100));
  const kidsHtml = document.getElementById('kids-list').innerHTML;
  assert(kidsHtml.includes('初三孩子'), 'kids list should load on settings page, got ' + kidsHtml);
  assert(kidsHtml.includes('编辑') && kidsHtml.includes('停用') && kidsHtml.includes('删除'), 'kids list should have edit/toggle/delete buttons');
  // 8b. 设置二级菜单：进设置页先是菜单，点孩子管理进子页，返回回菜单
  assert(document.getElementById('settings-menu').style.display === '', 'settings should open on menu');
  assert(document.getElementById('kids-card').style.display === 'none', 'kids card should be hidden until entered');
  showSettingsPage('kids');
  assert(document.getElementById('settings-menu').style.display === 'none', 'menu should hide on sub page');
  assert(document.getElementById('kids-card').style.display === '', 'kids card should show after entering');
  showSettingsMenu();
  assert(document.getElementById('settings-menu').style.display === '', 'back should return to menu');
  assert(document.getElementById('kids-card').style.display === 'none', 'kids card should hide after back');
  // 8b2. 管理页三张大统计卡已撤（2026-12-05 22:58 Tristan 定）：总量/待复习/
  // 已掌握大卡、mgOpenCard 点进筛选、“正在看”重复行一起去掉；学科筛选移到
  // 孩子选择同一行，搜索区里不再有学科下拉；设置中心错题管理入口已撤。
  const __html = globalThis.__pageHtml;
  assert(!__html.includes('id="mg-total"'), 'big total card should be gone');
  assert(!__html.includes('id="mg-due"'), 'big due card should be gone');
  assert(!__html.includes('id="mg-mastered"'), 'big mastered card should be gone');
  assert(!__html.includes('mgOpenCard'), 'mgOpenCard should be gone');
  assert(!__html.includes('id="mg-profile-note"'), 'profile note should be gone');
  assert(!__html.includes('正在看：'), 'profile note text should be gone');
  assert(__html.indexOf('id="mg-subj"') < __html.indexOf('搜索、筛选、排序'), 'subject filter should be in the top row, not the search area');
  assert(__html.indexOf('id="mg-profile"') < __html.indexOf('id="mg-subj"'), 'subject filter should sit after the profile picker');
  assert(!__html.includes('<span>错题管理</span><button'), 'settings manage entry should be gone');
  assert(__html.split('返回设置菜单').length - 1 === 1, 'only the settings sub-page back button should remain');
  // 8c. 主菜单去掉学科（2026-12-05 Tristan 定）：侧栏不再有「学科 ▾」按钮，
  // 学科页从首页各科卡片进；科目下拉 JS 留着，菜单默认收起、点开显示、
  // 选科后收起并切到该科，showSubject 不抛错。
  assert(document.getElementById('subject-nav').style.display === 'none', 'subject menu should start collapsed');
  toggleSubjectDrop({ stopPropagation() {} });
  assert(document.getElementById('subject-nav').style.display === 'block', 'subject menu should open on toggle');
  showSubject('语文');
  assert(document.getElementById('subject-nav').style.display === 'none', 'subject menu should close after picking');
  assert(document.getElementById('sec-subject').style.display === 'block', 'subject section should show after picking');
  assert(document.getElementById('page-title').textContent === '语文', 'title should show current subject');
  // 9. 本批视图（2026-12-05 Tristan 定：学科页只呈现本次录入的新卡，
  // 已入库的卡不渲染）：本批 4 张卡按 AI 顺序排，总览只算本批；
  // 没有本批视图时只显示去错题库的提示，已入库的卡一道也不渲染。
  // “仅显示 AI 预判的错题”筛选随旧工具栏一起撤了，不再有。
  const wrongDraft = { id: 101, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '测试题 2(x+3)=14', student_answer: 'x=5', correct_answer: 'x=4', is_wrong: true,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    created_at: '2026-12-03' };
  const rightDraft = { id: 102, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '全对题 1+1=2', student_answer: '2', correct_answer: '2', is_wrong: false,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    created_at: '2026-12-03' };
  const confirmedRight = { id: 103, subject: '数学', recognition_status: 'confirmed', collection_status: 'collected',
    question_text: '已确认全对题', student_answer: '2', correct_answer: '2', is_wrong: false,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    wrong_count: 1, interval_stage: 0, next_review_date: '2026-12-10', created_at: '2026-12-03' };
  const confirmedWrong = { id: 104, subject: '数学', recognition_status: 'confirmed', collection_status: 'collected',
    question_text: '已确认错题', student_answer: 'x=5', correct_answer: 'x=4', is_wrong: true,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    wrong_count: 2, interval_stage: 1, next_review_date: '2026-12-05', created_at: '2026-12-03' };
  subjectQs = [wrongDraft, rightDraft, confirmedRight, confirmedWrong];
  lastBatchIds = [104, 102, 101, 103]; lastBatchSubject = '数学'; curSubject = '数学';
  renderSubjectList();
  let lh = document.getElementById('subject-list').innerHTML;
  // 按 lastBatchIds 的顺序（AI 返回顺序），不是服务端倒序
  const order = [lh.indexOf('已确认错题'), lh.indexOf('全对题'), lh.indexOf('测试题'), lh.indexOf('已确认全对题')];
  assert(order.every((v, i) => i === 0 || v > order[i - 1]), 'batch view should follow AI order, got ' + JSON.stringify(order));
  const sum = document.getElementById('batch-summary').innerHTML;
  assert(sum.includes('总计识别 4 题'), 'batch summary should count 4, got ' + sum);
  assert(sum.includes('做错了 2 张') && sum.includes('正确 2 张') && sum.includes('没做 0 张'), 'batch summary should count wrong/right/not-done, got ' + sum);
  assert(sum.includes('去错题库查看全部'), 'batch summary should link to manage page');
  // 清掉本批视图：已入库的卡也不渲染，只剩提示
  clearBatchView(); renderSubjectList();
  lh = document.getElementById('subject-list').innerHTML;
  assert(!lh.includes('测试题') && !lh.includes('已确认错题'), 'without batch view stored cards must not render, got ' + lh);
  assert(lh.includes('去错题库查看全部'), 'empty batch view should point to manage page');
  // 10. 选项编号检查（2026-12-04 第 464 题实报）：带编号的正常选项不能被
  // 误判缺编号——“A. 尽情”点后有个空格，正则必须允许；裸选项仍要拦。
  assert(JSON.stringify(optionsMissingLetters(['A. 尽情','B. 尽头','C. 完了','D. 完结'])) === '[]',
    'lettered options with space after dot should pass, got ' + JSON.stringify(optionsMissingLetters(['A. 尽情','B. 尽头','C. 完了','D. 完结'])));
  assert(JSON.stringify(optionsMissingLetters(['A、尽情','B) 尽头','C．完了','D 完结'])) === '[]',
    'other letter styles should pass');
  assert(optionsMissingLetters(['尽情','尽头','完了','完结']).length === 4,
    'bare options should all be flagged');
  assert(JSON.stringify(optionsMissingLetters(['A. 尽情','尽头']).map(x=>x.i)) === '[1]',
    'only the bare line should be flagged');
  assert(optionsMissingMsg(['A. 尽情','B. 尽头','C. 完了','D. 完结']) === '',
    'lettered options should produce no missing message');
  // 11. LaTeX 显示（2026-12-05 Tristan 报：题目栏只见原始 $...$）：
  // 草稿卡题目/答案是 textarea、KaTeX 进不去，框下必须有渲染预览；
  // 编辑框仍是原始文本；输入时预览同步刷新；题库卡/测试卡保留原文供 tex() 渲染。
  const latexQ = { id: 201, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '已知 $\\triangle ABC \\sim \\triangle DEF$，求 $\\frac{\\sqrt{5}-1}{2}$',
    student_answer: '$(\\sqrt{5}-1)/2', correct_answer: '$\\frac{\\sqrt{5}-1}{2}$', is_wrong: false,
    options: ['A. $\\frac{1}{2}$', 'B. 1'], knowledge_points: [], solution_steps: ['$\\frac{\\sqrt{5}-1}{2}$'],
    error_reason: '', error_type: '', observed_error: '', original_image: '', original_sliced: 0,
    needs_manual_crop: false, created_at: '2026-12-03' };
  const dc = draftCard(latexQ, 0);
  assert(dc.indexOf('id="mp-q-201"') !== -1, 'draft card should have question math preview');
  assert(dc.indexOf('id="mp-s-201"') !== -1 && dc.indexOf('id="mp-a-201"') !== -1, 'draft card should have answer previews');
  assert(dc.indexOf('id="mp-opt-201"') !== -1 && dc.indexOf('id="mp-steps-201"') !== -1, 'draft card should have options/steps previews');
  assert(dc.indexOf('$\\triangle ABC') !== -1, 'preview must keep raw $...$ for KaTeX to render');
  assert(dc.indexOf('oninput="syncMathPreview(this,') !== -1, 'preview should sync on input');
  const prevEl = document.getElementById('mp-q-201');
  syncMathPreview({ value: '$\\sqrt{2}$' }, 'mp-q-201');
  assert(prevEl.innerHTML.indexOf('$\\sqrt{2}$') !== -1, 'syncMathPreview should refresh preview text, got ' + prevEl.innerHTML);
  const qc = qCard(latexQ, false, true);
  assert(qc.indexOf('$\\triangle ABC') !== -1 && qc.indexOf('class="qtext"') !== -1, 'qCard should keep raw $...$ in .qtext for tex()');
  // 2026-12-05 21:28 Tristan 报第 14 题：AI 有时用 \(...\) 定界符（若\(AB=2\)，
  // \(AD=4\)、配图 \(AE\perp BD\)），题库卡也要原样留给 tex() 渲染，不能丢。
  const parenQ = { id: 202, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '14. 若\\(AB=2\\)，\\(AD=4\\)，求 BD 的长', student_answer: '\\(BD=2\\sqrt{5}\\)',
    correct_answer: '\\(BD=2\\sqrt{5}\\)', is_wrong: false, options: [], knowledge_points: [],
    solution_steps: [], error_reason: '', error_type: '', observed_error: '', original_image: '',
    original_sliced: 0, needs_manual_crop: false, created_at: '2026-12-03', figure_text: '\\(AE\\perp BD\\)' };
  const pqc = qCard(parenQ, false, true);
  assert(pqc.indexOf('\\(AB=2\\)') !== -1 && pqc.indexOf('class="qtext"') !== -1, 'qCard should keep raw \\(...\\) in .qtext for tex()');
  assert(pqc.indexOf('\\(AE\\perp BD\\)') !== -1, 'qCard should keep raw \\(...\\) figure text for tex()');
  const tq = testQCard(latexQ, 0);
  assert(tq.indexOf('$\\triangle ABC') !== -1, 'testQCard should keep raw $...$ for tex()');
  // 12. 展示态为主（2026-12-05 21:21 Tristan 定）：草稿卡默认展示区可见、
  // 编辑区隐藏，右上角“编辑”点开才进编辑态；完成编辑回展示态，展示按
  // 编辑框当前值刷新；取消整卡恢复。
  assert(dc.indexOf('id="draft-view-201"') !== -1, 'draft card should have display section');
  assert(dc.indexOf('id="draft-edit-201" style="display:none"') !== -1, 'draft card edit section should start hidden');
  assert(dc.indexOf('id="draft-edit-btn-201"') !== -1 && dc.indexOf('>编辑</button>') !== -1, 'draft card should have edit button top-right');
  const viewPart = dc.slice(0, dc.indexOf('id="draft-edit-201"'));
  assert(viewPart.indexOf('class="qtext"') !== -1 && viewPart.indexOf('$\\triangle ABC') !== -1, 'display section should render question with raw $...$ for KaTeX');
  assert(viewPart.indexOf('批复：') !== -1, 'display section should show verdict');
  assert(viewPart.indexOf('id="d-q-201"') === -1, 'display section must not contain edit textareas');
  document.getElementById('draft-edit-201').style.display = 'none';
  toggleDraftEdit(201);
  assert(document.getElementById('draft-edit-201').style.display === 'block', 'edit should open on toggle');
  assert(document.getElementById('draft-view-201').style.display === 'none', 'display should hide while editing');
  assert(document.getElementById('draft-edit-btn-201').textContent === '收起', 'edit button should read 收起 while editing');
  toggleDraftEdit(201);
  assert(document.getElementById('draft-edit-201').style.display === 'none', 'edit should close on second toggle');
  assert(document.getElementById('draft-view-201').style.display === 'block', 'display should return after editing');
  assert(document.getElementById('draft-view-201').innerHTML.indexOf('批复：') !== -1, 'display should refresh from form values after editing');
  // 13. 候选项展示分行（2026-12-05 23:18/23:19 Tristan 定）：题干一段，A/B/C/D 每项一行；
  // 只改展示，不改存库、不改 AI 原文；options 数组有就用它，没有就拆题干里嵌着的选项。
  const sp1 = splitStemOptions({ question_text: '下列说法正确的是（ ）A. 苹果 B. 香蕉 C. 橙子 D. 葡萄', options: [] });
  assert(sp1.stem === '下列说法正确的是（ ）', 'stem should stop before A, got ' + sp1.stem);
  assert(sp1.opts.length === 4 && sp1.opts[0] === 'A. 苹果' && sp1.opts[3] === 'D. 葡萄', 'embedded options should split one per line');
  const sp2 = splitStemOptions({ question_text: '求 x 的值', options: ['A. 1', 'B. 2'] });
  assert(sp2.stem === '求 x 的值' && sp2.opts.length === 2, 'options array should win when present');
  const sp3 = splitStemOptions({ question_text: '如图 A 所示，求阴影面积', options: [] });
  assert(sp3.stem === '如图 A 所示，求阴影面积' && sp3.opts.length === 0, 'lone A. marker must not split');
  const sp4 = splitStemOptions({ question_text: '（1）选出正确的 A. 甲 B. 乙\\n（2）再选一个 C. 丙 D. 丁', options: [] });
  assert(sp4.opts.length === 0, 'options followed by next sub-question must not split, got ' + JSON.stringify(sp4.opts));
  const sp5 = splitStemOptions({ question_text: '下列正确的是（ ）A. $x=1$ B. 2 C. 3 D. 4', options: [] });
  assert(sp5.opts.length === 4 && sp5.opts[0].indexOf('$x=1$') !== -1, 'math in options must survive the split');
  const oh = optsHtml({ question_text: '下列说法正确的是（ ）A. 苹果 B. 香蕉', options: [] });
  assert(oh.indexOf('<div>A. 苹果</div><div>B. 香蕉</div>') !== -1, 'optsHtml should render one div per option, got ' + oh);
  // 重做页走同一拆分：题干里不再含选项，选项另起一段、每项一行
  const rq = { id: 301, subject: '数学', question_text: '下列说法正确的是（ ）A. 苹果 B. 香蕉 C. 橙子 D. 葡萄', interval_stage: 0, consecutive_wrong: 0 };
  renderReviewQuestion(rq);
  const roundHtml = document.getElementById('round').innerHTML;
  assert(roundHtml.indexOf('下列说法正确的是（ ）</div>') !== -1, 'review stem should exclude options');
  assert(roundHtml.indexOf('<div>A. 苹果</div>') !== -1, 'review should show options one per line');
  // 横向溢出总闸（2026-12-05 23:17）：照 fund 的做法，全端防撑破、长文本换行
  assert(globalThis.__pageHtml.indexOf('overflow-x:clip') !== -1, 'page must carry overflow-x clip guard');
  assert(globalThis.__pageHtml.indexOf('.katex-display{overflow-x:auto') !== -1, 'display math must scroll inside instead of bursting the page');
  assert(globalThis.__pageHtml.indexOf('img,input,select,button,textarea{max-width:100%}') !== -1, 'media and controls must not exceed container width');
  // 14. Markdown 表格与段落（2026-12-05 23:33 Tristan 报：第 26 题化学题实验数据表被压成一行）：
  // 展示时保留 AI 原文的段落和换行，Markdown 表格渲染成真表格；只改展示，不改存库。
  const mdIn = '实验数据如下：\\n| 实验次数 | 第1次 | 第2次 |\\n|---|---:|---:|\\n| 加入CaCl2溶液的质量/克 | 20.0 | 20.0 |';
  const mdOut = mathHtml(mdIn);
  assert(mdOut.indexOf('<table class="md-table">') !== -1, 'GFM table should render as a real table, got ' + mdOut);
  assert(mdOut.indexOf('>实验次数</th>') !== -1, 'table header cell should survive');
  assert(mdOut.indexOf('text-align:right') !== -1, '---: column should align right');
  assert(mdOut.indexOf('20.0') !== -1, 'table body cell should survive');
  assert(mdOut.indexOf('| 实验次数 |') === -1, 'pipe text must not leak into rendered output');
  assert(mdOut.indexOf('实验数据如下：') !== -1, 'text before the table should stay');
  assert(mathHtml('求 x 的值') === esc('求 x 的值'), 'plain single-line text must pass through unchanged');
  assert(mathHtml('A|B 的概率 $P(A|B)$') === esc('A|B 的概率 $P(A|B)$'), 'pipe text without a delimiter row must not become a table');
  const mdMath = mathHtml('| 式子 | 值 |\\n|---|---|\\n| $P(A|B)$ | 0.5 |');
  assert(mdMath.indexOf('$P(A|B)$') !== -1, 'pipe inside $...$ must not split the cell');
  const mdMulti = mathHtml('第一段。\\n\\n第二段。\\n第三行。');
  assert(mdMulti.indexOf('第一段。\\n\\n第二段。\\n第三行。') !== -1, 'paragraphs and line breaks must survive in the raw text for pre-line CSS');
  // 重做页题干含表时也渲染成真表格
  const rq2 = { id: 302, subject: '化学', question_text: mdIn, interval_stage: 0, consecutive_wrong: 0 };
  renderReviewQuestion(rq2);
  const roundHtml2 = document.getElementById('round').innerHTML;
  assert(roundHtml2.indexOf('<table class="md-table">') !== -1, 'review stem table should render as a real table');
  assert(roundHtml2.indexOf('| 实验次数 |') === -1, 'review stem must not show raw pipe text');
  // 15. 重做题卡三行按钮 + 翻卡（2026-12-05 23:39 Tristan 定）：查看行/判定行/翻卡行；
  // 上一题/下一题走栈；没判完且已是最后一张时下一题灰掉；查看按需取整题。
  // 2026-12-06 15:43 Tristan 定：“提示”按钮去掉；15:44 “录入时的错误答案”改成
  // “错误答案以及错误原因”，点开同时显示错误答案和错误原因（做对的卡没有错因，
  // 只显示错误答案，不显示“待判断”占位）；15:45 第一行再加“题目解析”和“题目知识点”。
  reviewStack=[]; reviewStackIdx=-1; reviewFullQ=null;
  const qA={id:401,subject:'数学',question_text:'第一题',interval_stage:0,consecutive_wrong:0,options:[],figure_images:[]};
  const qB={id:402,subject:'数学',question_text:'第二题',interval_stage:0,consecutive_wrong:0,options:[],figure_images:[]};
  reviewStack.push({q:qA,res:'correct',data:{review:{independent_correct:true,stage_before:0,stage_after:1}},full:null,view:null});
  reviewStack.push({q:qB,res:null,data:null,full:null,view:null});
  reviewStackIdx=1;
  renderReviewQuestion(qB);
  const navHtml=document.getElementById('round').innerHTML;
  assert(navHtml.indexOf('id="review-view-row"')!==-1,'card should have view row');
  assert(navHtml.indexOf('id="review-judge-row"')!==-1,'card should have judge row');
  assert(navHtml.indexOf('id="review-nav-row"')!==-1,'card should have nav row');
  assert(navHtml.indexOf('错误答案以及错误原因')!==-1 && navHtml.indexOf('正确答案')!==-1 && navHtml.indexOf('题目解析')!==-1 && navHtml.indexOf('题目知识点')!==-1,'view row should have the four view buttons');
  assert(navHtml.indexOf('btn-review-hint')===-1 && navHtml.indexOf('>提示</button>')===-1,'hint button must be gone');
  assert(navHtml.indexOf('上一题')!==-1 && navHtml.indexOf('下一题')!==-1 && navHtml.indexOf('退出')!==-1,'nav row should have prev/next/exit');
  assert(document.getElementById('btn-review-next').disabled===true,'next should be disabled on unanswered last card');
  assert(document.getElementById('btn-review-prev').disabled===false,'prev should be enabled when there is a previous card');
  reviewPrev();
  assert(document.getElementById('round').innerHTML.indexOf('第一题')!==-1,'prev should show the previous card');
  assert(document.getElementById('btn-review-next').disabled===false,'next should be enabled after going back');
  reviewNext();
  assert(document.getElementById('round').innerHTML.indexOf('第二题')!==-1,'next should return to the current card');
  await reviewShowWrong(402);
  let vb=document.getElementById('review-view-box').innerHTML;
  assert(vb.indexOf('错误答案以及错误原因')!==-1,'wrong-answer view should show');
  assert(vb.indexOf('x=5')!==-1 && vb.indexOf('去括号漏乘 3')!==-1,'wrong-answer view should show both the wrong answer and the error reason');
  await reviewShowAnswer(402);
  vb=document.getElementById('review-view-box').innerHTML;
  assert(vb.indexOf('正确答案')!==-1 && vb.indexOf('x=4')!==-1,'correct-answer view should show');
  await reviewShowExplanation(402);
  vb=document.getElementById('review-view-box').innerHTML;
  assert(vb.indexOf('题目解析')!==-1 && vb.indexOf('移项要变号')!==-1,'explanation view should show');
  await reviewShowKnowledge(402);
  vb=document.getElementById('review-view-box').innerHTML;
  assert(vb.indexOf('题目知识点')!==-1 && vb.indexOf('一元一次方程')!==-1,'knowledge view should show');
  await reviewShowKnowledge(402);
  assert(document.getElementById('review-view-box').innerHTML==='','clicking the same view button again should hide it');
  // 错因行不给占位：做对的卡、没错因文字的待判断卡都不显示错因部分
  assert(reviewErrLine({is_wrong:false,error_reason:'',error_type:'待判断'})==='','correct card must not show an error-reason part');
  assert(reviewErrLine({is_wrong:null,error_reason:'',error_type:'待判断'})==='','unjudged card without reason text must not show a 待判断 placeholder');
  assert(reviewErrLine({is_wrong:true,error_reason:'去括号漏乘',error_type:'计算失误'}).indexOf('去括号漏乘')!==-1,'wrong card with reason must show it');
  // 16. 做对的卡不显示错因相关（2026-12-06 Tristan 定）：错因行、
  // 知识点标签隐藏，只在做错/待判断的卡上显示；题目解析照常显示。
  // 题目知识点例外（10:59 版提示词改成每题都填）：做对的卡也要显示。
  const correctQ={id:501,subject:'英语',question_text:'about',student_answer:'about',correct_answer:'about',is_wrong:false,error_type:'待判断',error_reason:'',topic_knowledge_points:['介词'],knowledge_points:['介词用法'],explanation:'解析照常显示',figure_text:''};
  const wrongQ=Object.assign({},correctQ,{id:502,is_wrong:true});
  const undQ=Object.assign({},correctQ,{id:503,is_wrong:null});
  assert(errLine(correctQ)==='','correct card must hide errLine, got '+errLine(correctQ));
  assert(errLine(wrongQ).includes('错因类型：待判断'),'wrong card must show errLine');
  assert(errLine(undQ).includes('错因类型：待判断'),'unjudged card must still show errLine');
  assert(explLine(correctQ).includes('题目知识点'),'correct card must show topic knowledge points (10:59 prompt fills them for every card)');
  assert(explLine(correctQ).includes('解析照常显示'),'correct card must still show explanation');
  assert(explLine(wrongQ).includes('题目知识点'),'wrong card must show topic knowledge points');
  assert(kpHtml(correctQ)==='','correct card must hide knowledge point tags');
  assert(kpHtml(wrongQ).includes('介词用法'),'wrong card must show knowledge point tags');
  const tc=testQCard(correctQ,11);
  assert(!tc.includes('错因')&&tc.includes('>题目知识点：')&&!tc.includes('>知识点：'),'test preview correct card must hide error reason/kp tags but show topic knowledge points, got '+tc);
  assert(tc.includes('解析照常显示'),'test preview correct card must still show explanation');
  const tw=testQCard(wrongQ,11);
  assert(tw.includes('错因类型：待判断')&&tw.includes('题目知识点')&&tw.includes('知识点：'),'test preview wrong card must show error reason/topic/kp');
  // 2026-12-06 Tristan 定：待判断是兜底不是错因——有错因文字时测试预览也只
  // 显示文字，不拼“（待判断）”/“错因：待判断 · …”；没文字时才出现类型行。
  const pendReasonQ=Object.assign({},correctQ,{id:504,is_wrong:true,error_reason:'介词使用错误。此处表达的是……'});
  const tp=testQCard(pendReasonQ,11);
  assert(tp.includes('错因：介词使用错误')&&!tp.includes('待判断'),'test preview pending card with reason must show only the reason, got '+tp);
  // 17. 识别结果卡直接展示题目解析和题目知识点（2026-12-06 15:49 Tristan 定）：
  // 有就显示，空就不显示（和重做页“题目解析 / 题目知识点”按钮点开显示不同，
  // 这里是卡上直接展示）
  const explQ=Object.assign({},correctQ,{id:505,is_wrong:true,error_reason:'没通分直接加了',
    explanation:'先通分再相加，注意约分。',topic_knowledge_points:['分数加法','约分']});
  const dc2=draftCard(explQ,4);
  assert(dc2.indexOf('题目解析：')!==-1 && dc2.indexOf('先通分再相加')!==-1,'recognition card should show explanation directly');
  assert(dc2.indexOf('题目知识点：')!==-1 && dc2.indexOf('分数加法')!==-1,'recognition card should show topic knowledge points directly');
  const dc3=draftCard(Object.assign({},correctQ,{id:506,explanation:'',topic_knowledge_points:[]}),5);
  assert(dc3.indexOf('题目解析：')===-1 && dc3.indexOf('题目知识点：')===-1,'recognition card without explanation/KPs must not show empty placeholders');
  // 打印答案版也印题目知识点（解析本来就有，知识点是这次补上的）
  const pc=printCardHtml(explQ,0,'answers');
  assert(pc.indexOf('题目知识点：')!==-1 && pc.indexOf('分数加法')!==-1,'print answers card should show topic knowledge points');
  assert(printCardHtml(explQ,0,'questions').indexOf('题目知识点：')===-1,'print questions card must not show answers');
  // 18. 录入后未勾选的题还留在识别结果区（2026-12-06 Tristan 报：
  // 入库提示说“未勾选的题仍留在草稿里”，实际 confirm 后 clearBatchView
  // 把本批视图清了，未勾选的题在库里留着却在哪都找不回来；且全勾选时根本
  // 没有未勾选的题，那句话也照写）。
  const keepQ18 = { id: 102, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '未勾选题 3+3=6', student_answer: '6', correct_answer: '6', is_wrong: false,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    created_at: '2026-12-03' };
  const draftQ18 = { id: 101, subject: '数学', recognition_status: 'draft', collection_status: 'pending_collected',
    question_text: '测试题 2(x+3)=14', student_answer: 'x=5', correct_answer: 'x=4', is_wrong: true,
    options: [], knowledge_points: [], solution_steps: [], error_reason: '', error_type: '',
    observed_error: '', original_image: '', original_sliced: 0, needs_manual_crop: false,
    created_at: '2026-12-03' };
  subjectQs = [draftQ18, keepQ18]; lastBatchIds = [101, 102]; lastBatchSubject = '数学'; curSubject = '数学';
  renderSubjectList();
  let lh18 = document.getElementById('subject-list').innerHTML;
  assert(lh18.indexOf('测试题') !== -1 && lh18.indexOf('未勾选题') !== -1, 'batch view should show both cards before confirm, got ' + lh18);
  globalThis.__checked = [{ dataset: { qid: 101 } }];
  await confirmSelected();
  await new Promise(r => setTimeout(r, 100));
  assert(JSON.stringify(lastBatchIds) === '[102]', 'unchecked card should stay in batch view, got ' + JSON.stringify(lastBatchIds));
  lh18 = document.getElementById('subject-list').innerHTML;
  assert(lh18.indexOf('未勾选题') !== -1, 'unchecked card should still render after confirm, got ' + lh18);
  assert(lh18.indexOf('测试题') === -1, 'confirmed card should leave the batch view');
  const fb18 = document.getElementById('subject-feedback').innerHTML;
  assert(fb18.indexOf('已入库 1 道') !== -1, 'confirm message should say 1 entered, got ' + fb18);
  assert(fb18.indexOf('未勾选的 1 道题还在这批识别结果里') !== -1, 'confirm message should say where the unchecked card is, got ' + fb18);
  assert(fb18.indexOf('草稿里') === -1, 'confirm message must not say 草稿里, got ' + fb18);
  // 18b 全勾选：视图清掉，提示不提未勾选
  document.getElementById('subject-feedback').innerHTML = '';
  subjectQs = [draftQ18]; lastBatchIds = [101]; lastBatchSubject = '数学';
  renderSubjectList();
  globalThis.__checked = [{ dataset: { qid: 101 } }];
  await confirmSelected();
  await new Promise(r => setTimeout(r, 100));
  assert(lastBatchIds === null, 'batch view should clear when nothing remains');
  const fb18b = document.getElementById('subject-feedback').innerHTML;
  assert(fb18b.indexOf('已入库 1 道') !== -1, 'confirm message should say 1 entered, got ' + fb18b);
  assert(fb18b.indexOf('未勾选') === -1, 'confirm message must not mention unchecked when all were checked, got ' + fb18b);
  console.log('FRONTEND_SMOKE_PASS');
})().catch(e=>{ console.error('FRONTEND_SMOKE_FAIL', e && e.stack || e); process.exit(1); });
`;

vm.runInThisContext(m[1] + '\n' + testCode);
