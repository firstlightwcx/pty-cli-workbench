(() => {
'use strict';
/* 11-30：设置 → 关于 →“工作台版本”这一行加“检查更新 / 更新”（后台 updater.py）。
   - 打开“关于”时自动检查一次（后台 10 分钟内拉过 GitHub 就不重复联网）；“检查更新”强制重新拉。
   - 有新版本：行下列出 GitHub 上的新提交、两边都改过的文件和这次更新会带来的影响；“更新…”确认后在后台合并、备份、重启后台服务，
     这里每秒查一次进度（update-state 的 job），新服务起来后页面自动重新加载（app.js 发现 boot 变了就 reload）。
   - 上次更新的结果（成功 / 新服务起不来自动退回 / 退回失败）在下次打开页面时提示一次；App 外壳有更新时给“重新编译 App”。
   - 更新、编译进行中禁用“重启后台服务”；远程页面只看不动（按钮不显示，接口也在 remote.py 里拦住）。
   只在 ux-j.js 画好的关于页上加东西（MutationObserver 盯 .sj-ab），不改 ux-j.js。 */
const C = window.CWB;
if (!C || !C.sj || !C.sj.RENDER || !C.sj.RENDER.about) return;
const sj = C.sj, esc = C.esc;
const api = (n, b) => C.api(n, b), toast = t => C.toast(t);
const P = {res: null, err: '', applyErr: '', busy: '', stage: '', at: 0, done: '', state: null};
const two = n => String(n).padStart(2, '0');
const md = t => { const d = new Date(t * 1000); return `${d.getMonth() + 1}-${two(d.getDate())}`; };
const hm = t => { const d = new Date(t * 1000); return `${two(d.getHours())}:${two(d.getMinutes())}`; };
const ver = c => (c ? `${c.short} · ${md(c.t)}` : '');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const stateOf = () => (P.res && P.res.state) || P.state || {};
const remote = () => document.documentElement.classList.contains('cwb-remote');

/* 这次更新会带来什么（确认框和列表下方的说明共用） */
function effectLines(r) {
  const e = r.effects || {}, out = [];
  if (e.ptyd) out.push('终端守护有更新：会等所有对话空闲后再重启后台服务');
  else if (e.server) out.push('后台服务会自动重启，正在进行的对话不受影响');
  else if (e.static) out.push('只更新网页，页面会重新加载');
  if (e.deps) out.push('会安装新的 Python 依赖');
  if (e.native) out.push('App 外壳也有更新：更新后点“重新编译 App”生效');
  return out;
}

function hintOf() {
  const r = P.res, st = stateOf();
  if (P.busy === 'apply') return [`正在更新${P.stage ? '：' + P.stage : ''}…`, ''];
  if (P.busy === 'app') return [`正在编译 App${P.stage ? '（' + P.stage + '）' : ''}，约需 1 分钟，编好后自动重开…`, ''];
  if (P.done) return [P.done, 'ok'];
  if (P.applyErr) return ['更新没有完成：' + P.applyErr, 'bad'];
  if (st.phase === 'restarting') return [`已合并 GitHub ${st.targetShort || ''}，${st.restart === 'idle' ? '等所有对话空闲后重启后台服务生效' : '后台服务正在重启'}`, 'new'];
  if (st.phase === 'pending') return [`已合并 GitHub ${st.targetShort || ''}，但后台服务还没重启，点下方“重启后台服务”后生效`, 'warn'];
  if (st.phase === 'failed') return [`更新到 ${st.targetShort || ''} 后后台服务没起来，程序目录期间又被改过，没有自动退回（鼠标停在这里看原因）`, 'bad'];
  if (st.phase === 'rollback-failed') return [`更新到 ${st.targetShort || ''} 后后台服务没起来，自动退回也失败了（鼠标停在这里看原因）`, 'bad'];
  if (P.busy === 'check' && !r) return ['正在检查 GitHub 上的新版本…', ''];
  if (P.err) return ['检查更新失败：' + P.err, 'bad'];
  if (!r) return ['', ''];
  const local = r.local ? '，含本机改动' : '';
  if (!r.behind) return [`已是最新（GitHub ${ver(r.current)}${local}）${r.checkedAt ? ' · 检查于 ' + hm(r.checkedAt) : ''}`, 'ok'];
  const n = r.commitsNew || r.behind;
  if (r.conflicts && r.conflicts.length) return [`GitHub 有 ${n} 个新提交，但 ${r.conflicts.length} 个文件本机和 GitHub 都改过，没法自动更新`, 'warn'];
  if (r.blocked) return [`GitHub 有 ${n} 个新提交，但现在不能自动更新：${r.blocked}`, 'warn'];
  /* 上次更新到的正是这个版本、新服务没起来被退回了：一直标着，免得再点一次又失败 */
  if (st.phase === 'rolledback' && r.latest && st.targetShort === r.latest.short)
    return [`GitHub 最新版 ${ver(r.latest)} 上次更新后后台服务没起来，已自动退回，暂不建议再更新（鼠标停在这里看原因）`, 'bad'];
  return [`GitHub 有 ${n} 个新提交（最新 ${ver(r.latest)}），当前 ${r.current ? r.current.short : ''}${local}`, 'new'];
}
const showsErr = () => { const st = stateOf(); return ['failed', 'rollback-failed', 'rolledback'].includes(st.phase) && st.error; };

function canApply() {
  const r = P.res, st = stateOf();
  return !!(r && r.behind && !(r.conflicts && r.conflicts.length) && !r.blocked && !P.done && st.phase !== 'restarting');
}

function actsHtml() {
  if (remote()) return '<span class="sj-dim">请在电脑上更新</span>';
  const st = stateOf(), b = [];
  if (st.native && st.hasApp) b.push(`<button type="button" class="sj-btn" data-a="up-app"${P.busy ? ' disabled' : ''}>${P.busy === 'app' ? '<span class="sj-spin"></span>编译中…' : '重新编译 App'}</button>`);
  if (P.busy === 'check') b.push('<button type="button" class="sj-btn" disabled><span class="sj-spin"></span>检查中…</button>');
  else b.push(`<button type="button" class="sj-btn" data-a="up-check"${P.busy ? ' disabled' : ''}>检查更新</button>`);
  if (canApply() || P.busy === 'apply')
    b.push(`<button type="button" class="sj-btn up-pri" data-a="up-apply"${P.busy ? ' disabled' : ''}>${P.busy === 'apply' ? '<span class="sj-spin"></span>正在更新…' : '更新…'}</button>`);
  return b.join('');
}

function boxHtml() {
  const r = P.res;
  if (!r || !r.behind || P.done || P.busy === 'apply') return '';
  const cs = r.commits || [], MAX = 8;
  const rows = cs.slice(0, MAX).map(c => `<div class="sj-row up-c"><div class="sj-lb"><span class="up-s">${esc(c.subject || '')}</span>` +
    `<div class="sj-hint">${esc([c.short, c.author, c.t ? md(c.t) : ''].filter(Boolean).join(' · '))}</div></div></div>`).join('') +
    (cs.length > MAX ? `<div class="sj-row up-c"><span class="sj-dim">还有 ${cs.length - MAX} 个提交</span></div>` : '');
  const notes = [];
  if (r.conflicts && r.conflicts.length) {
    notes.push(`<div class="up-warn">本机和 GitHub 都改过这些文件：${r.conflicts.map(f => `<code>${esc(f)}</code>`).join('、')}。` +
      '自动合并会出错，所以这次不更新；可以把这些文件交给 Claude 手工合并后再点“检查更新”。</div>');
  } else if (r.blocked) {
    notes.push(`<div class="up-warn">${esc(r.blocked)}</div>`);
  } else {
    notes.push(...effectLines(r).map(t => `<div>${esc(t)}</div>`));
    if (r.dirty) notes.push('<div>本机还没提交的改动会先自动提交保存，再和 GitHub 合并</div>');
    notes.push('<div>本机的改动会保留；更新前的文件备份在下方“备份”里，可以随时退回</div>');
  }
  return `<div class="up-box"><div class="sj-sub">GitHub 上的新提交（${cs.length}）· ${esc(r.repo || '')}</div>` +
    `<div class="sj-grp up-list">${rows}</div><div class="up-note">${notes.join('')}</div></div>`;
}

function paint() {
  const body = sj.body && sj.body(), ab = body && body.querySelector('.sj-ab');
  if (!ab) return;
  ab.dataset.up = '1';
  const row = [...ab.querySelectorAll('.sj-row')].find(x => {
    const lb = x.querySelector('.sj-lb');
    return lb && lb.firstChild && (lb.firstChild.textContent || '').trim() === '工作台版本';
  });
  if (!row) return;
  const lb = row.querySelector('.sj-lb'), val = row.querySelector('.sj-val');
  row.classList.add('up-row');
  const [t, cls] = hintOf(), st = stateOf();
  let h = lb.querySelector('.up-hint');
  if (!h) { h = document.createElement('div'); lb.appendChild(h); }
  h.className = 'sj-hint up-hint' + (cls ? ' ' + cls : '');
  h.textContent = t;
  h.title = cls === 'bad' && showsErr() ? st.error : '';
  h.hidden = !t;
  let h2 = lb.querySelector('.up-hint2');   // App 外壳待编译：单独一行
  if (!h2) { h2 = document.createElement('div'); h2.className = 'sj-hint up-hint2 warn'; lb.appendChild(h2); }
  h2.textContent = st.native && st.hasApp && P.busy !== 'app' ? 'App 外壳（native/）有更新，点“重新编译 App”后生效' : '';
  h2.hidden = !h2.textContent;
  let a = val.querySelector('.up-acts');
  if (!a) { a = document.createElement('span'); a.className = 'up-acts'; val.appendChild(a); }
  a.innerHTML = actsHtml();
  const old = ab.querySelector('.up-box');
  if (old) old.remove();
  const bx = boxHtml(), grp = row.closest('.sj-grp');
  if (bx && grp) grp.insertAdjacentHTML('afterend', bx);
  const rs = ab.querySelector('[data-a="restart"]');   // 更新、编译时不让手动重启后台服务
  if (rs && P.busy && P.busy !== 'check') rs.disabled = true;
  sj.bind(a, {}, {'up-check': () => check(true), 'up-apply': apply, 'up-app': rebuild});
}

let obs = null, obsEl = null;
function watch() {
  const body = sj.body && sj.body();
  if (!body || obsEl === body) return;
  if (obs) obs.disconnect();
  obsEl = body;
  obs = new MutationObserver(() => {   // ux-j.js 每次 draw 都换掉 .sj-ab：重新挂上（自己改的地方在 .sj-ab 里，有 data-up 标记就跳过）
    const ab = body.querySelector('.sj-ab');
    if (ab && !ab.dataset.up) paint();
  });
  obs.observe(body, {childList: true, subtree: true});
}

async function check(force) {
  if (P.busy) return;
  P.busy = 'check'; P.err = ''; P.applyErr = ''; paint();
  try {
    const r = await api('update-check', force ? {force: true} : {});
    if (r && r.busy) {   // 后台正在更新或编译（比如另一个窗口点的）：跟着进度走
      P.busy = '';
      if (r.state) P.state = r.state;
      const j = r.state && r.state.job;
      if (j && !j.done && (j.kind === 'apply' || j.kind === 'app')) follow(j.kind);
      else setTimeout(() => check(false), 3000);
      paint(); return;
    }
    P.res = r || null; P.at = Date.now();
    if (r && r.state) P.state = r.state;
    if (r && r.adopted) console.info('已接入 GitHub 更新，起点', r.adopted.base, '补回', r.adopted.restored);
  } catch (e) { P.err = e.message; }
  P.busy = ''; paint();
}

/* 等后台任务做完：每秒查一次；服务重启中连不上就继续等（页面会随新服务自动刷新） */
async function waitJob(kind) {
  for (let i = 0; i < 1500; i++) {
    await sleep(1000);
    let s;
    try { s = await api('update-state'); } catch { continue; }
    const j = s && s.job;
    if (!j || j.kind !== kind) continue;
    P.state = s;
    if (P.res) P.res.state = s;
    if (j.done) return j;
    if (j.stage !== P.stage) { P.stage = j.stage || ''; paint(); }
  }
  throw new Error('等了很久还没完成，稍后打开“关于”看结果');
}

async function follow(kind) {
  P.busy = kind; P.stage = ''; paint();
  let j;
  try { j = await waitJob(kind); } catch (e) { P.busy = ''; P.applyErr = e.message; paint(); return; }
  P.busy = ''; P.stage = '';
  if (!j.ok) {
    if (kind === 'apply') { P.applyErr = j.err || '未知错误'; toast('更新没有完成：' + P.applyErr); P.res = null; P.at = 0; }
    else toast('编译 App 没有完成：' + (j.err || '未知错误'));
    paint();
    if (kind === 'apply') check(false);
    return;
  }
  const d = j.res || {};
  if (kind === 'apply') {
    const app = d.native && d.hasApp ? '；App 外壳也有更新，可点“重新编译 App”' : '';
    if (d.restart === 'now') P.done = `已更新到 ${d.target}，后台服务正在重启，页面稍后自动刷新${app}`;
    else if (d.restart === 'idle') P.done = `已更新到 ${d.target}，会等所有对话空闲后重启后台服务${app}`;
    else { P.done = `已更新到 ${d.target}，正在刷新页面`; setTimeout(() => location.reload(), 1200); }
    if (d.notes && d.notes.length) P.done += '（' + d.notes.join('；') + '）';
  } else {
    P.done = 'App 已编译好，马上自动重开';
  }
  toast(P.done);
  paint();
}

async function apply() {
  const r = P.res;
  if (!canApply() || P.busy) return;
  const lines = [`合并 ${r.commitsNew || r.behind} 个新提交，本机改动会保留`, ...effectLines(r)];
  if (r.dirty) lines.push('本机还没提交的改动会先自动提交保存');
  lines.push('更新前的文件会备份，可以随时退回');
  if (!confirm(`更新到 GitHub 最新版 ${ver(r.latest)}？\n\n${lines.map(x => '· ' + x).join('\n')}`)) return;
  P.applyErr = '';
  try { await api('update-apply', {target: r.target}); }
  catch (e) { P.applyErr = e.message; toast('更新没有完成：' + e.message); paint(); return; }
  follow('apply');
}

async function rebuild() {
  if (P.busy) return;
  if (!confirm('重新编译 App？\n编好后 App 会自动退出再打开（约 1 分钟），正在进行的对话不受影响。')) return;
  try { await api('update-app'); }
  catch (e) { toast('编译 App 没有完成：' + e.message); return; }
  follow('app');
}

const orig = sj.RENDER.about;
sj.RENDER.about = (...a) => {
  const ret = orig(...a);
  try {
    watch(); paint();
    if (!P.busy && !P.done && Date.now() - P.at > 60000) check(false);
  } catch (e) { console.error(e); }
  return ret;
};

/* 上次更新的结果：新服务起来后页面重新加载，在这里提示一次 */
setTimeout(() => {
  api('update-state').then(s => {
    if (!s || !s.phase || s.ack) return;
    P.state = s;
    const app = s.native && s.hasApp ? '。App 外壳也有更新：到“设置 → 关于”点“重新编译 App”' : '';
    if (s.phase === 'done') toast(`工作台已更新到 GitHub ${s.targetShort}${s.n ? `（${s.n} 个新提交）` : ''}${app}`);
    else if (s.phase === 'rolledback') toast('上次更新后后台服务没起来，已自动退回更新前的版本，详情见“设置 → 关于”');
    else if (s.phase === 'failed' || s.phase === 'rollback-failed') toast('上次更新后后台服务没起来，没能自动退回，详情见“设置 → 关于”');
    else return;
    api('update-state', {ack: true}).catch(() => {});
  }).catch(() => {});
}, 2500);
})();
