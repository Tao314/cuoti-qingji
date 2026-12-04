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
    { prompt_key: 'vision', prompt_name: '识别', task_instruction: '认题', default_instruction: '认题', format_prompt: '以下输出格式为固定约束，优先级高于上面的任务说明', version: 1, is_custom: false },
    { prompt_key: 'analyze', prompt_name: '分析', task_instruction: '分析错因', default_instruction: '分析错因', format_prompt: '以下输出格式为固定约束，优先级高于上面的任务说明', version: 2, is_custom: true }] });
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
  assert(listHtml.includes('确认勾选的题'), 'missing confirm-selected button');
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
  // 4b. 选项缺编号拦确认（2026-12-04 修选择题 ABCD 编号丢失）：选项框里有裸行
  // 时不调批量确认，列出缺编号的行让家长补上，不静默猜编号。
  document.getElementById('d-opt-101').value='吸气1次\\n呼气1次';
  globalThis.__batchConfirmCalls=[];
  await confirmSelected();
  assert(JSON.stringify(globalThis.__batchConfirmCalls)==='[]', 'confirmSelected must not batch-confirm when options lack letters, got '+JSON.stringify(globalThis.__batchConfirmCalls));
  document.getElementById('d-opt-101').value='';
  // 5. 提示词设置：任务说明可编辑、输出格式只读展示、每环节有保存/恢复默认
  await loadPrompts();
  const ph=document.getElementById('prompts-list').innerHTML;
  assert(ph.includes('prompt-task-vision'), 'prompt task textarea missing');
  assert(ph.includes('prompt-task-analyze'), 'prompt task textarea missing for analyze');
  assert(ph.includes('输出格式'), 'prompt format label missing');
  assert(ph.includes('只读'), 'prompt format must be marked readonly');
  assert(ph.includes("savePrompt('vision'"), 'prompt save button missing');
  assert(ph.includes("restorePrompt('vision'"), 'prompt restore button missing');
  assert(ph.includes('已改过'), 'custom prompt should be marked');
  // 6. 切到无题学科：不出现别科草稿，全选/一键全部录入/清空未确认都灰掉并说明原因；切回有题学科恢复
  showSubject('科学');
  await new Promise(r=>setTimeout(r,100));
  const sciList=document.getElementById('subject-list').innerHTML;
  assert(sciList.includes('暂无科学错题'), 'science list should be empty, got '+sciList);
  assert(!sciList.includes('draft-check'), 'science list must not show other subjects drafts');
  assert(document.getElementById('batch-all').disabled===true, 'batch-all should disable on empty list');
  assert(document.getElementById('batch-count').textContent.includes('全选不可用'), 'empty list should explain why batch-all is disabled');
  assert(document.getElementById('btn-confirm-all-unconfirmed').disabled===true, 'confirm-all should disable with 0 unconfirmed');
  assert(document.getElementById('btn-clear-unconfirmed').disabled===true, 'clear-unconfirmed should disable with 0 unconfirmed');
  showSubject('数学');
  await new Promise(r=>setTimeout(r,100));
  assert(document.getElementById('subject-list').innerHTML.includes('draft-check'), 'math drafts should show after switching back');
  assert(document.getElementById('batch-all').disabled===false, 'batch-all should enable when list has questions');
  // 6b. 一键全部录入：批量确认返回的重复提醒要进结果提示，不丢掉
  globalThis.__alerts = [];
  globalThis.alert = (m) => { globalThis.__alerts.push(String(m)); };
  const origFetch2 = globalThis.fetch;
  globalThis.fetch = async (url, opts) => { const u = String(url);
    if (u.includes('/api/questions/batch-confirm')) return { status: 200, ok: true, json: async () => ({ confirmed: [101], failed: [], confirm_hints: [], duplicate_warnings: ['发现相似错题（第 99 题·草稿，题干相同或前 30 字相同），已关联到该题；不想收录可以取消。'] }) };
    return origFetch2(url, opts); };
  await confirmAllUnconfirmed(document.getElementById('btn-confirm-all-unconfirmed'));
  globalThis.fetch = origFetch2;
  assert(globalThis.__alerts.some(a => a.includes('重复提醒') && a.includes('相似错题')), 'confirm-all must surface duplicate warnings, got ' + JSON.stringify(globalThis.__alerts));
  globalThis.alert = () => {};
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
  // 8c. 科目下拉：菜单默认收起，点开显示，选科后收起并切到该科
  assert(document.getElementById('subject-nav').style.display === 'none', 'subject menu should start collapsed');
  toggleSubjectDrop({ stopPropagation() {} });
  assert(document.getElementById('subject-nav').style.display === 'block', 'subject menu should open on toggle');
  showSubject('语文');
  assert(document.getElementById('subject-nav').style.display === 'none', 'subject menu should close after picking');
  assert(document.getElementById('subject-drop-btn').textContent.includes('语文'), 'drop button should show current subject');
  // 9. 仅显示 AI 预判的错题：默认全显；勾选后只剩做错的（未确认草稿+已确认错题），
  // 全对的隐藏；未确认计数、全选都跟筛选走；取消勾选恢复全部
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
  onlyWrong = false; batchSel.clear(); renderSubjectList(); updateBatchBar();
  let lh = document.getElementById('subject-list').innerHTML;
  assert(lh.includes('测试题') && lh.includes('全对题') && lh.includes('已确认全对题') && lh.includes('已确认错题'), 'default should show all questions, got ' + lh);
  assert(document.getElementById('unconfirmed-count').textContent.includes('未确认 2 道'), 'unconfirmed count should be 2 without filter, got ' + document.getElementById('unconfirmed-count').textContent);
  toggleOnlyWrong({ checked: true });
  lh = document.getElementById('subject-list').innerHTML;
  assert(lh.includes('测试题') && lh.includes('已确认错题'), 'filtered list should keep wrong questions, got ' + lh);
  assert(!lh.includes('全对题') && !lh.includes('已确认全对题'), 'filtered list should hide correct questions, got ' + lh);
  assert(document.getElementById('unconfirmed-count').textContent.includes('未确认 1 道'), 'unconfirmed count should follow filter, got ' + document.getElementById('unconfirmed-count').textContent);
  assert(document.getElementById('batch-all').disabled === false, 'batch-all should enable when filtered list has questions');
  toggleBatchAll({ checked: true });
  assert(batchSel.has(101) && batchSel.has(104) && !batchSel.has(102) && !batchSel.has(103), 'batch-all should only select visible wrong questions, got ' + JSON.stringify([...batchSel]));
  toggleOnlyWrong({ checked: false });
  lh = document.getElementById('subject-list').innerHTML;
  assert(lh.includes('全对题') && lh.includes('已确认全对题'), 'unchecking filter should restore all questions, got ' + lh);
  assert(batchSel.size === 0, 'toggling filter should clear batch selection');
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
  console.log('FRONTEND_SMOKE_PASS');
})().catch(e=>{ console.error('FRONTEND_SMOKE_FAIL', e && e.stack || e); process.exit(1); });
`;

vm.runInThisContext(m[1] + '\n' + testCode);
