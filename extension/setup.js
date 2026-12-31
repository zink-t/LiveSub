// The guide for the first start: which engines, what they need on this computer, how subtitles look, and the delay.
// Everything can be changed later in the panel.

import { LANGS, LOCAL_NOTES, NAMES, choice, h, hearsWith, select, slider, translator } from './panel.js';
import { options } from './options.js';
import { pace, paceBox } from './pace.js';
import { CLIS, KEY, PLANS, away, bars, chosen, compares, mixed, needs, rate } from './picks.js';
import { FONTS, Subtitles } from './subtitles.js';

const EARS = [
  ['local', '本地 Whisper', '免费，建议配备 NVIDIA 显卡；无独显请选择轻量模型'],
  ['elevenlabs', 'ElevenLabs API', '高准确度识别模型，适合嘈杂现场，约 $0.22/小时'],
  ['gemini', 'Gemini API', '轻量级通用模型，约 $1.2/小时'],
  ['openai', 'OpenAI API', '专用语音识别模型，约 $0.3/小时'],
  ['deepseek', 'DeepSeek API', '适合安静场景与演唱会，多人抢话易漏译，约 $0.12/小时'],
  ['codex', 'OpenAI 订阅', '登录 ChatGPT 账号即可使用，消耗订阅额度'],
  ['agy', 'Gemini 订阅', '登录 Google 账号即可使用，消耗订阅额度'],
];
const PENS = [
  ['along', '识别模型直译', '由识别模型直接输出译文'],
  ['openai', 'OpenAI API', '译文自然通顺，默认模型约 $0.4/小时'],
  ['deepseek', 'DeepSeek API', '速度快、性价比高，约 $0.1/小时'],
  ['gemini', 'Gemini API', '与 Gemini 识别共用同一 Key，直播约 $2/小时'],
  ['codex', 'OpenAI 订阅', '登录 ChatGPT 账号即可使用，消耗订阅额度'],
  ['agy', 'Gemini 订阅', '登录 Google 账号即可使用，消耗订阅额度'],
  ['plamo', '本地 PLaMo', '高水准免费日语翻译模型；需 NVIDIA 显卡，约占 5.5 GB 显存，需下载约 6 GB'],
  ['none', '不翻译', '仅显示识别原文'],
];
const busy = m => ['downloading', 'loading'].includes(m.state);

export class Setup {
  /** `done` is called once the guide is finished or skipped. */
  constructor(app, panel, dialog, done) {
    Object.assign(this, { app, panel, dialog, done, step: 0 });
    this.steps = [['选择识别与翻译方案', () => this.plans()], ['准备环境', () => this.ready()], ['字幕样式', () => this.look()], ['直播延迟', () => this.delay()], ['完成', () => this.end()]];
    dialog.addEventListener('cancel', e => e.preventDefault());   // Esc would throw the guide away by accident
  }

  get open() { return this.dialog.open; }

  async show() {
    const { app } = this;
    this.step = 0;
    this.touched = false;
    if (!this.dialog.open) {   // to go on with until everything is here
      const { asr: { language, ...asr }, translate } = structuredClone(app.cfg);
      this.before = app.cfg.configured ? { asr, translate } : null;
    }
    this.own = null;   // whether the viewer puts the engines together alone; null: goes by the settings
    this.build();
    if (!this.dialog.open) this.dialog.showModal();
    app.cli = null;   // something may have been installed since
    const redraw = () => { if (this.open && this.step < 2) this.build(); };
    await Promise.all([app.gpu === undefined && app.look(), app.lookCli()]);
    redraw();
    if (await app.lookModels()) redraw();
  }

  /** The recommendation in use, "own" for another choice, or nothing before the first one. */
  get plan() { return this.own ? 'own' : chosen(this.app.cfg, this.app.gpu) ?? (this.app.cfg.configured ? 'own' : null); }

  async close() {
    try {
      await this.app.save({ configured: true });
      if (this.touched || this.step) await this.app.adopt(this.before);   // skipped at once: nothing was chosen
    } catch (e) { this.app.toast(e.message); return; }
    this.dialog.close();
    this.panel.build();
    this.done();
  }

  go(step) { this.step = step; this.build(); this.dialog.querySelector('.setup-body').scrollTop = 0; }

  async save(patch) {
    this.touched = true;
    try { await this.app.save(patch); } catch (e) { this.app.toast(e.message); }
    this.build();
  }

  /** Shows what was measured just now, and leaves the viewer where they are. */
  measured() {
    if (!this.open || ![0, 3].includes(this.step) || this.dialog.contains(document.activeElement) && document.activeElement.matches('input, textarea, select')) return;
    const top = this.dialog.querySelector('.setup-body').scrollTop;
    this.build();
    this.dialog.querySelector('.setup-body').scrollTop = top;
  }

  build() {
    this.states = [];
    this.preview = null;
    const [title, make] = this.steps[this.step], last = this.step === this.steps.length - 1;
    const focus = this.dialog.contains(document.activeElement) && document.activeElement.dataset.v;
    this.dialog.replaceChildren(
      h('ol', { class: 'setup-steps' }, this.steps.map(([name], i) => h('li', { class: i === this.step ? 'on' : i < this.step ? 'past' : '', 'aria-current': i === this.step ? 'step' : 'false' }, name))),
      h('div', { class: 'setup-body' }, h('h2', {}, last ? '配置完成' : title), ...make()),
      h('div', { class: 'setup-foot' },
        last ? null : h('button', { class: 'link', type: 'button', onclick: () => this.close() }, '跳过引导'), h('span', { class: 'grow' }),
        this.step ? h('button', { class: 'btn', type: 'button', onclick: () => this.go(this.step - 1) }, '上一步') : null,
        h('button', { class: 'btn primary', type: 'button', disabled: !this.step && !this.plan, onclick: () => last ? this.close() : this.go(this.step + 1) }, last ? '开始使用' : '下一步')));
    if (focus) this.dialog.querySelector(`[data-v="${focus}"]`)?.focus();
    this.showModels();
  }

  // ------------------------------------------------------------ steps

  cards(label, options, value, pick) {
    return h('div', { class: 'cards', role: 'group', 'aria-label': label }, options.map(([v, name, text]) =>
      h('button', { type: 'button', 'data-v': v, 'aria-pressed': v === value, onclick: () => pick(v) }, h('strong', {}, name), h('small', {}, text))));
  }

  plans() {
    const { app } = this, { cfg, view, gpu } = app, plan = this.plan;
    const unfit = p => p.card && gpu !== undefined && (gpu?.gb ?? 0) < (p.gb ?? 1);
    const card = p => {
      const patch = p.set(gpu), all = mixed(cfg, patch), lacks = unfit(p);
      return h('button', { type: 'button', 'data-v': p.id, 'aria-pressed': p.id === plan, onclick: () => { this.own = false; this.save(patch); } },
        h('strong', {}, p.name), h('small', {}, p.about.replace(/^[\w.-]+(?= 直出)/, () => Object.values(patch.asr.models)[0])), bars(rate(all, gpu)),
        lacks ? h('small', { class: 'bad' }, gpu ? `需要 ${p.gb} GB 显存的 NVIDIA 显卡` : '未检测到 NVIDIA 显卡，不推荐')
          : h('small', { class: 'needs' }, needs(all, view, gpu, app.cli).map(([name, there]) => h('span', { class: there ? 'there' : '' }, `${there ? '✓' : '需要'} ${name}`)), away(all).map(name => h('span', { class: 'bad' }, `${name}连接失败`))));
    };
    return [
      h('p', { class: 'note' }, '选择后自动下载并配置'),
      this.gpuNote = h('p', { class: 'note' }),
      h('div', { class: 'cards plans', role: 'group', 'aria-label': '推荐方案' }, [...PLANS.filter(p => !unfit(p)), ...PLANS.filter(unfit)].map(card),
        h('button', { type: 'button', 'data-v': 'own', 'aria-pressed': plan === 'own', onclick: () => { this.own = true; this.build(); } },
          h('strong', {}, '自定义搭配'), h('small', {}, '分别选择识别与翻译引擎'), plan === 'own' ? bars(rate(cfg, gpu)) : null)),
      h('p', { class: 'note' }, KEY),
      ...(plan === 'own' ? [...this.ears(), ...this.pens()] : []),
      select('视频语言', Object.entries(LANGS), cfg.asr.language, v => this.save({ asr: { language: v } })),
    ];
  }

  ears() {
    const { app } = this, { asr } = app.cfg, have = app.view.model.installed;
    return [
      options(app, 'asr', '语音识别模型', EARS.map(([k]) => k), v => hearsWith(app.cfg, v), patch => this.save(patch)),
      h('p', { class: 'note' }, EARS.find(([k]) => k === asr.provider)?.[2] ?? ''),
      ...(asr.provider === 'local' ? [
        select('模型', app.view.local_models.map(m => [m, `${m}（${LOCAL_NOTES[m] ?? ''}${have.includes(m) ? '，已下载' : ''}）`]), asr.local_model, v => this.save({ asr: { local_model: v } })),
      ] : []),
    ];
  }

  pens() {
    const { app } = this, now = translator(app.cfg);
    return [
      options(app, 'translate', '翻译模型', PENS.map(([k]) => k).filter(k => CLIS.includes(app.cfg.asr.provider) ? !CLIS.includes(k) : k !== 'along'), v => ({ translate: { provider: v } }), patch => this.save(patch)),
      h('p', { class: 'note' }, PENS.find(([k]) => k === now)?.[2] ?? ''),
    ];
  }

  /** Everything that the choice needs, each with its state and a button for getting it. */
  ready() {
    const { app, panel } = this, { cfg } = app, { asr } = cfg, pen = translator(cfg), again = () => this.build();
    const twice = compares(pen) && asr.second !== 'off' && (asr.second !== asr.provider || asr.provider === 'local') ? asr.second : 'off';
    const used = [...new Set([asr.provider, twice, pen])], online = used.filter(p => !['local', 'plamo', 'none', 'off', 'along'].includes(p));
    return [
      h('p', { class: 'note' }, '配置账号与本地模型，缺失模型将在引导结束后自动下载'),
      ...(online.length ? [h('h3', {}, '账号与 API Key'), ...online.map(p => CLIS.includes(p) ? panel.cliBox(p, again) : panel.keyBox(p, again)),
        ...(asr.provider !== 'local' ? [panel.tester('asr', '测试识别')] : []), ...(online.includes(pen) ? [panel.tester('translate', '测试翻译')] : [])] : []),
      ...(used.includes('local') || pen === 'plamo' ? [h('h3', {}, '本地模型'), this.gpuNote = h('p', { class: 'note' })] : []),
      asr.provider === 'local' ? this.state('whisper') : null, twice === 'local' ? this.state('second') : null,
      ...(pen === 'plamo' ? [this.state('plamo'),
        h('p', { class: 'note' }, 'PLaMo 由 Preferred Networks 提供，个人和非商业用途免费', h('a', { href: 'https://plamo.preferredai.jp/info/plamo-community-license-en', target: '_blank', rel: 'noopener' }, '查看许可'))] : []),
      h('h3', {}, '知识库'), panel.autoBox(),
    ].filter(Boolean);
  }

  look() {
    const { app } = this, u = app.subs.ui;
    const live = patch => { app.setUi(patch); this.preview.apply(app.subs.ui); this.preview.render(null); };
    const box = h('div', { class: 'sub' }, h('div', { class: 'sub-inner' }, h('p', { class: 'zh' }), h('p', { class: 'src' })));
    const stage = h('div', { class: 'setup-stage' }, box, h('div', { class: 'guide' }, h('i', { class: 'v' })));
    const size = slider('大小', { min: 2, max: 14, step: 0.25, value: u.size, format: v => `画面高度的 ${v}%`, input: v => live({ size: v }) });
    this.preview = new Subtitles(stage, box, patch => { live(patch); size.set(app.subs.ui.size); });
    this.preview.preview = () => true;
    this.preview.apply({ ...u, show: true });
    this.preview.render(null);
    return [
      h('p', { class: 'note' }, '支持直接拖拽调整位置、滚轮缩放字号'), stage,
      choice('显示内容', [['zh', '仅译文'], ['both', '双语'], ['src', '仅原文']], u.mode, v => live({ mode: v })),
      choice('双语顺序', [['zh-first', '译文在上'], ['src-first', '原文在上']], u.order, v => live({ order: v })),
      choice('译文标点', [['gaps', '停顿用空格'], ['full', '保留逗号句号']], u.marks, v => live({ marks: v })),
      size,
      select('字体', [['hei', '黑体'], ['deng', '等线'], ['song', '宋体'], ['kai', '楷体']].filter(([k]) => FONTS[k]), u.font, v => live({ font: v })),
      choice('描边', [['outline', '黑色描边'], ['shadow', '阴影'], ['none', '无']], u.edge, v => live({ edge: v })),
    ];
  }

  delay() {
    return [
      h('p', { class: 'note' }, '直播模式下画面会略微延后几秒，以确保字幕与声音同步。'),
      paceBox(this.app, patch => this.save(patch)),
    ];
  }

  end() {
    const { cfg, cli, gpu } = this.app, pen = translator(cfg), u = this.app.subs.ui;
    const engine = p => {
      const missing = CLIS.includes(p) ? cli && !cli[p]?.signed && '未登录' : cfg.providers[p]?.key_source === 'none' && '未填写 API Key';
      return [NAMES[p] ?? '不翻译（仅显示原文）', missing ? h('button', { class: 'link', type: 'button', onclick: () => this.go(1) }, missing) : null];
    };
    const row = (name, ...value) => [h('dt', {}, name), h('dd', {}, ...value)];
    return [
      h('dl', { class: 'setup-sum' },
        row('语音识别', engine(cfg.asr.provider), cfg.asr.provider === 'local' ? `，${cfg.asr.local_model}` : ''),
        row('翻译', engine(pen)),
        row('字幕', { zh: '仅译文', both: '双语', src: '仅原文' }[u.mode]),
        row('直播延迟', `${cfg.sync.mode === 'near' ? '低延迟优先，' : ''}约 ${Math.round(pace(cfg, gpu).delay)} 秒`)),
      bars(rate(cfg, gpu)),
      cfg.asr.provider === 'local' ? this.state('whisper') : null, pen === 'plamo' ? this.state('plamo') : null,
      h('h3', {}, '使用方式'),
      h('p', {}, '打开播放中的直播或视频页面，点击工具栏 LiveSub 图标即可加载字幕。'),
      h('p', { class: 'note' }, '如需重看引导，可在“引擎”页底部点击“重新打开引导”。'),
    ];
  }

  // ------------------------------------------------------------ downloads

  state(which) {
    const text = h('p', { class: 'note', role: 'status' }), bar = h('i'), meter = h('div', { class: 'meter' }, bar);
    this.states.push({ which, text, bar, meter });
    return h('div', { class: 'setup-model' }, text, meter);
  }

  /** Reflects how far the downloads are. They go on whatever step is shown. */
  showModels() {
    if (!this.dialog.open && !this.states?.length) return;
    const { app } = this, { gpu } = app;
    if (this.gpuNote) this.gpuNote.textContent = gpu ? `检测到 ${gpu.name}（${gpu.gb} GB 显存），${gpu.gb >= 10 ? '可同时运行本地识别与本地翻译。' : gpu.gb >= 7 ? '建议仅开启本地识别或本地翻译其中一项。' : '适合本地识别，显存不足以运行本地翻译。'}` : gpu === null ? '未检测到 NVIDIA 显卡，本地识别较慢，建议使用订阅或 API 方案。' : '';
    const whisper = app.view.model, { provider, local_model: size } = app.cfg.asr;
    for (const { which, text, bar, meter } of this.states) {
      // Beside a local Whisper, the second one is of another size. It has a place of its own.
      const both = which === 'second' && provider === 'local', want = !both ? size : size === 'large-v3-turbo' ? 'large-v3' : 'large-v3-turbo';
      const job = app.view.switching?.find(j => j.models.includes(which === 'plamo' ? 'plamo' : want));
      const has = which === 'plamo' ? whisper.plamo : both ? { ...whisper.spare, installed: whisper.installed } : whisper;
      const m = job ? { ...has, state: job.error ? 'error' : 'downloading', detail: job.error || job.detail || '正在下载', progress: job.progress } : has;
      const name = which === 'plamo' ? '本地 PLaMo' : `Whisper ${want}`, gb = which === 'plamo' ? 6 : want === 'large-v3' ? 3 : 1.6;
      const use = which === 'second' ? '（点播二次校对）' : '';
      const have = which === 'plamo' ? m.installed : m.installed.includes(want), ready = m.state === 'ready' && (which === 'plamo' || m.model === want);
      text.className = `note ${have && !busy(m) && m.state !== 'error' ? 'good' : m.state === 'error' ? 'bad' : ''}`;
      text.textContent = ready ? `✓ ${name} 已就绪${use}` : busy(m) ? `${m.detail}${m.state === 'downloading' ? '，可先继续' : ''}` : m.state === 'error' ? m.detail
        : have ? `✓ ${name} 已下载${use}` : `${name} 未下载${use}（约 ${gb} GB），引导结束后自动下载`;
      meter.hidden = m.state !== 'downloading';
      bar.style.width = `${m.progress * 100}%`;
    }
  }
}
