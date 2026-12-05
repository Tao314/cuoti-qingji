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
  if (u.includes('/api/questions?')) {
    if (u.includes('subject=%E7%A7%91%E5%AD%A6')) return ok([]);
    return ok([draftQ]);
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
  // 5. 提示词设置：2026-12-05 只留建卡一套（整页识别），任务说明可编辑、
  // 输出格式只读展示（整页识别不发格式约束，格式为空）、有保存/恢复默认
  await loadPrompts();
  const ph=document.getElementById('prompts-list').innerHTML;
  assert(ph.includes('prompt-task-paper'), 'prompt task textarea missing for paper');
  assert(!ph.includes('prompt-task-vision') && !ph.includes('prompt-task-analyze'), 'only paper prompt should be in settings');
  assert(ph.includes('输出格式'), 'prompt format label missing');
  assert(ph.includes('只读'), 'prompt format must be marked readonly');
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
  // 8b2. 管理页数字卡片点进筛选：点“待确认”即按待确认筛列表，不抛错
  mgOpenCard('pending');
  assert(mgCardFilter === 'pending', 'card filter should be pending after clicking pending card');
  assert(document.getElementById('mg-card-filter').style.display === '', 'card filter line should show');
  mgClearCardFilter();
  assert(mgCardFilter === null, 'card filter should clear');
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
  console.log('FRONTEND_SMOKE_PASS');
})().catch(e=>{ console.error('FRONTEND_SMOKE_FAIL', e && e.stack || e); process.exit(1); });
`;

vm.runInThisContext(m[1] + '\n' + testCode);
