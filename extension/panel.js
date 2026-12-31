// The settings side panel. Controls are described as data and built once per tab.

import { paceBox } from './pace.js';
import { options } from './options.js';
import { CLIS, compares, variants } from './picks.js';
import { FONTS, UI_DEFAULTS, withGaps } from './subtitles.js';

export const NAMES = { local: '本地 Whisper', openai: 'OpenAI API', elevenlabs: 'ElevenLabs API', gemini: 'Gemini API', deepseek: 'DeepSeek API', plamo: '本地 PLaMo（免费离线）', codex: 'OpenAI 订阅', agy: 'Gemini 订阅', along: '识别模型直译（一步完成）', custom: '自定义接口（兼容 OpenAI）' };
const HEARS_ONLY = ['local', 'elevenlabs'];   // recognise speech, but cannot translate
/** The engine that translates, 'along' if the one that hears does it in the same step, or 'none'. */
export const translator = ({ asr, translate }) => translate.provider === 'along' ? CLIS.includes(asr.provider) ? 'along' : 'none'
  : translate.provider !== 'same' ? translate.provider : HEARS_ONLY.includes(asr.provider) ? 'none' : asr.provider;
/** The settings that another engine for hearing means. The one that translates stays, if it still can.
    A subscription that hears translates in the same step: asking one a second time takes more of the quota and is no better. */
export function hearsWith(cfg, provider) {
  const now = translator(cfg), pen = CLIS.includes(provider) ? CLIS.includes(now) ? 'along' : now : now === 'along' ? cfg.asr.provider : now;
  return { asr: { provider }, ...(pen !== cfg.translate.provider ? { translate: { provider: pen } } : {}) };
}
export const LANGS = { auto: '自动识别', ja: '日语', en: '英语', ko: '韩语', zh: '中文', yue: '粤语', fr: '法语', de: '德语', es: '西班牙语', ru: '俄语', pt: '葡萄牙语', it: '意大利语', th: '泰语', vi: '越南语', id: '印尼语', ar: '阿拉伯语', hi: '印地语', tr: '土耳其语', uk: '乌克兰语', pl: '波兰语', nl: '荷兰语' };
const KEYS_AT = { openai: 'https://platform.openai.com/api-keys', elevenlabs: 'https://elevenlabs.io/app/settings/api-keys', gemini: 'https://aistudio.google.com/apikey', deepseek: 'https://platform.deepseek.com/api_keys' };
const CLI_EARS = {
  codex: '登录 ChatGPT 账号使用订阅额度；准确度最高，Plus 账号看直播约消耗 5 小时额度的 46%/小时',
  agy: '登录 Google 账号即可使用订阅额度',
};
const ALONG_NOTE = '由识别模型直接生成译文，减少误差传递';
export const LOCAL_NOTES = { tiny: '速度最快，准确度较低', base: '速度较快，准确度一般', small: '速度较快，适合无独显设备', medium: '准确度较高，速度适中', 'large-v3-turbo': '速度与准确度均衡（推荐）', 'large-v3': '准确度最高（推荐 10 GB 以上显存）', 'distil-large-v3.5': '仅英语' };

export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return el;
}

const fill = r => r.style.setProperty('--p', `${(r.value - r.min) / (r.max - r.min) * 100}%`);

export function slider(label, { min, max, step, value, format, input, change }) {
  const out = h('output', {}, format(value));
  const range = h('input', { type: 'range', min, max, step, value, 'aria-label': label });
  range.addEventListener('input', () => { fill(range); out.textContent = format(+range.value); input?.(+range.value); });
  range.addEventListener('change', () => change?.(+range.value));
  fill(range);
  const el = h('label', { class: 'field' }, h('span', {}, label, out), range);
  el.set = v => { range.value = v; fill(range); out.textContent = format(v); };
  return el;
}

export function choice(label, options, value, pick) {
  const el = h('div', { class: 'seg', role: 'group', 'aria-label': label });
  el.set = v => { for (const b of el.children) b.setAttribute('aria-pressed', b.dataset.v === v); };
  for (const [v, text] of options) el.append(h('button', { type: 'button', 'data-v': v, onclick: () => { el.set(v); pick(v); } }, text));
  el.set(value);
  return el;
}

export function select(label, options, value, pick) {
  const sel = h('select', { onchange: () => pick(sel.value) }, options.map(([v, t]) => h('option', { value: v }, t)));
  sel.value = value;
  return h('label', { class: 'field' }, h('span', {}, label), sel);
}

const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

export class Panel {
  /** app: { cfg, view, save(patch), setUi(patch), api, toast, player, subs, session } */
  constructor(app) {
    this.app = app;
    this.pages = Object.fromEntries(['sub', 'engine', 'prompt', 'log'].map(k => [k, document.getElementById(`p-${k}`)]));
    this.tabs = [...document.querySelectorAll('.tabs button')];
    this.tab = 'sub';
    for (const b of this.tabs) {
      b.addEventListener('click', () => this.show(b.id.slice(2)));
      b.addEventListener('keydown', e => {
        const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (!d) return;
        const next = this.tabs[(this.tabs.indexOf(b) + d + this.tabs.length) % this.tabs.length];
        this.show(next.id.slice(2)); next.focus(); e.stopPropagation();
      });
    }
    this.buildLog();
  }

  show(name) {
    this.tab = name;
    for (const b of this.tabs) {
      const on = b.id === `t-${name}`;
      b.setAttribute('aria-selected', on);
      b.tabIndex = on ? 0 : -1;
    }
    for (const [k, el] of Object.entries(this.pages)) el.hidden = k !== name;
    this.app.onTab();
    if (name === 'log') this.follow(true);
  }

  build() { this.buildSub(); this.buildEngine(); this.buildPrompt(); }

  // ------------------------------------------------------------ 字幕

  buildSub() {
    const { app } = this, u = app.subs.ui, live = patch => app.setUi(patch);
    const pct = v => `${Math.round(v)}%`;
    this.ctl = {
      size: slider('大小', { min: 2, max: 14, step: 0.25, value: u.size, format: v => `画面高度的 ${v}%`, input: v => live({ size: v }) }),
      x: slider('水平位置', { min: 0, max: 100, step: 0.5, value: u.x, format: v => v === 50 ? '居中' : pct(v), input: v => live({ x: v }) }),
      y: slider('垂直位置', { min: 0, max: 100, step: 0.5, value: u.y, format: v => v < 1 ? '顶部' : v > 99 ? '底部' : pct(v), input: v => live({ y: v }) }),
    };
    const color = (label, key) => h('label', { class: 'field' }, h('span', {}, label), h('input', { type: 'color', value: u[key], oninput: e => live({ [key]: e.target.value }) }));
    this.pages.sub.replaceChildren(
      h('h3', {}, '大小与位置'),
      h('p', { class: 'note' }, '支持在画面上直接拖拽位置、滚轮缩放、双击复位。'),
      this.ctl.size, this.ctl.y, this.ctl.x,
      slider('最大宽度', { min: 30, max: 100, step: 1, value: u.width, format: pct, input: v => live({ width: v }) }),
      h('h3', {}, '显示内容'),
      choice('显示内容', [['zh', '仅译文'], ['both', '双语'], ['src', '仅原文']], u.mode, v => live({ mode: v })),
      choice('双语顺序', [['zh-first', '译文在上'], ['src-first', '原文在上']], u.order, v => live({ order: v })),
      choice('译文标点', [['gaps', '停顿用空格'], ['full', '保留逗号句号']], u.marks, v => { live({ marks: v }); this.addCues(app.subs.cues.filter(c => this.rows.has(c.id))); }),
      slider('原文相对大小', { min: 0.4, max: 1, step: 0.02, value: u.srcRatio, format: v => pct(v * 100), input: v => live({ srcRatio: v }) }),
      h('h3', {}, '歌曲'),
      choice('歌曲', [['lyrics', '自动匹配歌词'], ['heard', '常规识别'], ['quiet', '不出字幕']], app.cfg.songs, v => { app.save({ songs: v }).catch(e => app.toast(e.message)); this.showSongs(v); }),
      this.songCard = choice('歌曲信息', [['on', '间奏显示歌曲信息'], ['off', '隐藏歌曲信息']], u.songCard ? 'on' : 'off', v => live({ songCard: v === 'on' })),
      this.songs = h('div', { role: 'status' }),
      h('h3', {}, '样式'),
      select('字体', [['hei', '黑体'], ['deng', '等线'], ['song', '宋体'], ['kai', '楷体']].filter(([k]) => FONTS[k]), u.font, v => live({ font: v })),
      choice('粗细', [['b', '粗体'], ['n', '常规']], u.bold ? 'b' : 'n', v => live({ bold: v === 'b' })),
      choice('描边', [['outline', '黑色描边'], ['shadow', '阴影'], ['none', '无']], u.edge, v => live({ edge: v })),
      h('div', { class: 'inline' }, color('译文颜色', 'color'), color('原文颜色', 'srcColor')),
      slider('背景不透明度', { min: 0, max: 1, step: 0.05, value: u.bg, format: v => v ? pct(v * 100) : '无', input: v => live({ bg: v }) }),
      h('h3', {}, '弹幕'),
      this.ctl.danmaku = choice('弹幕', [['on', '显示'], ['off', '不显示']], u.danmaku ? 'on' : 'off', v => live({ danmaku: v === 'on' })),
      this.danmaku = h('p', { class: 'note', role: 'status' }),
      slider('弹幕大小', { min: 2, max: 8, step: 0.25, value: u.dmSize, format: v => `画面高度的 ${v}%`, input: v => live({ dmSize: v }) }),
      slider('不透明度', { min: 0.2, max: 1, step: 0.05, value: u.dmAlpha, format: v => pct(v * 100), input: v => live({ dmAlpha: v }) }),
      choice('弹幕范围', [['quarter', '顶部 1/4'], ['half', '上半屏'], ['full', '全屏']], u.dmArea, v => live({ dmArea: v })),
      choice('弹幕速度', [['slow', '慢'], ['mid', '正常'], ['fast', '快']], u.dmSpeed, v => live({ dmSpeed: v })),
      h('h3', {}, '时间微调'),
      slider('时间轴偏移', { min: -3, max: 3, step: 0.05, value: u.offset, format: v => v === 0 ? '不调整' : `${v > 0 ? '推后' : '提前'} ${Math.abs(v).toFixed(2)} 秒`, input: v => live({ offset: v }) }),
      h('button', { class: 'btn', type: 'button', onclick: () => { const { volume, panel, show, songCard, danmaku, srt, signIn } = app.subs.ui; app.setUi({ ...UI_DEFAULTS, volume, panel, show, songCard, danmaku, srt, signIn }); this.buildSub(); } }, '恢复默认样式'),
    );
    this.showSongs();
    this.showDanmaku();
  }

  /** Where the messages of other viewers come from, or why there are none. */
  showDanmaku() {
    if (!this.danmaku) return;
    const { state, note, items } = this.app.danmaku, st = this.app.player.status;
    this.danmaku.textContent = note || (st?.aside ? '原网页叠加模式下，弹幕由原网站自行渲染。' : state === 'loading' ? '正在加载弹幕…' : state === 'ready' ? st?.live ? '弹幕已连接，随画面同步显示。' : `已加载 ${items.length} 条弹幕。` : '支持 B 站视频/直播，以及 YouTube 直播/回放。');
  }

  /** What the chosen way of dealing with songs means, how far the lyrics are, and which song is on. */
  showSongs(way = this.app.cfg?.songs) {
    if (!this.songs || !way) return;   // the settings are not there yet
    const l = this.app.view.lyrics ?? {}, song = this.app.player.status?.song;
    const lines = {
      heard: ['按普通语音识别并翻译'],
      quiet: ['检测到唱歌时暂停输出字幕'],
      lyrics: ['首段间奏时在左上角展示歌名、歌手与词曲作者。', '自动识别曲目并匹配时间轴歌词与翻译',
        '歌词来源：网易云音乐 / LRCLIB。',
        l.problem || (l.busy ? `正在下载“${l.topic}”的歌词：${l.done} / ${l.total} 首` : l.topic ? `“${l.topic}”已匹配 ${l.found}/${l.total} 首歌曲歌词。` : '播放时将按所用知识库自动缓存歌词。'),
        song && `当前曲目：${song}`],
    }[way] ?? [];
    this.songCard.hidden = way !== 'lyrics';
    const text = lines.filter(Boolean).join('\n');
    if (this.songs.dataset.text === text) return;   // the status comes twice a second
    this.songs.dataset.text = text;
    this.songs.replaceChildren(...text.split('\n').map(t => h('p', { class: `note${t === l.problem ? ' bad' : ''}` }, t)));
  }

  /** Reflects changes made by dragging or by keyboard. */
  syncUi() { const u = this.app.subs.ui; for (const k of ['size', 'x', 'y']) this.ctl?.[k].set(u[k]); this.ctl?.danmaku.set(u.danmaku ? 'on' : 'off'); }

  // ------------------------------------------------------------ 引擎

  buildEngine() {
    const { app } = this, { cfg } = app, asr = cfg.asr, tr = cfg.translate;
    const save = async patch => { try { await app.change(patch); } catch (e) { app.toast(e.message); } this.buildEngine(); };
    const effective = translator(cfg);

    const asrBox = [];
    if (asr.provider === 'local') {
      asrBox.push(
        select('模型', app.view.local_models.map(m => [m, `${m}（${LOCAL_NOTES[m] ?? ''}${app.view.model.installed.includes(m) ? '，已下载' : ''}）`]), asr.local_model, v => save({ asr: { local_model: v } })),
        select('运行设备', [['auto', '自动（优先 GPU）'], ['cuda', 'NVIDIA 显卡'], ['cpu', 'CPU']], asr.device, v => save({ asr: { device: v } })),
        this.modelState = h('p', { class: 'note' }), 
      );
      this.modelButton = h('button', { class: 'btn', type: 'button', onclick: () => this.prepare() }, '下载并加载模型');
      asrBox.push(h('div', { class: 'inline' }, this.modelButton));
    } else if (CLIS.includes(asr.provider)) {
      asrBox.push(this.modelField(asr.provider, 'asr'), h('p', { class: 'note' }, CLI_EARS[asr.provider]), this.tester('asr', '测试识别'));
    } else {
      const model = asr.models[asr.provider];
      asrBox.push(this.modelField(asr.provider, 'asr'));
      if (asr.provider === 'openai' && /transcribe|whisper/.test(model)) asrBox.push(
        choice('点播精听模式', [['off', '单遍识别'], ['hard', '难段精听'], ['all', '全量精听']], asr.careful, v => app.save({ asr: { careful: v } })),
        h('p', { class: 'note' }, '使用 gpt-6.3-astra 对低置信片段复核（仅点播生效）'));
      if (asr.provider === 'deepseek') asrBox.push(h('p', { class: 'note' }, 'DeepSeek 识别接口不支持热词与语言指定，专有名词将在翻译阶段结合“自定义要求”纠正'));
      if (asr.provider === 'elevenlabs') asrBox.push(h('p', { class: 'note' }, '识别准确度高，需在下方另选翻译引擎'));
      asrBox.push(this.tester('asr', '测试识别'));
    }

    const second = ['gemini', 'elevenlabs', 'local', 'openai', 'deepseek', 'agy'].filter(k => k !== asr.provider || k === 'local');
    const again = second.includes(asr.second) ? asr.second : 'off';
    const twice = compares(effective);  // whether the translator can compare what two engines heard
    const used = [...new Set([asr.provider, ...(twice && again !== 'off' ? [again] : []), effective])].filter(p => !['local', 'plamo', 'none', 'along'].includes(p));

    this.pages.engine.replaceChildren(...[
      this.waiting = h('div', { role: 'status' }),
      h('h3', {}, '方案与延迟'),
      h('div', { class: 'group' },
        this.pace = paceBox(app, patch => save(patch).catch(e => app.toast(e.message))),
        this.lists = h('div')),
      h('button', { class: 'btn', type: 'button', onclick: () => app.guide() }, '切换推荐方案'),
      h('h3', {}, '语音识别'),
      ...asrBox,
      select('直播语言', Object.entries(LANGS), asr.language, v => save({ asr: { language: v } })),
      twice && (this.again = h('div')),
      twice && h('p', { class: 'note' }, '点播时使用第二引擎复核同一片段，两份原文合并交给翻译'),
      h('h3', {}, '目标译文（简体中文）'),
      effective === 'none' && h('p', { class: 'note' }, '未启用翻译引擎，仅显示原文。'),
      effective === 'plamo' ? this.plamoBox() : !['none', 'along'].includes(effective) && this.modelField(effective, 'translate'),
      effective === 'along' && h('p', { class: 'note' }, ALONG_NOTE),
      !['none', 'along'].includes(effective) && this.tester('translate', '测试翻译'),
      ...(used.length ? [h('h3', {}, '账号与 API Key')] : []),
      used.some(p => !CLIS.includes(p)) && h('p', { class: 'note' }, 'API Key 仅保存在本地，并通过 Windows 账户加密。'),
      ...used.map(p => CLIS.includes(p) ? this.cliBox(p) : this.keyBox(p)),
      h('h3', {}, '语音检测'),
      slider('人声判定', { min: 0.2, max: 0.8, step: 0.05, value: cfg.segment.threshold, format: v => v < 0.4 ? '灵敏' : v > 0.6 ? '严格' : '适中', change: v => app.save({ segment: { threshold: v } }) }),
      choice('嘈杂环境处理', [['on', '嘈杂环境兜底识别'], ['off', '仅识别清晰人声']], cfg.segment.noisy ? 'on' : 'off', v => app.save({ segment: { noisy: v === 'on' } })),
      this.usage = h('p', { class: 'note' }),
      h('button', { class: 'btn', type: 'button', onclick: () => app.guide() }, '重新打开引导'),
      h('h3', {}, '登录态访问'),
      h('label', { class: 'check' }, this.signIn = h('input', { type: 'checkbox', checked: app.subs.ui.signIn, onchange: e => app.setUi({ signIn: e.target.checked }) }), '使用 Chrome 登录状态打开受限视频'),
      h('p', { class: 'note' }, '仅在匿名无法访问会员/限定视频时启用，需先在 Chrome 登录目标站点。Cookie 仅在本地使用，不落盘、不发给 AI。'),
      h('h3', {}, '软件更新'),
      app.software.controls,
      h('h3', {}, '故障排查'),
      this.parsers = h('p', { class: 'note' }),
      this.renew = h('button', { class: 'btn', type: 'button', style: 'margin-bottom:16px', onclick: () => app.updateParsers() }, '更新解析组件'),
      h('p', { class: 'note' }, '更新后仍无法打开时，可在报错页点击“用 AI 抓流”，将页面源码与网络请求交由订阅 AI 解析视频流。'),
      this.thinkerBox('find'),
      h('p', { class: 'note' }, '导出诊断日志以便排查问题（含观看过的节目标题与网址，不含 API Key 与账号信息）。'),
      h('button', { class: 'btn', type: 'button', onclick: () => app.exportLog() }, '导出日志'),
    ].filter(Boolean));
    this.showOptions(second, patch => save(patch).catch(e => app.toast(e.message)));
    this.showModel();
    this.showPlamo();
    this.showStatus();
    this.showSwitching();
    this.showParsers();
  }

  /** Which model of a subscription does something that is asked for once, and with how much thought: `make` a file about a topic, or `find` the video of a page. */
  thinkerBox(job) {
    const { app } = this, box = h('div', { class: 'thinker', 'data-job': job });
    const [route, whose, how] = job === 'make' ? ['/api/making', '知识库生成模型', '知识库思考强度'] : ['/api/find', 'AI 抓流模型', 'AI 抓流思考强度'];
    const save = async patch => {
      try { await app.save(patch); } catch (e) { app.toast(e.message); }
      for (const el of document.querySelectorAll(`.thinker[data-job=${job}]`)) el.draw();   // it stands in the guide as well
    };
    box.draw = async () => {
      let x;
      try { x = await app.api('GET', route); } catch { return; }
      const name = m => { const [who, ...rest] = m.split('/'); return `${NAMES[who]}，${rest.join('/')}`; };
      const missing = x.offers.filter(o => !o.signed).map(o => o.who);
      const model = select(whose, [['', x.auto ? `自动（${name(x.auto)}）` : '自动']], '', v => save({ [`${job}_model`]: v })), list = model.querySelector('select');
      list.append(...x.offers.map(o => h('optgroup', { label: `${NAMES[o.who]}${o.signed ? '' : '（未登录）'}` }, o.models.map(m => h('option', { value: `${o.who}/${m}` }, m)))));
      list.value = x.model;
      box.replaceChildren(...[
        x.auto && model,
        x.auto && select(how, x.efforts.map(e => [e, `${e}${e === x.usual ? '（默认）' : ''}`]), x.effort, v => save({ [`${job}_effort`]: v })),
        missing.length && h('p', { class: 'note' }, `${missing.map(p => NAMES[p]).join('和 ')} 未登录。`,
          h('button', { class: 'link', type: 'button', onclick: e => { e.target.remove(); box.append(...missing.map(p => this.cliBox(p, box.draw))); } }, '前往登录')),
      ].filter(Boolean));
    };
    box.draw();
    return box;
  }

  showParsers() {
    const { app } = this, p = app.view?.parsers;
    if (!this.renew || !p) return;
    this.parsers.textContent = `站点无法解析时可更新解析组件，当前版本：${Object.entries(p.versions).map(([k, v]) => `${k} ${v || '未安装'}`).join('，')}${p.stale ? '（下次打开视频时生效）' : ''}。`;
    this.renew.disabled = app.updating;
    this.renew.textContent = app.updating ? '正在更新…' : '更新解析组件';
  }

  /** The engines, each with what choosing it would change. */
  async showOptions(second, pick) {
    const { app, lists } = this;
    const draw = () => {
      this.again?.replaceChildren(options(app, 'second', '点播二次校对', ['off', ...second], v => ({ asr: { second: v } }), pick));
      lists.replaceChildren(
      options(app, 'asr', '识别引擎', ['local', 'elevenlabs', 'openai', 'gemini', 'codex', 'agy', 'deepseek', 'custom'], v => hearsWith(app.cfg, v), pick),
      options(app, 'translate', '翻译引擎', [...(CLIS.includes(app.cfg.asr.provider) ? ['along'] : ['codex', 'agy']), 'openai', 'deepseek', 'gemini', 'plamo', 'custom', 'none'], v => ({ translate: { provider: v } }), pick));
    };
    draw();
    if (app.gpu === undefined) { await app.look(); draw(); this.showStatus(); }
    if (!app.cli) { await app.lookCli(); draw(); }
  }

  modelField(provider, job) {
    const { app } = this, id = `models-${job}`;
    if (provider === 'deepseek' && job === 'asr') return null;
    if (CLIS.includes(provider)) return this.accountModel(provider, job);
    const list = h('datalist', { id });
    const value = app.cfg[job].models[provider];
    const input = h('input', { type: 'text', value, list: id, spellcheck: false, placeholder: '模型名称', onchange: () => app.save({ [job]: { models: { [provider]: input.value.trim() } } }) });
    const load = h('button', { class: 'btn', type: 'button', onclick: async () => {
      load.disabled = true;
      try {
        const { models } = await app.api('GET', `/api/models?provider=${provider}`);
        list.replaceChildren(...models.map(m => h('option', { value: m.name })));
        input.placeholder = '点击选择模型';
        app.toast(`共 ${models.length} 个模型，点击输入框选择`);
        input.focus();
      } catch (e) { app.toast(e.message); }
      load.disabled = false;
    } }, '获取列表');
    return h('div', { class: 'inline' }, h('label', { class: 'field' }, h('span', {}, '模型'), input, list), h('div', { style: 'align-self:end' }, load));
  }

  /** The models that a subscription has at present, also those that came out after this version. */
  accountModel(provider, job) {
    const { app } = this, tested = variants(job, provider), box = h('div');
    const draw = () => {
      const now = app.cfg[job].models[provider], there = app.offers[provider]?.models.filter(m => job !== 'asr' || m.hears).map(m => m.name), gone = there && !there.includes(now);
      box.replaceChildren(select('模型', [...new Set([...(there ?? tested), now])].map(m => [m, m === now && gone ? `${m}（已下线）` : m]), now, async v => {
        try { await app.change({ [job]: { models: { [provider]: v } } }); } catch (e) { app.toast(e.message); }
        this.buildEngine();
      }), ...(gone ? [h('p', { class: 'note bad' }, '当前账号不可用此模型，请更换其他模型。')] : []));
    };
    draw();
    (app.cli ? Promise.resolve() : app.lookCli()).then(() => app.lookModels()).then(came => { if (came && box.isConnected) draw(); });
    return box;
  }

  tester(kind, label) {
    const out = h('span', { class: 'note', style: 'margin:0' });
    const b = h('button', { class: 'btn', type: 'button', onclick: async () => {
      b.disabled = true; out.className = 'note'; out.textContent = '正在测试…';
      try {
        const r = await this.app.api('POST', '/api/test', { kind });
        out.className = 'note good';
        out.textContent = `连接正常，耗时 ${(r.ms / 1000).toFixed(1)} 秒${r.text ? `：${r.text}` : ''}`;
      } catch (e) { out.className = 'note bad'; out.textContent = e.message; }
      b.disabled = false;
    } }, label);
    return h('div', { class: 'inline' }, b, out);
  }

  keyBox(p, again = () => this.buildEngine()) {
    const { app } = this, info = app.cfg.providers[p];
    const state = { saved: `已保存（${info.key_hint}）`, env: `环境变量（${info.key_hint}）`, none: p === 'custom' ? '本地服务可留空' : '未填写' }[info.key_source];
    const key = h('input', { type: 'password', autocomplete: 'off', placeholder: info.key_source === 'none' ? '粘贴 API Key' : '输入新 Key 以替换', onchange: async () => {
      try { await app.save({ providers: { [p]: { key: key.value } } }); app.toast('API Key 已保存'); again(); } catch (e) { app.toast(e.message); }
    } });
    const url = h('input', { type: 'text', value: info.base_url, spellcheck: false, onchange: async () => {
      try { await app.save({ providers: { [p]: { base_url: url.value } } }); } catch (e) { app.toast(e.message); url.value = info.base_url; }
    } });
    const address = h('label', { class: 'field' }, h('span', {}, '接口地址'), url);
    return h('div', { class: 'group' },
      h('label', { class: 'field' }, h('span', {}, h('strong', {}, NAMES[p]), h('output', {}, state)), key),
      info.key_source === 'none' && KEYS_AT[p] ? h('p', { class: 'note' }, '还没有 Key？', h('a', { href: KEYS_AT[p], target: '_blank', rel: 'noopener' }, `前往 ${NAMES[p].replace(' API', '')} 创建`), '（按量计费）。') : null,
      p === 'custom' ? address : h('details', {}, h('summary', {}, '接口地址'), address),
      info.key_source === 'saved' ? h('p', { class: 'note' }, h('button', { class: 'link', type: 'button', onclick: async () => { await app.save({ providers: { [p]: { key: '' } } }); again(); } }, '清除已保存的 Key')) : null);
  }

  /** For an engine that is used with an account: whether its command line is there and signed in, and a button for what is missing. */
  cliBox(p, again = () => {}) {
    const { app } = this, codex = p === 'codex', [tool, who] = codex ? ['Codex', 'ChatGPT'] : ['Antigravity', 'Google'];
    const text = h('p', { class: 'note', role: 'status' }), buttons = h('div', { class: 'inline' });
    const box = h('div', { class: 'group' }, h('p', {}, h('strong', {}, NAMES[p])), text, buttons,
      ...(codex ? [
        h('p', { class: 'note' }, '通过 OpenAI 官方 Codex CLI 调用。Plus 账号实测每小时消耗 5 小时额度的约 46%（直译）/ 4%（仅翻译）；点播约 25% / 2%。')]
      : [
        h('p', { class: 'note' }, '通过 Google 官方 Antigravity CLI 调用。Pro 账号推算每小时消耗 5 小时额度的约 30%（直译）/ 15%（仅翻译），点播仅翻译约 5%；Plus 账号每周约可用 40 分钟。'),
        h('p', { class: 'note' }, '风险提示：LiveSub 使用官方命令行工具，但使用条款中指出并不允许把它当成“模型接口”使用。因此请注意规避可能存在的微小的账号风险。（小声）或许可以考虑开小号进家庭组的方式？（不作为建议）', h('br'),
          h('a', { href: 'https://antigravity.google/terms', target: '_blank', rel: 'noopener' }, '查看条款'))]));
    const act = (label, install) => h('button', { class: `btn${install ? ' primary' : ''}`, type: 'button', onclick: async e => {
      e.target.disabled = true;
      try {
        await app.api('POST', '/api/cli', { name: p, install });
        box.waiting = Date.now() + 15 * 60e3;
        show();
        follow();
      } catch (x) { app.toast(x.message); e.target.disabled = false; }
    } }, label);
    const show = () => {
      const s = app.cli?.[p], waiting = box.waiting > Date.now();
      text.className = `note ${s?.signed ? 'good' : ''}`;
      text.textContent = !s ? '正在检查…' : s.signed ? `已登录（v${s.version}）` : waiting ? `已打开终端窗口，${s.installed ? '' : '安装完成后'}请在浏览器完成 ${who} 账号登录，完成后此处自动更新。`
        : s.installed ? '已安装，未登录' : `未检测到 ${tool} CLI。点击下方按钮运行官方安装命令并登录 ${who} 账号。`;
      if (s?.note) text.append(h('span', { class: 'bad' }, s.note));
      buttons.replaceChildren(...(!s || s.signed && !s.note ? [] : [act(s.installed ? '登录' : '安装并登录', !s.installed)]),
        h('button', { class: 'btn', type: 'button', onclick: async () => { app.cli = null; show(); await app.lookCli(); show(); if (app.cli?.[p]?.signed) again(); } }, '重新检查'));
    };
    const follow = async () => {
      while (box.waiting > Date.now()) {
        await new Promise(r => { setTimeout(r, 3000); });
        if (!box.isConnected) return;
        await app.lookCli();
        if (app.cli?.[p]?.signed) { box.waiting = 0; again(); }
        if (box.isConnected) show();
      }
    };
    show();
    if (!app.cli) app.lookCli().then(show);
    return box;
  }

  async prepare(button = this.modelButton, which = 'whisper') {
    button.disabled = true;
    try { await this.app.api('POST', '/api/prepare-model', { which }); } catch (e) { this.app.toast(e.message); }
    button.disabled = false;
  }

  plamoBox() {
    this.plamoState = h('p', { class: 'note' });
    this.plamoButton = h('button', { class: 'btn', type: 'button', onclick: () => this.prepare(this.plamoButton, 'plamo') });
    return h('div', { class: 'group' },
      h('p', { class: 'note' }, '本地显卡离线翻译，约占 5.5 GB 显存（与 Whisper large-v3 同开约占 10.6 GB）'),
      h('p', { class: 'note' }, '模型由 Preferred Networks 提供，个人和非商业用途免费。', h('a', { href: 'https://plamo.preferredai.jp/info/plamo-community-license-en', target: '_blank', rel: 'noopener' }, '查看许可')),
      this.plamoState, h('div', { class: 'inline' }, this.plamoButton));
  }

  fetching(model) { return (this.app.view.switching ?? []).some(j => j.models.includes(model)); }

  /** The changes that wait for a model to be fetched. */
  showSwitching() {
    if (!this.waiting) return;
    const { app } = this, ask = body => app.api('POST', '/api/switch', body).catch(e => app.toast(e.message));
    this.waiting.replaceChildren(...(app.view.switching ?? []).map(j => h('div', { class: 'group setup-model' },
      h('p', {}, h('strong', {}, j.error ? `${j.name} 下载失败` : `正在下载 ${j.name}`)),
      h('p', { class: `note${j.error ? ' bad' : ''}` }, j.error || `${j.detail ? `${j.detail}。` : ''}${{ ear: '可继续观看，模型就绪后自动开启字幕。', pen: '当前仅显示原文，模型就绪后自动开启翻译。', second: '下载完成后自动启用。' }[j.lacks] ?? '下载期间继续使用当前配置，完成后自动切换。'}`),
      j.error ? null : h('div', { class: 'meter' }, h('i', { style: `width:${j.progress * 100}%` })),
      h('div', { class: 'inline' }, j.error ? h('button', { class: 'btn', type: 'button', onclick: () => ask({ retry: j.id }) }, '重试') : null,
        j.lacks ? null : h('button', { class: 'btn', type: 'button', onclick: () => ask({ cancel: j.id }) }, '取消切换')))));
  }

  showPlamo() {
    if (!this.plamoState?.isConnected) return;
    const m = this.app.view.model.plamo, busy = ['downloading', 'loading'].includes(m.state);
    this.plamoState.className = `note ${m.state === 'ready' ? 'good' : m.state === 'error' ? 'bad' : ''}`;
    this.plamoState.textContent = m.state === 'ready' ? '已就绪，关闭播放器后自动停止' : busy || m.state === 'error' ? m.detail
      : m.installed ? '已下载，播放时自动启动' : '未下载，首次播放自动下载（约 6 GB）';
    this.plamoButton.parentElement.hidden = m.state === 'ready' || busy || this.fetching('plamo');
    this.plamoButton.textContent = m.state === 'error' ? '重试' : m.installed ? '立即启动' : '下载并启动';
  }

  showModel() {
    if (!this.modelState?.isConnected) return;
    const m = this.app.view.model, want = this.app.cfg.asr.local_model, ready = m.state === 'ready' && m.model === want;
    const have = m.installed.includes(want);
    this.modelState.className = `note ${ready ? 'good' : m.state === 'error' ? 'bad' : ''}`;
    this.modelState.textContent = ready ? `已就绪（${m.device === 'GPU' ? 'GPU' : ' CPU'}）`
      : ['downloading', 'loading', 'error'].includes(m.state) ? m.detail : have ? '已下载，播放时自动加载' : '未下载，首次播放自动下载（large 模型约 1.6–3 GB）';
    this.modelButton.parentElement.hidden = ready || this.fetching(want) || ['downloading', 'loading'].includes(m.state);
    this.modelButton.textContent = have ? '立即加载' : '下载并加载模型';
  }

  showStatus() {
    const st = this.app.player.status;
    if (this.pace?.isConnected) this.pace.show(st);
    if (this.usage?.isConnected) {
      const u = st?.usage;
      this.usage.textContent = u?.audio_seconds ? `本次用量：识别 ${(u.audio_seconds / 60).toFixed(1)} 分钟${u.close_seconds ? `（精听 ${(u.close_seconds / 60).toFixed(1)} 分钟）` : ''}${u.tokens_in ? `，翻译用量 ${u.tokens_in + u.tokens_out} tokens` : ''}。` : '';
    }
  }

  // ------------------------------------------------------------ 提示词

  buildPrompt() {
    const { app } = this, p = app.cfg.prompts, presets = app.cfg.presets;
    const save = debounce(patch => app.save({ prompts: patch }), 600);
    const area = (key, label, note, rows) => h('label', { class: 'field' }, h('span', {}, h('strong', {}, label)), h('p', { class: 'note', style: 'margin:0 0 5px' }, note),
      h('textarea', { rows, value: p[key], oninput: e => { p[key] = e.target.value; save({ ...p }); } }));
    const list = h('select', { 'aria-label': '方案', onchange: async () => {
      const it = presets.find(x => x.name === list.value);
      if (it) { await app.save({ prompts: { asr: it.asr, instructions: it.instructions } }); this.preset = it.name; this.buildPrompt(); app.toast(`已切换到“${it.name}”`); }
    } }, h('option', { value: '' }, presets.length ? '选择方案' : '暂无已保存方案'), presets.map(x => h('option', { value: x.name }, x.name)));
    list.value = presets.some(x => x.name === this.preset) ? this.preset : '';
    const name = h('input', { type: 'text', placeholder: '方案名称（如主播或节目名）', maxLength: 40, value: this.preset ?? '' });
    this.names = h('div', { class: 'names' });
    this.topics = h('div');
    this.pages.prompt.replaceChildren(
      h('h3', {}, '翻译'),
      area('instructions', '自定义要求', '选填。网页标题、简介与标签会自动作为背景；如需补充设定或指定译名规则可填于此处，优先级高于自动提取。', 6),
      this.topics,
      h('p', { class: 'note' }, '知识库用于固定特定主题的专有名词。',
        h('button', { class: 'link', type: 'button', onclick: async () => { try { await app.api('POST', '/api/knowledge', {}); } catch (e) { app.toast(e.message); } } }, '打开知识库文件夹'), '，保存后即时生效。'),
      this.autoBox(false),
      this.making = h('div', { role: 'status' }),
      this.maker(),
      this.names,
      h('h3', {}, '语音识别'),
      area('asr', '识别提示', '选填。可填写易听错的人名或专有名词（请使用源语言）。', 3),
      h('p', { class: 'note' }, '修改自动保存，从下一句起生效。'),
      h('button', { class: 'btn', type: 'button', onclick: async () => {
        try {
          const from = Math.max(0, (app.player.time ?? 0) - 60);
          const { count } = await app.api('POST', '/api/retranslate', { from });
          app.toast(count ? `正在按新要求重译 ${count} 句…` : '暂无可重译的字幕');
        } catch (e) { app.toast(e.message); }
      } }, '重译最近 1 分钟及后续字幕'),
      h('h3', {}, '方案'),
      h('p', { class: 'note' }, '将以上两项保存为预设方案，便于按直播间快速切换。'),
      h('label', { class: 'field' }, list),
      h('div', { class: 'inline' }, h('div', { class: 'field' }, name),
        h('button', { class: 'btn', type: 'button', onclick: async () => {
          const n = name.value.trim();
          if (!n) { name.focus(); return; }
          this.preset = n;
          await app.save({ prompts: { ...p }, presets: [...presets.filter(x => x.name !== n), { name: n, ...p }] });
          this.buildPrompt(); app.toast(`已保存“${n}”`);
        } }, '保存'),
        presets.some(x => x.name === this.preset) && h('button', { class: 'btn', type: 'button', onclick: async () => {
          await app.save({ presets: presets.filter(x => x.name !== this.preset) });
          this.preset = undefined; this.buildPrompt();
        } }, '删除')),
    );
    this.showTopics();
    this.showMaking();
    this.showTerms();
  }

  /** The files about topics: which one to use, and those that cannot be read. */
  showTopics() {
    if (!this.topics) return;
    const { app } = this, { topics, bad_topics: bad } = app.view;
    const known = [['ask', '打开视频时询问'], ['auto', '按页面内容自动匹配'], ['off', '不使用'], ...topics.map(t => [t.name, `${t.name}（${t.count} 条）`])];
    this.topics.replaceChildren(select('知识库', known, known.some(([k]) => k === app.cfg.knowledge) ? app.cfg.knowledge : 'ask', v => app.save({ knowledge: v })),
      ...Object.entries(bad).map(([file, why]) => h('p', { class: 'note bad' }, `${file} 加载失败：${why}`)));
  }

  /** Whether a subscription writes a file about the topic of every page that has none. `whole`: with the choice of the model, which on the page for the prompts stands next to the button. */
  autoBox(whole = true) {
    const { app } = this, box = h('div', { class: 'auto' });
    const draw = () => {
      const signed = CLIS.some(p => app.cli?.[p]?.signed);
      const tick = h('input', { type: 'checkbox', checked: app.cfg.make_knowledge, onchange: () => app.save({ make_knowledge: tick.checked }).catch(e => { app.toast(e.message); tick.checked = !tick.checked; }) });
      box.replaceChildren(h('label', { class: 'check' }, tick, '自动生成知识库'),
        h('p', { class: 'note' }, '打开页面时若无对应知识库，将通过 OpenAI 或 Gemini 订阅自动生成并保存至本地。',
          app.cli && !signed && ['未登录订阅账号时不会触发自动生成。', h('button', { class: 'link', type: 'button', onclick: () => box.append(this.cliBox('codex', draw), this.cliBox('agy', draw)) }, '前往登录')]),
        ...(whole && signed ? [this.thinkerBox('make')] : []));
    };
    draw();
    if (!app.cli) app.lookCli().then(() => { if (box.isConnected) draw(); });
    return box;
  }

  /** How far the subscription is with a file about a topic. */
  showMaking() {
    if (!this.making) return;
    const { state, note, name, count, by, since, searches } = this.app.view?.making ?? {}, minutes = Math.floor((Date.now() / 1000 - since) / 60);
    clearTimeout(this.later);
    this.making.replaceChildren(...{
      working: () => [h('p', { class: 'note' }, `正在生成知识库${name ? `“${name}”` : ''}${by ? `（${by}）` : ''}（${minutes ? `已用 ${minutes} 分钟` : '初始化中'}${searches ? `，检索 ${searches} 次` : ''}）`,
        h('button', { class: 'link', type: 'button', onclick: () => this.app.api('POST', '/api/knowledge', { stop: true }).catch(e => this.app.toast(e.message)) }, '停止'))],
      done: () => [h('p', { class: 'note good' }, `“${name}”已生成，共 ${count} 条`)],
      failed: () => [h('p', { class: 'note bad' }, `知识库生成失败：${note}`)],
    }[state]?.() ?? []);
    if (state === 'working') this.later = setTimeout(() => this.showMaking(), 20e3);
    if (this.make) this.make.disabled = state === 'working';
  }

  /** Files about topics from an AI: from a subscription at the press of a button, or from any other one with a text to copy. */
  maker() {
    const { app } = this;
    const about = h('input', { type: 'text', maxLength: 200, oninput: () => fill() });
    const text = h('textarea', { rows: 8, readOnly: true, 'aria-label': '给 AI 的提示词' });
    let made = '';
    const fill = () => { text.value = made.replace('【主题】', () => about.value.trim() || '（请填写主题）'); };
    const load = async () => { made ||= (await app.api('GET', '/api/knowledge')).prompt; fill(); };
    const copy = h('button', { class: 'btn', type: 'button', onclick: async () => {
      if (!about.value.trim()) { about.focus(); app.toast('请先填写主题'); return; }
      try { await load(); await navigator.clipboard.writeText(text.value); app.toast('已复制提示词，可粘贴给外部 AI 使用'); } catch (e) { app.toast(`复制失败：${e.message}`); }
    } }, '复制提示词');
    this.make = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      try { await app.api('POST', '/api/knowledge', { make: about.value.trim() }); } catch (e) { app.toast(e.message); }
    } }, '一键生成');
    const menus = h('div');
    const own = h('div', {}, h('p', { class: 'note' }, '使用已登录订阅生成，思考强度越高耗时越长；主题留空则以当前节目为准。自动生成共用此模型设置。'), menus, h('div', { class: 'inline' }, this.make));
    const answer = h('textarea', { rows: 4, 'aria-label': '粘贴 AI 返回结果' });
    const take = h('button', { class: 'btn', type: 'button', onclick: async () => {
      if (!answer.value.trim()) { answer.focus(); return; }
      try {
        const { name, count } = await app.api('POST', '/api/knowledge', { text: answer.value });
        answer.value = ''; app.toast(`已导入“${name}”，共 ${count} 条`);
      } catch (e) { app.toast(e.message); }
    } }, '导入');
    const signed = () => { own.hidden = !CLIS.some(p => app.cli?.[p]?.signed); if (!own.hidden && !menus.firstChild) menus.append(this.thinkerBox('make')); };
    signed();
    const folder = h('details', { ontoggle: async e => { if (!e.target.open) return; load().catch(x => app.toast(x.message)); if (!app.cli) await app.lookCli(); signed(); } }, h('summary', {}, 'AI 生成知识库'),
      h('label', { class: 'field' }, h('span', {}, '主题'), about), own,
      h('p', { class: 'note' }, '无订阅也可复制提示词交由外部联网 AI 生成，再将输出粘贴至下方导入；支持写文件的工具（如 Claude Code / Codex）保存后将自动导入。'),
      text, h('div', { class: 'inline' }, copy),
      h('label', { class: 'field' }, h('span', {}, '粘贴 AI 返回结果'), answer), h('div', { class: 'inline' }, take));
    this.openMaker = topic => { if (topic) about.value = topic; folder.open = true; folder.scrollIntoView({ block: 'start' }); about.focus(); };
    return folder;
  }

  /** What the AI made of the page and the background: what this is about, and the names it listens for. */
  showTerms(terms = this.terms) {
    this.terms = terms;
    if (!this.names) return;
    const { state, note, about, list, topic, by, old } = terms ?? {}, web = by === 'web', open = this.names.querySelector('details')?.open;
    const say = (text, bad) => h('p', { class: `note${bad ? ' bad' : ''}` }, text);
    const told = {
      working: () => [say('正在提取节目背景与术语…')],
      failed: () => [say(`背景提取失败，翻译不受影响。${note}`, true)],
      ready: () => [!by ? null : !about && !list.length ? say('未识别到特定作品或人物，无附加术语。') : about && say(`背景摘要（${web ? '维基百科' : 'AI'}）：${about}`),
        web && say(note ? `AI 提取失败，已回退至维基百科。${note}` : '无可用 AI 引擎，术语来自页面与维基百科。', !!note), old && say('已复用该节目的历史缓存。')],
    }[state];
    const anew = by || state === 'failed' ? h('button', { class: 'link', type: 'button', onclick: () => this.app.api('POST', '/api/terms', {}).catch(e => this.app.toast(e.message)) }, '重新提取') : null;
    const nick = t => t.calls ? t.calls.map(c => `${c.ja}（${c.zh}）`).join('、') : t.nick;
    this.names.replaceChildren(...[
      topic && say(`已启用知识库“${topic.name}”（${topic.count} 条），匹配时自动生效。`),
      ...(told?.() ?? []),
      list?.length > 0 && h('details', { open: !!open }, h('summary', {}, `当前术语表（${list.length} 条）`),
        h('ul', {}, list.map(t => h('li', {}, h('b', {}, t.name), t.reading && t.reading !== t.name && h('span', {}, t.reading), nick(t) && h('span', {}, `别名：${nick(t)}`), t.zh !== t.name && h('span', { class: 'zh' }, t.zh))))),
      anew,
    ].filter(Boolean));
  }

  // ------------------------------------------------------------ 记录

  buildLog() {
    this.rows = new Map();
    this.list = h('ol');
    this.none = h('p', { class: 'none' }, '已生成的字幕将按时间顺序显示于此，点击可跳转至对应画面。');
    this.stick = true;
    this.list.addEventListener('scroll', () => {
      if (this.scrolling) return;
      this.stick = !this.current || Math.abs(this.offsetOf(this.current) - this.list.scrollTop) < 160;
    });
    const download = mode => this.app.files.record(mode);
    this.pages.log.replaceChildren(
      h('div', { class: 'tools' }, h('button', { class: 'btn', type: 'button', onclick: () => download('zh') }, '导出中文 SRT'), h('button', { class: 'btn', type: 'button', onclick: () => download('both') }, '导出双语 SRT')),
      this.none, this.list);
  }

  clearLog() { this.rows.clear(); this.list.replaceChildren(); this.current = null; this.none.hidden = false; }

  removeCues(ids) {
    for (const id of ids ?? []) {
      this.rows.get(id)?.remove();
      this.rows.delete(id);
    }
  }

  addCues(cues) {
    for (const c of cues) {
      let li = this.rows.get(c.id);
      if (!li) {
        const t = Math.max(0, Math.floor(c.s)), hh = Math.floor(t / 3600);
        const stamp = `${hh ? `${hh}:` : ''}${String(Math.floor(t / 60) % 60).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`;
        li = h('li', {}, h('button', { type: 'button', onclick: () => this.app.player.seek(c.s - 0.2) }, h('time', {}, stamp), h('span', { class: 'z' }), h('span', { class: 's' })));
        li.start = c.s;
        this.rows.set(c.id, li);
        let before = null;
        for (let n = this.list.lastElementChild; n && n.start > c.s; n = n.previousElementSibling) before = n;
        this.list.insertBefore(li, before);
        if (this.rows.size > 600) { const [id, old] = this.rows.entries().next().value; old.remove(); this.rows.delete(id); }
      }
      const [, z, s] = li.firstElementChild.children;
      li.className = `${c.st === 'wait' ? 'pending' : ''} ${li === this.current ? 'now' : ''}`;
      z.textContent = c.zh ? (this.app.subs.ui.marks === 'gaps' ? withGaps(c.zh, ' ') : c.zh) : c.src;
      s.textContent = c.zh ? c.src : c.st === 'error' ? '翻译失败' : '';
    }
    this.none.hidden = this.rows.size > 0;
  }

  offsetOf(li) { return li.offsetTop - this.list.offsetTop - this.list.clientHeight / 2 + 30; }

  mark(cue) {
    if (!cue) return;
    this.current?.classList.remove('now');
    this.current = this.rows.get(cue.id) ?? null;
    this.current?.classList.add('now');
    this.follow();
  }

  follow(force = false) {
    if (!this.current || this.pages.log.hidden || !(this.stick || force)) return;
    this.scrolling = true;
    this.list.scrollTop = this.offsetOf(this.current);
    setTimeout(() => { this.scrolling = false; }, 80);
  }
}
