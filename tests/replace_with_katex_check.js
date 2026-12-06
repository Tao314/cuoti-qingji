// 回归：replaceWithDraftCard 就地换卡后公式必须渲染（2026-12-06 17:10 Tristan 报）。
// 根因：replaceWith 会把节点从 tmp 里移走，移完 tmp.firstElementChild 就是
// null，之前写 tex(tmp.firstElementChild) 等于 tex(null) 静默跳过——
// 加图/重识别/框选配图后整卡 \(...\) 全变原文，加图前好好的（初次渲染走
// loadSubject 的 tex(box)，没经过这条路）。修法：先把节点取出来再换、再渲染。
// 用法：node tests/replace_with_katex_check.js static/index.html
// 依赖 jsdom（本机 /tmp/katex-repro/node_modules 或 NODE_PATH 能找到即可，
// 找不到时 pytest 侧跳过本检查，不阻塞全量）。
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const htmlPath = process.argv[2] || 'static/index.html';
const base = path.dirname(__dirname); // 本脚本在 tests/ 下，仓库根目录就是上一级
const html = fs.readFileSync(htmlPath, 'utf8');

// 从 index.html 里抠出真正的 tex()（括号配对截取，不手写副本）。
function extractFn(src, name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('tex() not found in ' + htmlPath);
  let i = src.indexOf('{', start), depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (!depth) return src.slice(start, i + 1); }
  }
  throw new Error('unbalanced braces in tex()');
}

// 0. 先验真代码：replaceWithDraftCard 必须是“先取节点再换、再 tex(节点)”的写法，
// 不能是旧写法 tex(tmp.firstElementChild)——行为部分（下面 2/3 步）只证明
// 两种写法的结果不同，真正管住代码的是这一段静态断言。
const rwSrc = extractFn(html, 'replaceWithDraftCard')
  .split('\n').filter(l => !l.trim().startsWith('//')).join('\n'); // 只验代码行，注释里的旧写法不算
function assert(c, msg) { if (!c) throw new Error('assert failed: ' + msg); }
assert(rwSrc.includes('const el=tmp.firstElementChild'), 'replaceWithDraftCard must capture the node before replaceWith, got: ' + rwSrc);
assert(rwSrc.includes('card.replaceWith(el)'), 'replaceWithDraftCard must replaceWith(el)');
assert(rwSrc.includes('tex(el)'), 'replaceWithDraftCard must tex(el)');
assert(!rwSrc.includes('tex(tmp.firstElementChild)'), 'old buggy tex(tmp.firstElementChild) must be gone');

const dom = new JSDOM('<!DOCTYPE html><html><head></head><body><div id="root"></div></body></html>',
  { runScripts: 'dangerously' });
const { window } = dom;
window.eval(fs.readFileSync(path.join(base, 'static/katex/katex.min.js'), 'utf8'));
window.eval(fs.readFileSync(path.join(base, 'static/katex/contrib/auto-render.min.js'), 'utf8'));
if (typeof window.renderMathInElement !== 'function') throw new Error('renderMathInElement not loaded');
// 在 window 语境里定义真正的 tex()
window.eval(extractFn(html, 'tex'));
const tex = window.tex;
if (typeof tex !== 'function') throw new Error('tex() did not evaluate');

// Q14 真实内容：正确答案 + 题目解析共 7 处 \(...\)，加图后卡顶多一张配图
const EXPL = '在 Rt\\(\\triangle ABD\\) 中，\\(AB=2, AD=4\\)，\\(BD = \\sqrt{2^2+4^2} = 2\\sqrt{5}\\)。因为 \\(AE \\perp BD\\)，由射影定理得 \\(AB^2 = BF \\cdot BD\\)，解得 \\(BF = \\frac{2}{\\sqrt{5}} = \\frac{2\\sqrt{5}}{5}\\)。';
const ANS = '\\(\\frac{1}{5}\\)（或 0.2）';
function cardHtml(withFig) {
  return '<div class="card" id="draft-14"><div class="qtext">第14题</div>'
    + (withFig ? '<div><img src="/uploads/fig-14.jpg" style="max-width:100%"></div>' : '')
    + '<div class="ans-pair"><div class="ans-box right"><label>正确答案</label><div>' + ANS + '</div></div></div>'
    + '<div class="expl">题目解析：' + EXPL + '</div></div>';
}
function countKatex(root) { return root.querySelectorAll('.katex').length; }
function countRaw(root) { return (root.innerHTML.match(/\\\(/g) || []).length; }

const root = window.document.getElementById('root');
// 1. 初次渲染（加图前）：走容器 tex()，7 处公式都渲染
root.innerHTML = cardHtml(false);
tex(root.firstElementChild);
assert(countKatex(root) === 7, 'first render should give 7 .katex, got ' + countKatex(root));
assert(countRaw(root) === 0, 'first render should leave no raw \\(, got ' + countRaw(root));

// 2. 加图后就地换卡：按修好的 replaceWithDraftCard 写法——先取节点再换、再 tex()
const tmp = window.document.createElement('div');
tmp.innerHTML = cardHtml(true);
const el = tmp.firstElementChild;
root.firstElementChild.replaceWith(el);
tex(el);
assert(countKatex(root) === 7, 'after figure-add re-render should still give 7 .katex, got ' + countKatex(root));
assert(countRaw(root) === 0, 'after figure-add re-render should leave no raw \\(, got ' + countRaw(root));
assert(!!root.querySelector('img'), 'figure img should be present after re-render');

// 3. 反证：旧写法 tex(tmp.firstElementChild) 在移走节点后取到 null，
// tex(null) 静默返回，0 个公式——本检查必须能抓到这个 bug，
// 否则上面两步通过可能是假通过。
const dom2 = new JSDOM('<!DOCTYPE html><html><body><div id="root"></div></body></html>', { runScripts: 'dangerously' });
const w2 = dom2.window;
w2.eval(fs.readFileSync(path.join(base, 'static/katex/katex.min.js'), 'utf8'));
w2.eval(fs.readFileSync(path.join(base, 'static/katex/contrib/auto-render.min.js'), 'utf8'));
w2.eval(extractFn(html, 'tex'));
const root2 = w2.document.getElementById('root');
root2.innerHTML = cardHtml(false);
w2.tex(root2.firstElementChild);
assert(root2.querySelectorAll('.katex').length === 7, 'control: first render must work');
const tmp2 = w2.document.createElement('div');
tmp2.innerHTML = cardHtml(true);
root2.firstElementChild.replaceWith(tmp2.firstElementChild);
w2.tex(tmp2.firstElementChild); // 旧写法：此时 tmp2 已空，传 null
assert(root2.querySelectorAll('.katex').length === 0,
  'control: old tex(tmp.firstElementChild) after move must give 0 .katex (proves the check detects the bug)');

console.log('replace_with_katex_check: PASS (7 .katex after figure-add re-render, old pattern gives 0)');
