import { VERSION, extensionsPage, api, socket, start } from './backend.js';
import './pick.js';
import { Software } from './software.js';
import { Danmaku } from './danmaku.js';
import { Files, hand, has } from './files.js';
import { exportLog, note } from './log.js';
import { OnPage, same } from './onpage.js';
import { Panel, h, translator } from './panel.js';
import { CLIS, compares, learn, mixed, offer } from './picks.js';
import { Player } from './player.js';
import { Setup } from './setup.js';
import { Subtitles } from './subtitles.js';

// Looked up once: the floating window takes the stage, and everything in it, out of this document.
const byId = Object.fromEntries([...document.querySelectorAll('[id]')].map(el => [el.id, el]));
const $ = id => byId[id];
const stage = $('stage'), video = $('video');
const player = new Player(video, $('still'));
const icon = (btn, name, label) => { btn.querySelector('use').setAttribute('href', `#i-${name}`); if (label) btn.setAttribute('aria-label', label); };

/** Asks the extension's background script. */
const ask = (cmd, tabId, more) => chrome.runtime.sendMessage({ cmd, tabId, ...more }).catch(() => null);

let toastTimer;
function toast(text) {
  note('提示', text);
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
}

const danmaku = new Danmaku($('danmaku'), () => video.paused || player.holding || player.filling || video.readyState < 3 ? 0 : video.playbackRate);
const subs = new Subtitles(stage, $('sub'), patch => { setUi(patch); panel.syncUi(); });
subs.picture = () => video;
const app = {
  cfg: null, view: null, api, toast, player, subs, danmaku, setUi,
  software: new Software($, toast),
  /** A file with everything that helps to find out what went wrong. */
  exportLog: () => exportLog({
    video: { time: video.currentTime, ready: video.readyState, paused: video.paused, error: video.error?.message ?? '', width: video.videoWidth, height: video.videoHeight },
    player: { fault: player.fault, delay: player.delay, boot, bootNote }, cues: subs.cues.length,
  }).then(name => toast(`已保存 ${name}（含观看过的节目标题与网址）`), e => toast(e.message)),
  async save(patch) { useConfig(await api('POST', '/api/config', patch)); },
  /** Changes the engines. What an account or an API still lacks is asked for first. A model that is not here yet is fetched first, if the viewer agrees, and nothing changes until then. */
  async change(patch) {
    if (!patch.asr && !patch.translate) return app.save(patch);
    if (!await equip(patch)) return;
    let view = await api('POST', '/api/switch', { patch });
    if (view.missing) {
      if (!await agree(view.missing)) return;
      view = await api('POST', '/api/switch', { patch, download: true });
    }
    useConfig(view);
  },
  /** After the guide: what is missing is fetched, and the settings from `before` stay until then if they work. */
  async adopt(before) { useConfig(await api('POST', '/api/switch', { adopt: before })); },
  onTab() { subs.shown = null; },
  updateParsers: () => updateParsers(),
  get updating() { return updating; },
  translating: () => Subtitles.translating,
  /** What somebody who watches on the web page has to know, or nothing. */
  hint: st => st.state === 'error' ? `${st.note.split('\n')[0]}（详见 LiveSub 标签页）` : st.state === 'starting' ? '正在准备字幕…' : st.note || st.problem || '',
  guide() { setup.show(); },
  /** What there is to say, or to ask, about the knowledge file of what is playing. */
  choosing() {
    const st = player.status, choice = panel.terms?.choice;
    return st && choice && !st.export && st.state !== 'error' ? { sid: st.sid, choice, topics: app.view.topics, making: app.view.making?.state === 'working' && app.view.making.here === st.sid, failed: unmade?.sid === st.sid ? unmade.note : '' } : null;
  },
  async picked(what) {
    const { sid } = player;
    unmade = null;
    try {
      if (what.make && !app.cli) { toast('正在检查登录状态…'); await app.lookCli(); }
      if (!what.make || CLIS.some(p => app.cli?.[p]?.signed)) {
        await api('POST', '/api/knowledge', what.make ? { make: what.make, here: true, keep: what.keep, sid } : { ...what, sid });
        return;
      }
      // Without a subscription there is a text to copy for any other AI.
      await api('POST', '/api/knowledge', { later: true, sid });
      if (document.fullscreenElement) document.exitFullscreen();
      if (onPage.port) comeUp();
      togglePanel(true); panel.show('prompt'); panel.openMaker(what.make);
    } catch (e) { if (what.make) unmade = { sid, note: e.message }; toast(e.message); showPick(); }
  },
  gpu: undefined, cli: null,   // the graphics card, or null without one; the command lines that stand in for an API
  async look() { app.gpu = await api('GET', '/api/gpu').then(r => r.gpu, () => undefined); },
  async lookCli() { app.cli = await api('GET', '/api/cli').catch(() => app.cli); },
  offers: {},
  /** The models of the accounts that are signed in. They change now and then, so this is asked anew after a while. Says whether something came. */
  async lookModels() {
    const due = CLIS.filter(p => app.cli?.[p]?.signed && !(Date.now() - app.offers[p]?.at < 600e3));
    const got = await Promise.all(due.map(async p => {
      try {
        const { models } = await api('GET', `/api/models?provider=${p}`);
        app.offers[p] = { at: Date.now(), models };
        offer(p, models);
        return true;
      } catch { return false; }   // the tested ones are offered then
    }));
    return got.includes(true);
  },
};
const panel = new Panel(app);
const setup = new Setup(app, panel, $('setup'), () => { if (wanted) fromTab(); });
const onPage = new OnPage(app, {
  changed: () => { refresh(); showPick(); },
  refused: why => backHere(why),
  lost: () => { away = '原网页已关闭或已跳转，请在目标页面重新点击 LiveSub 图标。'; api('POST', '/api/stop', {}).catch(() => {}); refresh(); },
});
let unmade = null;   // why there is no file that was asked for on the card, which is all that somebody sees who watches on the web page
const card = new globalThis.livesubPick(stage, what => app.picked(what), () => player.started && !video.paused);

/** On the web page if it plays there, and otherwise here. */
function showPick() { card.take(onPage.on ? null : app.choosing()); onPage.pick(); }

let away = '';   // why the web page is not playing with subtitles any more
const files = app.files = new Files(app, $, { open: what => open(what), again: () => again(), fetched: j => fetched(j), settings: () => { togglePanel(true); panel.show('engine'); } });

// While something plays, the sample text only appears when the pointer or focus is on the style settings,
// and not where a song is to be without subtitles.
let styling = false;
for (const [on, off] of [['pointerenter', 'pointerleave'], ['focusin', 'focusout']]) {
  $('p-sub').addEventListener(on, () => { styling = true; });
  $('p-sub').addEventListener(off, () => { styling = false; });
}
subs.preview = () => !$('panel').hidden && panel.tab === 'sub' && (styling && app.cfg?.songs !== 'quiet' || !player.started && player.status?.state !== 'running' && !player.jumping && !player.status?.export && !player.status?.aside);

let renewed = null;

/** To be this close to the live moment, the picture has to be cut into shorter pieces, which only a new start can do. */
function renew() {
  const st = player.status;
  if (!player.fast || st.quick || st.aside || st.state !== 'running' || renewed === st.sid) return;
  renewed = st.sid;
  toast('正在切换至低延迟模式，画面将重新连接');
  open(again(), $('quality').value || undefined);
}

function useConfig(view) {
  app.view = view;
  app.cfg = view.config;
  learn(view.speeds);
  player.setSync(app.cfg.sync);
  renew();
  const engine = translator(app.cfg);
  Subtitles.translating = engine !== 'none';
  onPage.status();
  showHint(engine);
}

/** What the start page says is still to be done, or is being fetched. */
function showHint(engine = translator(app.cfg)) {
  const missing = [app.cfg.asr.provider, engine].find(p => p !== 'local' && p !== 'none' && p !== 'custom' && p !== 'plamo' && p !== 'along' && app.cfg.providers[p]?.key_source === 'none');
  const hint = $('setupHint');
  const jobs = app.view.switching ?? [], job = jobs.find(j => j.error) ?? jobs[0];
  hint.hidden = Subtitles.translating && !missing && !job;
  hint.replaceChildren(job && !missing ? fetched(job) : missing ? '尚未填写识别或翻译服务的 API Key。' : '尚未选择翻译引擎，当前仅显示原文。',
    h('button', { class: 'link', type: 'button', onclick: () => { togglePanel(true); panel.show('engine'); } }, job && !missing ? '查看进度' : '前往设置'));
}

/** How far a model is, and what that means meanwhile. */
function fetched(j) {
  const lack = { ear: '，当前暂无字幕', pen: '，当前仅显示原文' }[j.lacks] ?? '';
  return j.error ? `${j.name} 下载失败${lack}。` : `正在下载 ${j.name}（${Math.floor(j.progress * 100)}%）${lack || '，完成后自动切换'}。`;
}

/** The engines that such settings use. */
function engines(cfg) {
  const pen = translator(cfg), { provider, second } = cfg.asr;
  return new Set([provider, pen, ...(compares(pen) ? [second] : [])]);
}

/** Lets the viewer sign in, or enter the API key, for what this change would use. Resolves to false if that is called off. */
async function equip(patch) {
  const now = engines(app.cfg), named = [patch.asr?.provider, patch.asr?.second, patch.translate?.provider];
  const fresh = [...engines(mixed(app.cfg, patch))].filter(p => !now.has(p) || named.includes(p));
  const lacks = p => CLIS.includes(p) ? !app.cli?.[p]?.signed : p !== 'custom' && app.cfg.providers[p]?.key_source === 'none';
  if (fresh.some(p => CLIS.includes(p) && lacks(p))) { toast('正在检查登录状态…'); await app.lookCli(); $('toast').hidden = true; }
  const missing = fresh.filter(lacks);
  if (!missing.length) return true;
  const box = $('fetch');
  return new Promise(done => {
    let ok = false;
    const check = () => { if (box.open && !missing.some(lacks)) { ok = true; box.close(); } };
    box.replaceChildren(h('h2', { id: 'fetchTitle' }, missing.every(p => CLIS.includes(p)) ? '请先登录账号' : '请先填写 API Key'),
      h('p', { class: 'note' }, '配置完成后将自动切换，期间继续使用当前引擎。'),
      ...missing.map(p => CLIS.includes(p) ? panel.cliBox(p, check) : panel.keyBox(p, check)),
      h('div', { class: 'end' }, h('button', { class: 'btn', type: 'button', onclick: () => box.close() }, '取消')));
    box.addEventListener('close', () => { box.replaceChildren(); done(ok); }, { once: true });
    box.showModal();
  });
}

/** Asks whether to fetch models. Resolves to true or false. */
function agree(models) {
  const box = $('fetch'), names = models.map(m => m.name).join('、'), gb = +models.reduce((a, m) => a + m.gb, 0).toFixed(1);
  box.replaceChildren(h('form', { method: 'dialog' }, h('h2', { id: 'fetchTitle' }, `${names} 尚未下载`),
    h('p', {}, `需下载约 ${gb} GB，下载期间继续使用当前设置，完成后自动切换。`),
    h('div', { class: 'end' }, h('button', { class: 'btn', value: '' }, '取消'), ' ', h('button', { class: 'btn primary', value: 'yes', autofocus: true }, '下载'))));
  box.returnValue = '';
  box.showModal();
  return new Promise(done => { box.addEventListener('close', () => done(box.returnValue === 'yes'), { once: true }); });
}

let uiTimer;
function setUi(patch) {
  subs.apply({ ...subs.ui, ...patch });
  danmaku.apply(subs.ui);
  $('dmToggle').setAttribute('aria-pressed', subs.ui.danmaku);
  onPage.ui();
  clearTimeout(uiTimer);
  uiTimer = setTimeout(() => api('POST', '/api/config', { ui: subs.ui }).catch(() => {}), 500);
}

// ------------------------------------------------------------ backend

let ws, known = false;
let boot = '', bootNote = '';   // '' while all is well, otherwise starting | missing | failed
let wanted = +new URLSearchParams(location.search).get('tab') || null;   // the tab whose toolbar button was clicked
history.replaceState(null, '', location.pathname);   // reloading should continue, not start again

/** Chrome goes on with the background script it has loaded when the files are replaced, while the pages are new at once. Has it all
 *  loaded anew then, which closes this page and opens it again. Returns whether that is under way. */
async function loadAnew() {
  if (chrome.runtime.getManifest().version === VERSION) return false;
  const { renewal } = await chrome.storage.local.get('renewal');
  if (renewal?.to === VERSION) { toast('LiveSub 更新尚未生效，请在 ' + extensionsPage + ' 中刷新扩展'); return false; }
  await chrome.storage.local.set({ renewal: { to: VERSION, open: true, tab: wanted } });
  chrome.runtime.reload();
  return true;
}

async function connect() {
  const slow = setTimeout(() => { if (!known) boot ||= 'starting'; }, 400);
  try { await start(); }
  catch (e) {
    boot = e.missing ? 'missing' : 'failed';
    if (bootNote !== e.message) note('后端未启动', e.message);
    bootNote = e.message;
    setTimeout(connect, e.missing ? 2500 : 8000);
    return;
  } finally { clearTimeout(slow); }
  ws = socket();
  ws.onopen = () => { boot = ''; };
  ws.onmessage = e => handle(JSON.parse(e.data));
  ws.onclose = () => {
    if (app.software.reloading) return;
    if (known) $('hold').hidden = false, $('hold').textContent = '与后端连接断开，正在重连…', $('hold').dataset.lost = '1', $('hold').dataset.text = '';
    setTimeout(connect, 800);
  };
}

function handle(m) {
  if (m.type === 'read') hand(ws, m);
  else if (m.type === 'update') app.software.show(m.update);
  else if (m.type === 'hello') {
    app.software.show(m.update);
    delete $('hold').dataset.lost;
    // The backend was started anew and knows nothing of what was playing.
    const next = afterwards;
    afterwards = null; restarting = false;
    const lost = known && !m.session && (files.busy || ['starting', 'running'].includes(player.status?.state)) && again();
    useConfig(m);
    panel.terms = m.terms;
    if (!known) {
      known = true;
      subs.apply(m.config.ui);
      video.volume = subs.ui.volume;
      $('volume').value = subs.ui.volume;
      $('subToggle').setAttribute('aria-pressed', subs.ui.show);
      danmaku.apply(subs.ui);
      $('dmToggle').setAttribute('aria-pressed', subs.ui.danmaku);
      panel.build();
      const fresh = !m.config.configured;
      togglePanel(fresh || subs.ui.panel, false);
      panel.show('sub');
      if (fresh) setup.show();
    }
    panel.showTerms();
    panel.showMaking();
    setSession(m.session, m.cues);
    showPick();
    if (m.session?.aside && !onPage.on && !['ended', 'error'].includes(m.session.state)) rejoin();
    if (m.session?.file && !has(m.session.file) && !m.session.export?.done && m.session.state !== 'error') toast(`页面已刷新，请重新拖入“${m.session.file.name}”`);
    if (wanted) { if (!setup.open) fromTab(); }   // otherwise once the guide is done
    else if (next) open(...next);
    else if (lost) open(lost);
  } else if (m.type === 'session') { panel.showTerms(m.terms); setSession(m.session, m.cues); showPick(); }
  else if (m.type === 'status') { if (m.sid === player.sid) { player.setStatus(m); renew(); onPage.status(); if (m.export || m.aside) refresh(); } }   // the clock of a hidden page is slow
  else if (m.type === 'cues') {
    if (m.sid !== player.sid) return;
    subs.remove(m.gone); subs.add(m.cues, player.time);
    onPage.cues(m.cues, m.gone);
    panel.removeCues(m.gone); panel.addCues(m.cues);
  }
  else if (m.type === 'danmaku') { if (m.sid === player.sid) { danmaku.take(m); refresh(); panel.showDanmaku(); } }
  else if (m.type === 'terms') { if (m.sid === player.sid) { panel.showTerms(m.terms); showPick(); } }
  else if (m.type === 'model') { app.view.model = m.model; panel.showModel(); panel.showPlamo(); setup.showModels(); }
  else if (m.type === 'config') { useConfig(m); panel.showSwitching(); panel.showSongs(); }
  else if (m.type === 'finding') { if (app.view) app.view.finding = m.finding; refresh(); }
  else if (m.type === 'making') {
    app.view.making = m.making; panel.showMaking();
    if (m.making.state === 'failed' && m.making.here && m.making.here === player.sid) { unmade = { sid: player.sid, note: m.making.note }; toast(`知识库生成失败：${m.making.note}`); }
    showPick();
    if (m.making.state === 'done') toast(`知识库“${m.making.name}”已生成，共 ${m.making.count} 条`);
  } else if (m.type === 'lyrics') { app.view.lyrics = m.lyrics; panel.showSongs(); }
  else if (m.type === 'switching') { app.view.switching = m.switching; panel.showSwitching(); panel.showModel(); panel.showPlamo(); setup.showModels(); showHint(); }
  else if (m.type === 'switched') {
    useConfig(m); panel.buildEngine(); if (setup.open) setup.build();
    toast(m.lacked ? `${m.name} 下载完成，已启用` : `${m.name} 下载完成，已切换配置`);
    // What was prepared of a recording has no subtitles, or untranslated ones.
    if (['ear', 'pen'].includes(m.lacked) && player.status && !player.status.live && ['starting', 'running'].includes(player.status.state)) open(again(), $('quality').value || undefined);
  }
  else if (m.type === 'topics') {
    Object.assign(app.view, { topics: m.topics, bad_topics: m.bad_topics });
    panel.showTopics(); showPick();
    if (m.fresh.length) toast(m.fresh.map(t => t.new ? `已导入知识库“${t.name}”，共 ${t.count} 条` : `知识库“${t.name}”已更新，共 ${t.count} 条`).join('；'));
  }
  else if (m.type === 'speeds') { app.view.speeds = m.speeds; learn(m.speeds); if (!document.activeElement?.matches('input, textarea')) panel.buildEngine(); setup.measured(); }
}

function setSession(st, cues) {
  if (st && st.sid === player.sid) {   // the connection was lost for a moment, and some lines may have gone since
    const now = new Set(cues.map(c => c.id)), gone = subs.cues.map(c => c.id).filter(id => !now.has(id));
    subs.remove(gone); panel.removeCues(gone);
    player.setStatus(st); subs.add(cues); panel.addCues(cues);
    onPage.all();
    return;
  }
  subs.clear();
  danmaku.clear();
  panel.clearLog();
  panel.showDanmaku();
  if (!st) { onPage.leave(); player.reset(); video.removeAttribute('src'); video.load(); qualityKey = ''; refresh(); return; }
  player.setStatus(st);
  subs.add(cues);
  panel.addCues(cues);
  onPage.all();
  if (document.activeElement !== $('url')) $('url').value = st.url;
  refresh();
}

// ------------------------------------------------------------ opening streams

let updating = false, restarting = false;   // the parsers for web sites are being renewed; the backend is starting anew with them
let afterwards = null;   // what to open then
let advice = '';         // what came of it, for whoever still sees the error

const named = versions => Object.entries(versions).map(([k, v]) => `${k} ${v || '未安装'}`).join('，');

/** Has the backend start anew, unless something would be lost by that, and then opens something. Returns whether it does. */
async function restart(what) {
  const { ok } = await api('POST', '/api/restart', {});
  if (ok) { restarting = true; afterwards = what; }
  return ok;
}

/** Sites change, and cannot be read then until those who write the parsers have followed. */
async function updateParsers() {
  if (updating) return;
  updating = true; advice = '';
  panel.showParsers(); refresh();
  try {
    const got = await api('POST', '/api/parsers', {}), now = named(got.versions), state = player.status?.state;
    app.view.parsers = got;
    if (!got.changed && !got.stale) {
      advice = `解析组件已是最新版本（${now}）；若网站刚改版，请过几天再试。`;
      if (state !== 'error') toast(advice);
    } else if (['starting', 'running'].includes(state)) toast(`解析组件已更新（${now}），下次打开视频时生效`);
    else if (await restart(state === 'error' ? [again()] : null)) toast(`解析组件已更新（${now}）`);
    else toast('解析组件已更新，待后台模型下载或知识库生成完成后生效');
  } catch (e) {
    advice = e.message;
    if (player.status?.state !== 'error') toast(e.message);
  }
  updating = false;
  panel.showParsers(); refresh();
}

let finding = '';   // how far a subscription is with finding the video of a page

const signedIn = () => CLIS.some(p => app.cli?.[p]?.signed);

/** The cookies of the site, and of those that its video comes from. They go to the backend on this computer and no further. */
const signIn = async (url, media) => subs.ui.signIn && /^https?:/.test(url) ? await ask('cookies', undefined, { urls: [url, ...media.map(m => m.url)] }) ?? [] : [];

/** Has a subscription look for the video that could not be found otherwise, and plays it. */
async function findStream() {
  if (finding) return;
  const what = last ?? again(), sid = player.status?.sid;
  finding = '正在收集页面信息…'; advice = '';
  refresh();
  try {
    const seen = await ask('gather', what.from, { url: what.url }), me = await chrome.tabs.getCurrent();
    if (me && !me.active) await toTab(me.id);
    if (!finding || player.status?.sid !== sid) return;
    finding = '正在解析视频流…'; refresh();
    const { media } = await api('POST', '/api/find', { url: what.url, title: what.title, ...seen, cookies: await signIn(what.url, seen?.media ?? []) });
    finding = '已找到视频流，正在打开…';
    if (player.status?.sid === sid) await open({ ...what, title: what.title || seen?.title || '', media, tabId: undefined });
  } catch (e) { advice = finding && e.message; } finally { finding = ''; refresh(); }   // whoever stopped it knows why
}

const support = t => window.MediaSource?.isTypeSupported(`video/mp4; codecs="${t}"`) ?? false;
const caps = { hevc: support('hvc1.1.6.L120.90'), av1: support('av01.0.08M.08'), vp9: support('vp09.00.41.08'), 'h264 deep': support('avc1.6E0028') };
let last = null;

/** What is playing now, to be opened again at the same place. */
const again = () => ({ ...(last ?? { url: player.status.url, title: player.status.title, file: player.status.file }), at: player.status.live ? 0 : player.position ?? 0, save: !!player.status.export });

/** Opens a page, a stream or a file. With `save` it is not played, but gets all its subtitles at once, for an SRT.
 *  With `keep` those that it has already stay, even if they were made with another engine. `tabId` is the tab that it was just taken
 *  from, `from` the one that it came from some time. With `there` it goes on playing in that one, with the subtitles laid over it. */
async function open({ url = '', title = '', media = [], page = null, file = null, tabId, from = tabId, there = true, at = 0, save = false, keep = false, knowledge }, quality) {
  $('url').value = url;
  if (app.view.parsers?.stale && !file && await restart([arguments[0], quality]).catch(() => false)) return;   // it still works with the old ones
  if (Number.isInteger(tabId)) page = await ask('page', tabId);
  away = advice = '';
  const aside = there && Number.isInteger(from) && !save && !file;
  last = { url, title, media, page, file, from, there };
  if (!aside || onPage.tab !== from || !onPage.port) onPage.leave();   // or else the page that went before would still count as lost
  try {
    await api('POST', '/api/open', { url, title, media, page, file, caps, quality, at, export: save, keep, aside, knowledge, cookies: file ? [] : await signIn(url, media) });
    if (aside) await beside(from, tabId !== from || rests?.tab === from, at);   // one that was paused for the player goes on
    else if (Number.isInteger(tabId) && await ask('pause', tabId)) { rests = { tab: tabId, since: Date.now() }; toast('已暂停原网页视频'); }
  } catch (e) { if (Number.isInteger(tabId)) comeUp(); toast(e.message); }
}

let rests = null;   // the tab whose video was paused for the player, and since when

/** Lets the web page play, and shows it. */
async function beside(tab, play, at) {
  if (onPage.port && onPage.tab === tab) return;   // it plays there already, and only the engines were changed
  if (await onPage.enter(tab, { play, t: play && at ? at : null, idle: rests?.tab === tab ? (Date.now() - rests.since) / 1000 : 0 })) {
    rests = null;
    sessionStorage.setItem('beside', JSON.stringify(last));   // should this page be loaded anew
    await toTab(tab);
    return;
  }
  await backHere('无法连接原网页', tab, at);
}

/** The subtitles cannot be laid over the web page, so it goes on here. */
async function backHere(why, tab = onPage.tab, at = 0) {
  const what = again();
  what.at ||= at;   // where the web page was, if nothing has played yet
  onPage.leave();
  if (await ask('pause', tab)) rests = { tab, since: Date.now() };   // or else both would be heard
  toast(`${why}，已切换至播放器播放`);
  comeUp();
  await open({ ...what, there: false });
}

/** After this page was loaded anew. */
async function rejoin() {
  try { last = JSON.parse(sessionStorage.getItem('beside')) ?? last; } catch { /* then it is not known */ }
  if (!Number.isInteger(last?.from) || !await onPage.enter(last.from)) { away = '与原网页断开连接，请在原网页重新点击 LiveSub 图标。'; refresh(); }
}

const toTab = async id => {
  const tab = await chrome.tabs.update(id, { active: true }).catch(() => null);
  if (tab) await chrome.windows.update(tab.windowId, { focused: true }).catch(() => {});
};
const comeUp = () => chrome.tabs.getCurrent().then(me => toTab(me.id)).catch(() => {});

// The viewer may change the place, which counts for this video only.
$('onPage').addEventListener('click', async () => {
  const tab = await chrome.tabs.get(last.from).catch(() => null);
  if (tab && same(tab.url, last.url)) { open({ ...again(), there: true }); return; }
  last.from = undefined;
  toast('原网页已关闭或已跳转，请在目标页面重新点击 LiveSub 图标。');
  refresh();
});
$('awayGo').addEventListener('click', () => { if (onPage.on) toTab(onPage.tab); });
$('awayBack').addEventListener('click', () => { const from = onPage.tab ?? undefined; open({ ...again(), tabId: from, there: false }); });

/** The same because the viewer wants to, who is asked first if that would end an export. */
const go = async what => { if (await files.leave()) await open(what); };

$('openForm').addEventListener('submit', e => { e.preventDefault(); const url = $('url').value; if (!url.trim()) { $('url').focus(); return; } $('url').blur(); go({ url }); });
$('waitUpdate').addEventListener('click', () => updateParsers());
$('waitFind').addEventListener('click', () => findStream());
$('waitStop').addEventListener('click', () => { finding = ''; api('POST', '/api/find', { stop: true }).catch(() => {}); refresh(); });
$('waitLog').addEventListener('click', () => app.exportLog());
$('stop').addEventListener('click', async () => { if (await files.leave()) api('POST', '/api/stop', {}).catch(e => toast(e.message)); });
$('quality').addEventListener('change', e => { if (player.status) open(again(), e.target.value); });

/** Opens what plays in the tab whose toolbar button was clicked. */
async function fromTab() {
  const id = wanted, t = await ask('tab', id);
  if (t && (t.has || /live|watch|video/i.test(t.url))) await go(t);
  else { comeUp(); if (player.status) toast('当前标签页未检测到播放中的视频'); }   // it may still be hidden
  if (wanted === id) wanted = null;
}

// Not async: its promise would count as an answer to questions meant for the background script.
chrome.tabs.getCurrent().then(me => chrome.tabs.update(me.id, { autoDiscardable: false })).catch(() => {});   // Chrome closes tabs in the background to save memory
chrome.runtime.onMessage.addListener(({ cmd, to, tabId }) => {
  if (cmd === 'open') chrome.tabs.getCurrent().then(me => {
    if (me?.id !== to) return;
    // A second click on the page that is playing with subtitles leads here, to the settings.
    if (onPage.port && onPage.tab === tabId) { comeUp(); return; }
    if (!known || setup.open || files.busy) comeUp();
    wanted = tabId;
    if (known && !setup.open) fromTab();
  });
});

/** The one tab that is obviously meant, if there is one. */
function obvious(tabs) {
  for (const list of [tabs.filter(t => t.playing), tabs.filter(t => t.audible), tabs]) if (list.length === 1) return list[0];
  return null;
}

$('grab').addEventListener('click', async () => {
  $('grab').disabled = true;
  const tabs = await ask('tabs') ?? [], one = obvious(tabs);
  if (one) { if (await files.leave()) { toast(`正在打开：${one.title}`); await open(one); } }
  else if (!tabs.length) toast('未检测到播放中的标签页，请先在网页开始播放后重试');
  else pick(tabs);
  $('grab').disabled = false;
});

function pick(tabs) {
  $('pickerList').replaceChildren(...tabs.map(t => h('li', {}, h('button', { type: 'button', onclick: () => { $('picker').close(); go(t); } },
    h('strong', {}, t.title), h('small', {}, t.playing ? h('span', { class: 'on' }, t.live ? '正在直播 · ' : '正在播放 · ') : t.audible ? h('span', { class: 'on' }, '有声音 · ') : '', t.url)))));
  $('picker').showModal();
}

// ------------------------------------------------------------ display

const two = n => String(n).padStart(2, '0');
const clock = t => { t = Math.max(0, Math.floor(t)); const hh = Math.floor(t / 3600); return `${hh ? `${hh}:` : ''}${two(Math.floor(t / 60) % 60)}:${two(t % 60)}`; };
let qualityKey = '';

function refresh() {
  const st = player.status, on = player.started;
  const jumping = player.jumping && !player.fault, landing = player.landing !== null;
  $('install').hidden = boot !== 'missing';
  $('empty').hidden = !!st || !!boot || !!wanted || !!away;
  $('controls').hidden = !on && !jumping;
  $('onPage').hidden = !Number.isInteger(last?.from) || !!st?.file;
  $('dmToggle').hidden = !['loading', 'ready', 'failed'].includes(danmaku.state);
  const aside = !!st?.aside && st.state !== 'error' || !st && !!away;
  $('away').hidden = !aside;
  if (aside) showAway(st);
  $('stop').hidden = !st;
  const still = jumping ? player.paused : video.paused && !player.holding && !player.filling && !(landing && !player.paused);
  icon($('play'), still ? 'play' : 'pause', still ? '播放' : '暂停');
  icon($('mute'), video.muted || !video.volume ? 'mute' : 'vol', video.muted ? '取消静音' : '静音');
  $('volume').style.setProperty('--p', `${(video.muted ? 0 : video.volume) * 100}%`);

  const renewing = st?.state !== 'error' ? '' : finding ? app.view?.finding?.note || finding : updating ? '正在更新解析组件，请稍候…' : restarting ? '解析组件已更新，正在重启后端…' : '';
  const wait = $('wait'), failed = renewing ? false : st ? st.state === 'error' || !!player.fault : boot === 'failed';
  const busy = m => ['downloading', 'loading'].includes(m?.state), whisper = app.view?.model;
  const model = app.cfg?.asr.provider === 'local' && busy(whisper) ? whisper : whisper?.plamo, modelBusy = busy(model) && (model === whisper || translator(app.cfg) === 'plamo');
  files.draw(st, modelBusy ? model.detail : st?.note || (st?.export && !st.ready ? preparing() : ''));
  wait.hidden = st?.export || aside ? true : st ? !(failed || renewing || !on || player.filling || landing && $('still').hidden || (player.stalled && !player.holding && !video.paused && video.readyState < 3)) : boot === 'missing' || !boot && !wanted;
  wait.classList.toggle('failed', failed);
  if (!$('still').hidden && !jumping && !landing && (failed || !st || video.readyState > 1 && !video.seeking)) $('still').hidden = true;
  if (!wait.hidden) {
    $('waitText').textContent = renewing || (!st ? (failed ? `后端启动失败，请重新运行 LiveSub 目录下的 install.bat。\n${bootNote}` : '正在启动…')
      : failed ? [player.fault || st.note, advice].filter(Boolean).join('\n\n')
      : on ? '正在缓冲…'
      : modelBusy ? model.detail
      : st.note || (jumping ? `正在跳转到 ${clock(player.goal)}…` : st.live ? `正在准备字幕，画面将延后约 ${Math.round(player.delay)} 秒` : '正在准备字幕…'));
    $('waitLog').hidden = !failed;
    $('waitUpdate').hidden = !failed || !st?.sites;
    if (failed && st?.hunt && !app.cli) app.lookCli().then(() => app.cli && refresh());
    $('waitFind').hidden = !failed || !st?.hunt || !signedIn();
    $('waitUpdate').classList.toggle('primary', $('waitFind').hidden);
    $('waitStop').hidden = !finding || !app.view?.finding?.busy;
    $('waitBar').style.width = `${(modelBusy && model.state === 'downloading' ? model.progress : player.warmup) * 100}%`;
  }

  const hold = $('hold'), lacking = app.view?.switching?.find(j => ['ear', 'pen'].includes(j.lacks));
  if (!hold.dataset.lost) {
    const text = player.blocked && video.muted ? '浏览器限制自动发声，点击画面开启声音' : on && st.state !== 'error' && st.note ? st.note : player.holding ? '等待字幕同步…' : on && lacking ? fetched(lacking) : '';
    hold.hidden = !text;
    if (hold.dataset.text !== text) {
      hold.dataset.text = text;
      hold.replaceChildren(text, ...(text && st.live && st.state === 'ended' ? [h('button', { class: 'link', type: 'button', style: 'margin-left:12px', onclick: () => open(again()) }, '重新连接')] : []));
    }
  }
  $('alert').hidden = !st?.problem || failed || !!st.export?.done;
  if (st?.problem) { $('alertText').textContent = st.problem; $('alertFix').hidden = !/Key|模型|引擎|余额|额度|显卡|显存|GPU/.test(st.problem); }

  if (st) {
    const key = st.sid + st.qualities.join();
    if (key !== qualityKey) {
      qualityKey = key;
      $('quality').replaceChildren(...['best', ...st.qualities].map(q => h('option', { value: q }, q === 'best' ? '最高清晰度' : q)));
      $('quality').value = st.qualities.includes(st.quality) ? st.quality : 'best';
    }
    $('quality').hidden = st.qualities.length < 2;
    $('mediaTitle').textContent = $('mediaTitle').title = st.title;
    document.title = files.busy ? `${files.share ?? 0}% 导出 · ${st.title}` : `${st.title} · LiveSub`;
  } else document.title = 'LiveSub 直播字幕';
}

/** How it goes on the web page. */
function showAway(st) {
  const there = onPage.port, behind = st?.live ? player.behind : null;
  $('away').querySelector('h1').textContent = there ? '原网页叠加播放中' : away ? '原网页已暂停' : '正在连接原网页…';
  const lines = there ? ['字幕已叠加至原网页，支持拖拽位置与滚轮缩放，右侧设置实时生效。', '请保持此标签页开启。切换播放位置仅对当前视频生效。', onPage.at?.trouble === 'forbidden' && st?.live ? '该页面限制音频捕获，无法对齐直播字幕，请切回播放器观看。'
    : st?.note || st?.problem || (behind !== null ? `画面延迟 ${Math.round(behind)} 秒${onPage.at?.lag ? `，字幕额外延迟 ${Math.round(onPage.at.lag)} 秒（网站限制画面缓冲）` : ''}` : '')] : [away || st?.note || ''];
  const text = lines.filter(Boolean).join('\n');
  if ($('awayText').textContent !== text) $('awayText').textContent = text;
  $('awayGo').hidden = !there;
  $('awayBack').hidden = !st && !last;
}

/** What an export waits for before its first line. */
function preparing() {
  const l = app.view?.lyrics;
  return panel.terms?.state === 'working' ? '正在提取节目背景…' : app.cfg?.songs === 'lyrics' && l?.busy ? `正在下载歌词：${l.done} / ${l.total} 首` : '准备中…';
}

/** Draws the bar: all of a recording whose length is known, otherwise what is at hand. */
function rail(t) {
  const st = player.status, whole = !st.live && st.duration > 0;
  const first = whole ? 0 : st.first, end = whole ? st.duration : Math.max(st.playable, st.live ? player.liveMoment ?? 0 : 0, st.first + 1), span = end - first;
  const at = x => Math.min(100, Math.max(0, (x - first) / span * 100));
  for (const [id, to] of [['railBuf', st.playable], ['railReady', Math.min(st.ready, st.playable)]]) {
    $(id).style.left = `${at(st.first)}%`;
    $(id).style.width = `${player.started ? Math.max(0, at(to) - at(st.first)) : 0}%`;
  }
  $('railPlayed').style.width = $('railHead').style.left = `${at(t)}%`;
  $('rail').setAttribute('aria-valuenow', Math.round(at(t)));
  $('rail').setAttribute('aria-valuetext', clock(t));
  $('clock').textContent = st.live ? clock(t) : `${clock(t)} / ${clock(end)}`;
  const live = $('live'), behind = player.behind;
  live.hidden = !st.live || st.state !== 'running' || behind === null;
  if (!live.hidden) {
    const synced = player.follow && !player.paused;
    live.classList.toggle('off', !synced);
    live.textContent = synced ? `直播 · 延迟 ${Math.round(behind)} 秒` : `落后 ${Math.round(behind)} 秒 · 回到直播`;
    live.title = synced ? '音画与字幕已同步' : '回到同步最新进度 (L)';
  }
  return { first, span };
}

let sentAt = 0, slowAt = 0;
let dragged = null;   // the time under the pointer while the bar is being dragged
function frame() {
  const now = performance.now(), t = player.time;
  subs.grace = player.fast ? 0.8 : 0;
  subs.tick(t);
  danmaku.tick(player.status?.aside || !player.started ? null : t);
  if (now - slowAt > 200) {
    slowAt = now;
    refresh();
    if ((player.started || player.jumping) && player.position !== null) rail(dragged ?? player.position);
    if (!$('panel').hidden) ({ engine: () => panel.showStatus(), sub: () => panel.showSongs() })[panel.tab]?.();
  }
  if (t !== null && !player.status?.aside && now - sentAt > 1000 && ws?.readyState === 1) {
    sentAt = now;
    ws.send(JSON.stringify({ type: 'playhead', sid: player.sid, epoch: player.epoch, t, stops: player.stops }));
  }
}
subs.onActive = cue => panel.mark(cue);
(function loop() { requestAnimationFrame(loop); frame(); })();   // in this order: one mistake must not end all subtitles
// Animation frames stop in hidden windows, but the server still needs to hear from us.
setInterval(() => { if (document.hidden) frame(); if (!player.started && ws?.readyState === 1) ws.send('{"type":"alive"}'); }, 1000);
player.addEventListener('state', refresh);

// ------------------------------------------------------------ controls

let idleTimer;
function wake() {
  stage.classList.remove('idle');
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => { if (player.started && !video.paused && !stage.querySelector('.controls:hover, :focus-visible')) stage.classList.add('idle'); }, 2600);
}
stage.addEventListener('pointermove', wake);
stage.addEventListener('pointerleave', () => { if (player.started && !video.paused) stage.classList.add('idle'); });
stage.addEventListener('focusin', wake);

function unblock() { if (player.blocked) { player.blocked = false; video.muted = false; refresh(); return true; } return false; }
let clickTimer;
video.addEventListener('click', () => { if (unblock()) return; clearTimeout(clickTimer); clickTimer = setTimeout(() => player.toggle(), 220); });
video.addEventListener('dblclick', () => { clearTimeout(clickTimer); fullscreen(); });
$('play').addEventListener('click', () => player.toggle());
$('live').addEventListener('click', () => player.goLive());
$('mute').addEventListener('click', () => { player.blocked = false; video.muted = !video.muted; refresh(); });
$('volume').addEventListener('input', e => { player.blocked = false; video.muted = false; video.volume = +e.target.value; setUi({ volume: video.volume }); refresh(); });
$('full').addEventListener('click', fullscreen);
$('subToggle').addEventListener('click', toggleSubs);
$('dmToggle').addEventListener('click', toggleDanmaku);
$('alertFix').addEventListener('click', () => { if (document.fullscreenElement) document.exitFullscreen(); togglePanel(true); panel.show('engine'); });
$('panelToggle').addEventListener('click', () => togglePanel($('panel').hidden));

function fullscreen() { document.fullscreenElement ? document.exitFullscreen() : stage.requestFullscreen().catch(() => {}); }
function toggleSubs() { setUi({ show: !subs.ui.show }); $('subToggle').setAttribute('aria-pressed', subs.ui.show); }
function toggleDanmaku() { setUi({ danmaku: !subs.ui.danmaku }); panel.syncUi(); }
function togglePanel(show, remember = true) {
  $('panel').hidden = !show;
  $('panelToggle').setAttribute('aria-expanded', show);
  app.onTab();
  if (remember) setUi({ panel: show });
}

const railTime = e => {
  const r = $('rail').getBoundingClientRect(), { first, span } = rail(dragged ?? player.position ?? 0);
  return { t: first + Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * span, x: e.clientX - r.left };
};
const point = e => {
  const { t, x } = railTime(e), tip = $('railTip'), width = $('rail').clientWidth;
  if (dragged !== null) rail(dragged = t);
  tip.hidden = false;
  tip.textContent = clock(t);
  const half = tip.offsetWidth / 2;
  tip.style.left = `${Math.min(width - half, Math.max(half, x))}px`;
};
$('rail').addEventListener('pointerdown', e => {
  if (e.button || !player.started && !player.jumping) return;
  $('rail').setPointerCapture(e.pointerId);
  dragged = 0;
  point(e);
});
$('rail').addEventListener('pointermove', e => { if (player.started || player.jumping) point(e); });
$('rail').addEventListener('pointerup', () => { if (dragged === null) return; const t = dragged; dragged = null; player.seek(t); });
$('rail').addEventListener('pointercancel', () => { dragged = null; });
$('rail').addEventListener('pointerleave', () => { $('railTip').hidden = true; });

document.addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input, textarea, select, dialog, [role=tab]')) return;
  const u = subs.ui, bump = p => { setUi(p); panel.syncUi(); };
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (key === ' ' && e.target.closest('button')) return;
  const run = {
    ' ': () => player.toggle(), k: () => player.toggle(), f: fullscreen, m: () => $('mute').click(), c: toggleSubs, d: toggleDanmaku, l: () => player.goLive(),
    ArrowLeft: () => player.seek((player.position ?? 0) - 5), ArrowRight: () => player.seek((player.position ?? 0) + 5),
    '+': () => bump({ size: Math.min(14, u.size + 0.5) }), '=': () => bump({ size: Math.min(14, u.size + 0.5) }), '-': () => bump({ size: Math.max(2, u.size - 0.5) }),
    ArrowUp: () => bump({ y: Math.max(0, u.y - 2) }), ArrowDown: () => bump({ y: Math.min(100, u.y + 2) }),
  }[key];
  if (run) { e.preventDefault(); wake(); run(); }
});

// Floating window that keeps the subtitles, unlike the browser's own picture-in-picture.
if ('documentPictureInPicture' in window) {
  $('pip').hidden = false;
  $('pip').addEventListener('click', async () => {
    if (documentPictureInPicture.window) { documentPictureInPicture.window.close(); return; }
    const w = await documentPictureInPicture.requestWindow({ width: 640, height: 360 });
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = new URL('style.css', location.href).href;
    const symbols = document.querySelector('body > svg').cloneNode(true);
    w.document.head.append(css);
    w.document.documentElement.lang = 'zh-CN';
    const home = stage.parentElement, next = stage.nextSibling;
    w.document.body.className = 'pip';
    w.document.body.append(symbols, stage);
    // Animation frames stop here as soon as the tab is covered, but not in the floating window.
    (function loop() { frame(); w.requestAnimationFrame(loop); })();
    w.addEventListener('pagehide', () => { home.insertBefore(stage, next); if (!player.paused) player.play(); });
    if (!player.paused) player.play();
  });
}

window.livesub = { player, subs, app };   // for troubleshooting in the console
loadAnew().then(under => under || connect());
