// errLine / testQCard 待判断显示（2026-12-06 Tristan 定）：有错因文字时只显示
// 文字，不在末尾拼“（待判断）”；“错因类型：待判断”只在没有错因文字时才出现。
// 用法：node tests/frontend_errline_check.js static/index.html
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
globalThis.location = { href: '' };
globalThis.scrollTo = () => {};
globalThis.alert = () => {};
globalThis.confirm = () => true;
globalThis.fetch = async (url) => {
  const u = String(url);
  let data = {};
  if (u.includes('/api/profiles')) data = [{ id: 1, name: '初三孩子', grade: '初三', subjects: ['数学', '语文', '英语', '科学'], active: true }];
  else if (u.includes('/api/questions?')) data = [];
  return { status: 200, ok: true, json: async () => data };
};

const testCode = `
;(async()=>{
  function assert(c,msg){ if(!c) throw new Error('assert failed: '+msg); }
  await new Promise(r=>setTimeout(r,100));
  const base = { id: 1, subject: '语文', question_text: '选出介词使用错误的一项', student_answer: 'A',
    correct_answer: 'B', is_wrong: true, options: [], knowledge_points: [], solution_steps: [],
    explanation: '', topic_knowledge_points: [], figure_text: '' };
  // 1. 报的那张卡：待判断 + 有错因文字 → 只显示文字，不拼“（待判断）”
  const pend = Object.assign({}, base, { error_reason: '介词使用错误。此处表达的是……', error_type: '待判断' });
  const s1 = errLine(pend);
  assert(s1.includes('错因：介词使用错误'), 'pending+reason should show only the reason, got ' + s1);
  assert(!s1.includes('待判断'), 'pending+reason must not show 待判断, got ' + s1);
  assert(!s1.includes('（'), 'pending+reason must not append parens, got ' + s1);
  // 2. 待判断 + 次错因：次错因也不带出来（主错因是兜底时次错因无意义）
  const pend2 = Object.assign({}, base, { error_reason: '算错了', error_type: '待判断', error_type_secondary: '计算操作错误' });
  const s2 = errLine(pend2);
  assert(!s2.includes('待判断') && !s2.includes('次：'), 'pending primary must drop secondary too, got ' + s2);
  // 3. 真分类 + 文字 + 次错因：括号照常
  const real = Object.assign({}, base, { error_reason: '算错了', error_type: '计算操作错误', error_type_secondary: '审题理解错误' });
  assert(errLine(real).includes('（计算操作错误，次：审题理解错误）'), 'real type should keep parens, got ' + errLine(real));
  // 4. 真分类 + 文字、无次错因
  const real2 = Object.assign({}, base, { error_reason: '算错了', error_type: '计算操作错误' });
  assert(errLine(real2).includes('（计算操作错误）'), 'real type without secondary should keep parens, got ' + errLine(real2));
  // 5. 没错因文字：错因类型行才出现（待判断和真分类都一样）
  assert(errLine(Object.assign({}, base, { error_reason: '', error_type: '待判断' })).includes('错因类型：待判断'), 'pending without reason should show the type line');
  assert(errLine(Object.assign({}, base, { error_reason: '   ', error_type: '待判断' })).includes('错因类型：待判断'), 'blank reason counts as no reason');
  assert(errLine(Object.assign({}, base, { error_reason: '', error_type: '计算操作错误' })).includes('错因类型：计算操作错误'), 'real type without reason should show the type line');
  // 6. 没文字没分类 → 空；做对的卡 → 空
  assert(errLine(Object.assign({}, base, { error_reason: '', error_type: '' })) === '', 'no reason no type should render nothing');
  assert(errLine(Object.assign({}, pend, { is_wrong: false })) === '', 'correct card must hide errLine');
  // 7. 设置页测试预览同款规则（举一反三：testQCard 里同一处“错因：待判断 · …”）
  const tp = testQCard(pend, 12);
  assert(tp.includes('错因：介词使用错误'), 'test preview pending+reason should show only the reason, got ' + tp);
  assert(!tp.includes('待判断'), 'test preview pending+reason must not show 待判断, got ' + tp);
  const tp2 = testQCard(Object.assign({}, base, { error_reason: '', error_type: '待判断' }), 12);
  assert(tp2.includes('错因类型：待判断'), 'test preview pending without reason should show the type line, got ' + tp2);
  const tp3 = testQCard(real2, 12);
  assert(tp3.includes('错因：计算操作错误 · 算错了'), 'test preview real type should keep type + reason, got ' + tp3);
  console.log('ERRLINE_CHECK_PASS');
})().catch(e=>{ console.error('ERRLINE_CHECK_FAIL', e && e.stack || e); process.exit(1); });
`;

vm.runInThisContext(m[1] + '\n' + testCode);
