// Asks in the corner of the picture which knowledge file a programme is to be watched with, and says afterwards which one it is.
// This is no module, as it also runs inside web pages, see overlay.js.

(() => {
  if (globalThis.livesubPick) return;

  const WAIT = 15;   // seconds of the picture until the question goes away by itself
  const TOLD = 7;    // seconds that the line stays up. After that it only comes with the controls

  function el(tag, props, ...kids) {
    const e = Object.assign(document.createElement(tag), props);
    e.append(...kids.filter(x => x !== null && x !== undefined && x !== false));
    return e;
  }

  class Pick {
    /** `send` gets what the viewer wants: { pick: name, keep }, { make: topic, keep } or { later: true }. `playing` says whether they can be watching. */
    constructor(stage, send, playing) {
      Object.assign(this, { send, playing, m: null, open: false, left: 0 });
      this.box = el('div', { className: 'kb', hidden: true });
      this.line = el('div', { className: 'kb-line', hidden: true });
      for (const e of [this.box, this.line]) for (const n of ['click', 'dblclick', 'pointerdown', 'mousedown', 'keydown', 'paste']) e.addEventListener(n, x => x.stopPropagation());
      this.box.setAttribute('role', 'group');
      this.box.setAttribute('aria-label', '选择知识库');
      stage.append(this.line, this.box);
      this.timer = setInterval(() => this.count(), 250);
      // Letters that are typed here are no shortcuts of the page around, which may listen before the field does. They get into it all the same.
      this.mine = e => {
        if (!this.field || this.box.getRootNode().activeElement !== this.field) return;
        e.stopImmediatePropagation();
        if (e.type === 'keydown' && e.key === 'Escape' && !e.isComposing) { e.preventDefault(); this.back(); }
      };
      for (const n of ['keydown', 'keypress', 'keyup']) window.addEventListener(n, this.mine, true);
    }

    end() { clearInterval(this.timer); clearTimeout(this.fading); for (const n of ['keydown', 'keypress', 'keyup']) window.removeEventListener(n, this.mine, true); this.box.remove(); this.line.remove(); }

    /** m: { sid, choice, topics, making, failed }, or null while there is nothing to choose for. */
    take(m) {
      const before = this.m;
      if (JSON.stringify(m) === JSON.stringify(before)) return;
      this.m = m;
      if (m?.sid !== before?.sid) { this.open = this.asked = false; this.field = null; }
      if (!m) { this.box.hidden = this.line.hidden = true; return; }
      if (m.choice.ask && !this.asked) Object.assign(this, { asked: true, open: 'asked', left: WAIT, keep: m.choice.kept });
      else if (!m.choice.ask && this.open === 'asked') { this.open = false; this.field = null; }   // it was answered elsewhere
      this.draw();
      if (this.told !== `${m.sid} ${this.used} ${m.making} ${m.failed}`) this.tell();
    }

    /** The file that is in use. */
    get used() { const c = this.m.choice; return c.by ? c.name : c.sure ? c.likely : ''; }

    tell() {
      this.told = `${this.m.sid} ${this.used} ${this.m.making} ${this.m.failed}`;
      this.line.classList.toggle('fresh', true);
      clearTimeout(this.fading);
      this.fading = setTimeout(() => this.line.classList.remove('fresh'), TOLD * 1000);
    }

    draw() {
      if (this.open && this.field) return;   // somebody is typing
      const { m, open } = this, c = m.choice, used = this.used;
      this.box.hidden = !open;
      this.line.hidden = !!open || !m.topics.length && !used && !m.making && !m.failed;
      this.line.replaceChildren(el('span', {}, m.making ? '正在生成知识库，完成后自动启用' : m.failed ? `知识库生成失败：${m.failed}` : used ? `当前知识库：${used}` : '未启用知识库'),
        el('button', { type: 'button', onclick: () => { this.open = 'called'; this.keep = c.kept; this.draw(); this.box.querySelector('button')?.focus({ preventScroll: true }); } }, used ? '更换' : '选择'));
      if (!open) return;
      const first = c.by ? c.name : c.likely, none = c.by && !c.name;
      const names = [...m.topics.map(t => t.name)].sort((a, b) => (b === first) - (a === first));
      const row = (text, what, on, why) => el('button', { type: 'button', className: on ? 'on' : '', onclick: () => this.choose(what) }, el('span', {}, text), why && el('small', {}, why));
      const tick = el('input', { type: 'checkbox', checked: this.keep, onchange: () => { this.keep = tick.checked; } });
      this.after = el('p', { className: 'kb-after' });
      this.box.replaceChildren(
        el('div', { className: 'kb-head' }, el('b', {}, '为当前节目选择知识库'), el('button', { type: 'button', className: 'kb-x', ariaLabel: '收起', title: '收起', onclick: () => this.close() }, '×')),
        el('div', { className: 'kb-rows' }, ...names.map(n => row(n, { pick: n }, n === first, n !== first ? '' : c.by ? '当前' : c.last ? '上次选择' : c.sure ? '标题匹配' : '可能匹配')),
          row('不使用', { pick: 'off' }, none, none ? '当前' : ''),
          !m.making && el('button', { type: 'button', onclick: () => this.write() }, '无合适项，填写关键词生成')),
        c.channel ? el('label', {}, tick, '记住此频道的选择（不勾选则每次询问）') : '',
        this.after);
      this.say();
    }

    /** Asks what the new file is to be about. The page itself does not say it well enough. */
    write() {
      this.field = el('input', { type: 'text', className: 'kb-field', maxLength: 200, placeholder: '作品、团体或主播名', ariaLabel: '关键词' });
      this.box.replaceChildren(
        el('div', { className: 'kb-head' }, el('b', {}, '填写关键词生成知识库'), el('button', { type: 'button', className: 'kb-x', ariaLabel: '收起', title: '收起', onclick: () => this.close() }, '×')),
        el('form', { onsubmit: e => { e.preventDefault(); const make = this.field.value.trim(); if (make) this.choose({ make }); else this.field.focus(); } }, this.field,
          el('div', { className: 'kb-end' }, el('button', { type: 'button', onclick: () => this.back() }, '返回'), el('button', { type: 'submit', className: 'go' }, '开始生成'))));
      this.field.focus({ preventScroll: true });
    }

    back() {
      this.field = null;
      this.draw();
      this.box.querySelector('button')?.focus({ preventScroll: true });
    }

    say() {
      const c = this.m.choice;
      this.after.hidden = this.open !== 'asked';
      if (!this.after.hidden) this.after.textContent = `${Math.max(1, Math.ceil(this.left))} 秒后自动收起，${c.sure ? `默认使用“${c.likely}”` : '默认不使用'}`;
    }

    count() {
      if (this.open !== 'asked' || this.field || !this.m || !this.playing() || this.box.matches(':hover, :focus-within')) return;
      this.left -= 0.25;
      if (this.left <= 0) this.close();
      else this.say();
    }

    close() {
      if (this.open === 'asked') this.send({ later: true });
      this.open = false;
      this.field = null;
      this.draw();
      this.tell();
    }

    choose(what) {
      this.send({ ...what, keep: this.m.choice.channel ? this.keep : false });
      this.open = false;
      this.field = null;
      this.draw();
    }
  }

  globalThis.livesubPick = Pick;
})();
