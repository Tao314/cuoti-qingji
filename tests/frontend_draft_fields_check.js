// 录入卡补齐字段（2026-12-06）：配图只有文字时给提示+框选入口、备注框、
// 编辑态题目解析/题目知识点字段；空字段整行不显示；重做页不出现备注。
// 用法：node tests/frontend_draft_fields_check.js static/index.html
// DOM stub 抄 tests/frontend_smoke.js 的最小集，只够把整页 <script> 跑起来。
const fs = require('fs');
const vm = require('vm');

const html = fs.readFileSync(process.argv[2], 'utf8');
const m = html.match(/<script>([\s\S]*)<\/script>/);
if (!m) { console.error('no script found'); process.exit(1); }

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
globalThis.document = {
  getElementById(id) { if (!els.has(id)) els.set(id, makeEl(id)); return els.get(id); },
  querySelectorAll() { return []; },
  createElement() { return makeEl('x'); },
  body: makeEl('body'),
};
globalThis.window = globalThis;
globalThis.sessionStorage = { _s: {}, getItem(k) { return this._s[k] ?? null; }, setItem(k, v) { this._s[k] = String(v); }, removeItem(k) { delete this._s[k]; } };
globalThis.localStorage = { _s: {}, getItem(k) { return this._s[k] ?? null; }, setItem(k, v) { this._s[k] = String(v); }, removeItem(k) { delete this._s[k]; } };
globalThis.location = { href: '' };
globalThis.scrollTo = () => {};
globalThis.alert = () => {};
globalThis.confirm = () => true;
globalThis.fetch = async () => ({ status: 200, ok: true, json: async () => ({}) });
// 顶层启动链（loadErrorTypes/loadProfiles/loadAll）是异步的，本检查只用同步
// 渲染函数，忽略它的未处理拒绝；断言完直接退出，不等它跑完。
process.on('unhandledRejection', () => {});

vm.runInContext(m[1], vm.createContext(globalThis));

function assert(c, msg) { if (!c) throw new Error('assert failed: ' + msg); }

// 科学杠杆题（sj2 截图第 2 道同款结构）：错解 A、正确答案 B、批复做错了，
// 有配图文字、没配图，解析/知识点空。
const lever = { id: 201, subject: '科学', recognition_status: 'draft', collection_status: 'pending_collected',
  question_text: '下列工具中属于省力杠杆的是（ ）A. 镊子 B. 羊角锤 C. 钓鱼竿 D. 筷子',
  options: ['A. 镊子', 'B. 羊角锤', 'C. 钓鱼竿', 'D. 筷子'],
  student_answer: 'A', correct_answer: 'B', is_wrong: true,
  error_reason: '把费力杠杆认成省力杠杆', error_type: '待判断', error_type_secondary: '',
  explanation: '', topic_knowledge_points: [], knowledge_points: [], solution_steps: [],
  figure_text: '第2题图（四种工具）', figure_images: [], source_image: '1/page.jpg', original_image: '',
  original_sliced: 0, needs_manual_crop: false, card_no: '2', created_at: '2026-12-06', user_note: '' };

// 1. 有配图文字、没配图：明说原因 + 就近给框选配图入口
const v1 = draftViewHtml(lever);
assert(v1.includes('配图只有文字'), 'figure-text-only card should explain why there is no figure image');
assert(v1.includes('框选配图'), 'figure-text-only card should offer figure crop nearby');
assert(v1.includes('配图：第2题图（四种工具）'), 'figure text should still show, got: ' + v1.slice(0, 400));
// 错因文字在、错因类型是待判断：只显示文字，不拼“（待判断）”
assert(v1.includes('错因：把费力杠杆认成省力杠杆'), 'error reason text should show');
assert(!v1.includes('错因类型：待判断'), 'pending error type must not be appended when reason text exists');
// 空字段整行不显示
assert(!v1.includes('题目解析：'), 'empty explanation must hide the whole line');
assert(!v1.includes('题目知识点：'), 'empty topic knowledge points must hide the whole line');

// 2. 有配图文件时不提示，直接出图
const v2 = draftViewHtml({ ...lever, figure_images: ['1/fig.jpg'] });
assert(!v2.includes('配图只有文字'), 'card with figure image must not show the missing-figure hint');
assert(v2.includes('/uploads/1/fig.jpg'), 'figure image should render');

// 3. 有解析/题目知识点时按提示词顺序显示（错因 → 解析 → 题目知识点）
const v3 = draftViewHtml({ ...lever, explanation: '羊角锤动力臂长所以省力', topic_knowledge_points: ['杠杆原理'] });
assert(v3.includes('题目解析：'), 'explanation should show when present');
assert(v3.includes('题目知识点：') && v3.includes('杠杆原理'), 'topic knowledge points should show when present');
assert(v3.indexOf('错因：') < v3.indexOf('题目解析：') && v3.indexOf('题目解析：') < v3.indexOf('题目知识点：'),
  'display order must follow prompt order: error reason, explanation, topic knowledge points');

// 4. 备注框在展示态，带已填的值；编辑态有题目解析/题目知识点字段
const v4 = draftViewHtml({ ...lever, user_note: '提醒：动力臂大于阻力臂才省力' });
assert(v4.includes('id="note-201"'), 'draft view should have a note box');
assert(v4.includes('提醒：动力臂大于阻力臂才省力'), 'note box should carry the saved note');
const card = draftCard(lever, 1);
assert(card.includes('id="d-expl-201"'), 'draft edit should have an explanation field');
assert(card.includes('id="d-tkp-201"'), 'draft edit should have a topic-knowledge-points field');
assert(card.includes('id="note-201"'), 'draft card should keep the note box in view mode');

// 5. 编辑抽屉 / 确认提交 / 管理详情接上备注与解析字段；重做页不出现备注
assert(html.includes('id="e-expl"') && html.includes('id="e-tkp"') && html.includes('id="e-note"'),
  'edit drawer should have explanation, topic knowledge points and note fields');
assert(html.includes('user_note:_note'), 'confirm body should carry the note into batch-confirm');
assert(html.includes("topic_knowledge_points:_tkp"), 'confirm body should carry topic knowledge points');
assert(html.includes('id="mg-d-note"') && html.includes('mgSaveNote'), 'manage detail should show and save the note');
const rq = html.slice(html.indexOf('function renderReviewQuestion'), html.indexOf('function renderReviewResult'));
const rr = html.slice(html.indexOf('function renderReviewResult'), html.indexOf('function renderReviewResult') + 3000);
assert(!rq.includes('user_note') && !rr.includes('user_note'), 'redo view must not show the note');

console.log('frontend draft fields check ok');
process.exit(0);
