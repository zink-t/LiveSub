// How far a live stream is shown behind the live moment: the scenes to choose from, and what the delay is made of.

import { NAMES, h, slider } from './panel.js';
import { CLIS, learn, mixed, speed } from './picks.js';

// The same figures as in livesub/pace.py, so that every change shows at once, also before anything is playing.
const WORDS = { near: 5, calm: 5 }, SPARE = { near: 0.5, calm: 1.5 }, LONGEST = { near: 10, calm: 15 }, TOTAL = [10, 30];
const UNKNOWN = 3;   // seconds of an engine that was not tested
const LOSS = { near: 4, calm: 1 };   // marks that a scene costs against a video, where everything is known beforehand
const VIEW = 20;     // seconds of what is said before and after that help to translate a line of a video

const SCENES = [
  ['near', '直播 · 低延迟优先', '自动压低延迟，兼顾字幕同步与流畅度'],
  ['calm', '直播 · 稳定延迟', '上下文更完整，翻译更准确'],
];
const PARTS = [['words', '分段等待'], ['ear', '识别'], ['pen', '翻译'], ['spare', '余量']];

/** What the delay is made of. `real` is what the backend has measured in the stream that is playing. */
export function pace(cfg, gpu, real) {
  const { mode, total } = cfg.sync, guess = speed(cfg, gpu);
  if (real) return { ...real, spare: Math.max(0, real.delay - real.words - real.ear - real.pen), least: WORDS[mode] + real.ear + real.pen + SPARE[mode] };
  const ear = guess.ear ?? UNKNOWN, pen = guess.pen ?? UNKNOWN, least = WORDS[mode] + ear + pen + SPARE[mode];
  const delay = Math.ceil(Math.max(least, mode === 'calm' ? total : 0) * 2 - 0.1) / 2, words = Math.min(LONGEST[mode], delay - ear - pen - SPARE[mode]);
  return { ear, pen, words, delay, least, spare: delay - words - ear - pen, held: false, known: false };
}

const round = v => v < 9.95 ? +v.toFixed(1) : Math.round(v * 2) / 2;

/** What was measured about this computer and its connection. The seconds are those in the lists of engines. */
function found(app, { trip = {}, times = {}, lost = [] } = {}) {
  const { ear, pen } = speed(mixed(app.cfg, { asr: { provider: 'local' }, translate: { provider: 'plamo' } }), app.gpu);
  const engine = (k, text, s) => times[k] && s ? `${text}约 ${round(s)} 秒` : '';
  return [engine('local', '本地 Whisper 识别', ear), engine('plamo', '本地 PLaMo 翻译', pen), ...Object.entries(trip).filter(([k]) => !lost.includes(k)).map(([k, ms]) => `${NAMES[k].replace(' API', '')} 往返延迟 ${ms} ms`),
    ...lost.filter(k => !CLIS.includes(k)).map(k => `无法连接 ${NAMES[k].replace(' API', '')}`)].filter(Boolean).join('，');
}

/** Measures the engines and the connection again. It also happens by itself whenever the player is opened. */
function timer(app) {
  const out = h('span', { class: 'note', style: 'margin:0', role: 'status' }, found(app, app.view.speeds));
  const b = h('button', { class: 'btn', type: 'button', onclick: async () => {
    b.disabled = true; out.className = 'note'; out.textContent = '正在测速…';
    try {
      const speeds = await app.api('POST', '/api/speed', {});
      learn(speeds); out.className = 'note good'; out.textContent = found(app, speeds); app.toast('测速完成，已更新延迟参数');
    } catch (e) { out.className = 'note bad'; out.textContent = e.message; }
    b.disabled = false;
  } }, '重新测速');
  return h('div', { class: 'inline' }, b, out);
}

/** The choice of the scene with a drawing of the delay below. Its `show` takes the state of the stream that is playing. */
export function paceBox(app, save) {
  const { mode, total } = app.cfg.sync;
  const bar = h('div', { class: 'makeup', 'aria-hidden': 'true' }), key = h('p', { class: 'makeup-key' }), sum = h('p', { class: 'makeup-sum', role: 'status' }), note = h('p', { class: 'note' });
  const cards = h('div', { class: 'cards scenes', role: 'group', 'aria-label': '场景' }, SCENES.map(([v, name, text]) =>
    h('button', { type: 'button', 'data-v': v, 'aria-pressed': v === mode, onclick: () => save({ sync: { mode: v } }) }, h('strong', {}, name), h('small', {}, text), h('small', { class: 'price' }, `延迟 ${round(pace({ ...app.cfg, sync: { mode: v, total } }, app.gpu).delay)} 秒 · 准确度 -${LOSS[v]} 分`))),
  h('div', { class: 'scene' }, h('strong', {}, '点播视频'), h('small', {}, `自动启用，结合前后约 ${VIEW} 秒上下文，准确度最高`)));
  let asked = total, seen = '';
  const box = h('div', {}, cards,
    mode === 'calm' ? slider('目标延迟', { min: TOTAL[0], max: TOTAL[1], step: 1, value: total, format: v => `${v} 秒`, input: v => { asked = v; draw(); }, change: v => save({ sync: { total: v } }) }) : null,
    bar, key, sum, note, timer(app));
  let real = null, video = false;

  function draw() {
    const p = video ? null : pace({ ...app.cfg, sync: { mode, total: asked } }, app.gpu, asked === total ? real : null);
    const now = JSON.stringify([p, video]);
    if (now === seen) return;
    seen = now;
    const parts = p ? PARTS.map(([k, name]) => [k, name, p[k]]).filter(([, , v]) => v >= 0.05) : [];
    cards.lastChild.classList.toggle('on', video);
    bar.hidden = key.hidden = !p;
    bar.replaceChildren(...parts.map(([k, , v]) => h('i', { 'data-of': k, style: `flex-grow:${v}` })));
    key.replaceChildren(...parts.map(([k, name, v]) => h('span', {}, h('i', { 'data-of': k }), `${name} ${round(v)} 秒`)));
    if (!p) { sum.textContent = '点播模式无需等待画面延迟'; note.textContent = '提前缓冲'; return; }
    sum.textContent = `画面延迟约 ${round(p.delay)} 秒，字幕同步显示`;
    note.textContent = [
      app.gpu === null && app.cfg.asr.provider === 'local' ? '无 NVIDIA 显卡，本地 Whisper 运行较慢。' : '',
      p.held ? '受限于当前直播源分片延迟，继续降低易卡顿' : mode === 'near' ? '换用更快的引擎可进一步降低延迟。' : p.delay > asked ? `当前方案最低需 ${round(p.least)} 秒，已自动上调` : '',
      p.known ? '基于当前直播实测' : '开播后将按实际耗时动态微调',
    ].join('');
  }
  box.show = st => {
    video = !!st && !st.live && st.state !== 'error';
    real = st?.live && st.pace && st.fast === (mode === 'near') ? { ...st.pace, delay: st.suggested } : null;
    draw();
  };
  box.show(app.player.status);
  return box;
}
