// What others wrote while they watched, moving over the picture. Where a message is follows from its time and that of the picture
// alone, so the messages stop, jump and hurry together with it.

const AREAS = { quarter: 0.25, half: 0.5, full: 0.94 };
const SPEEDS = { slow: 12, mid: 9, fast: 6 };   // seconds from one edge to the other
const STILL = 4;       // seconds that one stays up that does not move
const LINE = 1.45;     // height of a lane, in letters
const GAP = 1;         // between two in a lane, in letters
const PATIENCE = 2;    // seconds that one waits for a free lane before it is left out
const LATE = 3;        // and that it may come after its time
const KEEP = 12000;

export class Danmaku {
  /** `rate` tells how fast the picture runs, 0 while it stands. */
  constructor(layer, rate) {
    this.layer = layer;
    this.rate = rate;
    this.ui = {};
    this.clear();
  }

  clear() {
    this.items = [];      // by time
    this.done = null;     // up to where they were put on the screen
    this.clock = null;
    this.state = this.note = '';
    this.wipe();
  }

  wipe() {
    this.up = [];
    this.late = [];       // came after their time, each with the moment when they may start
    this.lanes = { move: [], still: [] };
    this.layer.replaceChildren();
  }

  apply(ui) {
    const { danmaku, dmSize, dmAlpha, dmArea, dmSpeed } = ui, was = this.ui;
    this.ui = { danmaku, dmSize, dmAlpha, dmArea, dmSpeed };
    this.layer.style.setProperty('--dm', dmSize);
    this.layer.style.opacity = dmAlpha;
    this.layer.hidden = !danmaku;
    if (['danmaku', 'dmSize', 'dmArea', 'dmSpeed'].some(k => was[k] !== this.ui[k])) this.again();
  }

  /** Lays out anew what should be up at this moment. */
  again() { this.wipe(); this.done = null; }

  take(m) {
    if (m.all) this.clear();
    this.state = m.state; this.note = m.note;
    if (!m.items.length) return;
    const now = this.clock;
    if (this.done !== null) this.late.push(...m.items.filter(x => x.t <= this.done && x.t > this.done - LATE).map(x => [x, now]));
    const last = this.items.at(-1);
    this.items.push(...m.items);
    if (last && m.items[0].t < last.t || m.items.some((x, i) => i && x.t < m.items[i - 1].t)) this.items.sort((a, b) => a.t - b.t);
    if (this.items.length > KEEP) this.items.splice(0, this.items.length - KEEP);
  }

  /** The moment on screen. The clock of a video moves in little jerks, which would be seen, so this one only follows it. */
  tick(time) {
    const real = performance.now(), passed = Math.min(0.1, (real - (this.at ?? real)) / 1000);
    this.at = real;
    if (time === null || !this.ui.danmaku || !this.items.length) { if (this.up.length) this.wipe(); this.done = null; this.clock = null; return; }
    const rate = this.rate(), guess = (this.clock ?? time) + passed * rate, off = time - guess;
    if (this.clock === null || Math.abs(off) > 0.4) {
      if (this.clock === null || off < 0 || off > 1.5) this.again();   // a jump
      this.clock = time;
    } else if (rate) this.clock = Math.max(this.clock, guess + off * 0.02);
    this.show(this.clock);
  }

  show(now) {
    const width = this.layer.clientWidth, height = this.layer.clientHeight;
    if (!width || !height) return;
    const em = height * this.ui.dmSize / 100, takes = SPEEDS[this.ui.dmSpeed] ?? SPEEDS.mid;
    if (this.shape !== `${width} ${height}`) { this.shape = `${width} ${height}`; this.wipe(); this.done = null; }
    const fresh = this.late;
    for (let i = this.find(this.done ?? now - takes); i < this.items.length && this.items[i].t <= now; i++) fresh.push([this.items[i], this.items[i].t]);
    this.late = [];
    this.done = now;
    if (fresh.length) this.put(fresh.slice(-200), now, { width, em, takes, rows: Math.max(1, Math.floor(height * (AREAS[this.ui.dmArea] ?? 0.5) / (em * LINE))) });
    this.up = this.up.filter(x => {
      if (now >= x.end) { x.el.remove(); return false; }
      if (!x.still) x.el.style.transform = `translate3d(${(width - (width + x.wide) * (now - x.start) / takes).toFixed(1)}px, ${x.y}px, 0)`;
      return true;
    });
  }

  /** The first that comes after this time. */
  find(t) {
    let a = 0, b = this.items.length;
    while (a < b) { const m = (a + b) >> 1; if (this.items[m].t > t) b = m; else a = m + 1; }
    return a;
  }

  put(fresh, now, { width, em, takes, rows }) {
    const drawn = fresh.map(([x, t]) => {
      const el = document.createElement('div');
      el.className = x.paid ? 'dm paid' : x.still ? 'dm still' : 'dm';
      if (x.paid) el.style.background = x.back;
      else if (x.color !== '#ffffff') { el.style.color = x.color; if (dark(x.color)) el.classList.add('dark'); }
      if (x.paid) { const b = document.createElement('b'); b.textContent = x.paid; el.append(b); }
      for (const p of x.text) {
        if (typeof p === 'string') { el.append(p); continue; }
        const img = document.createElement('img');
        img.referrerPolicy = 'no-referrer';
        img.alt = p.alt; img.src = p.url;
        el.append(img);
      }
      return { x, t, el };
    });
    this.layer.append(...drawn.map(d => d.el));
    const wide = drawn.map(d => d.el.offsetWidth);   // all at once, as this makes the browser lay out the page
    drawn.forEach(({ x, t, el }, i) => {
      const still = !!x.still, lanes = this.lanes[still ? 'still' : 'move'], lasts = still ? STILL : takes, w = wide[i];
      // When a lane is free: the one before is in completely, and will not be caught up with.
      const free = Array.from({ length: rows }, (_, k) => {
        const p = lanes[k];
        if (!p) return -Infinity;
        if (still) return p.end;
        const inside = p.start + takes * (p.wide + GAP * em) / (width + p.wide);
        return Math.max(inside, p.end - takes * width / (width + w));
      });
      let lane = free.findIndex(f => f <= t);
      if (lane < 0) lane = free.indexOf(Math.min(...free));
      const start = Math.max(t, free[lane]);
      if (start - t > PATIENCE || start + lasts <= now) { el.remove(); return; }
      const one = { el, still, start, end: start + lasts, wide: w, y: Math.round(lane * em * LINE + em * 0.3) };
      lanes[lane] = one;
      el.style.transform = still ? `translate3d(${Math.round((width - w) / 2)}px, ${one.y}px, 0)` : `translate3d(${width}px, ${one.y}px, 0)`;
      this.up.push(one);
    });
  }
}

const dark = c => { const n = parseInt(c.slice(1), 16); return (n >> 16) * 0.3 + (n >> 8 & 255) * 0.59 + (n & 255) * 0.11 < 60; };
