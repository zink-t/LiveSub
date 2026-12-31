// Video files from this computer: dropping or choosing one, handing it to the backend, and making an SRT for all of it.

import { NAMES, choice, h, translator } from './panel.js';
import { careful, rate } from './picks.js';
import { toSrt } from './subtitles.js';

const KINDS = /\.(mp4|m4v|mkv|webm|mov|avi|flv|ts|m2ts|mts|wmv|mpe?g|vob|3gp|rmvb|rm|ogv|mp3|m4a|aac|flac|wav|ogg|opus|wma)$/i;
export const ACCEPT = 'video/*,audio/*,.mkv,.flv,.ts,.m2ts,.mts,.rmvb,.rm,.vob';
const usable = f => f.size > 0 && (/^(video|audio)\//.test(f.type) || KINDS.test(f.name));

// ------------------------------------------------------------ what the backend reads

const held = new Map();   // id -> File

/** Keeps a file for the backend and returns what stands for it there. The same file has the same id when it comes again. */
function hold(file) {
  const id = `${file.name}|${file.size}|${file.lastModified}`;
  held.set(id, file);
  return { id, name: file.name, size: file.size };
}
export const has = file => held.has(file?.id);

/** Chrome tells nobody where a file is, so the backend gets it from this page, one piece after the other. */
export async function hand(ws, { file, reader, piece, from, to }) {
  if (!held.has(file)) return;   // another player page may have it
  try {
    const bytes = new Uint8Array(await held.get(file).slice(from, to).arrayBuffer()), out = new Uint8Array(8 + bytes.length), head = new DataView(out.buffer);
    head.setUint32(0, reader);
    head.setUint32(4, piece);
    out.set(bytes, 8);
    ws.send(out);
  } catch {   // moved, changed or deleted
    held.delete(file);
    ws.send(JSON.stringify({ type: 'unread', reader }));
  }
}

// ------------------------------------------------------------ what the viewer sees

const about = s => s < 60 ? '不足 1 分钟' : s < 3570 ? `约 ${Math.round(s / 60)} 分钟` : `约 ${Math.floor((s + 30) / 3600)} 小时 ${Math.floor((s + 30) / 60) % 60} 分钟`;
const KIND = { both: '双语', zh: '仅中文' };

export class Files {
  /** `open` opens something, `again` tells what is open, `$` finds the parts of the page. */
  constructor(app, $, { open, again, fetched, settings }) {
    Object.assign(this, { app, $, open, again, fetched, settings });
    this.saved = JSON.parse(sessionStorage.getItem('saved') ?? '{}');   // by session, under which name and in which kind. Reloading does not save again
    this.watchDrops();
    $('fileButton').addEventListener('click', () => $('file').click());
    $('file').accept = ACCEPT;
    $('file').addEventListener('change', e => { const [f] = e.target.files; e.target.value = ''; if (f) this.offer(f); });
    window.addEventListener('beforeunload', e => { if (this.busy) e.preventDefault(); });
  }

  get status() { return this.app.player.status; }
  /** Whether subtitles are being made for all of a video. */
  get busy() { const st = this.status; return !!st?.export && !st.export.done && st.state !== 'error'; }
  get mode() { return translator(this.app.cfg) === 'none' ? 'src' : this.app.subs.ui.srt === 'zh' ? 'zh' : 'both'; }

  watchDrops() {
    const zones = this.$('drop'), files = e => e.dataTransfer?.types.includes('Files');
    const show = on => { zones.hidden = !on; };
    const point = e => { const at = e.target.closest?.('[data-do]'); for (const z of zones.children) z.classList.toggle('on', z === at); return at; };
    window.addEventListener('dragenter', e => { if (files(e) && !document.querySelector('dialog[open]')) show(true); });
    window.addEventListener('dragleave', e => { if (!e.relatedTarget) show(false); });
    window.addEventListener('dragover', e => {
      if (!files(e)) return;
      e.preventDefault();   // otherwise Chrome leaves this page and opens the file
      e.dataTransfer.dropEffect = zones.hidden ? 'none' : 'copy';
      point(e);
    });
    window.addEventListener('drop', e => {
      if (!files(e)) return;
      e.preventDefault();
      if (zones.hidden) return;
      const at = point(e);
      show(false);
      const all = [...e.dataTransfer.files], f = all.find(usable);
      if (!f) this.app.toast('不支持的文件格式');
      else if (at?.dataset.do === 'save') this.ask(f);
      else this.play(f);
      if (f && all.length > 1) this.app.toast(`一次仅支持单个文件，已打开“${f.name}”`);
    });
  }

  dialog(...content) {
    const box = this.$('fetch');
    return new Promise(done => {
      const pick = value => () => { box.returnValue = value; box.close(); };
      box.returnValue = '';
      box.replaceChildren(...content.flat().map(x => typeof x === 'function' ? x(pick) : x).filter(Boolean));
      box.addEventListener('close', () => { box.replaceChildren(); done(box.returnValue); }, { once: true });
      box.showModal();
    });
  }

  /** The title, what there is to say, and the buttons: [value, text], the last one being the one that is meant. */
  question(title, content, buttons) {
    return this.dialog(h('h2', { id: 'fetchTitle' }, title), content, pick => h('div', { class: 'end' },
      buttons.map(([value, text], i) => h('button', { class: `btn ${i === buttons.length - 1 ? 'primary' : ''}`, type: 'button', autofocus: i === buttons.length - 1, onclick: pick(value) }, text))));
  }

  /** Whether something else may be opened now. */
  async leave() {
    if (!this.busy) return true;
    return await this.question('正在导出字幕', h('p', {}, '离开页面将中止导出，已完成进度不会保留。'), [['go', '停止导出'], ['', '继续导出']]) === 'go';
  }

  /** After a file was chosen with the button. */
  async offer(f) {
    if (!usable(f)) { this.app.toast('不支持的文件格式'); return; }
    const what = await this.question(f.name, [], [['', '取消'], ['save', '导出 SRT'], ['play', '播放']]);
    if (what === 'play') this.play(f);
    else if (what === 'save') this.ask(f);
  }

  async play(f) {
    if (!await this.leave()) return;
    const file = hold(f), st = this.status;
    await this.open({ file, at: st?.file?.id === file.id && !st.export ? this.app.player.position ?? 0 : 0 });
  }

  /** Shows how the subtitles will be made, and asks what is to be in them. */
  async ask(f) {
    const { cfg, gpu, view } = this.app, pen = translator(cfg), { asr } = cfg;
    const job = view.switching?.find(j => ['ear', 'pen'].includes(j.lacks));
    if (job) { this.app.toast(`${this.fetched(job)}暂无法导出`); return; }
    const model = p => p === 'plamo' ? '' : `（${p === 'local' ? asr.local_model : p === pen ? cfg.translate.models[p] : asr.models[p]}）`;
    const ear = `${NAMES[asr.provider]}（${asr.provider === 'local' ? asr.local_model : asr.models[asr.provider]}）`;
    const file = hold(f), books = await this.books(file);
    const row = (name, ...value) => [h('dt', {}, name), h('dd', {}, ...value)];
    const ok = await this.question('导出 SRT 字幕', [
      h('p', { class: 'which' }, f.name),
      pen === 'none' ? h('p', { class: 'note' }, '未选择翻译引擎，将仅导出原文。') : choice('字幕内容', Object.entries(KIND), this.mode, v => this.app.setUi({ srt: v })),
      h('dl', { class: 'setup-sum' },
        row(pen === 'along' ? '识别与翻译' : '识别', ear),
        pen === 'along' || pen === 'none' ? [] : row('翻译', NAMES[pen].replace('（免费离线）', '') + model(pen)),
        cfg.songs === 'heard' ? [] : row('歌曲', { quiet: '不出字幕', lyrics: '自动匹配歌词' }[cfg.songs]),
        books && row('知识库', books),
        row('花费', rate(cfg, gpu, true).cost.text.replace('每小时 ', `每小时视频${careful(cfg) && asr.careful === 'hard' ? '最多' : ''}约 `))),
      h('p', { class: 'note' }, '如需更换引擎，请取消后在右侧“引擎”页调整。'),
    ], [['', '取消'], ['go', '开始导出']]);
    if (ok && await this.leave()) await this.open({ file, save: true, knowledge: books?.value || undefined });
  }

  /** The knowledge files to choose from, with the one on top that would be used without a word. Its value is empty where one is to be written. */
  async books(file) {
    const { cfg, view, api } = this.app;
    if (!view.topics.length) return null;
    const c = await api('POST', '/api/choice', file).catch(() => null);
    if (!c) return null;
    const first = c.by ? c.name : c.likely, writes = !c.by && !c.sure && cfg.make_knowledge && cfg.knowledge === 'auto';
    const names = view.topics.map(t => t.name).sort((a, b) => (b === first) - (a === first));
    const list = h('select', { 'aria-label': '知识库' }, [...writes ? [['', '自动生成']] : [],
      ...names.map(n => [n, c.by || n !== first ? n : `${n}（${c.sure ? '名称匹配' : '可能匹配'}）`]), ['off', '不使用']].map(([v, text]) => h('option', { value: v }, text)));
    list.value = c.by ? c.name || 'off' : c.sure ? c.likely : writes ? '' : 'off';
    return list;
  }

  // ------------------------------------------------------------ saving

  /** Saves the subtitles that are here. `other`: a second version beside the first, so it gets a name of its own. */
  save(mode = this.mode, other = false) {
    const { subs } = this.app, st = this.status;
    if (!subs.cues.length) { this.app.toast('暂无可导出的字幕'); return ''; }
    const title = (st?.file ? st.file.name.replace(/\.\w{1,5}$/, '') : st?.title || '字幕').replace(/[\\/:*?"<>|\n]/g, ' ').slice(0, 180);
    const name = `${title}${other ? { zh: '.中文', both: '.双语' }[mode] : ''}.srt`;
    const a = h('a', { href: URL.createObjectURL(new Blob(['\ufeff' + toSrt(subs.cues, mode, subs.ui)], { type: 'text/plain' })), download: name });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    return name;
  }

  /** The buttons above the record. A recording usually has subtitles only up to a little after the place that is being watched. */
  async record(mode) {
    const st = this.status;
    if (!st || st.live || st.complete || st.export || st.state === 'error') { this.save(mode); return; }
    const what = await this.question('字幕尚未生成完毕', h('p', {}, '当前仅包含已观看及少量预缓冲片段。选择“导出整个视频”将停止播放并补全剩余部分（已完成部分不会重复处理）。'),
      [['', '取消'], ['part', '仅导出当前已有'], ['all', '导出整个视频']]);
    if (what === 'part') this.save(mode);
    else if (what === 'all') { this.app.setUi({ srt: mode }); await this.open({ ...this.again(), at: 0, save: true }); }
  }

  /** Draws how far an export is. `detail` is what holds it up, if something does. */
  draw(st, detail) {
    const box = this.$('job');
    if (this.busy && !this.release) {   // Chrome puts no page to sleep that holds a lock
      const over = new Promise(done => { this.release = done; });
      navigator.locks.request('livesub-export', () => over);
    } else if (!this.busy && this.release) { this.release(); this.release = null; }
    box.hidden = !st?.export;
    if (box.hidden) { this.drawn = ''; return; }
    const { done, left } = st.export, failed = st.state === 'error', n = this.app.subs.cues.length, share = done ? 1 : st.duration ? Math.min(0.99, Math.max(0, st.ready / st.duration)) : 0;
    if (done && !this.saved[st.sid]) {
      this.saved = { [st.sid]: { name: n ? this.save() : '', kind: this.mode } };
      sessionStorage.setItem('saved', JSON.stringify(this.saved));
    }
    const { name, kind } = this.saved[st.sid] ?? {};
    this.share = done || failed ? null : Math.floor(share * 100);
    this.$('jobText').textContent = failed ? '导出已中断' : !done ? `正在导出字幕：${this.share}%` : n ? `已导出 ${name}` : '未检测到有效语音';
    this.$('jobNote').textContent = failed ? `${st.note}${n ? `\n已完成 ${n} 句。` : ''}` : done ? (n ? `共 ${n} 句，已保存至 浏览器下载目录；与视频同目录放置即可自动加载。` : '')
      : [detail || n && `已完成 ${n} 句`, left && `预计剩余${about(left)}`].filter(Boolean).join('，');
    this.$('jobBar').style.width = `${share * 100}%`;
    this.$('jobBar').parentElement.hidden = done || failed;
    const key = `${st.sid} ${done} ${failed} ${!!n} ${kind}`;
    if (this.drawn === key) return;   // the buttons stay, so that they can be clicked
    this.drawn = key;
    const button = (text, run, main) => h('button', { class: `btn ${main ? 'primary' : ''}`, type: 'button', onclick: run }, text);
    const again = more => this.open({ ...this.again(), at: 0, ...more }), other = kind === 'zh' ? 'both' : 'zh';
    this.$('jobDo').replaceChildren(...(done ? [
      n > 0 && kind !== 'src' && button(`另存为${{ zh: '中文', both: '双语' }[other]}字幕`, () => this.save(other, true)), button('播放该视频', () => again({ save: false }), true),
    ] : failed ? [
      n > 0 && button('保存已完成部分', () => this.save()), /Key|模型|引擎|余额|额度|显卡|显存|GPU|登录/.test(st.note) && button('前往设置', this.settings), (!st.file || has(st.file)) && button('继续', () => again({ save: true, keep: true }), true),
    ] : [button('停止', async () => { if (await this.leave()) this.app.api('POST', '/api/stop', {}).catch(e => this.app.toast(e.message)); })]).filter(Boolean));
  }
}
