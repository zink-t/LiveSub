// The other end of the line to overlay.js: lets the web page go on playing by itself and sends it the subtitles to lay over its picture.
//
// Meanwhile this page is mostly hidden. Chrome lets the timers of hidden pages run once a minute at the least, so everything here answers
// to something that comes in: a word from the web page twice a second, or one from the backend.

import { api, tell } from './backend.js';

const ask = (cmd, tabId) => chrome.runtime.sendMessage({ cmd, tabId }).catch(() => null);
const BEYOND = 15;     // seconds that a recording may play beyond what has been read before reading goes on there
const ANSWER = 5e3;    // ms that the web page has for its first word
const RETURN = 20e3;   // ms that a page which is being loaded anew has to come back

/** What tells one video of a site from another. */
const video = href => { try { const u = new URL(href); return u.pathname + ['v', 'p', 'id'].map(k => u.searchParams.get(k) ?? '').join(); } catch { return href; } };

/** Whether two addresses lead to the same video. */
export const same = (a, b) => video(a) === video(b);

/** Why subtitles cannot be laid over a page after all, by what overlay.js calls it. */
const REFUSED = { forbidden: '该页面限制音频捕获', lost: '音频对齐失败', other: '原网页播放的内容不匹配' };

export class OnPage {
  /** app: { player, subs, setUi, translating(), hint(st), choosing(), picked(what) }. `changed` is called when what there is to say about it changes, `lost` when the page is gone,
   *  and `refused` with the reason when it plays, but the subtitles cannot follow it. */
  constructor(app, { changed, lost, refused }) {
    Object.assign(this, { app, changed, lost, refused, tab: null, port: null, at: null });
    chrome.tabs.onRemoved.addListener(id => { if (id === this.tab) this.gone(); });
    chrome.tabs.onUpdated.addListener((id, { status }) => { if (id === this.tab && !this.port && !this.entering && status === 'complete') this.back(); });
  }

  get on() { return this.tab !== null; }

  /** Turns to a tab. With `play` its video goes on from `t`, or simply goes on after `idle` seconds of rest. Returns whether there is a video. */
  async enter(tabId, { play = false, t = null, idle = 0 } = {}) {
    this.leave();
    this.stayAwake();
    this.tab = tabId;
    this.home = null;
    this.loads = undefined;
    this.entering = true;
    try {
      for (let i = 0; this.tab === tabId; i++) {
        if (await this.join({ play, t, idle })) return true;
        if (i > 3 || (await chrome.tabs.get(tabId).catch(() => null))?.status !== 'loading') break;
        await new Promise(r => setTimeout(r, 1000));
      }
    } finally { this.entering = false; }
    if (this.tab === tabId) this.leave();
    return false;
  }

  /** Chrome does not freeze a hidden page that holds a lock, and the subtitles come through this one. */
  stayAwake() {
    if (!this.awake) navigator.locks.request('livesub-page', { mode: 'shared' }, () => new Promise(r => { this.awake = r; })).catch(() => {});
  }

  async join(how) {
    const tab = this.tab, frameId = await ask('overlay', tab);
    if (frameId === null || this.tab !== tab) return false;
    this.css ??= await (await fetch('sub.css')).text();
    const port = this.port = chrome.tabs.connect(tab, { name: 'livesub', frameId });
    let answered;
    const answer = new Promise(r => { answered = r; setTimeout(r, ANSWER, false); });
    port.onMessage.addListener(m => { answered(true); if (this.port === port) this.hear(m); });
    port.onDisconnect.addListener(() => { answered(false); if (this.port === port) { this.port = null; this.leftAt = Date.now(); this.at = null; this.changed(); } });
    this.loads = undefined;   // it counts anew in every page
    this.say({ cmd: 'begin', css: this.css, ...how });
    this.all();
    if (await answer) return this.port === port;
    if (this.port === port) { this.port = null; port.disconnect(); }   // nothing is laid over the page
    return false;
  }

  leave() {
    this.port?.disconnect();
    this.awake?.();
    this.awake = null;
    this.port = this.tab = this.at = null;
    this.turning = false;
  }

  gone() {
    if (!this.on) return;
    this.leave();
    this.lost();
  }

  /** The page has been loaded anew. */
  async back() {
    const tab = await chrome.tabs.get(this.tab).catch(() => null);
    if (!tab || Date.now() - this.leftAt > RETURN || this.home && !same(tab.url, this.home)) { this.gone(); return; }
    for (let i = 0; i < 8 && this.on && !this.port; i++) {   // its player may take a while
      if (await this.join({})) return;
      await new Promise(r => setTimeout(r, 1500));
    }
    if (!this.port) this.gone();
  }

  say(m) { try { this.port?.postMessage(m); } catch { /* the page was just closed */ } }

  // ------------------------------------------------------------ to the page

  all() {
    this.ui();
    this.status();
    this.cues(this.app.subs.cues, [], true);
    this.pick();
  }

  pick() { this.say({ cmd: 'pick', m: this.app.choosing() }); }

  ui() { this.say({ cmd: 'ui', ui: this.app.subs.ui }); }

  cues(cues, gone, all = false) { this.say({ cmd: 'cues', cues, gone, all }); }

  status() {
    const { player } = this.app, st = player.status;
    if (!this.port || !st) return;
    const live = player.liveMoment;
    this.say({
      cmd: 'state', sid: st.sid, live: st.live, known: !['starting', 'error'].includes(st.state), running: st.state === 'running', duration: st.duration, ready: st.state === 'ended' ? 1e9 : st.ready,
      ahead: live === null ? null : live - Date.now() / 1000, delay: player.delay, grace: player.fast ? 0.8 : 0, translating: this.app.translating(), text: this.app.hint(st),
    });
  }

  // ------------------------------------------------------------ from the page

  async hear(m) {
    const { player } = this.app, st = player.status;
    if (m.cmd === 'ui') this.app.setUi(m.patch);
    else if (m.cmd === 'pick') this.app.picked(m.what);
    else if (m.cmd === 'find') {
      const t = await api('POST', '/api/align', { sid: st?.sid, sound: m.sound, patience: m.patience }).then(r => r.t, () => null);
      this.say({ cmd: 'found', id: m.id, t });
    } else if (m.cmd === 'at') {
      this.home ??= m.href;
      this.loads ??= m.loads;
      if (m.loads !== this.loads) {
        this.loads = m.loads;
        if (!same(m.href, this.home)) { this.gone(); return; }   // the next video, without loading a page
      }
      const before = this.at;
      this.at = m;
      player.elsewhere = m.t;
      if (before?.trouble !== m.trouble || (before?.t === null) !== (m.t === null)) this.changed();
      if (!st?.aside) return;
      if (m.t === null && REFUSED[m.trouble] && (st.live || m.trouble === 'other')) { this.refused(REFUSED[m.trouble]); return; }
      if (st.seekable && m.t !== null && this.beyond(m, st)) this.turn(m.t, st);
      else tell({ type: 'playhead', sid: st.sid, epoch: player.epoch, t: this.turning ? null : m.t, stops: 0 });
    }
  }

  /** Whether the viewer has gone where nothing was read. */
  beyond({ t, moved }, st) { return !this.turning && (t < st.first - 1 || t > st.playable + BEYOND || moved && t > st.playable) && t < st.duration - 1; }

  /** Has the backend go on reading a recording there. */
  async turn(t, { sid }) {
    this.turning = true;
    try {
      const { epoch } = await api('POST', '/api/seek', { sid, t });
      if (this.app.player.sid === sid) this.app.player.epoch = epoch;
    } catch { /* it is tried again with the next word from the page */ }
    this.turning = false;
  }
}
