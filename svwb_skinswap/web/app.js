'use strict';
/* 影之诗工具箱 —— 界面逻辑（原生 JS，无依赖） */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const base = (p) => String(p).split('/').pop();

const CLASSES = [
  { cls: 'all', name: '全部', icon: 'i-all' },
  { cls: 1, name: '精灵', icon: 'i-c1', color: 'var(--c1)' },
  { cls: 2, name: '皇家护卫', icon: 'i-c2', color: 'var(--c2)' },
  { cls: 3, name: '巫师', icon: 'i-c3', color: 'var(--c3)' },
  { cls: 4, name: '龙族', icon: 'i-c4', color: 'var(--c4)' },
  { cls: 5, name: '梦魇', icon: 'i-c5', color: 'var(--c5)' },
  { cls: 6, name: '主教', icon: 'i-c6', color: 'var(--c6)' },
  { cls: 7, name: '超越者', icon: 'i-c7', color: 'var(--c7)' },
  { cls: 99, name: '特殊', icon: 'i-c99', color: 'var(--c99)' },
  { cls: 0, name: '中立', icon: 'i-c0', color: 'var(--c0)' },
];
const CLS_COLOR = Object.fromEntries(CLASSES.filter((c) => c.color).map((c) => [c.cls, c.color]));
const RING = 2 * Math.PI * 52;

const S = {
  state: null,
  skins: [],
  byId: new Map(),
  skinsVer: -1,
  cls: 'all',
  q: '',
  quick: new Set(),
  active: 'a',
  a: null,
  b: null,
  autoClass: false,
  preview: null,
  previewKey: '',
  previewSeq: 0,
  openCat: null,
  off: new Set(),        // 预览里取消勾选（不替换）的部分
  logSeq: 0,
  logs: [],
  unread: 0,
  resultSeq: null,
  offline: false,
  offlineSince: 0,
  offlineToast: null,
  toastSeen: {},
  dirOpen: false,
  dirDismissed: false,
  detected: null,
  planSig: '',
};

/* ------------------------------------------------------------------ 偏好 */
function loadPrefs() {
  try {
    const p = JSON.parse(localStorage.getItem('svwb-prefs') || '{}');
    if (p.cls !== undefined) S.cls = p.cls;
    if (Array.isArray(p.quick)) S.quick = new Set(p.quick);
  } catch (e) { /* 忽略 */ }
}
function savePrefs() {
  try { localStorage.setItem('svwb-prefs', JSON.stringify({ cls: S.cls, quick: [...S.quick] })); } catch (e) { /* 忽略 */ }
}

/* ------------------------------------------------------------------ 接口 */
async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  let res;
  try {
    res = await fetch(path, opt);
  } catch (e) {
    throw new Error('无法连接到工具后台，请确认程序仍在运行');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 JSON */ }
  if (!res.ok) throw new Error((data && data.error) || `请求失败（${res.status}）`);
  return data;
}

/* ------------------------------------------------------------------ 提示 */
function toast(kind, title, text, ms = 4200) {
  // 同一条提示 10 秒内只弹一次：后台被重启/接管时轮询会连续失败，别把提示堆成一片
  const key = kind + '|' + title + '|' + (text || '');
  const now = Date.now();
  if (S.toastSeen[key] && now - S.toastSeen[key] < 10000) return null;
  S.toastSeen[key] = now;
  const icon = { ok: 'i-check', err: 'i-warn', warn: 'i-warn', info: 'i-info' }[kind] || 'i-info';
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.innerHTML = `<svg class="ico"><use href="#${icon}"/></svg><div><b>${esc(title)}</b>${text ? esc(text) : ''}</div>`;
  $('#toasts').appendChild(el);
  const kill = () => { el.classList.add('out'); setTimeout(() => el.remove(), 220); };
  const t = setTimeout(kill, ms);
  el.addEventListener('click', () => { clearTimeout(t); kill(); });
  return el;
}
const fail = (e) => toast('err', '操作失败', e.message || String(e), 6000);

/* ------------------------------------------------------------------ 轮询 */
async function poll() {
  try {
    const st = await api('/api/state');
    if (S.updating && st.app.version !== S.updating.from) { location.reload(); return; }   // 新版本起来了
    if (st.app.build && S.build && st.app.build !== S.build) { location.reload(); return; }   // 后台换成了另一份程序（重新打开了新的 exe）
    if (st.app.build) S.build = st.app.build;
    if (S.offline) {
      // 断线提示只在真的断了一段时间后才报；短闪断（后台重启/切换版本）直接静默恢复
      if (S.offlineSince && Date.now() - S.offlineSince > 2500) toast('ok', '已重新连接到后台');
      if (S.offlineToast) { S.offlineToast.remove(); S.offlineToast = null; }
      S.offlineSince = 0;
    }
    S.offline = false;
    onState(st);
  } catch (e) {
    if (S.updating && Date.now() - S.updating.t > 60000) {
      S.updating = null;
      $('#updText').textContent = '新版本没有自动打开，请到工具所在的文件夹重新双击 exe。';
      $('#updActions').hidden = false;
      $('#updGo').hidden = true;
    }
    if (!S.offline && !S.updating) {
      S.offline = true;
      S.offlineSince = Date.now();
      S.offlineToast = toast('err', '与工具后台的连接中断', '如果关掉了程序，请重新打开。', 8000);
      setDot('err');
    }
  }
  const fast = S.state && S.state.task;
  setTimeout(poll, fast ? 400 : 1000);
}

function onState(st) {
  const first = !S.state;
  S.state = st;

  $('#demoBadge').hidden = !st.app.demo;
  renderVersion(st);
  renderDir(st);
  renderBanners(st);
  const auto = $('#autoRescan');
  if (document.activeElement !== auto) auto.checked = !!st.options.autoRescan;
  renderFps(st);
  renderIntl(st);
  renderWhatsNew(st);
  renderServer(st);
  if (JSON.stringify(st.ui || {}) !== S.uiSig && !S.uiBusy) { S.uiSig = JSON.stringify(st.ui || {}); applyUI(st.ui || {}); }

  if (st.skins.ver !== S.skinsVer && !st.skins.loading) loadSkins(st.skins.ver);
  if (st.skins.loading && !S.skins.length) renderSkeleton();

  const sig = JSON.stringify([st.plan, st.applied, st.dirty]);
  if (sig !== S.planSig) { S.planSig = sig; renderPlan(); renderGrid(); }
  renderActions(st);
  renderPlanSummary(st);
  renderMbar(st);
  renderCardArt(st);
  renderCardStyle(st);
  renderNameDot(st);
  renderGoldFrame(st);
  renderHomeBar(st);
  renderSleeveBar(st);
  renderClassicBar(st);
  renderFaceBar(st);
  renderCustomCardBar(st);
  renderModsBar(st);
  renderSideCounts(st);
  renderRightPanel(st);
  renderTask(st.task);

  if (st.logSeq !== S.logSeq) loadLogs();

  if (st.result) {
    if (S.resultSeq === null) S.resultSeq = st.result.seq;
    else if (st.result.seq !== S.resultSeq) {
      S.resultSeq = st.result.seq;
      const r = st.result;
      const nm = { revert: '还原', restore: '恢复', apply: '替换', update: '更新', intlkey: '获取口令' }[r.kind] || '操作';
      if (r.ok && r.kind === 'update' && r.restart) showRestarting(r.version);
      else if (r.ok) toast('ok', `${nm}完成`, r.summary + (r.kind === 'apply' ? '。启动游戏即可看到效果。' : ''), 7000);
      else toast('err', `${nm}失败`, r.summary, 9000);
    }
  } else if (S.resultSeq === null) S.resultSeq = 0;

  if (!st.game.ok && !S.dirOpen && !S.dirDismissed) openDir(true);
  if (first) document.body.classList.add('ready');
  if (first) {
    let t = 'skin';
    try { t = localStorage.getItem('svwb.tab') || 'skin'; } catch (e) { /* 忽略 */ }
    setTab(t);
  } else if (S.tab !== 'skin' && st.game.ok && !S.paneInit) setTab(S.tab);   // 游戏目录载入后再初始化页面内容
}

function setDot(kind) {
  const d = $('#dirDot');
  d.className = 'dot' + (kind ? ' ' + kind : '');
}

function renderDir(st) {
  const g = st.game;
  $('#dirText').textContent = g.dir || '未选择游戏目录';
  $('#dirChip').title = g.persist ? `资源目录：${g.persist}\n点击更换` : '点击选择游戏目录';
  setDot(st.task ? 'busy' : g.ok ? 'ok' : g.dir ? 'err' : '');
}

function renderBanners(st) {
  const run = st.game.running;
  $('#bannerRunning').hidden = !run;
  if (run) $('#runningName').textContent = run;
  const env = st.envProblem;
  $('#bannerEnv').hidden = !env;
  if (env) {
    $('#envText').textContent = env.text;
    $('#bannerEnv').classList.toggle('banner-danger', env.level === 'danger');
    $('#bannerEnv').classList.toggle('banner-warn', env.level !== 'danger');
  }
  const m = st.meta;
  const broken = !!(m && m.broken);
  const unreadable = !!(m && m.unreadable);
  $('#bannerMeta').hidden = !broken && !unreadable;
  if (unreadable) {
    $('#metaText').textContent = `读不了游戏的资源索引：${m.error || '原因不明'}。`
      + '请先完全退出游戏（游戏正在更新或运行时文件会被占用），再点「重新扫描」；还不行请把「日志」发给作者。';
    $('#btnRestoreMeta').hidden = true;
  } else if (broken) {
    $('#metaText').textContent = m.canRestore
      ? `检测到游戏把资源索引重置了（会要求重新下载约 ${m.needGb} GB）。缓存文件其实都还在，点“一键恢复”即可，不用重新下载。`
      : `检测到游戏把资源索引重置了（会要求重新下载约 ${m.needGb} GB），但没有找到可用的备份，只能在游戏里重新下载。`;
    $('#btnRestoreMeta').hidden = !m.canRestore;
    $('#btnRestoreMeta').disabled = !!run || !!st.task;
  }
  const h = st.health;
  const showH = !!(h && h.need && st.plan.length && !st.dirty && !st.task) && S.healthHidden !== h.reason;
  $('#bannerHealth').hidden = !showH;
  if (showH) $('#healthText').textContent = `替换需要更新：${h.reason}。`;
  $('#bannerApply').disabled = !!run;
}

/* ------------------------------------------------------------------ 皮肤列表 */
async function loadSkins(ver) {
  S.skinsVer = ver;
  try {
    const d = await api('/api/skins');
    S.skinsVer = d.ver;
    S.skins = d.skins || [];
    S.byId = new Map(S.skins.map((s) => [s.id, s]));
    if (S.a && !S.byId.has(S.a)) S.a = null;
    if (S.b && !S.byId.has(S.b)) S.b = null;
    applyUrlParams();
    renderClassBar();
    renderGrid();
    renderSlots();
    renderPlan();
    if (S.a && S.b) loadPreview();
    // 一代主战者页在皮肤列表加载完之前打开过（比如工具启动时停在这一页），当时拿到的可放皮肤是空的：重新取一次
    if (S.tab === 'classic' && S.state && S.state.classic && S.state.classic.pack) openClassic();
  } catch (e) {
    S.skinsVer = -1;
    fail(e);
  }
}

/* 地址栏参数（?a=1202&b=1203&cls=3）：方便直接打开某一组，只在首次加载时生效 */
let urlParamsUsed = false;
function applyUrlParams() {
  if (urlParamsUsed) return;
  urlParamsUsed = true;
  const q = new URLSearchParams(location.search);
  const a = q.get('a'), b = q.get('b'), cls = q.get('cls');
  if (a && S.byId.has(a)) S.a = a;
  if (b && S.byId.has(b) && b !== S.a) S.b = b;
  if (cls) S.cls = cls === 'all' ? 'all' : Number(cls);
  if (S.a) setActive('b');
}

function matchText(s, q) {
  if (!q) return true;
  return [s.name, s.nameJp, s.id, s.cv, s.cvEn, s.clsName].some((v) => v && String(v).toLowerCase().includes(q));
}
function matchQuick(s) {
  if (S.quick.has('deluxe') && !s.deluxe) return false;
  if (S.quick.has('voice') && !s.hasVoice) return false;
  if (S.quick.has('evolve') && !s.hasEvolve) return false;
  if (S.quick.has('evopoint') && !s.hasEvoPoint) return false;
  return true;
}
function filtered() {
  const q = S.q.trim().toLowerCase();
  return S.skins.filter((s) => (S.cls === 'all' || s.cls === S.cls) && matchQuick(s) && matchText(s, q));
}

function renderClassBar() {
  const q = S.q.trim().toLowerCase();
  const pool = S.skins.filter((s) => matchQuick(s) && matchText(s, q));
  const present = new Set(S.skins.map((s) => s.cls));
  const bar = $('#classBar');
  bar.innerHTML = '';
  CLASSES.forEach((c, i) => {
    if (c.cls !== 'all' && !present.has(c.cls)) return;
    const n = c.cls === 'all' ? pool.length : pool.filter((s) => s.cls === c.cls).length;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'cchip' + (S.cls === c.cls ? ' on' : '');
    b.dataset.cls = c.cls;
    if (c.color) b.style.setProperty('--cc', c.color);
    b.title = i < 9 ? `快捷键 ${i}` : '';
    b.setAttribute('aria-pressed', S.cls === c.cls);
    b.innerHTML = `<svg class="ico"><use href="#${c.icon}"/></svg>${esc(c.name)}<span class="n">${n}</span>`;
    bar.appendChild(b);
  });
}

function renderSkeleton() {
  const g = $('#grid');
  if (g.dataset.skeleton) return;
  g.dataset.skeleton = '1';
  g.innerHTML = Array.from({ length: 18 }, () => '<div class="skeleton"></div>').join('');
  $('#empty').hidden = true;
}

function planTargets() { return new Set((S.state ? S.state.plan : []).map((p) => p.target)); }

function renderGrid() {
  if (!S.skins.length) return;
  const g = $('#grid');
  delete g.dataset.skeleton;
  const list = filtered();
  const inPlan = planTargets();
  const frag = document.createDocumentFragment();
  for (const s of list) {
    const b = document.createElement('button');
    b.type = 'button';
    const pickingB = S.active === 'b';
    const disabled = pickingB && !s.downloaded;
    b.className = 'skin' + (S.a === s.id ? ' sel-a' : '') + (S.b === s.id ? ' sel-b' : '') + (!s.downloaded ? ' nodl' : '') + (disabled ? ' disabled' : '') + (inPlan.has(s.id) ? ' in-plan' : '');
    b.dataset.id = s.id;
    b.style.setProperty('--cc', CLS_COLOR[s.cls] || 'var(--c0)');
    b.setAttribute('role', 'option');
    b.setAttribute('aria-selected', S.a === s.id || S.b === s.id);
    b.title = `${s.name}（${s.nameJp}）\n${s.clsName} · ID ${s.id}${s.cv ? '\n声优：' + s.cv : ''}${!s.downloaded ? '\n未下载到本地' : ''}`;
    const feats = [];
    if (s.deluxe) feats.push('<span class="gold" title="豪华版（有豪华进化演出）"><svg class="ico"><use href="#i-crown"/></svg></span>');
    if (s.hasVoice) feats.push('<span title="有语音"><svg class="ico"><use href="#i-voice"/></svg></span>');
    if (s.hasEvolve) feats.push('<span title="有进化演出"><svg class="ico"><use href="#i-evo"/></svg></span>');
    if (s.hasEvoPoint) feats.push('<span title="有进化点插图"><svg class="ico"><use href="#i-orb"/></svg></span>');
    let tag = '';
    if (S.a === s.id) tag = '<span class="tag tag-a">我装备的</span>';
    else if (S.b === s.id) tag = '<span class="tag tag-b">换成</span>';
    else if (!s.downloaded) tag = '<span class="tag tag-dl">未下载</span>';
    else if (inPlan.has(s.id)) tag = '<span class="tag tag-plan">方案中</span>';
    b.innerHTML = `<img class="thumb" loading="lazy" decoding="async" alt="" src="/img/thumb/${s.id}">` +
      `<span class="shade"></span><span class="feats">${feats.join('')}</span>${tag}` +
      `<span class="info"><span class="nm">${esc(s.name)}</span><span class="sub"><span class="cl">${esc(s.clsName)}</span><span class="id">#${s.id}</span></span></span>`;
    const img = b.firstChild;
    img.addEventListener('error', () => {
      const ph = document.createElement('span');
      ph.className = 'ph';
      ph.textContent = (s.name || '?').slice(0, 1);
      img.replaceWith(ph);
    }, { once: true });
    frag.appendChild(b);
  }
  g.innerHTML = '';
  g.appendChild(frag);
  $('#empty').hidden = list.length > 0;
  $('#resultCount').textContent = `${list.length} / ${S.skins.length} 个皮肤`;
  renderSameClassHint();
}

function renderSameClassHint() {
  let el = $('#sameClass');
  const show = S.autoClass && S.active === 'b' && S.cls !== 'all';
  if (!show) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement('span');
    el.id = 'sameClass';
    el.className = 'same-class';
    $('.quickbar').insertBefore(el, $('#resultCount'));
  }
  const c = CLASSES.find((x) => x.cls === S.cls);
  el.innerHTML = `已切到同职业：${esc(c ? c.name : '')}<button type="button" id="showAll">显示全部</button>`;
  $('#showAll').onclick = () => setClass('all');
}

function setClass(cls) {
  S.cls = cls;
  S.autoClass = false;
  savePrefs();
  renderClassBar();
  renderGrid();
  $('#gridWrap').scrollTop = 0;
}

/* ------------------------------------------------------------------ 选择两侧 */
function setActive(slot) {
  S.active = slot;
  $('#slotA').classList.toggle('is-active', slot === 'a');
  $('#slotB').classList.toggle('is-active', slot === 'b');
  const p = $('#pickingHint');
  p.classList.toggle('b', slot === 'b');
  const a = S.a && S.byId.get(S.a);
  $('#pickingText').textContent = slot === 'a'
    ? '第 1 步：点选你拥有的皮肤（游戏里装备的那个）'
    : `第 2 步：点选想显示成的皮肤${a ? ` · 「${a.name}」将显示为它` : ''}`;
  renderGrid();
  renderPicker();
}

function pick(id) {
  const s = S.byId.get(id);
  if (!s) return;
  if (S.active === 'a') {
    if (S.b === id) S.b = null;
    S.a = id;
    if (!S.b) {
      if (S.cls === 'all' || S.cls !== s.cls) { S.cls = s.cls; S.autoClass = true; renderClassBar(); }
      setActive('b');
      $('#gridWrap').scrollTop = 0;
      scrollToEl($('.browser'));                 // 手机：回到列表顶部，开始第 2 步
    } else {
      setActive('a');
      setMStep('review');                        // 手机：两边都有了，去确认页
    }
  } else {
    if (!s.downloaded) { toast('warn', '这个皮肤还没下载到本地', '先在游戏里查看一次该皮肤让它下载，再回来选择。'); return; }
    if (S.a === id) { toast('warn', '两侧不能是同一个皮肤', '请选一个不同的皮肤来显示。'); return; }
    S.b = id;
    renderGrid();
    setMStep('review');                          // 手机：第 2 步选完，去确认页
  }
  renderSlots();
  loadPreview();
}

function renderSlots() {
  for (const k of ['a', 'b']) {
    const id = S[k];
    const s = id && S.byId.get(id);
    const slot = $(k === 'a' ? '#slotA' : '#slotB');
    const img = $(k === 'a' ? '#artA' : '#artB');
    slot.style.setProperty('--cc', s ? (CLS_COLOR[s.cls] || 'var(--c0)') : 'transparent');
    $(k === 'a' ? '#emptyA' : '#emptyB').hidden = !!s;
    if (s) {
      if (img.dataset.id !== id) {
        img.hidden = false;
        img.dataset.id = id;
        img.onerror = () => { img.hidden = true; };
        img.src = `/img/art/${id}`;
        img.style.animation = 'none';
        void img.offsetWidth;
        img.style.animation = '';
      }
      $(k === 'a' ? '#nameA' : '#nameB').textContent = s.name;
      $(k === 'a' ? '#metaA' : '#metaB').innerHTML = `<b>${esc(s.clsName)}</b> · #${s.id}${s.cv ? ' · ' + esc(s.cv) : ''}`;
    } else {
      img.hidden = true;
      img.removeAttribute('src');
      delete img.dataset.id;
      $(k === 'a' ? '#nameA' : '#nameB').textContent = '未选择';
      $(k === 'a' ? '#metaA' : '#metaB').textContent = k === 'a' ? '会被替换的那个' : '模型、语音、字幕的来源';
    }
  }
  renderPicker();
  if (S.state) renderRightPanel(S.state);
}

/* ------------------------------------------------------------------ 电脑版选择卡（A 版界面） */
const PART_SHORT = { model: '模型', vs: '对战立绘', evolve: '进化演出', evo_point: '进化点插图', battle_ui: '战斗界面',
  portrait: '头像与卡组', voice: '语音', sfx: '音效', other: '其他', subtitle: '字幕与名字', home: '主页插画' };
function renderPicker() {
  if (!$('#pickCard')) return;
  for (const k of ['a', 'b']) {
    const K = k.toUpperCase();
    const id = S[k];
    const s = id && S.byId.get(id);
    const slot = $('#pslot' + K);
    slot.classList.toggle('is-active', S.active === k);
    slot.classList.toggle('filled', !!s);
    slot.style.setProperty('--cc', s ? (CLS_COLOR[s.cls] || 'var(--c0)') : 'transparent');
    const img = $('#pav' + K);
    if (s) {
      if (img.dataset.id !== id) { img.dataset.id = id; img.hidden = false; img.onerror = () => { img.hidden = true; }; img.src = `/img/icon/${id}`; }
    } else { img.hidden = true; img.removeAttribute('src'); delete img.dataset.id; }
    $('#ptag' + K).textContent = (k === 'a' ? '① 我装备的' : '② 换成') + (S.active === k ? ' · 点下面的皮肤' : '');
    $('#pname' + K).textContent = s ? s.name : (k === 'a' ? '点下面的皮肤' : '未选择');
    $('#pmeta' + K).textContent = s
      ? [s.clsName, s.deluxe ? '豪华版' : '', s.hasVoice ? '有语音' : '', '#' + s.id].filter(Boolean).join(' · ')
      : (k === 'a' ? '游戏里正在用的那个' : '模型、语音、字幕的来源');
  }
  const p = S.preview && S.previewKey === `${S.a}>${S.b}` ? S.preview : null;
  const chips = $('#ppChips'), add = $('#pAdd'), note = $('#ppNote');
  if (!p) {
    const loading = S.a && S.b;
    $('#ppLbl').textContent = '③ 替换部位';
    chips.innerHTML = `<span class="pp-hint">${loading ? '<span class="spinner sm"></span>正在分析会替换哪些资源…' : '选好两边的皮肤后，这里列出会替换哪些部位'}</span>`;
    $('#ppAll').hidden = true;
    note.hidden = true;
    add.disabled = true;
    $('#pAddText').textContent = '加入方案';
    return;
  }
  const on = p.categories.filter((c) => !S.off.has(c.key));
  $('#ppLbl').textContent = `③ 替换部位 ${on.length}/${p.categories.length}`;
  chips.innerHTML = p.categories.map((c) => {
    const off = S.off.has(c.key);
    return `<button type="button" class="pp-chip${off ? '' : ' on'}" data-key="${c.key}" aria-pressed="${!off}" title="${esc(c.label)}：${c.count} 项${c.missing ? `（另有 ${c.missing} 项无对应位置）` : ''}\n${off ? '点一下：替换这部分' : '点一下：不替换这部分'}">`
      + `${off ? '' : '<svg class="ico"><use href="#i-check"/></svg>'}${esc(PART_SHORT[c.key] || c.label)}</button>`;
  }).join('');
  const allOn = on.length === p.categories.length;
  $('#ppAll').hidden = !p.categories.length;
  $('#ppAll').textContent = allOn ? '全不选' : '全选';
  $('#ppAll').dataset.all = allOn ? '0' : '1';
  const pn = S.previewNotes || { notes: [], hi: 0 };
  note.hidden = !pn.notes.length;
  note.innerHTML = pn.notes.map((t, i) => `<div${i < pn.hi ? ' class="hi"' : ''}>${esc(t)}</div>`).join('');
  const exists = planEntry(p.target);
  const parts = selectedParts(p);
  const same = !!(exists && exists.source === p.source && sameParts(exists.parts, parts));
  const none = p.categories.length > 0 && !on.length;
  add.disabled = same || none;
  $('#pAddText').textContent = none ? '至少选一个部位' : same ? '已在方案中' : exists ? '更新这一组' : '加入方案';
  add.querySelector('use').setAttribute('href', same ? '#i-check' : exists ? '#i-swap' : '#i-plus');
}

/* ------------------------------------------------------------------ 电脑版右栏：替换方案（A 版界面） */
function rpStatus(ok, st) {
  if (!ok) return '<em class="rs wait">未应用</em>';
  if (st.health && st.health.need) return '<em class="rs redo">需重新替换</em>';
  return '<em class="rs ok">已生效</em>';
}
function rpFeatures(st) {
  const n = (x) => (Array.isArray(x) ? x.length : Object.keys(x || {}).length);
  const dot = (id) => { const d = $(id); return !!d && !d.hidden; };
  const card = [], other = [];
  const push = (arr, tab, icon, title, cnt, dotId) => {
    const wait = dot(dotId);
    if (!cnt && !wait) return;
    arr.push({ tab, icon, title: cnt ? title : title.replace(/\s*\d+.*$/, '') + ' · 已全部取消', ok: !wait, cnt });
  };
  const sl = st.sleeves || [];
  push(card, 'art', 'i-cardplus', `卡面异画 ${n(st.cardArt)} 张${n(st.foilScenes) ? ` · 普卡闪卡（${foilFmt(st.foilScenes)}）` : ''}`, n(st.cardArt) + n(st.foilScenes), '#dotArt');
  push(card, 'face', 'i-swap', `卡面互换 ${n(st.cardFaces)} 张`, n(st.cardFaces), '#dotFace');
  push(card, 'customcard', 'i-image', `自定义卡面 ${n(st.customCards)} 张`, n(st.customCards), '#dotCustomCard');
  push(card, 'style', 'i-frame', `卡牌风格 ${n(st.cardStyle)} 张`, n(st.cardStyle), '#dotStyle');
  push(card, 'name', 'i-pen', `卡牌改名 ${n(st.names)} 张`, n(st.names), '#dotName');
  push(card, 'sleeve', 'i-layers', sl.length === 1 ? `卡背 ${sleeveName(sl[0].target)} → ${sleeveName(sl[0].source)}` : `卡背 ${sl.length} 个`, sl.length, '#dotSleeve');
  push(other, 'home', 'i-home', `主页插画 ${n(st.homeSwaps)} 张`, n(st.homeSwaps), '#dotHome');
  push(other, 'mods', 'i-puzzle', `第三方 Mod ${n(st.modPlan)} 组`, n(st.modPlan), '#dotMods');
  const av = st.avatar || [], avd = st.avatarApplied || [];
  const avWait = JSON.stringify(av) !== JSON.stringify(avd);
  if (av.length || avWait) other.push({ tab: 'avatar', icon: 'i-user', title: av.length ? `乐园小人 ${av.length} 个` : '乐园小人 · 已全部取消', ok: !avWait, cnt: av.length });
  return { card, other };
}
function renderRightPanel(st) {
  const body = $('#rpBody');
  if (!body || !st) return;
  const tab = S.tab || 'skin';
  const sig = (x) => `${x.target}>${x.source}>${JSON.stringify(x.parts || null)}`;
  const applied = new Set(st.applied.map(sig));
  const cpl = classicPlan(st), cap = classicApplied(st);
  const evoOk = !!(st.classic && st.classic.evoSupported !== false);
  const cSig = (p) => `${p.target}>${p.source}>${p.frame !== false}>${evoOk ? p.evo1 === true : ''}`;
  const cApplied = new Set(cap.map(cSig));
  const { card, other } = rpFeatures(st);
  // 二代换皮每一组也能选「一代进化动画」（进化卡牌放左上角）：开关状态和已替换进游戏的名单不一致时算未应用
  const evOn = new Set(st.swapEvo1 || []), evDone = new Set(st.evoApplied || []);
  const skinOk = (x) => applied.has(sig(x)) && (!evoOk || evOn.has(x.target) === evDone.has(x.target));
  let wait = 0;
  const sec = (title, n, inner) => `<div class="rp-sec"><div class="rp-sec-h"><span>${title}</span><b>${n}</b></div>${inner}</div>`;
  const line = (f) => {
    if (!f.ok) wait++;
    return `<button type="button" class="rp-line" data-go="${f.tab}"><svg class="ico"><use href="#${f.icon}"/></svg><span class="rp-line-t">${esc(f.title)}</span>${rpStatus(f.ok, st)}<svg class="ico rp-go"><use href="#i-arrow"/></svg></button>`;
  };
  const out = [];
  // 主战者换皮：在换皮页完整列出，其它页收成一行
  const skinRows = st.plan.map((x) => {
    const A = S.byId.get(x.target), B = S.byId.get(x.source);
    const ok = skinOk(x);
    if (!ok) wait++;
    const ps = partsSummary(x.parts) || '全部部位';
    const evBit = evoOk ? ` · <label class="mini-switch" title="打开：用一代的进化动画，随从进化时放大的卡牌放到左上角（不挡主战者的脸）；关掉：用二代的进化动画，卡牌照原样放在中间。改完点「一键替换」生效"><input type="checkbox" data-ev-s="${x.target}"${evOn.has(x.target) ? ' checked' : ''}><span class="switch-track"><span class="switch-thumb"></span></span>一代进化动画</label>` : '';
    const cur = tab === 'skin' && S.a === x.target && S.b === x.source;
    return `<div class="rp-item${cur ? ' cur' : ''}" data-skin="${x.target}" data-s="${x.source}" tabindex="0" title="点一下：在上面打开这一组">
      <span class="rp-avs"><img src="/img/icon/${x.target}" alt="" onerror="this.style.visibility='hidden'"><img src="/img/icon/${x.source}" alt="" onerror="this.style.visibility='hidden'"></span>
      <span class="rp-txt"><b>${esc(A ? A.name : x.target)} → ${esc(B ? B.name : x.source)}</b><small><span title="${esc(ps)}">${esc(ps)}</span>${evBit} · ${rpStatus(ok, st)}</small></span>
      <button type="button" class="rp-x" data-del-skin="${x.target}" title="从方案中移除" aria-label="移除"><svg class="ico"><use href="#i-close"/></svg></button></div>`;
  });
  const removed = st.applied.filter((x) => !st.plan.some((p) => p.target === x.target && p.source === x.source));
  if (!st.plan.length && removed.length) { wait++; skinRows.push(`<div class="rp-note">方案已清空，游戏里仍有 ${removed.length} 组换皮生效中，点「一键替换」撤销。</div>`); }
  const skinLine = (st.plan.length || removed.length)
    ? { tab: 'skin', icon: 'i-crown', title: st.plan.length ? `主战者换皮 ${st.plan.length} 组` : '主战者换皮 · 已全部取消', ok: st.plan.every(skinOk) && !removed.length } : null;
  if (tab === 'skin' && skinRows.length) out.push(sec('主战者换皮', st.plan.length, skinRows.join('')));
  // 一代主战者
  if (cpl.length || cap.length) {
    const fr = S.classicFrame || new Set();
    const rows = cpl.map((p, i) => {
      const ok = cApplied.has(cSig(p));
      if (!ok) wait++;
      const frame = p.frame !== false;
      const frBit = tab === 'classic' && fr.has(p.target)
        ? `<label class="mini-switch" title="带一代边框（战斗边框、进化点框）。改完点「一键替换」生效"><input type="checkbox" data-fr-c="${i}"${frame ? ' checked' : ''}><span class="switch-track"><span class="switch-thumb"></span></span>带边框</label>`
        : `<span>${fr.has(p.target) ? (frame ? '带边框' : '不带边框') : '只换人物'}</span>`;
      const evo1 = p.evo1 === true;
      const evBit = !evoOk ? '' : tab === 'classic'
        ? ` · <label class="mini-switch" title="打开：用一代的进化动画，随从进化时放大的卡牌放到左上角（不挡主战者的脸）；关掉：用二代的进化动画，卡牌照原样放在中间。改完点「一键替换」生效"><input type="checkbox" data-ev-c="${i}"${evo1 ? ' checked' : ''}><span class="switch-track"><span class="switch-thumb"></span></span>一代进化动画</label>`
        : ` · <span>${evo1 ? '一代进化动画' : '二代进化动画'}</span>`;
      return `<div class="rp-item" data-classic="${i}">
        <span class="rp-avs"><img src="/img/icon/${p.target}" alt="" onerror="this.style.visibility='hidden'"><img class="c1" src="/classic/head/${p.source}.webp" alt="" onerror="this.style.visibility='hidden'"></span>
        <span class="rp-txt"><b>${esc(wbName(p.target))} → 一代 ${esc(classicName(p.source))}</b><small>${frBit}${evBit} · ${rpStatus(ok, st)}</small></span>
        <button type="button" class="rp-x" data-del-c="${i}" title="从方案中移除" aria-label="移除"><svg class="ico"><use href="#i-close"/></svg></button></div>`;
    });
    if (!cpl.length) { wait++; rows.push('<div class="rp-note">一代主战者已全部取消，点「一键替换」恢复原样。</div>'); }
    out.push(sec('一代主战者', cpl.length, rows.join('')));
    if (cpl.some((p) => !(S.classicById || {})[p.source]) && !S.classicLoading && st.classic && st.classic.pack) loadClassicMeta();
  }
  if (card.length) out.push(sec('卡牌', card.reduce((a, f) => a + (f.cnt || 0), 0), card.map(line).join('')));
  const oth = (tab !== 'skin' && skinLine ? [skinLine] : []).concat(other);
  if (oth.length) out.push(sec('其他', oth.length, oth.map(line).join('')));
  if (!out.length) out.push('<div class="rp-empty"><svg class="ico"><use href="#i-list"/></svg><b>还没有替换方案</b><span>在左边选好「我装备的」和「换成」，点「加入方案」。卡牌、主页插画等在左侧菜单里设置。</span></div>');
  const html = out.join('');
  if (html !== S.rpHtml) { S.rpHtml = html; body.innerHTML = html; }
  const badge = $('#rpBadge');
  const any = st.plan.length || cpl.length || card.length || other.length || removed.length || cap.length;
  const redo = !!(st.health && st.health.need && !st.dirty);
  badge.hidden = !any;
  badge.className = 'rp-badge' + (wait ? ' wait' : redo ? ' redo' : ' ok');
  badge.innerHTML = `<i></i>${wait ? `${wait} 项未应用` : redo ? '需要重新替换' : '全部已生效'}`;
}
async function setSwapEvo(target, on) {
  try { onState(await api('/api/swap_evo', { target, on })); } catch (e) { fail(e); }
}
async function loadClassicMeta() {
  S.classicLoading = true;
  try {
    const d = await api('/api/classic');
    S.classic = d.leaders;
    S.classicById = Object.fromEntries(d.leaders.map((L) => [L.id, L]));
    S.classicTargets = new Set(d.targets);
    S.classicSpecial = new Set(d.special || []);
    S.classicFrame = new Set(d.frameTargets || []);
    S.rpHtml = '';
    if (S.state) renderRightPanel(S.state);
  } catch (e) { /* 右栏只是显示名字，取不到就显示编号 */ } finally { S.classicLoading = false; }
}
async function rpClassicEdit(fn) {
  const pairs = classicPlan(S.state).map((p) => ({ target: p.target, source: p.source, frame: p.frame !== false, evo1: p.evo1 === true }));
  fn(pairs);
  S.classicSel = pairs;
  if (S.tab === 'classic' && S.classicPick && $('#classicGrid')) renderClassic();
  try { onState(await api('/api/classic/plan', { pairs })); } catch (e) { fail(e); }
}

/* 左侧菜单的数量角标：有方案就显示数量，有没应用的改动时变成主题色 */
function renderSideCounts(st) {
  const n = (x) => (Array.isArray(x) ? x.length : Object.keys(x || {}).length);
  const cnt = { skin: st.plan.length, classic: classicPlan(st).length, avatar: n(st.avatar), art: n(st.cardArt), face: n(st.cardFaces),
    customcard: n(st.customCards), style: n(st.cardStyle), name: n(st.names), sleeve: n(st.sleeves), home: n(st.homeSwaps), mods: n(st.modPlan) };
  const sig = (x) => `${x.target}>${x.source}>${JSON.stringify(x.parts || null)}`;
  const skinWait = !!st.dirty && JSON.stringify(st.plan.map(sig).sort()) !== JSON.stringify(st.applied.map(sig).sort());
  const dotOf = { classic: '#dotClassic', art: '#dotArt', face: '#dotFace', customcard: '#dotCustomCard', style: '#dotStyle', name: '#dotName', sleeve: '#dotSleeve', home: '#dotHome', mods: '#dotMods' };
  $$('#tabs .tab-n').forEach((b) => {
    const k = b.dataset.n, v = cnt[k] || 0;
    const d = dotOf[k] && $(dotOf[k]);
    const w = k === 'skin' ? skinWait : k === 'avatar' ? JSON.stringify(st.avatar || []) !== JSON.stringify(st.avatarApplied || []) : !!(d && !d.hidden);
    b.hidden = !v;
    b.textContent = v > 99 ? '99+' : String(v);
    b.classList.toggle('wait', w);
  });
}

/* ------------------------------------------------------------------ 预览 */
async function loadPreview() {
  const { a, b } = S;
  if (!a || !b) {
    $('#preview').hidden = true;
    $('#previewLoading').hidden = true;
    S.preview = null;
    S.previewKey = '';
    renderPicker();
    return;
  }
  const key = `${a}>${b}`;
  if (key === S.previewKey && S.preview) { renderPreview(); return; }
  S.previewKey = key;
  const seq = ++S.previewSeq;
  $('#preview').hidden = true;
  $('#previewLoading').hidden = false;
  S.preview = null;
  renderPicker();
  try {
    const p = await api(`/api/preview?target=${encodeURIComponent(a)}&source=${encodeURIComponent(b)}`);
    if (seq !== S.previewSeq) return;
    S.preview = p;
    S.openCat = null;
    S.off = initialOff(p);
    renderPreview();
  } catch (e) {
    if (seq === S.previewSeq) { $('#previewLoading').hidden = true; S.previewKey = ''; renderPicker(); fail(e); }
  }
}

/* 选择替换哪些部分：S.off = 取消勾选的类别 key（默认全选） */
function allParts() { return (S.state && S.state.parts) || []; }
function planEntry(target) { return S.state ? S.state.plan.find((x) => x.target === target) : null; }
function offFromParts(parts) {
  if (!parts) return new Set();
  return new Set(allParts().filter((k) => !parts.includes(k)));
}
function initialOff(p) {
  const e = planEntry(p.target);
  return e && e.source === p.source ? offFromParts(e.parts) : new Set();
}
function selectedParts(p) {
  // 只把预览里出现的类别算作“取消勾选”；全选时返回 null（= 全部替换）
  const off = [...S.off].filter((k) => p.categories.some((c) => c.key === k));
  if (!off.length) return null;
  return allParts().filter((k) => !off.includes(k));
}
/* 有些部分游戏是按同一个编号加载的，勾选时要联动：
   frameLink：原皮肤没有专属边框 → 战斗界面、进化点插图一起换；evolveFrames：换进化演出会连带换这两项 */
const FRAME_KEYS = ['battle_ui', 'evo_point'];
function togglePart(k, on) {
  const set = (x, v) => { if (v) S.off.delete(x); else S.off.add(x); };
  set(k, on);
  const ev = (S.preview && S.preview.evolve) || {};
  if (ev.frameLink && FRAME_KEYS.includes(k)) FRAME_KEYS.forEach((x) => set(x, on));
  if (ev.evolveFrames) {
    if (k === 'evolve' && on) FRAME_KEYS.forEach((x) => set(x, true));
    if (FRAME_KEYS.includes(k) && !on) set('evolve', false);
  }
}
function sameParts(x, y) {
  const norm = (v) => (v ? [...v].sort() : null);
  return JSON.stringify(norm(x)) === JSON.stringify(norm(y));
}
function partsSummary(parts) {
  if (!parts) return '';
  const names = { model: '模型', vs: '对战立绘', evolve: '进化演出', evo_point: '进化点插图', battle_ui: '战斗界面',
    portrait: '头像与卡组', voice: '语音', sfx: '音效', other: '其他', subtitle: '字幕与名字' };
  const off = allParts().filter((k) => !parts.includes(k));
  if (!parts.length) return '一项都不换';
  return parts.length <= off.length ? '只换' + parts.map((k) => names[k] || k).join('、')
    : '不换' + off.map((k) => names[k] || k).join('、');
}

function renderPreview() {
  const p = S.preview;
  if (!p) return;
  const A = S.byId.get(p.target), B = S.byId.get(p.source);
  $('#previewLoading').hidden = true;
  $('#preview').hidden = false;
  const chosen = p.categories.filter((c) => !S.off.has(c.key)).reduce((n, c) => n + c.count, 0);
  const offN = p.categories.filter((c) => S.off.has(c.key)).length;
  $('#previewTotal').innerHTML = `共 <b>${chosen}</b> 项会被替换${offN ? `<span style="color:var(--text3)"> · ${offN} 部分不换</span>` : ''}${p.missing ? `<span style="color:var(--text3)"> · ${p.missing} 项无对应位置</span>` : ''}`;

  // 进化点插图对比
  const evo = $('#evoCompare');
  const hasEvo = B && B.hasEvoPoint;
  evo.hidden = !hasEvo;
  if (hasEvo) {
    const setImg = (el, url) => { el.hidden = false; el.onerror = () => { el.hidden = true; }; el.src = url; };
    setImg($('#evoA'), `/img/evo/${p.target}`);
    setImg($('#evoSA'), `/img/evosuper/${p.target}`);
    setImg($('#evoB'), `/img/evo/${p.source}`);
    setImg($('#evoSB'), `/img/evosuper/${p.source}`);
  }

  const cats = $('#cats');
  const allOn = p.categories.every((c) => !S.off.has(c.key));
  cats.innerHTML = `<div class="cats-head"><span>要替换的部分</span><button type="button" class="cats-all" data-all="${allOn ? 0 : 1}">${allOn ? '全不选' : '全选'}</button></div>`
    + p.categories.map((c) => {
      const off = S.off.has(c.key);
      return `<span class="cat${S.openCat === c.key ? ' on' : ''}${off ? ' off' : ''}" data-key="${c.key}">`
        + `<button type="button" class="cat-chk" data-key="${c.key}" role="checkbox" aria-checked="${!off}" title="${off ? '点一下：替换这部分' : '点一下：不替换这部分'}"><svg class="ico"><use href="#i-check"/></svg></button>`
        + `<button type="button" class="cat-lbl" data-key="${c.key}" title="查看包含哪些资源">${esc(c.label)} <b>${c.count}</b>${c.missing ? `<span class="miss">+${c.missing}</span>` : ''}</button></span>`;
    }).join('');
  renderCatDetail();

  const keep = $('#keepNote');
  const notes = [];
  const ev = p.evolve || {};
  let hi = 0;
  if (ev.frameLink && A && B) {
    notes.push(`「${A.name}」本身没有专属战斗边框：战斗边框和进化点插图会直接用「${B.name}」的原生资源，`
      + `游戏按同一个编号加载它们，所以这两项会一起勾选${ev.deluxe ? '；勾选进化演出也会连带换上它们' : ''}。`);
    hi = 1;
  } else if (ev.deluxe && B) {
    notes.push(`豪华进化演出、进化点插图、进化音效与战斗边框：直接使用「${B.name}」的原生资源。`);
    hi = 1;
  }
  if (ev.evolveFrames && !ev.frameLink) {
    notes.push('进化演出和战斗边框、进化点插图由游戏按同一个编号加载：换进化演出会连带换掉这两项。');
  }
  if (p.categories.some((c) => c.key === 'model' && c.items.some((it) => it.status === 'merge'))) {
    notes.push('进化时人物的动作和随动作出现的特效由模型自己播放，归在“主战者模型”里，跟模型一起替换。');
  }
  if (p.homeUnavail && A && B) {
    notes.push(`「${B.name}」没有对应的默认主页插画，「${A.name}」的主页插画会保持原样；想换主页插画请到左侧「主页插画」选项卡单独选一张。`);
  }
  if (p.keep && p.keep.length && A && B) {
    notes.push(`另有 ${p.keep.length} 项是「${A.name}」独有、「${B.name}」没有对应的资源，会保持原样。`);
  }
  notes.push('模型或图片比原文件大时，会自动适当降低纹理分辨率以放进原文件。');
  keep.hidden = !notes.length;
  keep.innerHTML = notes.map((t, i) => `<div${i < hi ? ' style="color:var(--gold-hi)"' : ''}>${esc(t)}</div>`).join('');
  S.previewNotes = { notes: notes.slice(0, -1), hi };      // 电脑版选择卡下面只显示要紧的几条（去掉最后那条通用说明）

  const exists = planEntry(p.target);
  const parts = selectedParts(p);
  const same = !!(exists && exists.source === p.source && sameParts(exists.parts, parts));
  const none = p.categories.length > 0 && p.categories.every((c) => S.off.has(c.key));
  const btn = $('#btnAdd');
  btn.innerHTML = none ? '<svg class="ico"><use href="#i-close"/></svg>至少选一个要替换的部分'
    : same ? '<svg class="ico"><use href="#i-check"/></svg>已在方案中'
      : exists ? '<svg class="ico"><use href="#i-swap"/></svg>更新方案中的这一组'
        : '<svg class="ico"><use href="#i-plus"/></svg>加入替换方案';
  btn.disabled = same || none;
  renderPicker();
}

function renderCatDetail() {
  const d = $('#catDetail');
  const p = S.preview;
  const c = p && p.categories.find((x) => x.key === S.openCat);
  if (!c) { d.hidden = true; d.innerHTML = ''; return; }
  d.hidden = false;
  const st = {
    replace: '',
    native: '<span class="st add">直接用来源原生资源</span>',
    merge: '<span class="st add">并入模型一起替换</span>',
    skip: '<span class="st">原皮肤无此项，保持原样</span>',
    missing: '<span class="st missing">来源未下载</span>',
    target_missing: '<span class="st missing">原皮肤这项未下载</span>',
  };
  d.innerHTML = c.items.map((it) => c.key === 'subtitle'
    ? `<div class="row"><span class="k">${esc(it.name.replace(/_\d+$/, '').replace(/^ET_/, '').replace(/^LSPT_N/, '名字').replace(/^LSPT_C/, '声优').replace(/^LSPT_I/, '介绍'))}</span><span class="v" title="${esc(it.text)}">${esc(it.text)}</span></div>`
    : `<div class="row"><span class="v" title="${esc(it.name)}">${esc(base(it.name))}</span>${st[it.status] || ''}</div>`).join('');
}

/* ------------------------------------------------------------------ 方案 */
async function savePlan(plan, okMsg) {
  try {
    const st = await api('/api/plan', { plan });
    onState(st);
    if (okMsg) toast('ok', okMsg[0], okMsg[1]);
  } catch (e) { fail(e); }
}

function addToPlan() {
  const p = S.preview;
  if (!p || !S.state) return;
  const parts = selectedParts(p);
  const item = { target: p.target, source: p.source };
  if (parts) item.parts = [...parts].sort();
  const plan = S.state.plan.filter((x) => x.target !== p.target).concat([item]);
  const A = S.byId.get(p.target), B = S.byId.get(p.source);
  const note = parts ? `（${partsSummary(parts)}）` : '';
  savePlan(plan, ['已加入替换方案', `「${A ? A.name : p.target}」将显示为「${B ? B.name : p.source}」${note}。`
    + (isPhone() ? '点顶部的「应用」生效。' : '点「一键替换」生效。')]).then(() => {
    renderPreview();
    if (isPhone()) {
      // 手机：留在确认页看方案；两侧清空，点「再选一组」回第 1 页
      S.a = null; S.b = null;
      renderSlots();
      loadPreview();
      setActive('a');
      scrollToEl($('.stage'));
    }
  });
}

function renderPlan() {
  const st = S.state;
  if (!st) return;
  const list = $('#planList');
  const sig = (x) => `${x.target}>${x.source}>${JSON.stringify(x.parts || null)}`;
  const applied = new Set(st.applied.map(sig));
  $('#planEmpty').hidden = st.plan.length > 0;
  $('#dirtyTag').hidden = !st.dirty;
  const evoOk = !!(st.classic && st.classic.evoSupported !== false);
  const evOn = new Set(st.swapEvo1 || []), evDone = new Set(st.evoApplied || []);
  list.innerHTML = st.plan.map((x) => {
    const A = S.byId.get(x.target), B = S.byId.get(x.source);
    const ok = applied.has(sig(x)) && (!evoOk || evOn.has(x.target) === evDone.has(x.target));
    const ps = partsSummary(x.parts);
    const evBit = evoOk ? `<div class="plan-evo"><label class="mini-switch" title="打开：用一代的进化动画，随从进化时放大的卡牌放到左上角（不挡主战者的脸）；关掉：用二代的进化动画，卡牌照原样放在中间。改完点「一键替换」生效"><input type="checkbox" data-ev-s="${x.target}"${evOn.has(x.target) ? ' checked' : ''}><span class="switch-track"><span class="switch-thumb"></span></span>一代进化动画</label></div>` : '';
    return `<div class="plan-row" data-t="${x.target}" data-s="${x.source}" tabindex="0" title="点击在右边查看这一组">
      <img class="av a" src="/img/icon/${x.target}" alt="" onerror="this.style.visibility='hidden'">
      <span class="nm">${esc(A ? A.name : x.target)}<small>#${x.target}</small></span>
      <svg class="ico to"><use href="#i-arrow"/></svg>
      <img class="av b" src="/img/icon/${x.source}" alt="" onerror="this.style.visibility='hidden'">
      <span class="nm">${esc(B ? B.name : x.source)}<small>#${x.source}${ps ? ` · <span class="parts" title="${esc(ps)}">${esc(ps)}</span>` : ''}</small></span>
      ${ok ? '<span class="pill pill-ok"><svg class="ico"><use href="#i-check"/></svg>已生效</span>' : '<span class="pill pill-wait">待应用</span>'}
      <button class="rm" type="button" title="从方案中移除" aria-label="移除"><svg class="ico"><use href="#i-close"/></svg></button>${evBit}
    </div>`;
  }).join('');
  // 还有已生效但已从方案移除的
  const removed = st.applied.filter((x) => !st.plan.some((p) => p.target === x.target && p.source === x.source));
  if (removed.length && st.plan.length === 0) {
    list.innerHTML = `<div class="plan-empty" style="color:var(--warn)">方案已清空，但游戏里仍有 ${removed.length} 组替换生效中。点右下角的按钮即可撤销。</div>`;
    $('#planEmpty').hidden = true;
  }
  renderPlanSummary(st);
}

const FOIL_SC_NAMES = { battle: '战斗中', deck: '牌组', collection: '收藏详情' };
function foilFmt(sc) { return (sc || []).map((k) => FOIL_SC_NAMES[k] || k).join('/'); }

/* 右边折叠成一项的「替换方案」：一行概要，点开在左边看详情 */
function planSumParts(st) {
  const n = (x) => (Array.isArray(x) ? x.length : Object.keys(x || {}).length);
  const parts = [];
  if (st.plan.length) parts.push(`换皮 ${st.plan.length} 组`);
  if (n(st.cardArt)) parts.push(`异画 ${n(st.cardArt)} 张`);
  if (n(st.foilScenes)) parts.push(`普卡闪卡（${foilFmt(st.foilScenes)}）`);
  if (n(st.cardStyle)) parts.push(`风格 ${n(st.cardStyle)} 张`);
  if (n(st.cardFaces)) parts.push(`卡面互换 ${n(st.cardFaces)} 张`);
  if (n(st.customCards)) parts.push(`自定义卡面 ${n(st.customCards)} 张`);
  if (n(st.homeSwaps)) parts.push(`主页插画 ${n(st.homeSwaps)} 张`);
  if (n(st.sleeves)) parts.push(`卡背 ${n(st.sleeves)} 个`);
  if (n(st.modPlan)) parts.push(`第三方 Mod ${n(st.modPlan)} 组`);
  if (n(st.names)) parts.push(`改名 ${n(st.names)} 张`);
  if (classicPlan(st).length) parts.push(`一代 ${classicPlan(st).length} 组`);
  return parts;
}
function renderPlanSummary(st) {
  const parts = planSumParts(st);
  $('#planSumText').textContent = parts.length ? parts.join(' · ') : '还没有替换方案';
  $('#planSumDirty').hidden = !st.dirty;
  $('#planCount').textContent = st.plan.length ? `${st.plan.length} 组` : '';
}

/* ------------------------------------------------------------------ 操作区 */
function renderActions(st) {
  const busy = !!st.task;
  const blocked = !st.game.ok || !!st.game.running || busy || !!(st.meta && st.meta.broken);
  const btn = $('#btnApply');
  const txt = $('#applyText');
  const planN = st.plan.length + (st.cardArt || []).length + Object.keys(st.cardStyle || {}).length + (st.homeSwaps || []).length
    + (st.sleeves || []).length + ((st.foilScenes || []).length ? 1 : 0)
    + (st.cardFaces || []).length + Object.keys(st.customCards || {}).length + (st.modPlan || []).length + classicPlan(st).length;
  const appliedN = st.applied.length + (st.cardArtApplied || []).length + Object.keys(st.cardStyleApplied || {}).length
    + (st.sleevesApplied || []).length + ((st.foilScenesApplied || []).length ? 1 : 0)
    + (st.homeApplied || []).length + (st.cardFacesApplied || []).length + Object.keys(st.customCardsApplied || {}).length + (st.modApplied || []).length + classicApplied(st).length;
  let label = '一键替换', disabled = blocked;
  if (!planN && !appliedN) { disabled = true; btn.title = '先在上方选好两侧皮肤并加入方案'; }
  else if (!planN && appliedN) { label = '应用（撤销全部替换）'; btn.title = ''; }
  else if (st.dirty) { label = '一键替换'; btn.title = ''; }
  else if (st.health && st.health.need) { label = '重新替换'; btn.title = st.health.reason; }
  else { label = '已生效 · 重新替换'; btn.title = '替换已生效；游戏更新后也可以点这里重新替换'; }
  txt.textContent = label;
  btn.disabled = disabled;
  $('#btnRevert').disabled = blocked || (!appliedN && !planN);
  $('#btnPick').disabled = blocked || (!appliedN && !planN);
  $('#btnCheck').disabled = !st.game.ok || busy;
  // 免模拟器启动：电脑上找到了合作版启动器才显示；游戏在运行或正在替换时不能点
  $('#btnLaunch').hidden = !st.game.launcher;
  $('#btnLaunch').disabled = !!st.game.running || !!st.task;
}

async function doLaunch() {
  const b = $('#btnLaunch');
  b.disabled = true;
  try {
    onState(await api('/api/launch', {}));
    toast('ok', '正在启动游戏', '不经过 MuMu 模拟器，直接启动影之诗高清版。', 5000);
  } catch (e) { fail(e); b.disabled = false; }
}

/* 手机竖屏：顶部固定的方案栏（电脑上 CSS 不显示它） */
function isPhone() { return window.matchMedia('(max-width: 720px)').matches; }

function renderMbar(st) {
  const names = st.plan.map((x) => {
    const A = S.byId.get(x.target), B = S.byId.get(x.source);
    return `${A ? A.name : x.target}→${B ? B.name : x.source}`;
  });
  const extra = [
    [(st.cardArt || []).length, '张卡面异画'], [Object.keys(st.cardStyle || {}).length, '张卡牌风格'],
    [(st.cardFaces || []).length, '张卡面互换'], [Object.keys(st.customCards || {}).length, '张自定义卡面'],
    [(st.modPlan || []).length, '个第三方 Mod'], [(st.homeSwaps || []).length, '组主页插画'],
    [classicPlan(st).length, '个一代主战者'],
  ].filter(([n]) => n).map(([n, t]) => `${n} ${t}`);
  if ((st.foilScenes || []).length) extra.push(`普卡闪卡(${foilFmt(st.foilScenes)})`);
  const parts = names.concat(extra);
  $('#mbarPlan').textContent = parts.length ? parts.join('，') : '还没有替换方案，先在下面选皮肤';
  const btn = $('#btnApply');
  const state = $('#mbarState');
  if (!parts.length) state.innerHTML = '';
  else if (st.dirty) state.innerHTML = '<span class="wait">有未应用的修改</span>';
  else state.innerHTML = '<span class="on">已生效</span>';
  $('#mbarApply').disabled = btn.disabled;
  $('#mbarApplyText').textContent = !parts.length && btn.disabled ? '应用'
    : st.dirty ? '应用' : (st.health && st.health.need ? '重新替换' : '重新应用');
}

/* 手机换皮分三页：'pick'（第 1、2 步，只有列表）/ 'review'（第 3 步确认页，只有这一组、预览和方案）。
   电脑上 CSS 不看这个属性，两栏照常同时显示。 */
function setMStep(step) {
  $('#app').dataset.mstep = step;
  if (step === 'review') scrollToEl($('.stage'));
}

/* 手机上把某个区域滚到顶部方案栏下面 */
function scrollToEl(el) {
  if (!el || !isPhone()) return;
  // 等这一轮重新渲染（换职业、刷新网格）完了再滚，不然位置会被布局变化打乱
  setTimeout(() => {
    const bar = $('#mbar').getBoundingClientRect().height || 0;
    window.scrollTo({ top: Math.max(0, window.scrollY + el.getBoundingClientRect().top - bar - 8), behavior: 'auto' });
  }, 30);
}

/* 替换进度（B2）：居中弹窗，分步骤显示；可以「在后台继续」，右下角留一个小进度条，点一下再打开 */
const APPLY_STEPS = [['读取游戏文件', '找到要替换的游戏资源'], ['生成替换内容', ''], ['备份并写入游戏文件', '先备份原文件，再写入'], ['校验并完成', '']];
function applyStep(task) {
  const t = task.text || '';
  if (t === '完成') return 3;
  if (t.startsWith('写入游戏文件')) return 2;
  if (!task.total || !task.done || t.startsWith('准备') || t.startsWith('读取')) return 0;
  return 1;
}
function taskMini() {
  let m = $('#taskMini');
  if (!m) {
    m = document.createElement('button');
    m.type = 'button';
    m.id = 'taskMini';
    m.className = 'task-mini';
    m.title = '点一下：打开进度';
    m.innerHTML = '<span class="spinner sm"></span><span class="tm-t"></span><span class="tm-bar"><i></i></span>';
    m.addEventListener('click', () => { S.taskBg = false; renderTask(S.state && S.state.task); });
    document.body.appendChild(m);
  }
  return m;
}
function renderTask(task) {
  const el = $('#task');
  if (!task) {
    el.hidden = true;
    S.taskBg = false;
    S.taskKey = '';
    const m = $('#taskMini'); if (m) m.hidden = true;
    return;
  }
  const key = task.kind + '|' + (task.started || task.label);
  if (key !== S.taskKey) { S.taskKey = key; S.taskBg = false; }      // 新的一次任务：重新弹出
  const pct = task.total ? Math.min(100, Math.round((task.done / task.total) * 100)) : 0;
  const m = taskMini();
  m.hidden = !S.taskBg;
  m.querySelector('.tm-t').textContent = `正在${task.label} ${pct}%`;
  m.querySelector('.tm-bar i').style.width = pct + '%';
  el.hidden = !!S.taskBg;
  $('#ringFg').style.strokeDashoffset = String(RING * (1 - pct / 100));
  $('#ringFg').style.stroke = task.kind === 'revert' ? 'var(--danger, #ef5a5a)' : 'var(--violet)';
  $('#taskPct').textContent = `${pct}%`;
  $('#taskLabel').textContent = `正在${task.label}`;
  const isApply = task.kind === 'apply';
  $('#taskSub').textContent = isApply ? '替换期间请不要启动游戏。完成后这里会提示你。'
    : task.kind === 'revert' ? '还原期间请不要启动游戏。完成后这里会提示你。' : '请稍候，完成后这里会提示你。';
  const steps = $('#taskSteps');
  steps.hidden = !isApply;
  $('#taskText').hidden = isApply || !task.text;
  $('#taskText').textContent = task.text ? base(task.text) : '';
  if (!isApply) return;
  const cur = applyStep(task);
  const sum = S.state ? planSumParts(S.state) : [];
  const sub = (i) => {
    if (i !== cur) return APPLY_STEPS[i][1] && i > cur ? APPLY_STEPS[i][1] : '';
    if (i === 1) {
      const t = task.text ? base(task.text) : '';
      return `共 ${task.total ? Math.max(0, task.total - 1) : '—'} 项${sum.length ? '：' + sum.join(' · ') : ''}${t ? `\n当前：${t}` : ''}`;
    }
    return APPLY_STEPS[i][1] || (task.text ? base(task.text) : '');
  };
  const stepPct = cur === 1 && task.total > 1 ? Math.min(100, Math.round((task.done / (task.total - 1)) * 100)) : 0;
  steps.innerHTML = APPLY_STEPS.map(([t], i) => {
    const st = i < cur ? 'done' : i === cur ? 'cur' : '';
    const s2 = sub(i);
    return `<li class="ts ${st}"><span class="ts-i">${i < cur ? '<svg class="ico"><use href="#i-check"/></svg>' : i === cur ? '<span class="spinner sm"></span>' : i + 1}</span>`
      + `<span class="ts-t"><b>${t}</b>${s2 ? `<small>${esc(s2)}</small>` : ''}${i === cur && i === 1 ? `<span class="ts-bar"><i style="width:${stepPct}%"></i></span>` : ''}</span>`
      + `<span class="ts-s">${i < cur ? '完成' : i === cur ? '进行中' : ''}</span></li>`;
  }).join('');
}

/* ------------------------------------------------------------------ 120 帧 */
function renderFps(st) {
  const f = st.fps, box = $('#fpsSwitch'), inp = $('#fps120');
  box.hidden = !f;                 // 演示模式 / 还没选游戏目录
  $('#fpsRow').hidden = !f;
  if (f && f.phone) {
    $('#fpsNote').textContent = '开启后游戏设置里的「帧率」选项变成 120 / 60（原版是 60 / 30）。为了降低发热，最高渲染分辨率会限制在 894'
      + '（游戏设置里「相机分辨率」100% 档原来是手机原生分辨率），帧率仍是 120；还是发烫的话，可以在游戏设置里把画质调低一档。'
      + '游戏提示有版本更新时，请先关闭本开关，更新完成后再开启。';
  }
  if (!f || S.fpsBusy) return;
  const on = f.state === '120';
  inp.checked = on;
  const running = !!st.game.running;
  inp.disabled = running || !!st.task || !(on ? f.canOff : f.canOn);
  box.classList.toggle('is-disabled', inp.disabled);
  const tip = [];
  const intl = !!f.intl;
  if (f.state === 'unknown') tip.push(intl
    ? `这一版国际服的 GameAssembly.dll 认不出来，暂时开不了 120 帧（${f.error || '游戏可能更新了'}）`
    : `这一版游戏代码认不出来，暂时开不了 120 帧（${f.error || '游戏可能更新了'}）`);
  else if (on) tip.push(intl
    ? '已开启 120 帧：游戏设置里选「60」那一档实际跑 120 帧（国际服的档位文字改不了，界面仍显示 60 / 30）'
    : '已开启 120 帧：在游戏设置里把「帧率」选成 120 即可',
    '游戏提示有版本更新时，请先关闭本开关，更新完成后再开启。', '关掉开关恢复原版 60 帧');
  else tip.push(intl
    ? '开启后：游戏设置里选「60」那一档实际跑 120 帧（国际服的档位文字改不了，界面仍显示 60 / 30）'
    : '开启后游戏设置里的「帧率」选项变成 120 / 60（原版是 60 / 30）');
  if (f.phone && f.state !== 'unknown') tip.push('手机上开启时，为了降低发热，最高渲染分辨率限制在 894（游戏设置里「相机分辨率」100% 档原来是手机原生分辨率），帧率仍是 120');
  if (f.want && !on && f.state !== 'unknown') tip.push('游戏更新把 120 帧补丁覆盖了，打开开关即可重新开启');
  if (running) tip.push('游戏正在运行，退出游戏后才能切换');
  if (f.hz && f.hz < 120) tip.push(`注意：显示器现在是 ${f.hz}Hz，要 120Hz 以上才看得出区别`);
  if (f.version) tip.push(`游戏代码版本 ${f.version}`);
  box.title = tip.join('\n');
}

async function onFpsToggle(e) {
  const on = e.target.checked;
  S.fpsBusy = true;
  e.target.disabled = true;
  let st = null;
  try {
    st = await api('/api/fps', { on });
  } catch (err) {
    e.target.checked = !on;
    fail(err);
  }
  S.fpsBusy = false;
  if (st) {
    onState(st);
    const hz = st.fps && st.fps.hz;
    if (on) toast('ok', '已开启 120 帧', '重新打开游戏，在游戏设置里把「帧率」选成 120。'
      + (hz && hz < 120 ? `你的显示器现在是 ${hz}Hz，要 120Hz 以上才看得出区别。` : '')
      + ' 注意：游戏提示有版本更新时，请先关闭本开关，更新完成后再开启。', 12000);
    else toast('ok', '已恢复原版 60 帧', '重新打开游戏生效，帧率选项回到 60 / 30。', 5000);
  } else if (S.state) renderFps(S.state);
}

/* ------------------------------------------------------------------ 国际服口令 */
function renderIntl(st) {
  const it = st.intl || {};
  const btn = $('#btnIntlKey');
  btn.hidden = !(it.encrypted && it.canAuto);        // 只有加密的国际服 meta 才显示
  if (btn.hidden) return;
  const running = !!(st.game && st.game.running);
  btn.disabled = running || !!st.task;
  const tip = [];
  if (!it.keyFile) tip.push('现在用的是内置口令，游戏更新后可能失效；失效时点这里自动获取一次');
  else tip.push('已经用自动获取的口令了；游戏更新后口令变了就再点一次');
  tip.push('会启动游戏一次（约 20 秒）读出口令，读完自动关掉游戏；只读口令，不改游戏文件。');
  if (running) tip.push('游戏正在运行：请先完全退出游戏');
  else if (st.task) tip.push(`正在${st.task.label}，完成后再试`);
  btn.title = tip.join('\n');
}

function openIntl() {
  const st = S.state;
  if (st && st.game && st.game.running) { toast('warn', '游戏正在运行', '自动获取口令需要先完全退出游戏。', 5000); return; }
  if (st && st.task) { toast('warn', '正在忙', `正在${st.task.label}，完成后再试。`, 4000); return; }
  $('#intlOverlay').hidden = false;
  $('#intlNo').focus();
}
function closeIntl() { $('#intlOverlay').hidden = true; }
async function doIntlKey() {
  closeIntl();
  try { onState(await api('/api/intl_key', {})); } catch (e) { fail(e); }
}

async function doApply() {
  const st = S.state;
  if (!st) return;
  const art = (st.cardArt || []).length + Object.keys(st.cardStyle || {}).length + (st.homeSwaps || []).length
    + ((st.foilScenes || []).length ? 1 : 0)
    + (st.cardFaces || []).length + Object.keys(st.customCards || {}).length + (st.modPlan || []).length + classicPlan(st).length;
  const artApplied = (st.cardArtApplied || []).length + Object.keys(st.cardStyleApplied || {}).length + (st.homeApplied || []).length
    + ((st.foilScenesApplied || []).length ? 1 : 0)
    + (st.cardFacesApplied || []).length + Object.keys(st.customCardsApplied || {}).length + (st.modApplied || []).length + classicApplied(st).length;
  if (!st.plan.length && !art && (st.applied.length || artApplied)) { openConfirm(); return; }
  try { onState(await api('/api/apply', {})); } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 只替换选中的 */
const PICK_ST = { done: '已生效', new: '待应用', changed: '有改动', remove: '待取消' };
const PICK_KIND = { skin: '换皮', classic: '一代主战者', home: '主页插画', cards: '卡面', sleeve: '卡背', customcard: '自定义卡面', mod: '第三方 Mod' };
async function openPick() {
  const st = S.state;
  if (st && st.game && st.game.running) { toast('warn', '游戏正在运行', '替换前请先完全退出游戏。', 5000); return; }
  let d;
  try { d = await api('/api/groups'); } catch (e) { fail(e); return; }
  S.pickGroups = d.groups || [];
  S.pickSel = new Set(S.pickGroups.filter((g) => g.status !== 'done').map((g) => g.key));
  if (d.stale) toast('info', '工具更新了替换方式', '建议用「一键替换」全部重新替换一次。', 6000);
  renderPick();
  $('#pickOverlay').hidden = false;
}
function renderPick() {
  const box = $('#pickList');
  const gs = S.pickGroups || [];
  if (!gs.length) box.innerHTML = '<div class="pick-empty">还没有替换方案</div>';
  else {
    box.innerHTML = gs.map((g) => `
      <label class="pick-item${S.pickSel.has(g.key) ? ' on' : ''}">
        <input type="checkbox" data-key="${esc(g.key)}"${S.pickSel.has(g.key) ? ' checked' : ''}>
        <div class="pick-main">
          <div class="pick-label" title="${esc(g.label)}">${esc(g.label)}</div>
          ${g.was ? `<div class="pick-was" title="${esc(g.was)}">游戏里现在：${esc(g.was)}</div>` : ''}
        </div>
        <span class="pick-kind">${esc(PICK_KIND[g.kind] || '')}</span>
        <span class="pick-st ${g.status}">${PICK_ST[g.status] || g.status}</span>
      </label>`).join('');
  }
  const n = S.pickSel.size;
  $('#pickCount').textContent = `共 ${gs.length} 项 · 已选 ${n} 项`;
  $('#pickYesText').textContent = n ? `替换选中的（${n} 项）` : '替换选中的';
  $('#pickYes').disabled = !n || !!(S.state && S.state.task);
}
function closePick() { $('#pickOverlay').hidden = true; }
async function doPick() {
  const keys = [...S.pickSel];
  if (!keys.length) return;
  closePick();
  try { onState(await api('/api/apply', { groups: keys })); } catch (e) { fail(e); }
}

function renderFoilPanel(st) {
  const intl = !!(st.intl && st.intl.encrypted);
  const sc = st.foilScenes || [];
  if (sc.length) S.foilLast = sc.slice();
  const en = $('#foilEnable');
  if (en) {
    en.checked = sc.length > 0;
    en.disabled = intl || !!st.task;
  }
  const shown = sc.length ? sc : (S.foilLast || ['battle']);
  $$('#foilScenesWrap input[name="foilScene"]').forEach((cb) => {
    cb.checked = shown.includes(cb.value);
    cb.disabled = intl || !sc.length || !!st.task;
    cb.closest('label').classList.toggle('off', cb.disabled);
  });
  const note = $('#foilNote');
  if (note) {
    note.textContent = intl
      ? '国际服暂时不支持“普卡显示为官方闪卡”（仅国服生效）。'
      : '仅修改所选场景的客户端视觉效果，100% 不影响抽卡包开包、分解合成与对手视角；改动后点右边的「一键替换」生效。';
  }
}

async function saveFoilScenes(scenes) {
  try { onState(await api('/api/foil_scenes', { scenes })); } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 卡面异画 */
function renderCardArt(st) {
  renderFoilPanel(st);
  const sel = [...(st.cardArt || [])].sort(), done = [...(st.cardArtApplied || [])].sort();
  const fSel = st.foilScenes || [], fDone = st.foilScenesApplied || [];
  const fSame = JSON.stringify(fSel) === JSON.stringify(fDone);
  const sum = $('#cardArtSum');
  const qSame = JSON.stringify((st.cardQuiet || []).filter((x) => sel.includes(x)).sort()) === JSON.stringify([...(st.cardQuietApplied || [])].sort());
  const artSame = JSON.stringify(sel) === JSON.stringify(done) && qSame;
  const fTxt = fSel.length ? `普卡闪卡(${foilFmt(fSel)})` : '';
  if (!sel.length && !done.length && !fSel.length && !fDone.length) sum.textContent = '把普通卡显示成带动画的高级异画或官方闪卡';
  else if (artSame && fSame) {
    const segs = (sel.length ? [`${sel.length} 张异画`] : []).concat(fTxt ? [fTxt] : []);
    sum.innerHTML = `<span class="on">${segs.join(' + ')} 已生效</span>`;
  } else if (!sel.length && !fSel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原卡面';
  else {
    const segs = (sel.length ? [`已选 ${sel.length} 张异画`] : []).concat(fTxt ? [fTxt] : []);
    sum.innerHTML = `<span class="on">${segs.join(' + ')}</span> · 点「一键替换」生效`;
  }
  $('#btnCardArt').disabled = !st.game.ok || !!st.task;
  $('#dotArt').hidden = artSame && fSame;
}

async function openCards() {
  S.cardSel = new Set((S.state && S.state.cardArt) || []);
  S.cardQuiet = new Set((S.state && S.state.cardQuiet) || []);
  $('#cardSearch').value = '';
  if (!S.cards) {
    try { S.cards = (await api('/api/cards')).cards; } catch (e) { fail(e); return; }
  }
  renderCards();
  $('#cardSearch').focus();
}

const QUIET_TIP = '打出这张卡时，异画专属的人物立绘登场演出。关掉后卡面异画照样显示，只是登场时放普通版的演出。'
  + '注意：如果你本来就拥有这张卡的真异画版，它的入场立绘也会一起关掉。';

function renderCards() {
  const q = $('#cardSearch').value.trim();
  const all = S.cards || [];
  const list = all.filter((c) => !q || c.name.includes(q) || String(c.id).includes(q));
  $('#cardList').innerHTML = list.length ? list.map((c) => {
    const on = S.cardSel.has(c.id);
    const tip = c.downloaded ? '' : '这张卡的异画资源还没下载：先在游戏里打开一次这张卡的异画（商店/收藏），再回来勾选';
    const quiet = S.cardQuiet.has(c.id);
    return `<label class="card-item${on ? ' on' : ''}${c.downloaded ? '' : ' off'}" title="${esc(tip)}">
      <input type="checkbox" data-id="${c.id}"${on ? ' checked' : ''}${c.downloaded ? '' : ' disabled'}>
      <img src="/img/card/${c.id}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
      <span class="nm">${esc(c.name)}<small>#${c.id}</small>
        <button type="button" class="quiet-btn${quiet ? ' off' : ''}" data-quiet="${c.id}" title="${esc(QUIET_TIP)}">入场立绘：${quiet ? '关' : '开'}</button></span>
    </label>`;
  }).join('') : '<div class="plan-empty">没有找到这张卡</div>';
  $('#cardCount').textContent = `已选 ${S.cardSel.size} / ${all.length}`;
}

async function saveCards() {
  try {
    const quiet = [...S.cardQuiet].filter((id) => S.cardSel.has(id));
    onState(await api('/api/card_art', { ids: [...S.cardSel], quiet }));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 卡牌风格 */
function styleKey(m) { return JSON.stringify(Object.keys(m || {}).sort().map((k) => [k, m[k]])); }
function renderCardStyle(st) {
  const sel = st.cardStyle || {}, done = st.cardStyleApplied || {};
  const n = Object.keys(sel).length, nd = Object.keys(done).length;
  const sum = $('#cardStyleSum');
  if (!n && !nd) sum.textContent = '把卡显示成联动、Q 版等其它卡牌风格';
  else if (styleKey(sel) === styleKey(done)) sum.innerHTML = `<span class="on">${n} 张已生效</span>`;
  else if (!n) sum.innerHTML = '已全部恢复原版 · 点「一键替换」生效';
  else sum.innerHTML = `<span class="on">已选 ${n} 张</span> · 点「一键替换」生效`;
  $('#btnCardStyle').disabled = !st.game.ok || !!st.task;
  $('#dotStyle').hidden = styleKey(sel) === styleKey(done);
}

function renderNameDot(st) {
  const want = st.names || {}, done = st.namesApplied || {};
  const changed = Object.keys(want).length > 0 && styleKey(want) !== styleKey(done);
  const dot = $('#dotName');
  if (dot) dot.hidden = !changed;
}

function renderGoldFrame(st) {
  // 暗金卡框开关跟着后端状态走（切换后会立刻保存）
  const box = $('#styleGoldFrame');
  const intl = !!(st.intl && st.intl.encrypted);
  if (box) {
    box.checked = !!st.frameGold && !intl;
    box.disabled = intl;
    const lab = box.closest('label');
    if (lab) {
      lab.classList.toggle('off', intl);
      lab.title = intl ? '国际服暂不支持暗金卡框（缺少战场卡框的修复，开了会让战场上所有卡都变暗金）。'
        : '给官方有暗金框版本的卡显示暗金框，其它卡保持默认。官方暗金框的形状改不了，只换颜色质感；在游戏里要完全退出再替换。';
    }
  }
}

/* ------------------------------------------------------------------ 卡牌改名 */
async function openNames() {
  S.names = Object.assign({}, (S.state && S.state.names) || {});
  const q = $('#nameSearch');
  q.value = '';
  if (!S.nameCards) {
    try { S.nameCards = (await api('/api/names')).cards; } catch (e) { fail(e); return; }
  }
  renderNames();
  q.focus();
}

function renderNames() {
  const q = ($('#nameSearch').value || '').trim();
  const all = S.nameCards || [];
  const list = all.filter((c) => !q || c.name.includes(q) || String(c.id).includes(q));
  const shown = list.slice(0, 300);
  $('#nameList').innerHTML = shown.length ? shown.map((c) => {
    const v = S.names[c.id] || '';
    return `<div class="name-row"><div class="nm">${esc(c.name)}<small>#${c.id}</small></div>
      <input type="text" class="name-input" data-id="${c.id}" maxlength="40" value="${esc(v)}"
        placeholder="${esc(c.name)}" spellcheck="false"></div>`;
  }).join('') + (list.length > shown.length ? `<div class="plan-empty">还有 ${list.length - shown.length} 张没显示，输入卡名或 ID 继续找</div>` : '')
    : '<div class="plan-empty">没有找到这张卡</div>';
  $('#nameCount').textContent = `已改 ${Object.keys(S.names).length} 张 / 共 ${all.length} 张`;
}

let nameTimer = 0;
function queueSaveNames() {
  clearTimeout(nameTimer);
  nameTimer = setTimeout(saveNames, 400);
}

async function saveNames() {
  try {
    onState(await api('/api/names', { names: S.names }));
  } catch (e) { fail(e); }
}

async function openStyles() {
  S.styleSel = Object.assign({}, (S.state && S.state.cardStyle) || {});
  S.styleKeep = new Set(((S.state && S.state.cardStyleKeepVoice) || []).map(String));
  $('#styleVoiceAll').checked = !S.state || S.state.cardStyleVoice !== false;
  $('#styleGoldFrame').checked = !!(S.state && S.state.frameGold);
  $('#styleSearch').value = '';
  $('#styleOnlySel').checked = false;
  if (!S.styleCards) {
    try { S.styleCards = (await api('/api/card_styles')).cards; } catch (e) { fail(e); return; }
  }
  renderStyles();
  $('#styleSearch').focus();
}

function renderStyles() {
  const q = $('#styleSearch').value.trim();
  const only = $('#styleOnlySel').checked;
  const all = S.styleCards || [];
  const list = all.filter((c) => (!q || c.name.includes(q) || String(c.id).includes(q)) && (!only || S.styleSel[c.id]));
  const darkTip = '游戏里这个风格另有带暗金框的版本（两者插画相同）。卡框要在游戏里真正拥有并装备才会显示，本工具只能换插画，卡框保持原样。';
  $('#styleList').innerHTML = list.length ? list.map((c) => {
    const cur = Number(S.styleSel[c.id] || 0);
    const opt = (s) => {
      const on = s ? (s.sids || [s.sid]).includes(cur) : !cur;
      const tip = s && !s.downloaded ? '这个风格的卡面还没下载' : s && s.darkGold ? darkTip : '';
      return `<button type="button" class="style-opt${on ? ' on' : ''}" data-card="${c.id}" data-sid="${s ? s.sid : 0}"${s && !s.downloaded ? ' disabled' : ''}${tip ? ` title="${esc(tip)}"` : ''}>
        <img src="/img/cardtex/${s ? s.tex : c.origTex}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
        ${s && s.darkGold ? '<i class="gold-tag">暗金框</i>' : ''}<span>${esc(s ? s.name : '原版')}${s && s.voice ? ' · 语音' : ''}</span></button>`;
    };
    const also = (c.also || []).length ? `<em>同时换：${esc(c.also.join('、'))}</em>` : '';
    const sel = c.styles.find((s) => (s.sids || [s.sid]).includes(cur));
    const keep = S.styleKeep.has(String(c.id));
    const vbtn = sel && sel.voice && $('#styleVoiceAll').checked
      ? `<button type="button" class="quiet-btn voice-btn${keep ? ' off' : ''}" data-voice="${c.id}" title="${esc(VOICE_TIP)}">语音：${keep ? '原版' : '风格版'}</button>` : '';
    return `<div class="style-card${cur ? ' on' : ''}">
      <div class="nm">${esc(c.name)}<small>#${c.id}</small>${also}${vbtn}</div>
      <div class="style-opts">${opt(null)}${c.styles.map(opt).join('')}</div>
    </div>`;
  }).join('') : `<div class="plan-empty">${only ? '还没有选任何风格' : '没有找到这张卡'}</div>`;
  $('#styleCount').textContent = `已选 ${Object.keys(S.styleSel).length} 张 / 共 ${all.length} 张有风格`;
}

const VOICE_TIP = '这个风格带专属语音（打出、攻击、进化、破坏时的台词）。默认跟着风格换；选「原版」就保留这张卡原来的语音，插画和特效照样换成风格的。'
  + '注意：如果你本来就拥有这个风格，它的语音也会一起变回原版。';

async function saveStyles() {
  try {
    const keepVoice = [...S.styleKeep].filter((id) => S.styleSel[id]).map(Number);
    const voice = $('#styleVoiceAll').checked;
    onState(await api('/api/card_style', { styles: S.styleSel, keepVoice, voice, frame: $('#styleGoldFrame').checked }));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 选项卡 */
const TAB_PANES = { art: '#cardOverlay', style: '#styleOverlay', name: '#nameOverlay', face: '#faceOverlay', customcard: '#customCardOverlay', home: '#homeOverlay', sleeve: '#sleeveOverlay', mods: '#modsOverlay', classic: '#classicOverlay', avatar: '#avatarOverlay' };
function mountPanes() {
  // 卡面异画 / 卡牌风格 / 主页插画原来是弹窗：把内容搬进主区域左栏，作为选项卡页面
  for (const [k, sel] of Object.entries(TAB_PANES)) {
    const ov = $(sel);
    if (!ov) continue;
    const pane = document.createElement('section');
    pane.className = 'pane';
    pane.id = `pane-${k}`;
    pane.hidden = true;
    pane.appendChild(ov.querySelector('.dialog'));
    $('.main').insertBefore(pane, $('.stage'));
    ov.remove();
  }
}
/* 手机版 App（安卓 WebView 注入了 SvApp 接口）：菜单和电脑版一样，窄屏时左侧菜单自动变成顶部横排 */
const IN_APP = !!window.SvApp;
function phoneLayout() {
  if (IN_APP) document.documentElement.classList.add('in-app');
}

function setTab(t) {
  if (!['skin', 'art', 'style', 'name', 'avatar', 'face', 'customcard', 'home', 'sleeve', 'mods', 'classic', 'settings', 'plan'].includes(t)) t = 'skin';
  if (t === 'plan' && S.tab && S.tab !== 'plan') S.prevTab = S.tab;      // 「返回」回到点开前的那一页
  S.tab = t;
  $('#app').dataset.tab = t;
  document.querySelectorAll('#tabs .tab').forEach((b) => b.classList.toggle('on', b.dataset.tab === t));
  $('.browser').hidden = t !== 'skin';
  for (const k of Object.keys(TAB_PANES)) { const p = $(`#pane-${k}`); if (p) p.hidden = t !== k; }
  $('#pane-settings').hidden = t !== 'settings';
  $('#pane-plan').hidden = t !== 'plan';
  $('#planSummary').classList.toggle('on', t === 'plan');
  $('#btnSettings').classList.toggle('on', t === 'settings');
  if (t === 'settings') { renderSwatches(); loadProfiles(); }
  S.paneInit = !!(S.state && S.state.game.ok);
  if (S.paneInit) {
    if (t === 'art') openCards();
    else if (t === 'style') openStyles();
    else if (t === 'name') openNames();
    else if (t === 'home') openHomes();
    else if (t === 'sleeve') openSleeves();
    else if (t === 'face') openFaces();
    else if (t === 'customcard') openCustomCards();
    else if (t === 'mods') openMods();
    else if (t === 'classic') openClassic();
  }
  if (t !== 'plan') { try { localStorage.setItem('svwb.tab', t); } catch (e) { /* 忽略 */ } }
  if (S.state) renderRightPanel(S.state);
}

/* ------------------------------------------------------------------ 外观：主题、主题色 */
// 2026-12-05 界面改成 A 版（暗金工坊）：默认主题色从紫色换成暗金色，紫色留作可选
const ACCENTS = [
  ['#e9b949', '暗金（默认）'], ['#8e7dff', '紫'], ['#5b8cff', '蓝'], ['#2fb3c8', '青'], ['#3dbb78', '绿'],
  ['#e86aa8', '粉'], ['#ef5a5a', '红'], ['#f08c3a', '橙'], ['#9aa0b4', '灰'],
];
const DEFAULT_ACCENT = '#e9b949';
// 旧版默认色 #8f7dff 会随设置一起存进配置（没主动选过也有）：当作「没选过」，显示新的默认暗金；
// 想要紫色的在设置里点「紫」，存的是 #8e7dff（肉眼看不出区别），不受影响
const OLD_DEFAULT_ACCENT = '#8f7dff';
function lumi(h) { const [r, g, b] = hexRgb(h); return (0.299 * r + 0.587 * g + 0.114 * b) / 255; }
function hexRgb(h) { const n = parseInt(h.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; }
function mixHex(h, to, k) {
  const a = hexRgb(h), b = hexRgb(to);
  return '#' + a.map((v, i) => Math.round(v + (b[i] - v) * k).toString(16).padStart(2, '0')).join('');
}
// 有背景图片时，界面三块各自的透明度（0 = 不透明，最大 90）：左侧菜单和顶栏 / 选择卡 / 右栏替换方案；没设置过的按 GLASS_DEFAULT
const GLASS_PARTS = ['side', 'pick', 'rp'];
const GLASS_DEFAULT = 40;
function glassVals(ui) {
  const g = (ui && ui.glassA) || {};
  const out = {};
  for (const k of GLASS_PARTS) out[k] = Number.isFinite(+g[k]) ? Math.max(0, Math.min(90, Math.round(+g[k]))) : GLASS_DEFAULT;
  return out;
}
function applyUI(ui) {
  const theme = ui.theme === 'light' ? 'light' : 'dark';
  let acc = /^#[0-9a-f]{6}$/i.test(ui.accent || '') ? ui.accent.toLowerCase() : DEFAULT_ACCENT;
  if (acc === OLD_DEFAULT_ACCENT) acc = DEFAULT_ACCENT;
  const root = document.documentElement;
  root.dataset.theme = theme;
  const st = root.style;
  ['--violet', '--violet-hi', '--violet-lo', '--acc-rgb', '--acc-text', '--on-acc'].forEach((k) => st.removeProperty(k));
  if (acc !== DEFAULT_ACCENT) {
    st.setProperty('--violet', acc);
    st.setProperty('--violet-hi', mixHex(acc, '#ffffff', 0.45));
    st.setProperty('--violet-lo', mixHex(acc, '#000000', 0.22));
    st.setProperty('--acc-rgb', hexRgb(acc).join(', '));
    st.setProperty('--acc-text', theme === 'light' ? mixHex(acc, '#000000', 0.32) : mixHex(acc, '#ffffff', 0.35));
    st.setProperty('--on-acc', lumi(acc) > 0.6 ? '#2a1a00' : '#ffffff');      // 主题色当底色时上面文字的颜色
  }
  const alpha = Number.isFinite(+ui.bgAlpha) ? Math.max(0, Math.min(95, +ui.bgAlpha)) : 60;
  const layer = $('#bgLayer');
  if (ui.bg) {
    const url = `/bg?v=${ui.bg}`;
    if (layer.dataset.url !== url) { layer.dataset.url = url; layer.style.backgroundImage = `url("${url}")`; }
    layer.style.opacity = String(1 - alpha / 100);
    layer.hidden = false;
  } else {
    layer.hidden = true;
    layer.dataset.url = '';
    layer.style.backgroundImage = '';
  }
  const glassA = glassVals(ui);
  for (const k of GLASS_PARTS) {
    root.classList.toggle(`glass-${k}`, !!ui.bg && glassA[k] > 0);
    st.setProperty(`--ga-${k}`, String(1 - glassA[k] / 100));
  }
  S.ui = { theme, accent: acc, bg: ui.bg || 0, bgAlpha: alpha, glassA };
  try { localStorage.setItem('svwb.ui', JSON.stringify(S.ui)); } catch (e) { /* 忽略 */ }
  if (!$('#pane-settings').hidden) renderSwatches();
}
function renderSwatches() {
  const ui = S.ui || { theme: 'dark', accent: DEFAULT_ACCENT };
  document.querySelectorAll('#themeSeg button').forEach((b) => b.classList.toggle('on', b.dataset.theme === ui.theme));
  const box = $('#accentSwatches');
  box.querySelectorAll('.swatch:not(.swatch-custom)').forEach((x) => x.remove());
  const custom = box.querySelector('.swatch-custom');
  let known = false;
  for (const [hex, name] of ACCENTS) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'swatch' + (hex === ui.accent ? ' on' : '');
    b.style.setProperty('--sw', hex);
    b.title = name;
    b.dataset.accent = hex;
    if (hex === ui.accent) known = true;
    box.insertBefore(b, custom);
  }
  custom.classList.toggle('on', !known);
  $('#accentCustom').value = ui.accent;
  const hasBg = !!ui.bg;
  $('#bgClear').hidden = !hasBg;
  $('#bgPick').textContent = hasBg ? '换一张…' : '选择图片…';
  $('#bgAlphaRow').classList.toggle('is-off', !hasBg);
  if (document.activeElement !== $('#bgAlpha')) $('#bgAlpha').value = ui.bgAlpha;
  $('#bgAlphaVal').textContent = `${ui.bgAlpha}%`;
  const ga = glassVals(ui);
  document.querySelectorAll('input[data-glass]').forEach((x) => {
    const k = x.dataset.glass;
    x.closest('.set-row').classList.toggle('is-off', !hasBg);
    if (document.activeElement !== x) x.value = ga[k];
    x.parentElement.querySelector('span').textContent = `${ga[k]}%`;
  });
}
async function saveUI(patch) {
  const ui = Object.assign({}, S.ui || {}, patch);
  S.uiBusy = true;
  applyUI(ui);
  try { const st = await api('/api/options', { ui }); S.uiSig = JSON.stringify(st.ui || {}); onState(st); } catch (e) { fail(e); }
  S.uiBusy = false;
}
(function earlyUI() {          // 启动时先用上次的主题，免得白/黑闪一下
  try { const ui = JSON.parse(localStorage.getItem('svwb.ui') || 'null'); if (ui) applyUI(ui); } catch (e) { /* 忽略 */ }
})();

async function onBgFile(e) {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  if (f.size > 30 * 1024 * 1024) { toast('warn', '图片太大了', '请换一张 30 MB 以内的图片。'); return; }
  const data = await new Promise((ok, bad) => {
    const r = new FileReader();
    r.onload = () => ok(r.result);
    r.onerror = () => bad(new Error('读不了这张图片'));
    r.readAsDataURL(f);
  }).catch((err) => { fail(err); return null; });
  if (!data) return;
  try {
    const st = await api('/api/bg', { data });
    S.uiSig = ''; onState(st);
    toast('ok', '已设置背景图片', '可以在下面调背景透明度。');
  } catch (err) { fail(err); }
}
async function onBgClear() {
  try { const st = await api('/api/bg', { clear: true }); S.uiSig = ''; onState(st); } catch (err) { fail(err); }
}

/* ------------------------------------------------------------------ 国服 / 国际服 */
function renderServer(st) {
  const sv = st.server || {};
  const seg = $('#serverSeg');
  seg.hidden = !sv.show;
  if (!sv.show) return;
  const busy = !!st.task || !!st.skins.loading || S.serverBusy;
  seg.querySelectorAll('button').forEach((b) => {
    const k = b.dataset.kind;
    b.classList.toggle('on', sv.kind === k);
    b.disabled = busy;
    const dir = sv.dirs && sv.dirs[k];
    const nm = k === 'cn' ? '国服（网易 MuMu模拟器x影之诗高清版）' : '国际服（Steam / Epic）';
    b.title = sv.kind === k ? `现在用的是${nm}\n${dir || ''}`
      : dir ? `切换到${nm}\n${dir}` : `切换到${nm}\n还没找到它的安装目录，点了会提示怎么选择`;
  });
}
async function switchServer(kind) {
  const st = S.state;
  if (!st || (st.server && st.server.kind === kind)) return;
  if (st.task) { toast('warn', '正在忙', `正在${st.task.label}，完成后再切换。`, 4000); return; }
  S.serverBusy = true;
  renderServer(st);
  try {
    onState(await api('/api/server', { kind }));
    toast('ok', `已切换到${kind === 'cn' ? '国服' : '国际服'}`, '替换方案保持不变；点「一键替换」写进这个游戏。', 5000);
  } catch (e) { fail(e); }
  S.serverBusy = false;
  if (S.state) renderServer(S.state);
}

/* ------------------------------------------------------------------ 配置方案 */
async function loadProfiles() {
  try { renderProfiles((await api('/api/profiles')).profiles); } catch (e) { fail(e); }
}
function renderProfiles(list) {
  S.profiles = list || [];
  const box = $('#profList');
  if (!S.profiles.length) {
    box.innerHTML = '<div class="prof-empty">还没有保存过配置。在上面填个名字，点「保存当前配置」。</div>';
    return;
  }
  box.innerHTML = S.profiles.map((p) => `
    <div class="prof-item${p.current ? ' cur' : ''}" data-name="${esc(p.name)}">
      <div class="prof-main">
        <div class="prof-name">${esc(p.name)}${p.current ? '<span class="badge">当前</span>' : ''}</div>
        <div class="prof-sum" title="${esc(p.summary)}">${esc(p.time)} · ${esc(p.summary)}</div>
      </div>
      <div class="prof-acts">
        <button class="btn btn-sm btn-violet" type="button" data-act="load"${p.current ? ' disabled' : ''}>载入</button>
        <button class="btn btn-sm btn-ghost" type="button" data-act="save" title="用现在的方案和设置覆盖这份配置">覆盖保存</button>
        <button class="btn btn-sm btn-ghost" type="button" data-act="export" title="存成文件，可以发给别人或换电脑时导入">导出</button>
        <button class="btn btn-sm btn-danger-ghost" type="button" data-act="delete">删除</button>
      </div>
    </div>`).join('');
}
async function profileAct(action, name, extra) {
  const r = await api('/api/profiles', Object.assign({ action, name }, extra || {}));
  if (r.state) onState(r.state);
  if (r.profiles) renderProfiles(r.profiles);
  return r;
}
async function onProfileClick(e) {
  const b = e.target.closest('button[data-act]');
  if (!b) return;
  const name = b.closest('.prof-item').dataset.name;
  const act = b.dataset.act;
  try {
    if (act === 'load') {
      await profileAct('load', name);
      toast('ok', `已载入配置「${name}」`, '方案和设置已经换好，点「一键替换」写进游戏。', 6000);
      S.homes = null;
    } else if (act === 'save') {
      await profileAct('save', name);
      toast('ok', `已覆盖保存「${name}」`);
    } else if (act === 'delete') {
      if (!confirm(`删除配置「${name}」？\n只删这份保存的配置，不影响游戏和现在的方案。`)) return;
      await profileAct('delete', name);
    } else if (act === 'export') {
      const r = await api('/api/profiles', { action: 'export', name });
      const blob = new Blob([JSON.stringify(r.file, null, 1)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `影之诗工具箱配置-${name}.json`;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
  } catch (err) { fail(err); }
}
async function onProfileSave() {
  const inp = $('#profName');
  const name = inp.value.trim();
  if (!name) { inp.focus(); toast('warn', '先给这份配置起个名字'); return; }
  if ((S.profiles || []).some((p) => p.name === name) && !confirm(`已经有叫「${name}」的配置了，要覆盖它吗？`)) return;
  try {
    await profileAct('save', name);
    inp.value = '';
    toast('ok', `已保存配置「${name}」`);
  } catch (e) { fail(e); }
}
async function onProfileFile(e) {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  try {
    const file = JSON.parse(await f.text());
    await profileAct('import', '', { file });
    toast('ok', '已导入配置', '在列表里点「载入」使用它。');
  } catch (err) { fail(err instanceof SyntaxError ? new Error('文件内容不是配置文件') : err); }
}

/* ------------------------------------------------------------------ 主页插画 */
function pairKey(list) { return JSON.stringify((list || []).map((p) => [p.target, p.source]).sort()); }
function homeName(id) {
  const h = (S.homes || []).find((x) => x.id === String(id));
  return h ? h.name : String(id);
}
function renderHomeBar(st) {
  const sel = st.homeSwaps || [], done = st.homeApplied || [];
  const sum = $('#homeSum');
  if (!sel.length && !done.length) sum.textContent = '把你装备的主页插画显示成其它任意一张';
  else if (pairKey(sel) === pairKey(done)) sum.innerHTML = `<span class="on">${sel.length} 组已生效</span>`;
  else if (!sel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已选 ${sel.length} 组</span> · 点「一键替换」生效`;
  $('#btnHome').disabled = !st.game.ok || !!st.task;
  $('#dotHome').hidden = pairKey(sel) === pairKey(done);
}

async function openHomes() {
  S.homeSel = ((S.state && S.state.homeSwaps) || []).map((p) => ({ target: p.target, source: p.source }));
  S.homePick = { a: [], b: '', slot: 'a' };
  $('#homeSearch').value = '';
  if (!S.homes) {
    try { S.homes = (await api('/api/homes')).homes; } catch (e) { fail(e); return; }
  }
  renderHomes();
  $('#homeSearch').focus();
}

function homeVoice(id) { const h = (S.homes || []).find((x) => x.id === String(id)); return !!(h && h.voice); }
function renderHomes() {
  const pk = S.homePick;
  const slotA = $('#homeSlotA'), slotB = $('#homeSlotB');
  slotA.classList.toggle('active', pk.slot === 'a');
  slotA.classList.toggle('filled', pk.a.length > 0);
  slotA.querySelector('b').textContent = !pk.a.length ? '点下面的插画（可多选）'
    : pk.a.length === 1 ? homeName(pk.a[0]) : `已选 ${pk.a.length} 张`;
  slotB.classList.toggle('active', pk.slot === 'b');
  slotB.classList.toggle('filled', !!pk.b);
  slotB.querySelector('b').textContent = pk.b ? homeName(pk.b) : '点下面的插画';
  const ok = pk.a.filter((x) => x !== pk.b);
  $('#homeAdd').disabled = !ok.length || !pk.b;
  $('#homeAdd').textContent = ok.length > 1 && pk.b ? `加入 ${ok.length} 组` : '加入';
  $('#homePairs').innerHTML = S.homeSel.map((p, i) => {
    const borrow = !homeVoice(p.target) && homeVoice(p.source);
    return `<span class="home-pair">${esc(homeName(p.target))} → ${esc(homeName(p.source))}${borrow ? '<em class="home-borrow" title="原插画没有语音，替换后直接播放来源插画的语音和台词">借用语音</em>' : ''}<button type="button" data-del="${i}" title="移除">×</button></span>`;
  }).join('');
  const q = $('#homeSearch').value.trim();
  const all = S.homes || [];
  const list = all.filter((h) => !q || h.name.includes(q) || h.id.includes(q));
  const appliedMap = new Map(((S.state && S.state.homeApplied) || []).map((p) => [p.target, p.source]));
  const selMap = new Map(S.homeSel.map((p) => [p.target, p.source]));
  $('#homeGrid').innerHTML = list.length ? list.map((h) => {
    const src = selMap.get(h.id);
    const badge = !src ? '' : appliedMap.get(h.id) === src ? '<i class="face-mark">已生效</i>'
      : '<i class="face-mark" title="已在方案中，点右边「一键替换」后写入游戏">待应用</i>';
    return `<button type="button" class="home-tile${pk.a.includes(h.id) ? ' is-a' : ''}${pk.b === h.id ? ' is-b' : ''}" data-id="${h.id}"${h.downloaded ? '' : ' disabled title="这张主页插画还没下载"'}>
      <img src="/img/home/${h.id}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">${badge}${h.voice ? '<i class="home-vo">语音</i>' : ''}<span>${esc(h.name)}</span></button>`;
  }).join('')
    : '<div class="plan-empty">没有找到这张插画</div>';
  $('#homeCount').textContent = `已选 ${S.homeSel.length} 组 / 共 ${all.length} 张`;
}

async function saveHomes() {
  try {
    onState(await api('/api/home_swaps', { pairs: S.homeSel }));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 卡背 */
function sleeveName(id) { const x = (S.sleeves || []).find((v) => v.id === String(id)); return x ? x.name : String(id); }
function renderSleeveBar(st) {
  const sel = st.sleeves || [], done = st.sleevesApplied || [];
  const sum = $('#sleeveSum');
  if (!sel.length && !done.length) sum.textContent = '把你装备的卡背显示成其它任意一个';
  else if (pairKey(sel) === pairKey(done)) sum.innerHTML = `<span class="on">${sel.length} 组已生效</span>`;
  else if (!sel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已选 ${sel.length} 组</span> · 点「一键替换」生效`;
  $('#btnSleeve').disabled = !st.game.ok || !!st.task;
  $('#dotSleeve').hidden = pairKey(sel) === pairKey(done);
  renderSleeve1(st);
  const sleevePane = $('#pane-sleeve');
  if (!S.sleeves && sleevePane && !sleevePane.hidden && !S.sleevesLoading) {
    // 刚导入/换了一代卡背数据包：重新读卡背列表
    S.sleevesLoading = true;
    api('/api/sleeve_list').then((r) => { S.sleeves = r.sleeves; renderSleeves(); })
      .catch(fail).finally(() => { S.sleevesLoading = false; });
  }
}

function renderSleeve1(st) {
  const pk = st && st.sleeve1;
  $('#sleeve1Text').textContent = pk
    ? `已导入一代卡背数据包：${pk.count} 个一代卡背（${Math.round(pk.size / 1048576)} MB），可以选在「想显示成」`
    : '还没有导入一代卡背数据包（.svsleeve 文件）：导入后一代（怀旧服）的卡背也能选在「想显示成」';
  $('#sleeve1Import').textContent = pk ? '换一个数据包…' : '导入一代卡背…';
  const c1 = $('#sleeveGen').querySelector('option[value="c1"]');
  c1.textContent = pk ? `只看一代卡背（${pk.count}）` : '只看一代卡背（需先导入数据包）';
  const key = JSON.stringify(pk || null);
  if (S.sleeve1Seen !== undefined && S.sleeve1Seen !== key) S.sleeves = null;   // 换了数据包：重新读卡背列表
  S.sleeve1Seen = key;
}

async function openSleeves() {
  S.sleeveSel = ((S.state && S.state.sleeves) || []).map((p) => ({ target: p.target, source: p.source }));
  S.sleevePick = { a: [], b: '', slot: 'a' };
  $('#sleeveSearch').value = '';
  renderSleeve1(S.state);
  if (!S.sleeves) {
    try { S.sleeves = (await api('/api/sleeve_list')).sleeves; } catch (e) { fail(e); return; }
  }
  renderSleeves();
  $('#sleeveSearch').focus();
}

function renderSleeves() {
  const pk = S.sleevePick;
  const slotA = $('#sleeveSlotA'), slotB = $('#sleeveSlotB');
  slotA.classList.toggle('active', pk.slot === 'a');
  slotA.classList.toggle('filled', pk.a.length > 0);
  slotA.querySelector('b').textContent = !pk.a.length ? '点下面的卡背（可多选）'
    : pk.a.length === 1 ? sleeveName(pk.a[0]) : `已选 ${pk.a.length} 个`;
  slotB.classList.toggle('active', pk.slot === 'b');
  slotB.classList.toggle('filled', !!pk.b);
  slotB.querySelector('b').textContent = pk.b ? sleeveName(pk.b) : '点下面的卡背';
  const ok = pk.a.filter((x) => x !== pk.b);
  $('#sleeveAdd').disabled = !ok.length || !pk.b;
  $('#sleeveAdd').textContent = ok.length > 1 && pk.b ? `加入 ${ok.length} 组` : '加入';
  $('#sleevePairs').innerHTML = S.sleeveSel.map((p, i) => `<span class="home-pair">${esc(sleeveName(p.target))} → ${esc(sleeveName(p.source))}<button type="button" data-del="${i}" title="移除">×</button></span>`).join('');
  const q = $('#sleeveSearch').value.trim();
  const animOnly = $('#sleeveAnimOnly').checked;
  const gen = $('#sleeveGen').value;          // '' 全部 / 'wb' 二代 / 'c1' 一代
  const all = S.sleeves || [];
  const list = all.filter((x) => (!q || x.name.includes(q) || (x.nameJp || '').includes(q) || x.id.includes(q) || (x.cat || '').includes(q))
    && (!animOnly || x.anim) && (!gen || (gen === 'c1') === !!x.classic));
  const used = new Set(S.sleeveSel.map((p) => p.target));
  $('#sleeveGrid').innerHTML = list.length ? list.map((x) => `<button type="button" class="home-tile sleeve-tile${pk.a.includes(x.id) ? ' is-a' : ''}${pk.b === x.id ? ' is-b' : ''}" data-id="${x.id}"${x.downloaded ? '' : ' disabled title="这个卡背还没下载"'} title="${esc(x.name)}${x.nameJp ? '（日文名：' + esc(x.nameJp) + '）' : ''}（${x.id}${x.cat ? ' · ' + esc(x.cat) : ''}）">
      <img src="/img/sleeve/${x.id}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">${used.has(x.id) ? '<i class="face-mark">已换</i>' : ''}${x.anim || x.classic ? `<i class="home-vo${x.classic ? ' gen-c1' : ''}">${[x.classic && '一代', x.anim && '动态'].filter(Boolean).join(' · ')}</i>` : ''}<span>${esc(x.name)}</span></button>`).join('')
    : `<div class="plan-empty">${gen === 'c1' && !all.some((x) => x.classic) ? '还没有导入一代卡背数据包：点上面的「导入一代卡背…」' : '没有找到这个卡背'}</div>`;
  const nC1 = all.filter((x) => x.classic).length;
  $('#sleeveGen').querySelector('option[value="wb"]').textContent = `只看二代卡背（${all.length - nC1}）`;
  $('#sleeveCount').textContent = `已选 ${S.sleeveSel.length} 组 · 显示 ${list.length} / ${all.length}`;
}

async function saveSleeves() {
  try {
    onState(await api('/api/sleeves', { pairs: S.sleeveSel }));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 手机版诊断 */
async function openDiag() {
  $('#diagOverlay').hidden = false;
  $('#diagText').textContent = '正在生成诊断报告，大约要十几秒…';
  $('#diagSub').textContent = '只读取信息，不会改动任何文件。';
  $('#diagShare').hidden = !(window.SvApp && window.SvApp.share);
  $('#diagCopy').disabled = $('#diagShare').disabled = true;
  try {
    const r = await api('/api/diag', {});
    $('#diagText').textContent = r.text;
    $('#diagSub').textContent = `已生成，另存了一份：${r.path}。点「复制」或「分享」发给帮你排查的人。`;
  } catch (e) {
    $('#diagText').textContent = '生成失败：' + (e.message || e);
  }
  $('#diagCopy').disabled = $('#diagShare').disabled = false;
}

/* ------------------------------------------------------------------ 一代（怀旧服）主战者 */
function classicPlan(st) { return (st && st.classic && st.classic.plan) || []; }
function classicApplied(st) { return (st && st.classic && st.classic.applied) || []; }
function classicName(id) { const L = (S.classicById || {})[id]; return L ? L.name : String(id); }
function wbName(id) { const s = S.byId && S.byId.get(String(id)); return s ? s.name : String(id); }
function renderClassicBar(st) {
  const sel = classicPlan(st), done = classicApplied(st);
  const sum = $('#classicSum');
  const pk = st.classic && st.classic.pack;
  if (!pk) sum.textContent = '把怀旧服（初代）的主战者放进二代使用（先导入数据包）';
  else if (!sel.length && !done.length) sum.textContent = `数据包里有 ${pk.count} 个一代主战者`;
  else if (pairKey(sel) === pairKey(done)) sum.innerHTML = `<span class="on">${sel.length} 个已生效</span>`;
  else if (!sel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已选 ${sel.length} 个</span> · 点「一键替换」生效`;
  $('#btnClassic').disabled = !st.game.ok || !!st.task;
  $('#dotClassic').hidden = pairKey(sel) === pairKey(done);
  if (S.tab === 'classic' && S.classicPackSeen !== JSON.stringify(pk)) openClassic();
}

async function openClassic() {
  const st = S.state || {};
  const pk = st.classic && st.classic.pack;
  S.classicPackSeen = JSON.stringify(pk);
  $('#classicPackText').textContent = pk
    ? `已导入数据包：${pk.count} 个一代主战者（${Math.round(pk.size / 1048576)} MB，${pk.texts ? '带台词字幕' : '没有台词字幕'}）`
    : '还没有导入一代主战者数据包（.svpack 文件）';
  $('#classicImport').textContent = pk ? '换一个数据包…' : '导入数据包…';
  // 标题右边的数据包标签：高清 v2 / 高清 / 普通
  $('#classicPackChip').hidden = !pk;
  $('#classicPack').hidden = !!pk;      // 已导入时标题右边的标签就够了，鼠标放上去看详情
  if (pk) {
    const up = pk.upscaled || '';
    $('#classicPackName').textContent = !up ? '数据包 · 普通' : /v2/i.test(up) ? '数据包 · 高清 v2' : '数据包 · 高清';
    $('#classicPackChip').title = `${pk.count} 个一代主战者，${Math.round(pk.size / 1048576)} MB${up ? '\n' + up : ''}`;
  }
  $('#classicBody').hidden = !pk;
  $('#classicClear').hidden = !pk;
  if (!pk) return;
  S.classicSel = classicPlan(st).map((p) => ({ target: p.target, source: p.source, frame: p.frame !== false, evo1: p.evo1 === true }));
  S.classicPick = S.classicPick || { a: '', b: '', slot: 'a' };
  try {
    const d = await api('/api/classic');
    S.classic = d.leaders;
    S.classicById = Object.fromEntries(d.leaders.map((L) => [L.id, L]));
    S.classicTargets = new Set(d.targets);
    S.classicSpecial = new Set(d.special || []);
    S.classicFrame = new Set(d.frameTargets || []);
  } catch (e) { fail(e); return; }
  const sel = $('#classicClass');
  const cls = [...new Map(S.classic.map((L) => [L.cls, L.clsName])).entries()].sort((a, b) => a[0] - b[0]);
  sel.innerHTML = '<option value="">全部职业</option>' + cls.map(([c, n]) => `<option value="${c}">${esc(n)}</option>`).join('');
  renderClassic();
}

function renderClassic() {
  const pk = S.classicPick;
  const slotA = $('#classicSlotA'), slotB = $('#classicSlotB');
  slotA.classList.toggle('active', pk.slot === 'a');
  slotA.classList.toggle('filled', !!pk.a);
  slotA.querySelector('b').textContent = pk.a ? wbName(pk.a) : '点下面的皮肤';
  slotA.querySelector('small').textContent = '① 我装备的' + (pk.slot === 'a' ? ' · 点下面的皮肤' : '');
  slotB.querySelector('small').textContent = '② 换成（一代）' + (pk.slot === 'b' ? ' · 点下面的主战者' : '');
  const setAv = (slot, url) => {
    const img = slot.querySelector('.cav');
    if (!url) { img.hidden = true; img.removeAttribute('src'); return; }
    if (img.getAttribute('src') !== url) { img.hidden = false; img.onerror = () => { img.hidden = true; }; img.src = url; }
  };
  setAv(slotA, pk.a ? `/img/icon/${pk.a}` : '');
  setAv(slotB, pk.b ? `/classic/head/${pk.b}.webp` : '');
  const sa = pk.a && S.byId.get(String(pk.a)), La = pk.b && (S.classicById || {})[pk.b];
  slotA.querySelector('.cmeta').textContent = sa ? [sa.clsName, (S.classicFrame || new Set()).has(pk.a) ? '可带边框' : ''].filter(Boolean).join(' · ') : '游戏里正在用的那个';
  slotB.querySelector('.cmeta').textContent = La ? [La.clsName, `语音 ${La.voices} 句`].join(' · ') : '怀旧服的主战者';
  slotB.classList.toggle('active', pk.slot === 'b');
  slotB.classList.toggle('filled', !!pk.b);
  slotB.querySelector('b').textContent = pk.b ? classicName(pk.b) : '点下面的主战者';
  $('#classicAdd').disabled = !pk.a || !pk.b;
  // 带边框：选了一代主战者才出现；勾上后二代皮肤只列能放一代边框的（独占专属边框的豪华皮肤）
  const fr = S.classicFrame || new Set();
  const Lb = pk.b ? (S.classicById || {})[pk.b] : null;
  $('#classicWantFrameWrap').hidden = !Lb;
  if (Lb) {
    $('#classicWantFrame').checked = !!pk.frame;
    $('#classicWantFrameText').textContent = (Lb.frame === 'own' || Lb.frame === 'group') ? '带专属边框' : '带一代通用边框';
  }
  const wantFrame = !!(Lb && pk.frame);
  // 换皮方案里同一个目标：包含主战者模型（或全部替换）→ 一代让出来；只换一部分（比如只换对战立绘用二代原生的开战立绘）→ 一代照常，只让出那几部分
  const planParts = new Map();
  (S.state && S.state.plan || []).forEach((x) => {
    const parts = x.parts || null;
    if (parts && parts.length === 1 && parts[0] === 'home') return;
    planParts.set(x.target, parts);
  });
  const PART_ZH = { model: '主战者模型', vs: '对战立绘', evolve: '进化演出', evo_point: '进化点插图', battle_ui: '战斗界面',
    portrait: '头像与卡组', voice: '语音', sfx: '音效', other: '其他', home: '主页插画', subtitle: '字幕' };
  const note = (t) => {
    if (!planParts.has(t)) return ['', ''];
    const parts = planParts.get(t);
    if (!parts || parts.includes('model')) return ['（以换皮方案为准）', '这个皮肤在「主战者换皮」里也有方案（含主战者模型），以那边为准'];
    const names = parts.filter((k) => k !== 'subtitle').map((k) => PART_ZH[k] || k).join('、');
    return [`（${names}用换皮方案）`, `「主战者换皮」里给这个皮肤设了${names}，这几部分用那边的来源，其余照常用一代主战者`];
  };
  const frTag = (p, i) => fr.has(p.target)
    ? `<button type="button" class="pair-frame${p.frame ? ' on' : ''}" data-fr="${i}" title="点一下切换：带一代边框 / 不带（边框保持二代原样）。改完点「一键替换」生效">${p.frame ? '带边框' : '不带边框'}</button>`
    : '';
  const evoOk = !!(S.state && S.state.classic && S.state.classic.evoSupported !== false);
  const evTag = (p, i) => evoOk
    ? `<button type="button" class="pair-frame${p.evo1 === true ? ' on' : ''}" data-ev="${i}" title="点一下切换：一代进化动画（随从进化时放大的卡牌放左上角，不挡脸）/ 二代进化动画（卡牌照原样放中间）。改完点「一键替换」生效">${p.evo1 === true ? '一代进化动画' : '二代进化动画'}</button>`
    : '';
  $('#classicPairs').innerHTML = S.classicSel.map((p, i) => { const [tag, tip] = note(p.target); return `<span class="home-pair"${tip ? ` title="${esc(tip)}"` : ''}>${esc(wbName(p.target))} → ${esc(classicName(p.source))}${esc(tag)}${frTag(p, i)}${evTag(p, i)}<button type="button" data-del="${i}" title="移除">×</button></span>`; }).join('');
  const q = $('#classicSearch').value.trim();
  const grid = $('#classicGrid');
  if (pk.slot === 'a') {
    const used = new Set(S.classicSel.map((p) => p.target));
    const list = (S.skins || []).filter((s) => S.classicTargets.has(s.id) && (!q || s.name.includes(q) || s.id.includes(q)) && (!wantFrame || fr.has(s.id)));
    grid.classList.remove('classic-sv1');
    const sp = S.classicSpecial || new Set();
    const tip = (id) => fr.has(id) ? '可带一代边框：这个豪华皮肤独占一套专属边框，放一代主战者后战斗边框、进化点框换成一代主战者的边框（进化和超进化用普通皮肤的通用效果）'
      : sp.has(id) ? '特殊皮肤：放一代主战者后，进化和超进化改用普通皮肤的通用效果；它的专属边框和别的皮肤共用，不能换成一代边框，会换回普通的'
      : '普通皮肤：没有专属边框，放一代主战者后不显示一代边框（要边框请选标「可带边框」的豪华皮肤）';
    const mark = (id) => fr.has(id) ? '<i class="face-mark frame-ok">可带边框</i>' : sp.has(id) ? '<i class="face-mark">通用进化</i>' : '';
    grid.innerHTML = list.length ? list.map((s) => `<button type="button" class="home-tile${pk.a === s.id ? ' is-a' : ''}" data-id="${s.id}" title="${esc(s.name + '：' + tip(s.id))}">
      <img src="/img/thumb/${s.id}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">${used.has(s.id) ? '<i class="face-mark">已选</i>' : mark(s.id)}<span>${esc(s.name)}</span></button>`).join('')
      : '<div class="plan-empty">没有找到皮肤（皮肤的模型要先在游戏里下载）</div>';
    $('#classicCount').textContent = wantFrame ? `能带边框的 ${list.length} 个`
      : `可放的皮肤 ${list.length} 个（能带边框 ${[...fr].filter((x) => S.classicTargets.has(x)).length} 个）`;
    const hid = wantFrame ? (S.skins || []).filter((s) => S.classicTargets.has(s.id) && !fr.has(s.id)).length : 0;
    $('#classicNote').hidden = !wantFrame;
    $('#classicNote').textContent = wantFrame ? `已开启「带边框」：下面只列出能显示边框的二代皮肤，另外 ${hid} 个已隐藏。不要边框请关掉「带边框」。` : '';
  } else {
    const c = $('#classicClass').value;
    const list = (S.classic || []).filter((L) => (!c || String(L.cls) === c) && (!q || L.name.includes(q) || L.nameJp.includes(q) || L.id.includes(q)));
    grid.classList.add('classic-sv1');
    const FRAME_TIP = { own: '有一代专属边框', group: '有一代系列专属边框', default: '用一代通用边框' };
    grid.innerHTML = list.length ? list.map((L) => `<button type="button" class="home-tile${pk.b === L.id ? ' is-b' : ''}" data-id="${L.id}" title="${esc(L.name + (L.nameJp ? '（' + L.nameJp + '）' : '') + ' · ' + L.clsName + ' · 语音 ' + L.voices + ' 句' + (L.texts ? '' : ' · 没有台词字幕') + ' · ' + (FRAME_TIP[L.frame] || FRAME_TIP.default) + '：要显示边框，请放到标「可带边框」的豪华皮肤上')}">
      <img src="/classic/head/${L.id}.webp" alt="" loading="lazy" onerror="this.style.visibility='hidden'">${L.frame === 'own' || L.frame === 'group' ? '<i class="face-mark frame-ok">专属边框</i>' : ''}<span>${esc(L.name)}</span></button>`).join('')
      : '<div class="plan-empty">没有找到这个主战者</div>';
    $('#classicCount').textContent = `一代主战者 ${list.length} / ${(S.classic || []).length} 个`;
    $('#classicNote').hidden = true;
  }
}

async function saveClassic() {
  try { onState(await api('/api/classic/plan', { pairs: S.classicSel })); } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 卡面互换 */
function faceKey(list) { return JSON.stringify((list || []).map((p) => [p.target, p.source, p.voice !== false, !!p.foil]).sort()); }
function faceHasFoil(id) { const c = faceCard(id); return !!(c && c.hp); }
function faceCard(id) { return (S.faceById || {})[id]; }
function faceName(id) { const c = faceCard(id); return c ? c.name : String(id); }
function faceOk(a, b) {            // b 的卡面能不能给 a 用：随从（有进化卡面）只能换成同样有进化卡面的
  const ca = faceCard(a), cb = faceCard(b);
  return !(ca && cb && ca.evo && !cb.evo);
}
function renderFaceBar(st) {
  const sel = st.cardFaces || [], done = st.cardFacesApplied || [];
  const sum = $('#faceSum');
  if (!sel.length && !done.length) sum.textContent = '把任意一张卡显示成另一张卡的卡面';
  else if (faceKey(sel) === faceKey(done)) sum.innerHTML = `<span class="on">${sel.length} 张已生效</span>`;
  else if (!sel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已选 ${sel.length} 张</span> · 点「一键替换」生效`;
  $('#btnFace').disabled = !st.game.ok || !!st.task;
  $('#dotFace').hidden = faceKey(sel) === faceKey(done);
}

async function openFaces() {
  S.faceSel = ((S.state && S.state.cardFaces) || []).map((p) => ({ target: p.target, source: p.source, voice: p.voice !== false, foil: !!p.foil }));
  S.facePick = { a: 0, b: 0, slot: 'a' };
  if (!S.faces) {
    try {
      const r = await api('/api/card_faces');
      S.faces = r.cards;
      S.faceById = {};
      r.cards.forEach((c) => { S.faceById[c.id] = c; });
      $('#faceClass').innerHTML = '<option value="">全部职业</option>'
        + Object.entries(r.classes || {}).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
    } catch (e) { fail(e); return; }
  }
  renderFaceGrid();
}

function renderFaceGrid() {
  const q = $('#faceSearch').value.trim(), cls = $('#faceClass').value, tok = $('#faceToken').checked;
  const list = (S.faces || []).filter((c) => (tok || !c.token) && (!cls || String(c.cls) === cls)
    && (!q || c.name.includes(q) || String(c.id).includes(q) || c.also.some((n) => n.includes(q))));
  $('#faceGrid').innerHTML = list.length ? list.map((c) => `<button type="button" class="home-tile face-tile" data-id="${c.id}" title="${esc(c.name + (c.also.length ? '\n同一张卡面：' + c.also.join('、') : ''))}">
      <img src="/img/cardtex/${c.tex}" alt="" loading="lazy" onerror="this.style.visibility='hidden'"><i class="face-mark" hidden></i>${c.hp ? '<i class="face-hp" title="有动态异画">异画</i>' : ''}<span>${esc(c.name)}</span></button>`).join('')
    : '<div class="plan-empty">没有找到这张卡</div>';
  renderFacePick();
}

function renderFacePick() {
  const pk = S.facePick, st = S.state || {};
  for (const k of ['a', 'b']) {
    const el = $(k === 'a' ? '#faceSlotA' : '#faceSlotB');
    el.classList.toggle('active', pk.slot === k);
    el.classList.toggle('filled', !!pk[k]);
    el.querySelector('b').textContent = pk[k] ? faceName(pk[k]) : '点下面的卡';
  }
  const both = $('#faceBoth').checked;
  const canFoil = !!pk.b && faceHasFoil(pk.b);
  $('#faceFoil').disabled = !canFoil;
  $('#faceFoilLbl').classList.toggle('is-off', !canFoil);
  const ok = pk.a && pk.b && pk.a !== pk.b && faceOk(pk.a, pk.b) && (!both || faceOk(pk.b, pk.a));
  $('#faceAdd').disabled = !ok;
  $('#faceAdd').title = pk.a && pk.b && !ok ? '随从有进化后的卡面，只能换成同样有进化卡面的卡' : '';
  const over = (id) => (st.cardArt || []).includes(id) || String(id) in (st.cardStyle || {});
  $('#facePairs').innerHTML = S.faceSel.map((p, i) => `<span class="home-pair"${over(p.target) ? ' title="这张卡也选了卡面异画或卡牌风格，以那边为准"' : ''}>${esc(faceName(p.target))} → ${esc(faceName(p.source))}${over(p.target) ? '（以异画/风格为准）' : ''}${faceHasFoil(p.source) ? `<button type="button" class="face-vo${p.foil ? '' : ' off'}" data-foil="${i}" title="${p.foil ? '显示成来源卡的动态异画（带动画和入场立绘），点一下改成普通卡面' : '只用普通卡面，点一下改成动态异画（带动画和入场立绘）'}">异画</button>` : ''}<button type="button" class="face-vo${p.voice ? '' : ' off'}" data-vo="${i}" title="${p.voice ? '语音也换成来源卡的，点一下改成保留原版语音' : '只换卡面、保留原版语音，点一下改成语音也换'}">语音</button><button type="button" data-del="${i}" title="移除">×</button></span>`).join('');
  const tg = new Set(S.faceSel.map((p) => p.target)), src = new Set(S.faceSel.map((p) => p.source));
  document.querySelectorAll('#faceGrid .face-tile').forEach((t) => {
    const id = Number(t.dataset.id);
    t.classList.toggle('is-a', pk.a === id);
    t.classList.toggle('is-b', pk.b === id);
    t.disabled = pk.slot === 'b' && !!pk.a && id !== pk.a && !faceOk(pk.a, id);
    const m = t.querySelector('.face-mark');
    m.hidden = !tg.has(id) && !src.has(id);
    m.classList.toggle('is-src', !tg.has(id));
    m.textContent = tg.has(id) ? '已换' : '来源';
  });
  $('#faceCount').textContent = `已选 ${S.faceSel.length} 张 / 共 ${(S.faces || []).length} 张`;
}

async function saveFaces() {
  try {
    onState(await api('/api/card_faces', { pairs: S.faceSel }));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 自定义卡面 */
function ccKey(map) {
  return JSON.stringify(Object.keys(map || {}).sort().map((k) => {
    const v = map[k] || {};
    return [k, v.fit || 'cover', !!v.evoSame, v.normalSha1 || '', v.evoSha1 || ''];
  }));
}
function renderCustomCardBar(st) {
  const cur = st.customCards || {}, done = st.customCardsApplied || {};
  const n = Object.keys(cur).length, m = Object.keys(done).length;
  const sum = $('#customCardSum');
  if (!n && !m) sum.textContent = '用自己上传的图片替换指定卡牌的原图卡面';
  else if (ccKey(cur) === ccKey(done)) sum.innerHTML = `<span class="on">${n} 张已生效</span>`;
  else if (!n) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已设置 ${n} 张</span> · 点「一键替换」生效`;
  $('#btnCustomCard').disabled = !st.game.ok || !!st.task;
  $('#dotCustomCard').hidden = ccKey(cur) === ccKey(done);
  if (S.tab === 'customcard' && S.faces) {
    renderCustomCardPairs();
    renderCustomCardEditor();
  }
}

async function openCustomCards() {
  if (!S.faces) {
    try {
      const r = await api('/api/card_faces');
      S.faces = r.cards;
      S.faceById = {};
      r.cards.forEach((c) => { S.faceById[c.id] = c; });
      const opts = '<option value="">全部职业</option>'
        + Object.entries(r.classes || {}).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
      $('#faceClass').innerHTML = opts;
      $('#ccClass').innerHTML = opts;
    } catch (e) { fail(e); return; }
  } else if (!$('#ccClass').options.length || $('#ccClass').options.length === 1) {
    $('#ccClass').innerHTML = $('#faceClass').innerHTML;
  }
  renderCustomCardPairs();
  renderCustomCardGrid();
  renderCustomCardEditor();
}

function renderCustomCardPairs() {
  const cc = (S.state && S.state.customCards) || {};
  const keys = Object.keys(cc).sort((a, b) => Number(a) - Number(b));
  $('#ccPairs').innerHTML = keys.map((k) => {
    const nm = (S.faceById && S.faceById[Number(k)]) ? S.faceById[Number(k)].name : k;
    return `<span class="home-pair${S.ccCid === Number(k) ? ' is-sel' : ''}" data-cc-pick="${k}">${esc(nm)}<button type="button" data-cc-del="${k}" title="移除">×</button></span>`;
  }).join('');
}

function renderCustomCardEditor() {
  const card = S.ccCid && S.faceById ? S.faceById[S.ccCid] : null;
  $('#ccEmpty').hidden = !!card;
  $('#ccPanel').hidden = !card;
  if (!card) return;
  const st = S.state || {};
  const cc = (st.customCards && st.customCards[String(card.id)]) || null;
  const over = (st.cardArt || []).includes(card.id) || String(card.id) in (st.cardStyle || {})
    || (st.cardFaces || []).some((p) => p.target === card.id);
  $('#ccCardName').textContent = card.name;
  const notes = [];
  if (card.also && card.also.length) notes.push(`同一卡面共用：${card.also.join('、')}`);
  if (over) notes.push('提示：该卡已选异画/风格/卡面互换，游戏中以那边为准');
  $('#ccCardMeta').textContent = notes.join(' · ') || `ID ${card.id}`;
  $('#ccRemoveCard').hidden = !cc;

  const fit = cc ? cc.fit : 'cover';
  const evoSame = cc ? cc.evoSame !== false : true;
  $('#ccFit').value = fit;
  $('#ccEvoSame').checked = evoSame;
  $('#ccBoxNorm').classList.toggle('is-contain', fit === 'contain');
  $('#ccBoxEvo').classList.toggle('is-contain', fit === 'contain');

  $('#ccOrigNorm').src = `/img/cardtex/${card.tex}`;
  if (cc && cc.normalUrl) {
    $('#ccNewNorm').src = cc.normalUrl;
    $('#ccNewNorm').hidden = false;
    $('#ccHintNorm').hidden = true;
  } else {
    $('#ccNewNorm').hidden = true;
    $('#ccHintNorm').hidden = false;
  }

  $('#ccEvoSlot').hidden = !card.evo;
  $('#ccEvoSameWrap').hidden = !card.evo;
  if (card.evo) {
    $('#ccOrigEvo').src = `/img/cardtex/${card.tex + 1}`;
    const hasEvo = !!(cc && cc.evoUrl);
    const evoPreviewUrl = hasEvo ? cc.evoUrl : (cc && cc.normalUrl && evoSame ? cc.normalUrl : '');
    $('#ccClearEvo').hidden = !hasEvo;
    if (evoPreviewUrl) {
      $('#ccNewEvo').src = evoPreviewUrl;
      $('#ccNewEvo').hidden = false;
      $('#ccHintEvo').hidden = true;
    } else {
      $('#ccNewEvo').hidden = true;
      $('#ccHintEvo').hidden = false;
      $('#ccHintEvo').textContent = evoSame ? '将复用主图' : '保留原进化图';
    }
  }
}

function renderCustomCardGrid() {
  const q = $('#ccSearch').value.trim(), cls = $('#ccClass').value;
  const tok = $('#ccToken').checked, onlySet = $('#ccOnlySet').checked;
  const cc = (S.state && S.state.customCards) || {};
  const list = (S.faces || []).filter((c) => (tok || !c.token) && (!cls || String(c.cls) === cls)
    && (!onlySet || String(c.id) in cc)
    && (!q || c.name.includes(q) || String(c.id).includes(q) || c.also.some((n) => n.includes(q))));
  $('#ccGrid').innerHTML = list.length ? list.map((c) => {
    const has = String(c.id) in cc;
    const isCur = S.ccCid === c.id;
    return `<button type="button" class="home-tile face-tile${has ? ' is-cc' : ''}${isCur ? ' is-a' : ''}" data-id="${c.id}" title="${esc(c.name + (c.also.length ? '\n同一卡面：' + c.also.join('、') : ''))}">
      <img src="/img/cardtex/${c.tex}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">${has ? '<i class="cc-badge">已改</i>' : ''}<span>${esc(c.name)}</span></button>`;
  }).join('') : '<div class="plan-empty">没有找到符合条件的卡牌</div>';
  $('#ccCount').textContent = `已自定义 ${Object.keys(cc).length} 张 / 共 ${(S.faces || []).length} 张`;
}

async function uploadCustomCardImage(file, slot) {
  if (!file || !S.ccCid) return;
  if (file.size > 30 * 1024 * 1024) { toast('warn', '图片太大了', '请换一张 30 MB 以内的图片。'); return; }
  const data = await new Promise((ok, bad) => {
    const r = new FileReader();
    r.onload = () => ok(r.result);
    r.onerror = () => bad(new Error('读取图片失败'));
    r.readAsDataURL(file);
  }).catch((err) => { fail(err); return null; });
  if (!data) return;
  try {
    const st = await api('/api/custom_cards', {
      action: 'set', cid: S.ccCid, slot, data,
      fit: $('#ccFit').value, evoSame: $('#ccEvoSame').checked,
    });
    onState(st);
    renderCustomCardGrid();
    renderCustomCardEditor();
    toast('ok', '已保存自定义卡面', '点右下角「一键替换」写进游戏即可生效。');
  } catch (err) { fail(err); }
}

/* ------------------------------------------------------------------ 第三方 Mod 自定义主战者 */
const MOD_CAT_ZH = {
  model: '模型', vs: '立绘', evolve: '进化', evo_point: '进化点',
  battle_ui: '战斗UI', portrait: '头像', voice: '语音', sfx: '音效', home: '主页', other: '其他',
};
function modKey(arr) {
  return JSON.stringify((arr || []).map((x) => [x.target, x.modId, x.parts || null]).sort());
}
function renderModsBar(st) {
  const sel = st.modPlan || [], done = st.modApplied || [];
  const sum = $('#modsSum');
  if (!sel.length && !done.length) sum.textContent = '导入外部主战者 Mod 自动扫描并指定目标主战者';
  else if (modKey(sel) === modKey(done)) sum.innerHTML = `<span class="on">${sel.length} 组已生效</span>`;
  else if (!sel.length) sum.innerHTML = '已全部取消 · 点「一键替换」恢复原样';
  else sum.innerHTML = `<span class="on">已选 ${sel.length} 组</span> · 点「一键替换」生效`;
  $('#btnMods').disabled = !st.game.ok || !!st.task;
  $('#dotMods').hidden = modKey(sel) === modKey(done);
  if (S.tab === 'mods') renderModsPane();
}

function openMods() {
  if (!S.modPick) S.modPick = { a: '', b: '', slot: 'a' };
  const st = S.state || {};
  if (!S.modPick.b && st.mods && st.mods.length === 1) S.modPick.b = st.mods[0].id;
  renderModsPane();
}

function renderModsPane() {
  const st = S.state || {};
  const mods = st.mods || [];
  const modById = Object.fromEntries(mods.map((m) => [m.id, m]));
  const pk = S.modPick || { a: '', b: '', slot: 'a' };
  S.modPick = pk;
  const plan = st.modPlan || [];

  const skA = pk.a ? S.byId.get(pk.a) : null;
  const mB = pk.b ? modById[pk.b] : null;
  $('#modSlotA').classList.toggle('active', pk.slot === 'a');
  $('#modSlotA').classList.toggle('filled', !!pk.a);
  $('#modSlotA').querySelector('b').textContent = skA ? `${skA.name}(${skA.id})` : (pk.a || '点下面选目标');
  $('#modSlotB').classList.toggle('active', pk.slot === 'b');
  $('#modSlotB').classList.toggle('filled', !!mB);
  $('#modSlotB').querySelector('b').textContent = mB ? mB.name : '点下面选 Mod';
  $('#modAdd').disabled = !(pk.a && mB);

  $('#modPairs').innerHTML = plan.map((p, i) => {
    const sk = S.byId.get(p.target);
    const md = modById[p.modId];
    return `<span class="home-pair">${esc(sk ? sk.name : p.target)} ← ${esc(md ? md.name : p.modId)}<button type="button" data-md-del="${i}" title="移除">×</button></span>`;
  }).join('');

  $('#modLibCount').textContent = `${mods.length} 个`;
  $('#modLib').innerHTML = mods.length ? mods.map((m) => {
    const tags = Object.entries(m.cats || {}).map(([k, v]) => `<span class="mod-tag">${esc(MOD_CAT_ZH[k] || k)} ${v}</span>`).join('');
    const srcTxt = m.origId ? `来自 ${esc(m.origName || m.origId)}` : '自动识别';
    const warnTxt = m.unmatchedCount ? ` · ${m.unmatchedCount} 个未识别` : '';
    return `<div class="mod-card${pk.b === m.id ? ' is-b' : ''}" data-mod-id="${esc(m.id)}">
      <div class="mod-thumb">${m.thumbUrl ? `<img src="${m.thumbUrl}" alt="" loading="lazy">` : 'Mod'}</div>
      <div class="mod-info">
        <div class="mod-name" title="${esc(m.name)}">${esc(m.name)}</div>
        <div class="mod-sub" title="${esc((m.unmatched || []).join(', '))}">${srcTxt} · ${m.assetCount} 项资源${warnTxt}</div>
        <div class="mod-tags">${tags}</div>
      </div>
      <div class="mod-acts">
        <button type="button" class="btn btn-sm btn-ghost" data-mod-ren="${esc(m.id)}">改名</button>
        <button type="button" class="btn btn-sm btn-danger-ghost" data-mod-rm="${esc(m.id)}">删除</button>
      </div>
    </div>`;
  }).join('') : '<div class="pick-empty">还没有导入第三方 Mod，点上方「扫描 Mod 文件夹…」或「扫描压缩包…」添加。</div>';

  const q = $('#modTargetSearch').value.trim().toLowerCase();
  const usedTargets = new Set(plan.map((p) => p.target));
  const skins = (S.skins || []).filter((s) => s.downloaded && (!q || s.name.toLowerCase().includes(q) || s.id.includes(q)));
  $('#modTargetGrid').innerHTML = skins.length ? skins.map((s) => `<button type="button" class="home-tile face-tile${pk.a === s.id ? ' is-a' : ''}${usedTargets.has(s.id) ? ' is-cc' : ''}" data-id="${s.id}" title="${esc(s.name)} (${s.id})">
      <img src="/img/thumb/${s.id}" alt="" loading="lazy">${usedTargets.has(s.id) ? '<i class="cc-badge">已配</i>' : ''}<span>${esc(s.name)}</span></button>`).join('')
    : '<div class="plan-empty">没有找到已下载的目标主战者</div>';
}

async function importThirdMod(body) {
  const b1 = $('#modImportDir'), b2 = $('#modImportFile');
  b1.disabled = true; b2.disabled = true;
  try {
    const r = await api('/api/mods/import', body);
    if (r.state) onState(r.state);
    if (!r.cancelled && r.imported) {
      if (!S.modPick) S.modPick = { a: '', b: '', slot: 'a' };
      S.modPick.b = r.imported;
      if (r.origId && S.byId.has(String(r.origId)) && !S.modPick.a) S.modPick.a = String(r.origId);
      renderModsPane();
      toast('ok', '扫描导入完成', `识别到 ${r.assetCount} 项主战者资源${r.unmatchedCount ? `（${r.unmatchedCount} 个文件未识别）` : ''}`);
    }
  } catch (e) { fail(e); } finally { b1.disabled = false; b2.disabled = false; }
}

/* ------------------------------------------------------------------ 工具新版本 */
function renderVersion(st) {
  const u = st.appUpdate || {};
  const cur = `v${st.app.version}`;
  const chip = $('#verChip');
  let text = cur, cls = '', title = '点一下：检查 GitHub 上有没有新版本';
  if (u.checking) { text = `${cur} · 检查中…`; cls = 'checking'; }
  else if (u.error) { text = `${cur} · 检查失败`; cls = 'err'; title = `检查新版本失败：${u.error}\n点一下重试`; }
  else if (u.newer) {
    text = `新版本 v${u.latest}`; cls = 'new';
    title = `当前 ${cur}，${u.sourceName || 'GitHub'} 上已有 v${u.latest}。点一下更新${u.notes ? '\n\n' + u.notes.slice(0, 300) : ''}`;
  } else if (u.latest) { text = `${cur} · 已是最新`; cls = 'ok'; title = `${u.sourceName || 'GitHub'} 上是 v${u.latest}。点一下重新检查`; }
  chip.className = 'ver-chip' + (cls ? ' ' + cls : '');
  $('#verText').textContent = text;
  chip.title = title;
  const sv = $('#sideVer');
  if (sv) {
    sv.className = 'side-ver' + (cls ? ' ' + cls : '');
    sv.title = title;
    $('#sideVerText').textContent = text.replace('已是最新', '已是最新版本');
  }
  // 结果提示：发现新版本只提示一次；手动检查完成时提示结果
  if (!u.checking && u.time && u.time !== S.verSeen) {
    const manual = S.verManual;
    S.verSeen = u.time;
    S.verManual = false;
    if (u.newer) toast('warn', `发现新版本 v${u.latest}`, u.canInstall ? '点左上角的版本号即可自动更新。' : '点左上角的版本号打开下载页。', 8000);
    else if (manual && u.error) toast('err', '检查新版本失败', u.error, 6500);
    else if (manual) toast('ok', '已是最新版本', `当前 ${cur}，${u.sourceName || 'GitHub'} 上是 v${u.latest}。`);
  }
}

async function onVersionClick() {
  const u = (S.state && S.state.appUpdate) || {};
  if (u.checking) return;
  try {
    if (u.newer) { openUpdate(); return; }
    S.verManual = true;
    onState(await api('/api/app_update', {}));
  } catch (e) { fail(e); }
}

/* ------------------------------------------------------------------ 工具自动更新 */
function openUpdate() {
  const u = (S.state && S.state.appUpdate) || {};
  $('#updTitle').textContent = `更新到 v${u.latest}？`;
  const mb = u.size ? `（约 ${(u.size / 1048576).toFixed(0)} MB）` : '';
  $('#updText').textContent = u.canInstall
    ? `当前 v${u.current}。会从 ${u.sourceName || 'GitHub'} 下载新版本${mb}，校验通过后自动替换并重新打开工具，替换方案和设置都会保留。`
    : `当前 v${u.current}。${u.installWhy || '没法自动更新'}，请打开更新页面手动下载。`;
  $('#updNotes').hidden = !u.notes;
  $('#updNotes').textContent = u.notes || '';
  $('#updGo').hidden = !u.canInstall;
  $('#updActions').hidden = false;
  $('#updOverlay').hidden = false;
}
function closeUpdate() { if (!S.updating) $('#updOverlay').hidden = true; }
async function doInstall() {
  $('#updOverlay').hidden = true;
  try { onState(await api('/api/app_update/install', {})); } catch (e) { fail(e); }
}
function renderWhatsNew(st) {
  const w = st.whatsNew;
  if (!w || S.newsShown || S.updating) return;
  S.newsShown = true;
  $('#newsTitle').textContent = `已更新到 v${w.to}`;
  $('#newsSub').textContent = w.from ? `从 v${w.from} 升级，这次更新了这些内容：` : '这次更新了这些内容：';
  const list = $('#newsList');
  list.innerHTML = '';
  for (const n of w.notes || []) {
    const item = document.createElement('div');
    item.className = 'news-item';
    const h = document.createElement('h3');
    h.textContent = `v${n.version}`;
    if (n.published) {
      const d = document.createElement('small');
      d.textContent = String(n.published).slice(0, 10);
      h.appendChild(d);
    }
    const pre = document.createElement('pre');
    pre.className = 'upd-notes';
    pre.textContent = n.notes;
    item.append(h, pre);
    list.appendChild(item);
  }
  $('#newsOverlay').hidden = false;
  $('#newsOk').focus();
}
async function closeWhatsNew() {
  $('#newsOverlay').hidden = true;
  try { onState(await api('/api/whats_new/ack', {})); } catch (e) { /* 只是不再弹出，失败无所谓 */ }
}

function showRestarting(ver) {
  S.updating = { from: S.state.app.version, to: ver, t: Date.now() };
  $('#updTitle').textContent = `已更新到 v${ver}`;
  $('#updText').textContent = '正在重新打开工具，几秒后这个窗口会自动刷新…';
  $('#updNotes').hidden = true;
  $('#updActions').hidden = true;
  $('#updOverlay').hidden = false;
}

async function doCheck() {
  const btn = $('#btnCheck');
  btn.disabled = true;
  try {
    const r = await api('/api/check', {});
    onState(r.state);
    if (r.need) toast('warn', '需要更新', `${r.reason}。点「一键替换」即可更新。`, 6500);
    else toast('ok', '检查完成', r.reason === '没有变化' ? '替换仍然有效，没有新增资源。' : r.reason);
  } catch (e) { fail(e); } finally { btn.disabled = false; }
}

/* ------------------------------------------------------------------ 确认还原 */
function openConfirm() {
  const st = S.state;
  const n = st ? st.applied.length : 0;
  $('#confirmText').textContent = n
    ? `游戏里 ${n} 组替换都会撤销，恢复成原本的皮肤，替换方案也会清空。`
    : '替换方案会被清空。';
  $('#confirmOverlay').hidden = false;
  $('#confirmNo').focus();
}
function closeConfirm() { $('#confirmOverlay').hidden = true; }
async function doRevert() {
  closeConfirm();
  try { onState(await api('/api/revert', { clearPlan: true })); } catch (e) { fail(e); }
  if (S.tab && S.tab !== 'skin') setTab(S.tab);
}

/* ------------------------------------------------------------------ 目录 */
function openDir(firstRun = false) {
  S.dirOpen = true;
  const st = S.state;
  $('#dirOverlay').hidden = false;
  $('#dirCancel').hidden = !(st && st.game.ok);
  $('#dirError').hidden = !(st && st.game.error && !st.game.ok);
  if (st && st.game.error && !st.game.ok) $('#dirError').textContent = st.game.error;
  $('#dirInput').value = (st && st.game.dir) || '';
  $('#dirTitle').textContent = firstRun ? '先告诉我影之诗装在哪里' : '更换影之诗的安装目录';
  renderDetected();
  if (!S.detected) {
    api('/api/detect').then((d) => { S.detected = d.dirs || []; renderDetected(); }).catch(() => { S.detected = []; renderDetected(); });
  }
}
function closeDir() {
  if (!(S.state && S.state.game.ok)) return;
  S.dirOpen = false;
  $('#dirOverlay').hidden = true;
}
function renderDetected() {
  const box = $('#detected');
  if (!S.detected) { box.innerHTML = '<div class="detected-loading"><div class="spinner"></div>正在自动查找…</div>'; return; }
  if (!S.detected.length) { box.innerHTML = '<div class="detected-none">没有自动找到，请点「浏览…」或在下面粘贴路径。</div>'; return; }
  const cur = (S.state && S.state.game.ok && S.state.game.dir || '').toLowerCase();
  box.innerHTML = S.detected.map((d) => {
    const isCur = d.dir.toLowerCase() === cur;
    return `<button type="button" class="detected-item${isCur ? ' current' : ''}" data-dir="${esc(d.dir)}">
      <svg class="ico"><use href="#i-folder"/></svg>
      <span class="p">${esc(d.dir)}<span class="s" style="display:block">自动检测到</span></span>
      <span class="go">${isCur ? '当前使用' : '使用这个'}</span></button>`;
  }).join('');
}
async function useDir(path) {
  path = (path || '').trim().replace(/^"|"$/g, '');
  if (!path) { showDirError('请输入游戏目录'); return; }
  $('#dirError').hidden = true;
  try {
    const st = await api('/api/dir', { path });
    S.skinsVer = -1;
    S.a = S.b = null;
    renderSlots();
    loadPreview();
    onState(st);
    S.dirOpen = false;
    $('#dirOverlay').hidden = true;
    toast('ok', '已载入游戏目录', path);
  } catch (e) { showDirError(e.message); }
}
function showDirError(msg) { const el = $('#dirError'); el.hidden = false; el.textContent = msg; }
async function browseDir() {
  const btn = $('#dirBrowse');
  btn.disabled = true;
  try {
    const r = await api('/api/browse', {});
    if (r.path) {
      S.skinsVer = -1;
      S.a = S.b = null;
      renderSlots();
      loadPreview();
      onState(r.state);
      S.dirOpen = false;
      $('#dirOverlay').hidden = true;
      toast('ok', '已载入游戏目录', r.path);
    }
  } catch (e) { showDirError(e.message); } finally { btn.disabled = false; }
}

/* ------------------------------------------------------------------ 日志 */
async function loadLogs() {
  try {
    const d = await api(`/api/log?after=${S.logSeq}`);
    S.logSeq = d.seq;
    const open = !$('#logDrawer').hidden;
    for (const l of d.lines) {
      S.logs.push(l);
      if (!open && (l.level === 'warn' || l.level === 'error')) S.unread++;
    }
    if (S.logs.length > 800) S.logs.splice(0, S.logs.length - 800);
    renderLogBadge();
    if (open) renderLogs();
  } catch (e) { /* 下次再拉 */ }
}
function renderLogBadge() {
  const b = $('#logBadge');
  b.hidden = !S.unread;
  b.textContent = S.unread > 99 ? '99+' : S.unread;
}
function renderLogs() {
  const showDebug = $('#showDebug').checked;
  const box = $('#logList');
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  box.innerHTML = S.logs.filter((l) => showDebug || l.level !== 'debug')
    .map((l) => `<div class="logline ${l.level}"><span class="t">${l.t}</span><span class="x">${esc(l.text)}</span></div>`).join('') ||
    '<div class="logline"><span class="x" style="color:var(--text3)">暂无日志</span></div>';
  if (stick) box.scrollTop = box.scrollHeight;
}
function toggleLog(force) {
  const d = $('#logDrawer');
  const open = force !== undefined ? force : d.hidden;
  d.hidden = !open;
  if (open) { S.unread = 0; renderLogBadge(); renderLogs(); const box = $('#logList'); box.scrollTop = box.scrollHeight; }
}

async function exportRecentLogs() {
  const btn = $('#btnLogExport');
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/log/export', { cache: 'no-store' });
    if (!res.ok) throw new Error(`导出失败（${res.status}）`);
    const blob = await res.blob();
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const stamp = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
    const fname = `影之诗工具箱日志-${stamp}.txt`;
    if (window.SvApp && (window.SvApp.share || window.SvApp.copy)) {
      const text = await blob.text();
      if (window.SvApp.share) {
        window.SvApp.share(text);
        toast('ok', '已调起分享日志', '可保存或发送到其他应用');
      } else if (window.SvApp.copy(text)) {
        toast('ok', '已复制最近日志', '日志内容已复制到剪贴板');
      }
      return;
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    toast('ok', '已导出最近日志', `文件名：${fname}`);
  } catch (e) {
    fail(e);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ------------------------------------------------------------------ 事件 */
function bind() {
  $('#classBar').addEventListener('click', (e) => {
    const b = e.target.closest('.cchip');
    if (!b) return;
    const v = b.dataset.cls;
    setClass(v === 'all' ? 'all' : Number(v));
  });
  document.querySelectorAll('.qchip').forEach((b) => {
    b.classList.toggle('on', S.quick.has(b.dataset.q));
    b.addEventListener('click', () => {
      const q = b.dataset.q;
      S.quick.has(q) ? S.quick.delete(q) : S.quick.add(q);
      b.classList.toggle('on', S.quick.has(q));
      savePrefs();
      renderClassBar();
      renderGrid();
    });
  });
  let t;
  $('#search').addEventListener('input', (e) => {
    clearTimeout(t);
    t = setTimeout(() => { S.q = e.target.value; renderClassBar(); renderGrid(); }, 120);
  });
  $('#clearFilters').addEventListener('click', () => {
    S.q = ''; $('#search').value = ''; S.quick.clear();
    document.querySelectorAll('.qchip').forEach((b) => b.classList.remove('on'));
    setClass('all');
  });
  $('#grid').addEventListener('click', (e) => {
    const c = e.target.closest('.skin');
    if (c) pick(c.dataset.id);
  });
  // 点某一侧：改选那一侧（手机上回到列表页重新选）
  const reSlot = (k) => {
    setActive(k);
    if (isPhone()) { setMStep('pick'); scrollToEl($('.browser')); }
  };
  $('#slotA').addEventListener('click', () => reSlot('a'));
  $('#slotB').addEventListener('click', () => reSlot('b'));
  $('#mBack').addEventListener('click', () => { setMStep('pick'); scrollToEl($('.browser')); });
  $('#btnHelp').addEventListener('click', () => { $('#helpOverlay').hidden = false; });
  $('#helpClose').addEventListener('click', () => {
    $('#helpOverlay').hidden = true;
    try { localStorage.setItem('svHelpSeen', '1'); } catch (e) { /* 忽略 */ }
  });
  $('#mMore').addEventListener('click', () => {
    S.a = null; S.b = null;
    renderSlots();
    loadPreview();
    setActive('a');
    setMStep('pick');
    scrollToEl($('.browser'));
  });
  $('.mbar-text').addEventListener('click', () => {        // 点顶部方案栏：去确认页看方案
    if ($('#app').dataset.tab !== 'skin') setTab('skin');
    setMStep('review');
  });
  $('#cats').addEventListener('click', (e) => {
    const all = e.target.closest('.cats-all');
    if (all && S.preview) {
      S.off = all.dataset.all === '1' ? new Set() : new Set(S.preview.categories.map((c) => c.key));
      renderPreview();
      return;
    }
    const chk = e.target.closest('.cat-chk');
    if (chk) {
      const k = chk.dataset.key;
      togglePart(k, S.off.has(k));
      renderPreview();
      return;
    }
    const b = e.target.closest('.cat-lbl');
    if (!b) return;
    S.openCat = S.openCat === b.dataset.key ? null : b.dataset.key;
    document.querySelectorAll('.cat').forEach((x) => x.classList.toggle('on', x.dataset.key === S.openCat));
    renderCatDetail();
  });
  $('#btnAdd').addEventListener('click', addToPlan);
  // 电脑版选择卡（A 版界面）
  $('#pslotA').addEventListener('click', () => setActive('a'));
  $('#pslotB').addEventListener('click', () => setActive('b'));
  $('#pAdd').addEventListener('click', addToPlan);
  $('#ppChips').addEventListener('click', (e) => {
    const c = e.target.closest('.pp-chip');
    if (!c || !S.preview) return;
    togglePart(c.dataset.key, S.off.has(c.dataset.key));
    renderPreview();
  });
  $('#ppAll').addEventListener('click', (e) => {
    if (!S.preview) return;
    S.off = e.currentTarget.dataset.all === '1' ? new Set() : new Set(S.preview.categories.map((c) => c.key));
    renderPreview();
  });
  // 电脑版右栏：替换方案
  $('#rpBody').addEventListener('click', (e) => {
    const ds = e.target.closest('[data-del-skin]');
    if (ds) {
      const t = ds.dataset.delSkin;
      const A = S.byId.get(t);
      savePlan(S.state.plan.filter((x) => x.target !== t), ['已从方案中移除', `${A ? A.name : t}（点「一键替换」后生效）`]);
      return;
    }
    const dc = e.target.closest('[data-del-c]');
    if (dc) { const i = Number(dc.dataset.delC); rpClassicEdit((pairs) => pairs.splice(i, 1)); return; }
    if (e.target.closest('.mini-switch')) return;
    const go = e.target.closest('[data-go]');
    if (go) { setTab(go.dataset.go); return; }
    const row = e.target.closest('[data-skin]');
    if (row) {
      if (S.tab !== 'skin') setTab('skin');
      S.a = row.dataset.skin; S.b = row.dataset.s;
      setActive('b');
      renderSlots();
      loadPreview();
      return;
    }
    if (e.target.closest('[data-classic]') && S.tab !== 'classic') setTab('classic');
  });
  $('#rpBody').addEventListener('change', (e) => {
    const es = e.target.closest('[data-ev-s]');
    if (es) { setSwapEvo(es.dataset.evS, es.checked); return; }
    const ev = e.target.closest('[data-ev-c]');
    if (ev) {
      const i = Number(ev.dataset.evC), on = ev.checked;
      rpClassicEdit((pairs) => { if (pairs[i]) pairs[i].evo1 = on; });
      return;
    }
    const f = e.target.closest('[data-fr-c]');
    if (!f) return;
    const i = Number(f.dataset.frC), on = f.checked;
    rpClassicEdit((pairs) => { if (pairs[i]) pairs[i].frame = on; });
  });
  $('#rpBody').addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('[data-skin]')) { e.preventDefault(); e.target.click(); }
  });
  $('#taskBg').addEventListener('click', () => { S.taskBg = true; renderTask(S.state && S.state.task); });
  $('#taskLog').addEventListener('click', () => { S.taskBg = true; renderTask(S.state && S.state.task); toggleLog(true); });
  $('#bannerHealthX').addEventListener('click', () => {
    const h = S.state && S.state.health;
    S.healthHidden = h ? h.reason : '';
    $('#bannerHealth').hidden = true;
  });
  $('#btnHelpDesk').addEventListener('click', () => { $('#helpOverlay').hidden = false; });
  $('#sideVer').addEventListener('click', onVersionClick);
  $('#classicHelpBtn').addEventListener('click', () => {
    const el = $('#classicLong');
    el.hidden = !el.hidden;
    $('#classicHelpBtn').classList.toggle('on', !el.hidden);
  });
  $('#planList').addEventListener('click', (e) => {
    const row = e.target.closest('.plan-row');
    if (!row || e.target.closest('.mini-switch')) return;
    if (e.target.closest('.rm')) {
      const plan = S.state.plan.filter((x) => x.target !== row.dataset.t);
      const A = S.byId.get(row.dataset.t);
      savePlan(plan, ['已从方案中移除', `${A ? A.name : row.dataset.t}（点「一键替换」后生效）`]);
      return;
    }
    S.a = row.dataset.t; S.b = row.dataset.s;
    setActive('b');
    renderSlots();
    loadPreview();
  });
  $('#planList').addEventListener('change', (e) => {
    const es = e.target.closest('[data-ev-s]');
    if (es) setSwapEvo(es.dataset.evS, es.checked);
  });
  $('#planList').addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.classList.contains('plan-row')) { e.preventDefault(); e.target.click(); }
  });
  $('#planSummary').addEventListener('click', () => setTab(S.tab === 'plan' ? (S.prevTab || 'skin') : 'plan'));
  $('#planBack').addEventListener('click', () => setTab(S.prevTab || 'skin'));
  $('#btnApply').addEventListener('click', doApply);
  $('#mbarApply').addEventListener('click', doApply);
  $('#btnRestoreMeta').addEventListener('click', async () => {
    try { onState(await api('/api/restore_meta', {})); } catch (e) { fail(e); }
  });
  $('#bannerApply').addEventListener('click', doApply);
  $('#btnRevert').addEventListener('click', openConfirm);
  $('#newsOk').addEventListener('click', closeWhatsNew);
  $('#updLater').addEventListener('click', closeUpdate);
  $('#updPage').addEventListener('click', () => { closeUpdate(); api('/api/open', { what: 'release' }).catch(fail); });
  $('#updGo').addEventListener('click', doInstall);
  $('#confirmNo').addEventListener('click', closeConfirm);
  $('#confirmYes').addEventListener('click', doRevert);
  $('#tabs').addEventListener('click', (e) => { const b = e.target.closest('.tab'); if (b) setTab(b.dataset.tab); });
  $('#btnSettings').addEventListener('click', () => { setTab('settings'); window.scrollTo(0, 0); });
  $('#serverSeg').addEventListener('click', (e) => { const b = e.target.closest('button[data-kind]'); if (b) switchServer(b.dataset.kind); });
  $('#themeSeg').addEventListener('click', (e) => { const b = e.target.closest('button[data-theme]'); if (b) saveUI({ theme: b.dataset.theme }); });
  $('#accentSwatches').addEventListener('click', (e) => { const b = e.target.closest('.swatch[data-accent]'); if (b) saveUI({ accent: b.dataset.accent }); });
  $('#accentCustom').addEventListener('input', (e) => applyUI(Object.assign({}, S.ui, { accent: e.target.value })));
  $('#accentCustom').addEventListener('change', (e) => saveUI({ accent: e.target.value }));
  $('#bgPick').addEventListener('click', () => $('#bgFile').click());
  $('#bgFile').addEventListener('change', onBgFile);
  $('#bgClear').addEventListener('click', onBgClear);
  $('#bgAlpha').addEventListener('input', (e) => {
    const v = +e.target.value;
    $('#bgAlphaVal').textContent = `${v}%`;
    applyUI(Object.assign({}, S.ui, { bgAlpha: v }));
  });
  $('#bgAlpha').addEventListener('change', (e) => saveUI({ bgAlpha: +e.target.value }));
  document.querySelectorAll('input[data-glass]').forEach((x) => {
    const k = x.dataset.glass;
    const withV = () => Object.assign({}, glassVals(S.ui), { [k]: +x.value });
    x.addEventListener('input', () => {
      x.parentElement.querySelector('span').textContent = `${x.value}%`;
      applyUI(Object.assign({}, S.ui, { glassA: withV() }));
    });
    x.addEventListener('change', () => saveUI({ glassA: withV() }));
  });
  $('#btnPick').addEventListener('click', openPick);
  $('#pickNo').addEventListener('click', closePick);
  $('#pickYes').addEventListener('click', doPick);
  $('#pickAll').addEventListener('click', () => { S.pickSel = new Set((S.pickGroups || []).map((g) => g.key)); renderPick(); });
  $('#pickChanged').addEventListener('click', () => { S.pickSel = new Set((S.pickGroups || []).filter((g) => g.status !== 'done').map((g) => g.key)); renderPick(); });
  $('#pickNone').addEventListener('click', () => { S.pickSel = new Set(); renderPick(); });
  $('#pickList').addEventListener('change', (e) => {
    const k = e.target.dataset && e.target.dataset.key;
    if (!k) return;
    if (e.target.checked) S.pickSel.add(k); else S.pickSel.delete(k);
    renderPick();
  });
  $('#profSave').addEventListener('click', onProfileSave);
  $('#profName').addEventListener('keydown', (e) => { if (e.key === 'Enter') onProfileSave(); });
  $('#profList').addEventListener('click', onProfileClick);
  $('#profImport').addEventListener('click', () => $('#profFile').click());
  $('#profFile').addEventListener('change', onProfileFile);
  document.querySelectorAll('[data-goto]').forEach((b) => b.addEventListener('click', () => setTab(b.dataset.goto)));
  $('#homeClear').addEventListener('click', () => { S.homeSel = []; renderHomes(); saveHomes(); });
  $('#homeSearch').addEventListener('input', renderHomes);
  $('#homeSlotA').addEventListener('click', () => { S.homePick.slot = 'a'; renderHomes(); });
  $('#homeSlotB').addEventListener('click', () => { S.homePick.slot = 'b'; renderHomes(); });
  $('#homeAdd').addEventListener('click', () => {
    const { b } = S.homePick;
    const a = S.homePick.a.filter((x) => x !== b);
    if (!a.length || !b) return;
    S.homeSel = S.homeSel.filter((p) => !a.includes(p.target)).concat(a.map((t) => ({ target: t, source: b })));
    S.homePick = { a: [], b: '', slot: 'a' };
    renderHomes();
    saveHomes();
  });
  $('#homePairs').addEventListener('click', (e) => {
    const b = e.target.closest('[data-del]');
    if (!b) return;
    S.homeSel.splice(Number(b.dataset.del), 1);
    renderHomes();
    saveHomes();
  });
  $('#homeGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.home-tile');
    if (!t || t.disabled) return;
    const pk = S.homePick, id = t.dataset.id;
    if (pk.slot === 'a') {
      // 「我装备的」可以多选：再点一次取消（随机主页时随机列表里的每张都要换）
      pk.a = pk.a.includes(id) ? pk.a.filter((x) => x !== id) : pk.a.concat([id]);
    } else {
      pk.b = id;
    }
    const top = $('#homeGrid').scrollTop;
    renderHomes();
    $('#homeGrid').scrollTop = top;
  });
  $('#sleeveClear').addEventListener('click', () => { S.sleeveSel = []; renderSleeves(); saveSleeves(); });
  $('#sleeveSearch').addEventListener('input', renderSleeves);
  $('#sleeveAnimOnly').addEventListener('change', renderSleeves);
  $('#sleeveGen').addEventListener('change', renderSleeves);
  $('#sleeve1Import').addEventListener('click', async () => {
    try { onState(await api('/api/sleeve1/import', {})); } catch (e) { fail(e); }
  });
  $('#sleeveSlotA').addEventListener('click', () => { S.sleevePick.slot = 'a'; renderSleeves(); });
  $('#sleeveSlotB').addEventListener('click', () => { S.sleevePick.slot = 'b'; renderSleeves(); });
  $('#sleeveAdd').addEventListener('click', () => {
    const { b } = S.sleevePick;
    const a = S.sleevePick.a.filter((x) => x !== b);
    if (!a.length || !b) return;
    S.sleeveSel = S.sleeveSel.filter((p) => !a.includes(p.target)).concat(a.map((t) => ({ target: t, source: b })));
    S.sleevePick = { a: [], b: '', slot: 'a' };
    renderSleeves();
    saveSleeves();
  });
  $('#sleevePairs').addEventListener('click', (e) => {
    const b = e.target.closest('[data-del]');
    if (!b) return;
    S.sleeveSel.splice(Number(b.dataset.del), 1);
    renderSleeves();
    saveSleeves();
  });
  $('#sleeveGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.home-tile');
    if (!t || t.disabled) return;
    const pk = S.sleevePick, id = t.dataset.id;
    if (pk.slot === 'a' && id.startsWith('c1_')) {
      // 一代卡背游戏里装备不了，只能当「想显示成」
      pk.b = id;
      if (pk.a.length) pk.slot = 'b';
      toast('info', '一代卡背只能选在「想显示成」', '「我装备的」要选你在二代里装备的卡背');
    } else if (pk.slot === 'a') pk.a = pk.a.includes(id) ? pk.a.filter((x) => x !== id) : pk.a.concat([id]);
    else pk.b = id;
    const top = $('#sleeveGrid').scrollTop;
    renderSleeves();
    $('#sleeveGrid').scrollTop = top;
  });
  $('#btnDiag').addEventListener('click', openDiag);
  $('#diagClose').addEventListener('click', () => { $('#diagOverlay').hidden = true; });
  $('#diagCopy').addEventListener('click', () => {
    const t = $('#diagText').textContent;
    let ok = false;
    try { ok = !!(window.SvApp && window.SvApp.copy(t)); } catch (e) { /* 忽略 */ }
    if (!ok && navigator.clipboard) { navigator.clipboard.writeText(t).then(() => toast('ok', '已复制', '诊断报告已复制到剪贴板')).catch(() => toast('err', '复制失败', '请长按报告文字手动复制')); return; }
    toast(ok ? 'ok' : 'err', ok ? '已复制' : '复制失败', ok ? '诊断报告已复制到剪贴板' : '请长按报告文字手动复制');
  });
  $('#diagShare').addEventListener('click', () => {
    try { window.SvApp.share($('#diagText').textContent); } catch (e) { toast('err', '分享失败', '请用「复制」'); }
  });
  $('#classicImport').addEventListener('click', async () => {
    try { onState(await api('/api/classic/import', {})); } catch (e) { fail(e); }
  });
  $('#classicClear').addEventListener('click', () => { S.classicSel = []; renderClassic(); saveClassic(); });
  $('#classicSearch').addEventListener('input', renderClassic);
  $('#classicWantFrame').addEventListener('change', (e) => {
    const pk = S.classicPick;
    pk.frame = e.target.checked;
    const fr = S.classicFrame || new Set();
    if (pk.frame && pk.a && !fr.has(pk.a)) {
      toast('info', '一代主战者', `${wbName(pk.a)} 放不了一代边框，请从左边列出的能带边框的皮肤里重选。`);
      pk.a = '';
    }
    if (pk.frame && !pk.a) { pk.slot = 'a'; $('#classicSearch').value = ''; }
    renderClassic();
  });
  $('#classicClass').addEventListener('change', () => { S.classicPick.slot = 'b'; renderClassic(); });
  $('#classicSlotA').addEventListener('click', () => { S.classicPick.slot = 'a'; $('#classicSearch').value = ''; renderClassic(); });
  $('#classicSlotB').addEventListener('click', () => { S.classicPick.slot = 'b'; $('#classicSearch').value = ''; renderClassic(); });
  $('#classicAdd').addEventListener('click', () => {
    const { a, b } = S.classicPick;
    if (!a || !b) return;
    S.classicSel = S.classicSel.filter((p) => p.target !== a).concat([{ target: a, source: b, frame: !!S.classicPick.frame, evo1: false }]);
    S.classicPick = { a: '', b: '', slot: 'a' };
    renderClassic();
    saveClassic();
  });
  $('#classicPairs').addEventListener('click', (e) => {
    const f = e.target.closest('[data-fr]');
    if (f) {
      const p = S.classicSel[Number(f.dataset.fr)];
      if (p) { p.frame = !p.frame; renderClassic(); saveClassic(); }
      return;
    }
    const ev = e.target.closest('[data-ev]');
    if (ev) {
      const p = S.classicSel[Number(ev.dataset.ev)];
      if (p) { p.evo1 = p.evo1 !== true; renderClassic(); saveClassic(); }
      return;
    }
    const b = e.target.closest('[data-del]');
    if (!b) return;
    S.classicSel.splice(Number(b.dataset.del), 1);
    renderClassic();
    saveClassic();
  });
  $('#classicGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.home-tile');
    if (!t || t.disabled) return;
    const pk = S.classicPick;
    if (pk.slot === 'a') { pk.a = t.dataset.id; pk.slot = pk.b ? 'a' : 'b'; $('#classicSearch').value = ''; }
    else {
      pk.b = t.dataset.id;
      // 有专属边框的一代主战者默认带边框；左边已选的皮肤放不了边框就默认不带（可以再勾上，会让你重选皮肤）
      const L = (S.classicById || {})[pk.b];
      const own = !!L && (L.frame === 'own' || L.frame === 'group');
      pk.frame = own && (!pk.a || (S.classicFrame || new Set()).has(pk.a));
    }
    const top = $('#classicGrid').scrollTop;
    renderClassic();
    if (pk.slot === 'b' && !pk.b) $('#classicGrid').scrollTop = 0; else $('#classicGrid').scrollTop = top;
  });
  $('#faceClear').addEventListener('click', () => { S.faceSel = []; renderFacePick(); saveFaces(); });
  $('#faceSearch').addEventListener('input', renderFaceGrid);
  $('#faceClass').addEventListener('change', renderFaceGrid);
  $('#faceToken').addEventListener('change', renderFaceGrid);
  $('#ccSearch').addEventListener('input', renderCustomCardGrid);
  $('#ccClass').addEventListener('change', renderCustomCardGrid);
  $('#ccToken').addEventListener('change', renderCustomCardGrid);
  $('#ccOnlySet').addEventListener('change', renderCustomCardGrid);
  $('#ccGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.face-tile');
    if (!t) return;
    S.ccCid = Number(t.dataset.id);
    renderCustomCardGrid();
    renderCustomCardPairs();
    renderCustomCardEditor();
  });
  $('#ccPairs').addEventListener('click', async (e) => {
    const del = e.target.closest('[data-cc-del]');
    if (del) {
      e.stopPropagation();
      try {
        onState(await api('/api/custom_cards', { action: 'remove', cid: Number(del.dataset.ccDel) }));
        renderCustomCardGrid();
      } catch (err) { fail(err); }
      return;
    }
    const p = e.target.closest('[data-cc-pick]');
    if (p) {
      S.ccCid = Number(p.dataset.ccPick);
      renderCustomCardGrid();
      renderCustomCardPairs();
      renderCustomCardEditor();
    }
  });
  $('#ccPickNorm').addEventListener('click', () => $('#ccFileNorm').click());
  $('#ccPickEvo').addEventListener('click', () => $('#ccFileEvo').click());
  $('#ccFileNorm').addEventListener('change', async (e) => {
    const f = e.target.files && e.target.files[0]; e.target.value = '';
    await uploadCustomCardImage(f, 'normal');
  });
  $('#ccFileEvo').addEventListener('change', async (e) => {
    const f = e.target.files && e.target.files[0]; e.target.value = '';
    await uploadCustomCardImage(f, 'evo');
  });
  $('#ccFit').addEventListener('change', async () => {
    if (!S.ccCid || !((S.state && S.state.customCards || {})[String(S.ccCid)])) { renderCustomCardEditor(); return; }
    try {
      onState(await api('/api/custom_cards', { action: 'update', cid: S.ccCid, fit: $('#ccFit').value }));
      renderCustomCardEditor();
    } catch (err) { fail(err); }
  });
  $('#ccEvoSame').addEventListener('change', async () => {
    if (!S.ccCid || !((S.state && S.state.customCards || {})[String(S.ccCid)])) { renderCustomCardEditor(); return; }
    try {
      onState(await api('/api/custom_cards', { action: 'update', cid: S.ccCid, evoSame: $('#ccEvoSame').checked }));
      renderCustomCardEditor();
    } catch (err) { fail(err); }
  });
  $('#ccClearEvo').addEventListener('click', async () => {
    if (!S.ccCid) return;
    try {
      onState(await api('/api/custom_cards', { action: 'update', cid: S.ccCid, clearSlot: 'evo' }));
      renderCustomCardEditor();
    } catch (err) { fail(err); }
  });
  $('#ccRemoveCard').addEventListener('click', async () => {
    if (!S.ccCid) return;
    try {
      onState(await api('/api/custom_cards', { action: 'remove', cid: S.ccCid }));
      renderCustomCardGrid();
      renderCustomCardEditor();
    } catch (err) { fail(err); }
  });
  $('#ccClearAll').addEventListener('click', async () => {
    if (!Object.keys((S.state && S.state.customCards) || {}).length) return;
    try {
      onState(await api('/api/custom_cards', { action: 'clear' }));
      renderCustomCardGrid();
      renderCustomCardEditor();
    } catch (err) { fail(err); }
  });
  if (IN_APP && $('#modImportDir')) $('#modImportDir').hidden = true;
  $('#modImportDir').addEventListener('click', () => importThirdMod({ mode: 'folder' }));
  $('#modImportFile').addEventListener('click', () => {
    if (window.SvApp) $('#modFileUp').click();
    else importThirdMod({ mode: 'file' });
  });
  $('#modFileUp').addEventListener('change', async (e) => {
    const f = e.target.files && e.target.files[0]; e.target.value = '';
    if (!f) return;
    const data = await new Promise((ok, bad) => {
      const r = new FileReader();
      r.onload = () => ok(r.result);
      r.onerror = () => bad(new Error('读取文件失败'));
      r.readAsDataURL(f);
    }).catch((err) => { fail(err); return null; });
    if (data) importThirdMod({ name: f.name, data });
  });
  $('#modSlotA').addEventListener('click', () => { S.modPick.slot = 'a'; renderModsPane(); });
  $('#modSlotB').addEventListener('click', () => { S.modPick.slot = 'b'; renderModsPane(); });
  $('#modTargetSearch').addEventListener('input', renderModsPane);
  $('#modLib').addEventListener('click', async (e) => {
    const ren = e.target.closest('[data-mod-ren]');
    if (ren) {
      e.stopPropagation();
      const id = ren.dataset.modRen;
      const cur = ((S.state && S.state.mods) || []).find((x) => x.id === id);
      const nn = prompt('给这个第三方 Mod 起个新名字：', cur ? cur.name : '');
      if (nn && nn.trim()) {
        try { onState(await api('/api/mods/act', { action: 'rename', modId: id, name: nn.trim() })); } catch (err) { fail(err); }
      }
      return;
    }
    const rm = e.target.closest('[data-mod-rm]');
    if (rm) {
      e.stopPropagation();
      const id = rm.dataset.modRm;
      if (!confirm('删除这个已导入的第三方 Mod？')) return;
      try {
        if (S.modPick && S.modPick.b === id) S.modPick.b = '';
        onState(await api('/api/mods/act', { action: 'delete', modId: id }));
      } catch (err) { fail(err); }
      return;
    }
    const card = e.target.closest('.mod-card');
    if (card) { S.modPick.b = card.dataset.modId; renderModsPane(); }
  });
  $('#modTargetGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.face-tile');
    if (!t) return;
    S.modPick.a = t.dataset.id;
    renderModsPane();
  });
  $('#modAdd').addEventListener('click', async () => {
    const pk = S.modPick || {};
    if (!pk.a || !pk.b) return;
    const plan = ((S.state && S.state.modPlan) || []).filter((p) => p.target !== pk.a).concat([{ target: pk.a, modId: pk.b, parts: null }]);
    try {
      onState(await api('/api/mods/plan', { items: plan }));
      toast('ok', '已加入替换方案', '点右边的「一键替换」即可写入游戏。');
    } catch (err) { fail(err); }
  });
  $('#modPairs').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-md-del]');
    if (!b) return;
    const plan = ((S.state && S.state.modPlan) || []).slice();
    plan.splice(Number(b.dataset.mdDel), 1);
    try { onState(await api('/api/mods/plan', { items: plan })); } catch (err) { fail(err); }
  });
  $('#modClearPlan').addEventListener('click', async () => {
    try { onState(await api('/api/mods/plan', { items: [] })); } catch (err) { fail(err); }
  });
  $('#faceBoth').addEventListener('change', renderFacePick);
  $('#faceSlotA').addEventListener('click', () => { S.facePick.slot = 'a'; renderFacePick(); });
  $('#faceSlotB').addEventListener('click', () => { S.facePick.slot = 'b'; renderFacePick(); });
  $('#faceAdd').addEventListener('click', () => {
    const { a, b } = S.facePick;
    if (!a || !b || a === b) return;
    const voice = $('#faceVoice').checked, foil = $('#faceFoil').checked;
    const add = [{ target: a, source: b, voice, foil: foil && faceHasFoil(b) }];
    if ($('#faceBoth').checked) add.push({ target: b, source: a, voice, foil: foil && faceHasFoil(a) });
    const ts = new Set(add.map((p) => p.target));
    S.faceSel = S.faceSel.filter((p) => !ts.has(p.target)).concat(add);
    S.facePick = { a: 0, b: 0, slot: 'a' };
    renderFacePick();
    saveFaces();
  });
  $('#facePairs').addEventListener('click', (e) => {
    const v = e.target.closest('[data-vo]'), d = e.target.closest('[data-del]'), f = e.target.closest('[data-foil]');
    if (f) S.faceSel[Number(f.dataset.foil)].foil = !S.faceSel[Number(f.dataset.foil)].foil;
    else if (v) S.faceSel[Number(v.dataset.vo)].voice = !S.faceSel[Number(v.dataset.vo)].voice;
    else if (d) S.faceSel.splice(Number(d.dataset.del), 1);
    else return;
    renderFacePick();
    saveFaces();
  });
  $('#faceGrid').addEventListener('click', (e) => {
    const t = e.target.closest('.face-tile');
    if (!t || t.disabled) return;
    const pk = S.facePick;
    pk[pk.slot] = Number(t.dataset.id);
    if (pk.slot === 'a') pk.slot = 'b';
    renderFacePick();
  });
  $('#styleClear').addEventListener('click', () => { S.styleSel = {}; renderStyles(); saveStyles(); });
  $('#styleGoldFrame').addEventListener('change', saveStyles);
  $('#styleSearch').addEventListener('input', renderStyles);
  $('#styleOnlySel').addEventListener('change', renderStyles);
  $('#styleVoiceAll').addEventListener('change', () => { const t = $('#styleList').scrollTop; renderStyles(); $('#styleList').scrollTop = t; saveStyles(); });
  $('#nameSearch').addEventListener('input', renderNames);
  $('#nameList').addEventListener('change', (e) => {
    const inp = e.target.closest('input.name-input');
    if (!inp) return;
    const id = inp.dataset.id, v = inp.value.trim();
    if (v) S.names[id] = v; else delete S.names[id];
    queueSaveNames();
    renderNameDot({ names: S.names, namesApplied: (S.state && S.state.namesApplied) || {} });
  });
  $('#nameList').addEventListener('input', (e) => {
    const inp = e.target.closest('input.name-input');
    if (inp) inp.classList.toggle('changed', inp.value.trim() !== inp.placeholder);
  });
  $('#nameClear').addEventListener('click', () => { S.names = {}; renderNames(); saveNames(); });
  $('#styleList').addEventListener('click', (e) => {
    const v = e.target.closest('.voice-btn');
    if (v) {
      const id = v.dataset.voice;
      if (S.styleKeep.has(id)) S.styleKeep.delete(id); else S.styleKeep.add(id);
      const keep = S.styleKeep.has(id);
      v.classList.toggle('off', keep);
      v.textContent = `语音：${keep ? '原版' : '风格版'}`;
      saveStyles();
      return;
    }
    const b = e.target.closest('.style-opt');
    if (!b || b.disabled) return;
    const card = b.dataset.card, sid = Number(b.dataset.sid);
    if (sid) S.styleSel[card] = sid; else delete S.styleSel[card];
    const top = $('#styleList').scrollTop;
    renderStyles();                                  // 语音按钮跟着选中的风格出现/消失
    $('#styleList').scrollTop = top;
    saveStyles();
  });
  $('#cardClear').addEventListener('click', () => { S.cardSel = new Set(); renderCards(); saveCards(); });
  $('#foilEnable').addEventListener('change', (e) => {
    if (e.target.checked) {
      const sc = S.foilLast && S.foilLast.length ? S.foilLast : ['battle'];
      saveFoilScenes(sc);
    } else {
      const cur = $$('#foilScenesWrap input[name="foilScene"]:checked').map((cb) => cb.value);
      if (cur.length) S.foilLast = cur;
      saveFoilScenes([]);
    }
  });
  $('#foilScenesWrap').addEventListener('change', () => {
    const cur = $$('#foilScenesWrap input[name="foilScene"]:checked').map((cb) => cb.value);
    if (cur.length) S.foilLast = cur;
    saveFoilScenes(cur);
  });
  $('#cardSearch').addEventListener('input', renderCards);
  $('#cardList').addEventListener('click', (e) => {
    const b = e.target.closest('.quiet-btn');
    if (!b) return;
    e.preventDefault();
    const id = Number(b.dataset.quiet);
    if (S.cardQuiet.has(id)) S.cardQuiet.delete(id); else S.cardQuiet.add(id);
    const q = S.cardQuiet.has(id);
    b.classList.toggle('off', q);
    b.textContent = `入场立绘：${q ? '关' : '开'}`;
    saveCards();
  });
  $('#cardList').addEventListener('change', (e) => {
    const id = Number(e.target.dataset.id);
    if (!id) return;
    if (e.target.checked) S.cardSel.add(id); else S.cardSel.delete(id);
    e.target.closest('.card-item').classList.toggle('on', e.target.checked);
    $('#cardCount').textContent = `已选 ${S.cardSel.size} / ${(S.cards || []).length}`;
    saveCards();
  });
  $('#btnCheck').addEventListener('click', doCheck);
  $('#btnLaunch').addEventListener('click', doLaunch);
  $('#verChip').addEventListener('click', onVersionClick);
  $('#fps120').addEventListener('change', onFpsToggle);
  $('#btnIntlKey').addEventListener('click', openIntl);
  $('#intlNo').addEventListener('click', closeIntl);
  $('#intlYes').addEventListener('click', doIntlKey);
  $('#autoRescan').addEventListener('change', async (e) => {
    const on = e.target.checked;
    try {
      onState(await api('/api/options', { autoRescan: on }));
      toast('ok', on ? '已开启：启动时自动重新扫描' : '已关闭自动重新扫描', on ? '以后每次打开工具，发现游戏更新覆盖了替换或有新资源时会自动重新替换。' : '');
    } catch (err) { e.target.checked = !on; fail(err); }
  });
  $('#btnLog').addEventListener('click', () => toggleLog());
  $('#logClose').addEventListener('click', () => toggleLog(false));
  $('#showDebug').addEventListener('change', renderLogs);
  $('#btnLogExport').addEventListener('click', exportRecentLogs);
  $('#dirChip').addEventListener('click', () => openDir(false));
  $('#dirCancel').addEventListener('click', closeDir);
  $('#dirUse').addEventListener('click', () => useDir($('#dirInput').value));
  $('#dirInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') useDir(e.target.value); });
  $('#dirBrowse').addEventListener('click', browseDir);
  $('#detected').addEventListener('click', (e) => {
    const b = e.target.closest('.detected-item');
    if (b) useDir(b.dataset.dir);
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (!$('#newsOverlay').hidden) closeWhatsNew();
      else if (!$('#updOverlay').hidden) closeUpdate();
      else if (!$('#confirmOverlay').hidden) closeConfirm();
      else if (!$('#dirOverlay').hidden) closeDir();
      else if (!$('#logDrawer').hidden) toggleLog(false);
      return;
    }
    const typing = /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName);
    if ((e.ctrlKey && e.key.toLowerCase() === 'f') || (!typing && e.key === '/')) {
      e.preventDefault();
      $('#search').focus();
      $('#search').select();
      return;
    }
    if (!typing && !e.ctrlKey && !e.altKey && /^[0-8]$/.test(e.key) && $('#dirOverlay').hidden && $('#confirmOverlay').hidden) {
      const chips = [...document.querySelectorAll('.cchip')];
      const c = chips[Number(e.key)];
      if (c) c.click();
    }
  });
  window.addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye', ''); } catch (e) { /* 忽略 */ } });
}

/* ------------------------------------------------------------------ 启动 */
loadPrefs();
mountPanes();
phoneLayout();
bind();
$('#app').dataset.mstep = 'pick';
try {
  if (isPhone() && !localStorage.getItem('svHelpSeen')) $('#helpOverlay').hidden = false;   // 手机上第一次打开：先看说明
} catch (e) { /* 忽略 */ }
setActive('a');
renderSkeleton();
poll();

/* ================= 乐园小人（3D 小人部件模型替换） ================= */
const AVATAR = { slots: [], costumes: [], list: [], thumbs: {}, pickSrc: '', pickDst: '' };
const avatarCostume = (id) => AVATAR.costumes.find((c) => c.id === String(id));
const avatarName = (id) => { const c = avatarCostume(id); return c ? c.name : String(id); };
// 卡片和列表里只显示角色名：「变身套装（阿尔贝尔）」→「阿尔贝尔」；未上架的显示模型名
const avatarShort = (id) => {
  const c = avatarCostume(id);
  if (!c) return String(id);
  if (c.hidden) return c.model;
  return c.name.replace(/^变身套装[（【]?/, '').replace(/[）】]$/, '') || c.name;
};
function avatarRender() {
  const box = $('#avatarList');
  if (!box) return;
  const lab = (slot) => slot === 'costume' ? '变身套装' : ((AVATAR.slots.find((x) => x.slot === slot) || {}).label || slot);
  const nm = (slot, v) => esc(slot === 'costume' ? avatarShort(v) : v);
  box.innerHTML = AVATAR.list.length ? AVATAR.list.map(([slot, src, dst], i) =>
    `<div class="home-pair"><span>${lab(slot)}：<b>${nm(slot, src)}</b></span><svg class="ico home-arrow"><use href="#i-arrow"/></svg><span><b>${nm(slot, dst)}</b></span><button type="button" class="btn btn-ghost btn-sm" data-i="${i}">删除</button></div>`).join('')
    : '<p class="dialog-sub">还没有替换。选好两套后点「加入」。</p>';
  box.querySelectorAll('button[data-i]').forEach((b) => b.addEventListener('click', async () => {
    AVATAR.list.splice(+b.dataset.i, 1);
    avatarRender();
    try { onState(await api('/api/avatar', { list: AVATAR.list })); } catch (e) { fail(e); }
  }));
}
function avatarThumb(c, on) {
  const img = c.thumb ? `<img src="${c.thumb}" alt="" loading="lazy">` : '<div class="avatar-noimg">无预览</div>';
  const short = avatarShort(c.id);
  return `<div class="avatar-thumb${on ? ' on' : ''}${c.hidden ? ' hidden-costume' : ''}" data-id="${c.id}" title="${esc(c.name)}（${esc(c.model)}，${c.colors} 种配色）">${img}<span>${esc(short)}</span>${c.hidden ? '<i>未上架</i>' : ''}</div>`;
}
async function avatarInit() {
  const sel = $('#avatarSlot'), src = $('#avatarSrc'), dst = $('#avatarDst');
  if (!sel || !src || !dst) return;
  try {
    const d = await api('/api/avatar');
    AVATAR.slots = d.slots || [];
    AVATAR.costumes = d.costumes || [];
    AVATAR.thumbs = d.thumbs || {};
    AVATAR.list = (d.list || []).map((x) => [x[0], x[1], x[2]]);
  } catch (e) { fail(e); return; }
  const paintGrids = () => {
    const cs = AVATAR.costumes;
    if (!cs.length) {
      $('#avatarSrcGrid').innerHTML = '<p class="dialog-sub">读不到变身套装（游戏目录没找到或主数据读取失败）。</p>';
      $('#avatarDstGrid').innerHTML = '';
      return;
    }
    if (!avatarCostume(AVATAR.pickSrc)) AVATAR.pickSrc = cs[0].id;
    if (!avatarCostume(AVATAR.pickDst)) AVATAR.pickDst = (cs[1] || cs[0]).id;
    $('#avatarSrcGrid').innerHTML = cs.map((c) => avatarThumb(c, c.id === AVATAR.pickSrc)).join('');
    $('#avatarDstGrid').innerHTML = cs.map((c) => avatarThumb(c, c.id === AVATAR.pickDst)).join('');
    $('#avatarSrcGrid').querySelectorAll('.avatar-thumb').forEach((el) => el.addEventListener('click', () => {
      AVATAR.pickSrc = el.dataset.id; paintGrids();
    }));
    $('#avatarDstGrid').querySelectorAll('.avatar-thumb').forEach((el) => el.addEventListener('click', () => {
      AVATAR.pickDst = el.dataset.id; paintGrids();
    }));
    const cA = avatarCostume(AVATAR.pickSrc), cB = avatarCostume(AVATAR.pickDst);
    const fewer = cA && cB && cB.colors < cA.colors
      ? `<br><span class="warn-text">注意：原来的有 ${cA.colors} 种配色，要显示成的只有 ${cB.colors} 种。游戏里穿第 ${cB.colors + 1} 种及以后的配色时找不到贴图，小人会全白，请在乐园衣柜里换成前 ${cB.colors} 种配色。</span>` : '';
    $('#avatarPickText').innerHTML = `<b>${esc(avatarShort(AVATAR.pickSrc))}</b> 显示成 <b>${esc(avatarShort(AVATAR.pickDst))}</b>${fewer}`;
  };
  paintGrids();
  // 其它部位（按模型名换，和以前一样）
  sel.innerHTML = AVATAR.slots.map((s) => `<option value="${s.slot}">${s.label}（${s.models.length}）</option>`).join('');
  const cur = () => (AVATAR.slots.find((x) => x.slot === sel.value) || {});
  const fill = () => {
    const s = cur();
    const opt = (m) => `<option value="${esc(m)}">${esc(m)}</option>`;
    src.innerHTML = (s.models || []).map(opt).join('');
    dst.innerHTML = (s.models || []).map(opt).join('');
    if (dst.options.length > 1) dst.selectedIndex = 1;
  };
  fill();
  sel.addEventListener('change', fill);
  const add = async (slot, a, b) => {
    if (!slot || !a || !b) return;
    if (a === b) { toast('warn', '乐园小人', '原来的和要显示成的不能一样。'); return; }
    // 同一部位同一个原来的只保留最新的一条
    AVATAR.list = AVATAR.list.filter(([s, x]) => !(s === slot && x === a));
    AVATAR.list.push([slot, a, b]);
    avatarRender();
    try { onState(await api('/api/avatar', { list: AVATAR.list })); toast('ok', '乐园小人', '已加入，点右边的「一键替换」生效。'); } catch (e) { fail(e); }
  };
  $('#avatarAdd').addEventListener('click', () => add('costume', AVATAR.pickSrc, AVATAR.pickDst));
  $('#avatarPartAdd').addEventListener('click', () => add(sel.value, src.value, dst.value));
  $('#avatarClear').addEventListener('click', async () => {
    AVATAR.list = [];
    avatarRender();
    try { onState(await api('/api/avatar', { list: AVATAR.list })); } catch (e) { fail(e); }
  });
  avatarRender();
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', avatarInit); else avatarInit();
