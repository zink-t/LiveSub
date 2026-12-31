// Runs inside a web page that goes on playing by itself: lays the subtitles over its picture, tells where the picture is, and holds a
// live one back until its subtitles are there. onpage.js brings it here, together with draw.js and pick.js, and is at the other end of the line.
//
// The clock of the page is not that of the backend. In a recording both count from its beginning. For a live stream, and to be sure in
// a recording, some seconds of what the page plays are sent along, and the backend looks for them in the sound that it has read itself.

(() => {
  if (globalThis.livesubOverlay) return;   // it is here already, and only needs a new line
  globalThis.livesubOverlay = {};
  const { Subtitles } = globalThis.livesubDraw, Pick = globalThis.livesubPick;

  const RATE = 8000, SAMPLES = 32768;   // of the sound that is compared: four seconds
  const EARLY = 0.3;     // seconds that a live picture may be too soon
  const GENTLY = 0.8;    // up to this much is made up for by playing a little slower
  const REFUSALS = 2;    // so often a site may jump back to its own place at once, or HOLDS times in WITHIN ms, before that is accepted
  const HOLDS = 6;
  const LOST = 4;        // times that the sound of a live stream is not found, a quarter of a minute each, before that is given up
  const OTHER = 120;     // seconds that the page may play something else before the programme, such as advertisements
  const WITHIN = 240e3;
  const SURE = 2;        // a moment further away than that from where it was has to be found twice, as jingles are heard more than once
  const NEAR = 30;       // seconds that the clock of a recording can be off at the most, such as for an opening that was cut away
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const now = () => performance.now();

  const CSS = `
    * { box-sizing: border-box; } p { margin: 0; }
    .stage { position: absolute; inset: 0; container-type: size; font: 14px/1.55 "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; }
    .stage.up .sub { --lift: 64px; }
    .say { position: absolute; top: 12px; left: 12px; max-width: 70%; padding: 4px 11px; border-radius: 6px; background: rgb(13 15 17 / .82); color: #e9e6df; font-size: 13px; }
    [hidden] { display: none !important; }`;

  function el(tag, name, ...kids) {
    const e = document.createElement(tag);
    if (name) e.className = name;
    e.append(...kids);
    return e;
  }

  /** The videos of the page, the one that is watched first. */
  function videos() {
    const all = [];
    const walk = root => {
      for (const e of root.querySelectorAll('*')) {
        if (e instanceof HTMLVideoElement) all.push(e);
        if (e.shadowRoot) walk(e.shadowRoot);
      }
    };
    walk(document);
    const area = v => v.clientWidth * v.clientHeight, busy = v => !v.paused && !v.ended && v.readyState > 2;
    return all.filter(area).sort((a, b) => busy(b) - busy(a) || area(b) - area(a));
  }

  /** The last four seconds that a video has played, and where it was at their end. Throws a word for what is in the way. */
  async function listen(video, changes) {
    const before = changes();
    let stream, ctx;
    try { stream = video.captureStream(); } catch { throw 'forbidden'; }
    try {
      for (const t of stream.getVideoTracks()) t.stop();
      const [track] = stream.getAudioTracks();
      if (!track) throw 'forbidden';
      ctx = new AudioContext({ sampleRate: RATE });
      if (ctx.state !== 'running') await Promise.race([ctx.resume(), wait(600)]);
      if (ctx.state !== 'running') throw 'blocked';   // until the first click into the page
      const ear = ctx.createAnalyser(), sound = new Float32Array(SAMPLES);
      ear.fftSize = SAMPLES;
      ctx.createMediaStreamSource(new MediaStream([track])).connect(ear);
      await wait(SAMPLES / RATE * 1000 + 250);
      const at = video.currentTime;
      ear.getFloatTimeDomainData(sound);
      if (changes() !== before || video.paused) throw 'moved';
      const peak = sound.reduce((a, x) => Math.max(a, Math.abs(x)), 0);
      if (peak < 1e-4) throw 'quiet';
      const bytes = new Uint8Array(Int16Array.from(sound, x => x / peak * 32000).buffer);
      let text = '';
      for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192));
      return { sound: btoa(text), at };
    } finally {
      for (const t of stream.getTracks()) t.stop();
      ctx?.close();
    }
  }

  class Overlay {
    constructor(port) {
      this.port = port;
      this.st = null;         // how the backend is
      this.shift = null;      // what turns the clock of the page into the time of the subtitles
      this.lag = 0;           // seconds that the subtitles come late, where the site does not let its picture wait
      this.changes = 0;       // counts what interrupts the sound
      this.loads = 0;         // and how often the video was loaded anew
      this.moved = false;     // the picture has jumped since the last word about it
      this.fails = 0;
      this.found = 0;
      this.listenAt = 0;
      this.heldAt = -1e9;
      this.heldBy = 0;
      this.refused = 0;
      this.late = false;      // it was paused for a while by us, and may catch up
      this.holds = [];
      this.trouble = '';
      this.rumour = NaN;      // where the picture may be instead
      this.asked = new Map();
      this.build();
      this.watch(videos()[0] ?? null);
      port.onMessage.addListener(m => this.hear(m));
      port.onDisconnect.addListener(() => this.end());
      this.timer = setInterval(() => this.step(), 250);
      const loop = () => { if (this.over) return; requestAnimationFrame(loop); this.frame(); };
      loop();
      this.tell();   // so that the other end knows that it works
    }

    build() {
      const box = el('div', 'sub', el('div', 'sub-inner', el('p', 'zh'), el('p', 'src')));
      box.hidden = true;
      this.note = el('div', 'say');
      this.note.hidden = true;
      this.stage = el('div', 'stage', el('div', 'card'), box, el('div', 'guide', el('i', 'v')), this.note);
      this.host = el('div');
      this.sheet = new CSSStyleSheet();
      const root = this.host.attachShadow({ mode: 'closed' });
      root.adoptedStyleSheets = [this.sheet];
      root.append(this.stage);
      this.pick = new Pick(this.stage, what => this.port.postMessage({ cmd: 'pick', what }), () => this.video && !this.video.paused);
      const look = { all: 'initial', position: 'fixed', inset: 'auto', margin: '0', padding: '0', border: '0', background: 'none', overflow: 'visible', 'pointer-events': 'none', 'z-index': '2147483647' };
      for (const [k, v] of Object.entries(look)) this.host.style.setProperty(k, v, 'important');
      this.host.popover = 'manual';   // so that it lies above everything, also in full screen
      document.documentElement.append(this.host);
      this.subs = new Subtitles(this.stage, box, patch => { this.subs.apply({ ...this.subs.ui, ...patch }); this.port.postMessage({ cmd: 'ui', patch }); });
      this.subs.picture = () => this.video;
      this.raise = () => { try { this.host.hidePopover(); } catch { /* was not shown */ } try { this.host.showPopover(); } catch { /* the page is being left */ } };
      this.raise();
      document.addEventListener('fullscreenchange', this.raise);
      this.stir = e => {
        const r = this.video?.getBoundingClientRect();
        if (!r || e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) return;
        this.stage.classList.add('up');   // the controls of the site come up below
        clearTimeout(this.calm);
        this.calm = setTimeout(() => this.stage.classList.remove('up'), 2600);
      };
      document.addEventListener('pointermove', this.stir, { capture: true, passive: true });
    }

    end() {
      this.over = true;
      clearInterval(this.timer);
      clearTimeout(this.calm);
      this.goOn();
      this.watch(null);
      this.pick.end();
      document.removeEventListener('fullscreenchange', this.raise);
      document.removeEventListener('pointermove', this.stir, { capture: true });
      this.host.remove();
    }

    // ------------------------------------------------------------ the video of the page

    watch(video) {
      if (this.video === video) return;
      this.slower(false);
      this.watching?.abort();
      this.video = video;
      this.shift = this.st && !this.st.live ? 0 : null;
      if (!video) return;
      this.watching = new AbortController();
      const on = (names, fn) => { for (const n of names) video.addEventListener(n, fn, { signal: this.watching.signal }); };
      on(['seeking', 'emptied', 'pause', 'waiting', 'ratechange'], () => { this.changes++; });
      on(['seeking'], () => { this.moved = true; this.listenAt = Math.min(this.listenAt, now() + 1500); });
      on(['emptied'], () => { this.loads++; this.moved = true; this.found = 0; if (this.st?.live) this.shift = null; this.listenAt = 0; });
      on(['play'], () => { if (this.waiting) { clearTimeout(this.waiting); this.waiting = 0; } });   // the viewer does not want to wait
    }

    /** Whether it shows the recording that the subtitles belong to, and not an advertisement. */
    get fits() { return this.match(this.video); }

    match(v) {
      const want = this.st?.live ? 0 : this.st?.duration, has = v?.duration;
      return !want || !Number.isFinite(has) || Math.abs(has - want) < Math.max(3, want * 0.01);
    }

    /** The moment of the programme that is on screen, if it is known. */
    get time() { return this.video && this.shift !== null && this.fits ? this.video.currentTime + this.shift : null; }

    // ------------------------------------------------------------ the line

    hear(m) {
      if (m.cmd === 'begin') {
        this.sheet.replaceSync(CSS + m.css);
        this.goal = m.play ? { t: m.t, idle: m.idle } : null;
      } else if (m.cmd === 'ui') this.subs.apply(m.ui);
      else if (m.cmd === 'pick') this.pick.take(m.m);
      else if (m.cmd === 'state') {
        const fresh = this.st?.sid !== m.sid || this.st.live !== m.live;   // which it is only shows once the stream has been found
        this.st = m;
        Subtitles.translating = m.translating;
        this.subs.grace = m.grace;
        if (fresh) {
          Object.assign(this, { shift: m.live ? null : 0, lag: 0, fails: 0, found: 0, listenAt: 0, holds: [], heldBy: 0, refused: 0, once: false, oddFor: 0 });
          this.listenAt = m.live ? 0 : now() + 4000;
        }
        if (this.goal && m.known) this.start(this.goal);
      } else if (m.cmd === 'cues') {
        if (m.all) this.subs.clear();
        this.subs.remove(m.gone);
        this.subs.add(m.cues, m.all ? null : this.shown);
      } else if (m.cmd === 'found') { this.asked.get(m.id)?.(m.t); this.asked.delete(m.id); }
    }

    /** Goes on where the viewer was in the player. */
    start({ t, idle }) {
      this.goal = null;
      if (!this.video) return;
      if (t !== null && !this.st.live && this.fits) this.video.currentTime = t;
      this.late = this.st.live;
      if (this.late && idle > 5) this.hurry(idle);   // or else it would play what the backend has never read
      this.video.play().catch(() => {});   // then the viewer has to
    }

    tell() {
      const v = this.video, t = this.time;
      this.port.postMessage({ cmd: 'at', t, playing: !!v && !v.paused, moved: this.moved && !v?.seeking, href: location.href, loads: this.loads, lag: this.lag, trouble: this.trouble || this.hopeless() });
      if (!v?.seeking) this.moved = false;
    }

    /** What is wrong for good: it was never found out where the picture is, although it plays. An advertisement is over before that. */
    hopeless() {
      const v = this.video, st = this.st;
      if (this.time !== null) this.once = true;
      if (this.once || !st?.known || !st.running || !v || v.paused) { this.oddFor = 0; return ''; }
      if (this.fits) this.oddFor = 0;
      else if ((this.oddFor = (this.oddFor || 0) + 0.5) >= OTHER) return 'other';
      return st.live && this.fails >= LOST ? 'lost' : '';
    }

    // ------------------------------------------------------------ which moment it is

    async align() {
      const v = this.video, st = this.st;
      if (this.listening || !v || v.paused || v.seeking || v.readyState < 3 || this.waiting || !st?.known || !this.fits || Math.abs(v.playbackRate - 1) > 0.1 || this.slowed || now() < this.listenAt) return;
      this.listening = true;
      if (v.playbackRate !== 1) v.playbackRate = 1;   // some sites hurry a little now and then, which changes the waves
      const loads = this.loads;
      try {
        const { sound, at } = await listen(v, () => this.changes);
        if (this.over) return;
        if (this.trouble) this.trouble = '';
        this.shut = 0;
        const id = this.asks = (this.asks ?? 0) + 1;
        const t = await new Promise(done => { this.asked.set(id, done); this.port.postMessage({ cmd: 'find', id, sound, patience: st.live && this.shift === null ? 12 : 3 }); });
        if (this.loads !== loads || this.video !== v || this.over) return;
        if (t === null) { this.fails++; this.found = 0; this.listenAt = now() + (st.live ? 800 : 20e3); return; }
        const shift = t - at, off = this.shift === null ? Infinity : Math.abs(shift - this.shift);
        this.fails = 0;
        if (off > SURE && this.shift !== null && !(Math.abs(shift - this.rumour) < 0.3)) { this.rumour = shift; this.listenAt = now() + 1000; return; }
        if (off > NEAR && !st.live) { this.listenAt = now() + 60e3; return; }
        // Both clocks are read a little unevenly, so small differences are evened out.
        if (off > 0.15) { this.shift = shift; this.found = 1; } else { this.shift += (shift - this.shift) / 3; this.found++; }
        this.listenAt = now() + [5e3, 10e3, 30e3, 60e3][Math.min(this.found, 3)] * (st.live ? 1 : 5);
      } catch (e) {
        if (typeof e !== 'string') throw e;
        this.shut = e === 'forbidden' ? (this.shut || 0) + 1 : 0;   // once may be because the page is only just starting
        this.trouble = this.shut > 1 || e === 'blocked' ? e : '';
        this.listenAt = now() + { forbidden: this.shut > 1 ? 15e3 : 2000, blocked: 1000, quiet: 2000, moved: 300 }[e];
      } finally { this.listening = false; }
    }

    /** The page plays something else for the moment, such as an advertisement in a live stream. */
    get elsewhere() { return this.fails > 3; }

    // ------------------------------------------------------------ holding a live picture back

    slower(on) {
      if (on === !!this.slowed || !this.video) return;
      this.slowed = on;
      this.video.playbackRate = on ? 0.95 : 1;
    }

    keepBack() {
      const v = this.video, st = this.st, t = this.time;
      if (t === null || v.paused || v.seeking || this.waiting || !st.running || st.ahead === null || this.elsewhere) { this.slower(false); return; }
      const early = t - (Date.now() / 1000 + st.ahead - st.delay);   // seconds that the picture is ahead of where its subtitles are there in time
      if (this.lag) { if (Math.abs(early - this.lag) > 0.5) this.lag = Math.max(0, early); return; }
      if (this.late) { this.late = false; if (early < -2) { this.hurry(-early); return; } }
      if (early < EARLY && !this.slowed || early < 0.05) { this.slower(false); return; }
      if (early < GENTLY) { this.slower(true); return; }
      this.slower(false);
      const since = now() - this.heldAt;
      if (since < 2500) return;
      if (this.heldBy) this.refused = since < 12e3 && early > this.heldBy / 2 ? this.refused + 1 : 0;
      this.heldAt = now();
      this.holds = [...this.holds.filter(x => now() - x < WITHIN), now()];
      if (this.refused >= REFUSALS || this.holds.length > HOLDS) { this.lag = early; return; }
      this.heldBy = early;
      this.hold(early);
    }

    /** Lets the picture be that many seconds later: by going back in what the page has at hand, or else by waiting. */
    hold(by) {
      const v = this.video, b = v.buffered, to = v.currentTime - by;
      for (let i = 0; i < b.length; i++) if (b.start(i) + 0.3 <= to && b.end(i) >= v.currentTime - 0.1) { v.currentTime = to; return; }
      v.pause();
      this.waitUntil = now() + by * 1000;
      this.waiting = setTimeout(() => this.goOn(), by * 1000);
    }

    /** Goes forward, as far as the page has something there. */
    hurry(by) {
      const v = this.video, s = v.seekable, end = s.length ? s.end(s.length - 1) - 1 : 0;
      if (end > v.currentTime + 1) v.currentTime = Math.min(v.currentTime + by, end);
    }

    goOn() {
      this.slower(false);
      if (!this.waiting) return;
      clearTimeout(this.waiting);
      this.waiting = 0;
      this.video?.play().catch(() => {});
    }

    // ------------------------------------------------------------ all the time

    step() {
      const v = this.video, there = v?.isConnected && v.clientWidth > 0;
      if (!there || !this.fits) { const all = videos(); this.watch(all.find(x => this.match(x)) ?? (there ? v : all[0] ?? null)); }
      if (this.st?.live) this.keepBack();
      this.align().catch(e => console.warn('LiveSub', e));
      if (this.odd = !this.odd) this.tell();
      this.say();
    }

    /** What the viewer has to know at the moment. */
    say() {
      const st = this.st, t = this.shown;
      const text = !st ? '' : !this.video ? '当前页面未检测到视频' : st.text ? st.text
        : this.waiting ? `画面同步等待中（剩余 ${Math.max(1, Math.ceil((this.waitUntil - now()) / 1000))} 秒）`
        : this.video.paused || !st.running ? ''
        : !this.fits ? '' : st.live && this.trouble === 'blocked' ? '请点击页面任意位置以启用音频对齐'
        : st.live && this.trouble === 'forbidden' && this.shift === null ? '该页面限制音频捕获，无法对齐字幕，正在切换至播放器…'
        : st.live && this.shift === null ? this.fails > 2 ? '音频对齐失败，正在重试（请确保画面处于直播最新进度且非广告）' : '正在对齐字幕…'
        : st.live && this.elsewhere ? '检测到非正片内容，字幕已暂停'
        : t !== null && t > st.ready + 0.5 ? '正在准备字幕…' : '';
      if (this.note.textContent !== text) this.note.textContent = text;
      this.note.hidden = !text;
    }

    /** The moment whose subtitles are up. */
    get shown() { const t = this.time; return t === null || this.st?.live && this.elsewhere ? null : t - this.lag; }

    frame() {
      const r = this.video?.getBoundingClientRect(), s = this.host.style;
      const place = r && r.width > 160 && r.height > 90 ? [r.left, r.top, r.width, r.height].map(x => `${Math.round(x)}px`) : null;
      if (`${place}` !== this.place) {
        this.place = `${place}`;
        s.setProperty('visibility', place ? 'visible' : 'hidden', 'important');
        if (place) ['left', 'top', 'width', 'height'].forEach((k, i) => s.setProperty(k, place[i], 'important'));
      }
      if (this.st) this.subs.tick(this.shown);
    }
  }

  let last = null;
  chrome.runtime.onConnect.addListener(port => {
    if (port.name !== 'livesub') return;
    last?.end();
    last = globalThis.livesubOverlay.last = new Overlay(port);   // for troubleshooting in the console
  });
})();
