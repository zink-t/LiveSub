// Finds the line for the moment on screen, styles it, and lets the viewer drag it around.
// This is no module, as it also runs inside web pages, see overlay.js. The others take it from subtitles.js.

(() => {
  if (globalThis.livesubDraw) return;

  const UI_DEFAULTS = {
    show: true, mode: 'both', order: 'zh-first', marks: 'gaps', size: 6, srcRatio: 0.62, x: 50, y: 92, width: 84,
    srt: 'both', color: '#ffffff', srcColor: '#d9d9d9', edge: 'outline', bg: 0, font: 'hei', bold: true, offset: 0,
    songCard: true, danmaku: true, dmSize: 4, dmAlpha: 0.85, dmArea: 'half', dmSpeed: 'mid',
    volume: 0.8, panel: true, signIn: true,
  };

  const FONTS = {
    hei: '"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif',
    song: '"SimSun","Songti SC","Noto Serif SC",serif',
    kai: '"KaiTi","Kaiti SC","STKaiti",serif',
    deng: '"DengXian","Microsoft YaHei UI",sans-serif',
  };

  const CARD = 7;   // seconds that the name of a song stays up

  const SAMPLE = { zh: '字幕预览位置，支持直接拖拽', src: 'Drag me anywhere on the picture' };

  const words = window.Intl?.Segmenter ? new Intl.Segmenter('zh', { granularity: 'word' }) : null;
  const CLINGS = /^[的了着过吗呢吧啊呀哦嘛啦们地得\p{P}\p{S}]/u;     // never starts a new line
  const OPENS = /[「『“‘（《【\p{Ps}\p{Pi}]$/u;                        // never ends one

  /** Puts text into el so that long lines only wrap between words, not through the middle of one. */
  function setText(el, text, lang = 'zh-CN') {
    el.lang = lang;
    if (el.lang !== 'zh-CN' || !words || text.length < 8) { el.textContent = text; return; }
    const parts = [];
    for (const { segment } of words.segment(text)) {
      const last = parts.length - 1;
      if (last >= 0 && (CLINGS.test(segment) || OPENS.test(parts[last]) || /\d$/.test(parts[last]))) parts[last] += segment;
      else parts.push(segment);
    }
    el.replaceChildren(...parts.flatMap((p, i) => i ? [document.createElement('wbr'), p] : [p]));
  }

  /** Chinese as subtitles are written: a gap where there would be a comma or a full stop. Marks that carry a tone stay. */
  function withGaps(zh, gap = '\u2002') {
    return zh.replace(/[，。；]+(?=[」』”’）》]|$)/g, '').replace(/[，。；]+\s*/g, gap).replace(/、$/, '').trim();
  }

  class Subtitles {
    constructor(stage, box, onChange) {
      this.stage = stage;
      this.box = box;
      this.inner = box.firstElementChild;
      [this.zh, this.src] = this.inner.children;
      this.onChange = onChange;
      this.cues = [];
      this.byId = new Map();
      this.ui = { ...UI_DEFAULTS };
      this.preview = () => false;   // whether to show sample text while no line is up
      this.translated = true;
      this.grace = 0;   // seconds in which a line without a translation is not shown yet, because that is about to come
      this.shown = '';
      this.active = null;
      this.card = stage.querySelector('.card');   // tells what is being sung
      this.cards = [];          // the lines after which there is time for that
      this.picture = () => null;   // the video, to find the corner of its picture
      this.drag();
    }

    // ------------------------------------------------------------ data

    clear() { this.cues = []; this.cards = []; this.byId.clear(); this.active = this.up = null; this.render(null); this.announce(null); }

    /** `now` is the moment on screen. A line that comes after its time is noted, so that it still stays up long enough to be read. */
    add(list, now = null) {
      let sort = false;
      for (const c of list) {
        const old = this.byId.get(c.id), told = old?.card;
        if (now !== null && now > c.s && (c.zh || c.st !== 'wait') && !(old?.zh)) c.late = now - this.ui.offset - c.s;
        if (old) Object.assign(old, c);
        else {
          this.byId.set(c.id, c);
          sort ||= this.cues.length > 0 && this.cues[this.cues.length - 1].s > c.s;
          this.cues.push(c);
        }
        if (now !== null && c.card && !told && now - this.ui.offset > c.card.at[0]) (old ?? c).came = now - this.ui.offset;
      }
      if (sort) this.cues.sort((a, b) => a.s - b.s);
      if (list.some(c => 'card' in c)) this.cards = this.cues.filter(c => c.card);
      this.shown = null;   // redraw even if the same line is still up
    }

    /** Takes lines away that a later look at the same part has replaced. */
    remove(ids) {
      if (!ids?.length) return;
      for (const id of ids) this.byId.delete(id);
      this.cues = this.cues.filter(c => this.byId.has(c.id));
      this.cards = this.cards.filter(c => this.byId.has(c.id));
      this.shown = null;
    }

    static visible(c) { return !(c.st === 'done' && !c.zh && Subtitles.translating); }

    /** Seconds that it takes to read a line. */
    static reading(c) { return Math.min(6, 0.9 + (c.zh || c.src).length * 0.11); }

    /** Lines linger a little so short ones can be read. */
    static until(c) { return Math.min(Math.max(c.e + 0.35, c.s + Subtitles.reading(c)), c.e + 2.5); }

    /** The line on screen at time t. */
    at(t) {
      const list = this.cues;
      let lo = 0, hi = list.length;
      while (lo < hi) { const m = (lo + hi) >> 1; if (list[m].s <= t) lo = m + 1; else hi = m; }
      for (let i = lo - 1; i >= Math.max(0, lo - 4); i--) {
        const c = list[i];
        if (!Subtitles.visible(c)) continue;
        const read = Subtitles.reading(c), late = c.late > 0.3 && c.late < 6 ? c.s + c.late : 0;
        const until = Math.max(Subtitles.until(c), late && late + Math.min(read, 2.2));
        // A late line is not pushed off the screen at once by the next one.
        const before = list[i - 1];
        if (before?.late > 0.3 && before.late < 6 && Subtitles.visible(before) && t < before.s + before.late + Math.min(1.2, read)) return before;
        return t < until ? c : null;
      }
      return null;
    }

    tick(t) {
      let c = t === null ? null : this.at(t - this.ui.offset);
      if (c?.st === 'wait' && !c.zh && Subtitles.translating && t - this.ui.offset - c.s < this.grace) c = null;
      if (c !== this.active) { this.active = c; this.onActive?.(c); }
      this.render(c);
      this.announce(t === null ? null : t - this.ui.offset);
    }

    /** Names the song in the corner of the picture during its first interlude, the way television does. */
    announce(t) {
      const { card, ui } = this;
      if (!card) return;
      let c = null;
      if (t !== null && ui.show && ui.songCard) {
        c = this.cards.findLast(({ card: { at: [from, until] }, came = from }) => t >= came && t < Math.min(until, came + CARD));
        if (c) this.up = { name: c.card.name, from: c.came ?? c.card.at[0] };
        // Its line may be moved a little while it is up. Then it stays.
        else if (this.up && t >= this.up.from && t < this.up.from + CARD) c = this.cards.find(x => x.card.name === this.up.name && Math.abs(x.card.at[0] - this.up.from) < CARD && t < x.card.at[0] + CARD);
      }
      card.classList.toggle('on', !!c);
      if (!c) return;   // it fades out as it is
      // Where the picture itself is, between the black bars, and how large.
      const v = this.picture(), [W, H] = [v?.clientWidth || this.stage.clientWidth, v?.clientHeight || this.stage.clientHeight];
      const k = v?.videoWidth ? Math.min(W / v.videoWidth, H / v.videoHeight) : 0, [w, h] = k ? [v.videoWidth * k, v.videoHeight * k] : [W, H];
      for (const [name, px] of [['--px', (W - w) / 2], ['--py', (H - h) / 2], ['--pw', w], ['--u', Math.min(h, w * 0.8) / 100]]) card.style.setProperty(name, `${px.toFixed(2)}px`);
      const told = JSON.stringify(c.card);
      if (told === this.told) return;
      this.told = told;
      const { at, name, zh, 歌手: by, ...rest } = c.card, made = [];
      for (const [what, who] of Object.entries(rest)) {   // whoever did several things is named once
        const same = made.find(m => m[1] === who);
        if (same) same[0] += `・${what}`; else made.push([what, who]);
      }
      const line = (name, ...kids) => { const p = document.createElement('p'); p.className = name; p.append(...kids); return p; };
      const part = (text, tag = 'span') => { const e = document.createElement(tag); e.textContent = text; return e; };
      card.replaceChildren(
        line('name', part(name), ...(zh && zh !== name && ui.mode !== 'src' ? [part(zh, 'small')] : [])),
        ...(by ? [line('by', by)] : []),
        ...(made.length ? [line('made', ...made.map(([what, who]) => { const e = part('', 'span'); e.append(part(what, 'i'), who); return e; }))] : []));
      card.firstChild.lang = /[\u3040-\u30ff]/.test(name) ? 'ja' : '';
    }

    render(c) {
      let zh = '', src = '';
      const written = text => this.ui.mode === 'src' ? '' : this.ui.marks === 'gaps' ? withGaps(text ?? '') : text;
      if (this.ui.show && c) {
        // Until a translation arrives, or if it failed, the original is better than nothing.
        zh = written(c.zh);
        src = this.ui.mode === 'zh' && c.zh ? '' : c.src;
      } else if (this.ui.show && this.preview()) {
        zh = written(SAMPLE.zh);
        src = this.ui.mode === 'zh' ? '' : SAMPLE.src;
      }
      const key = zh + '\n' + src;
      if (key === this.shown) return;
      this.shown = key;
      setText(this.zh, zh);
      setText(this.src, src, /[\u3040-\u30ff]/.test(src) ? 'ja' : /[\uac00-\ud7af]/.test(src) ? 'ko' : 'zh-CN');
      this.src.style.fontSize = zh ? `${this.ui.srcRatio}em` : '1em';
      this.box.hidden = !zh && !src;
    }

    // ------------------------------------------------------------ look

    apply(ui) {
      this.ui = { ...UI_DEFAULTS, ...ui };
      const u = this.ui, s = this.inner.style;
      s.fontFamily = FONTS[u.font] ?? FONTS.hei;
      s.fontSize = `${u.size}cqh`;
      s.fontWeight = u.bold ? 700 : 400;
      s.maxWidth = `${u.width}%`;
      s.background = u.bg ? `rgb(0 0 0 / ${u.bg})` : 'none';
      this.zh.style.color = u.color;
      this.src.style.color = u.srcColor;
      this.zh.style.order = u.order === 'zh-first' ? 0 : 1;
      this.inner.style.display = 'flex';
      this.inner.style.flexDirection = u.order === 'zh-first' ? 'column' : 'column-reverse';
      for (const p of [this.zh, this.src]) {
        p.style.order = '';
        p.style.webkitTextStroke = u.edge === 'outline' ? '.13em #000' : '0';
        p.style.textShadow = u.edge === 'shadow' ? '0 .05em .16em #000, 0 0 .3em rgb(0 0 0 / .8)' : 'none';
      }
      this.place();
      this.shown = null;
    }

    /** Low subtitles grow upwards and high ones downwards, so extra lines never leave the picture. */
    place() {
      const { x, y } = this.ui, b = this.box.style;
      if (y > 50) { b.bottom = `max(${100 - y}%, var(--lift, 0px))`; b.top = 'auto'; } else { b.top = `${y}%`; b.bottom = 'auto'; }
      b.transform = `translateX(${x - 50}%)`;
    }

    drag() {
      let from = null;
      const el = this.inner, guide = this.stage.querySelector('.guide');
      el.addEventListener('pointerdown', e => {
        if (e.button) return;
        from = { px: e.clientX, py: e.clientY, x: this.ui.x, y: this.ui.y, moved: false };
        el.setPointerCapture(e.pointerId);
        e.preventDefault();
      });
      el.addEventListener('pointermove', e => {
        if (!from) return;
        const r = this.stage.getBoundingClientRect(), me = el.getBoundingClientRect();
        const dx = e.clientX - from.px, dy = e.clientY - from.py;
        if (!from.moved && Math.hypot(dx, dy) < 4) return;
        from.moved = true;
        el.classList.add('dragging');
        guide.classList.add('on');
        let x = from.x + dx / r.width * 100;
        const half = Math.min(50, me.width / r.width * 50);
        x = Math.min(100 - half, Math.max(half, x));
        if (Math.abs(x - 50) < 1.2) x = 50;      // snaps to the centre line
        // Crossing the middle switches the anchored edge; compensate so the text does not jump.
        const height = me.height / r.height * 100;
        let y = from.y + dy / r.height * 100;
        const wasLow = from.y > 50;
        const bottom = wasLow ? y : y + height, top = wasLow ? y - height : y;
        y = (top + bottom) / 2 > 50 ? Math.min(100, Math.max(bottom, 50.1)) : Math.max(0, Math.min(top, 50));
        this.ui.x = Math.round(x * 10) / 10;
        this.ui.y = Math.round(y * 10) / 10;
        this.place();
      });
      const end = () => {
        if (!from) return;
        const moved = from.moved;
        from = null;
        el.classList.remove('dragging');
        guide.classList.remove('on');
        if (moved) this.onChange({ x: this.ui.x, y: this.ui.y });
      };
      el.addEventListener('pointerup', end);
      el.addEventListener('pointercancel', end);
      el.addEventListener('dblclick', e => {
        e.stopPropagation();
        this.onChange({ x: UI_DEFAULTS.x, y: UI_DEFAULTS.y });
      });
      el.addEventListener('wheel', e => {
        e.preventDefault();
        const size = Math.min(14, Math.max(2, this.ui.size + (e.deltaY < 0 ? 0.25 : -0.25)));
        this.onChange({ size: Math.round(size * 100) / 100 });
      }, { passive: false });
    }
  }
  Subtitles.translating = true;

  globalThis.livesubDraw = { UI_DEFAULTS, FONTS, Subtitles, withGaps };
})();
