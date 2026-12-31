// The engines as lists in which every choice shows beforehand what it would change: accuracy, delay and money.

import { NAMES, h, translator } from './panel.js';
import { CLIS, lost, mixed, quota, rate, step, variants } from './picks.js';

const COLUMNS = [['good', '准确度', 70, 100], ['wait', '延迟', 0, 10], ['cost', '美元/时', 0, 1.5]];   // with the ends of the bars
const SHORT = { plamo: '本地 PLaMo', along: '识别模型直译', custom: '自定义接口', none: '不翻译', off: '不使用' };
const NICK = { 'gemini-4-carbon': '最准', 'gemini-helium': '较省', 'gemini-transcribe-1': '最省', 'gpt-6.2-sol': '最通顺', 'gpt-6.1-terra': '较通顺', 'gpt-6-luna': '最省' };

/** What to expect of the settings, as numbers, or null where nothing is known. The seconds are those of the step that the list is about:
    how late a stream is as a whole can be the same for all of them, as a quicker engine leaves more time for listening. */
function figures(job, cfg, gpu) {
  const r = rate(cfg, gpu), pen = translator(cfg), gone = lost(job === 'translate' && pen !== 'along' ? pen : cfg.asr.provider);
  return { gone, good: r.good.value ?? null, wait: job === 'second' || gone ? null : step(job, cfg, gpu), cost: r.cost.value ?? null, paid: [cfg.asr.provider, translator(cfg)].some(p => CLIS.includes(p)), quota: quota(cfg) };
}

const tidy = (k, v) => k === 'good' ? Math.round(v) : k === 'wait' ? +v.toFixed(1) : +v.toFixed(v < 0.1 ? 2 : 1);
const text = (k, v, f) => k === 'wait' && f.gone ? '无法连接' : v === null ? '—' : k === 'cost' && v < 0.01 ? f.quota ? `额度 ${f.quota}%` : f.paid ? '订阅' : '免费' : String(tidy(k, v));

function cell([k, name, from, to], f, now) {
  const v = f[k], at = x => `${Math.min(100, Math.max(3, (x - from) / (to - from) * 100))}%`;
  const change = v === null || now[k] === null ? 0 : +(tidy(k, v) - tidy(k, now[k])).toFixed(2);
  return h('span', { class: 'effect', 'data-of': k },
    h('span', { class: 'figure' }, text(k, v, f), change ? h('em', { class: change > 0 === (k === 'good') ? 'better' : 'worse' }, `${change > 0 ? '+' : '−'}${Math.abs(change)}`) : null),
    h('i', { 'aria-hidden': 'true' }, v ? h('b', { style: `width:${at(v)}` }) : k === 'cost' && f.quota ? h('b', { class: 'quota', style: `width:${Math.min(100, f.quota)}%` }) : null, now[k] === null ? null : h('u', { style: `left:${at(now[k])}` })));
}

/** What a service still needs before it can be used. */
function lack(app, p) {
  if (p === 'local' || p === 'plamo') return app.gpu === null ? '无独显' : '';
  if (CLIS.includes(p)) return app.cli && !app.cli[p]?.signed ? '需登录' : '';
  return p !== 'custom' && app.cfg.providers[p]?.key_source === 'none' ? '需 API Key' : '';
}

/** One list. `job` is "asr", "translate" or "second", `patch` gives the settings that choosing a service means. */
export function options(app, job, label, services, patch, pick) {
  const { cfg, gpu } = app, now = figures(job, cfg, gpu), chosen = job === 'asr' ? cfg.asr.provider : job === 'second' ? cfg.asr.second : translator(cfg);
  const columns = job === 'second' ? COLUMNS.filter(([k]) => k !== 'wait') : COLUMNS;
  const row = (change, name, on, state, sub) => {
    const f = figures(job, mixed(cfg, change), gpu);
    return h('button', { type: 'button', class: sub ? 'variant' : '', 'data-v': `${job} ${name}`, 'aria-pressed': on, onclick: () => on || pick(change) },
      h('span', { class: 'who' }, name, state && h('small', {}, state)), columns.map(c => cell(c, f, now)));
  };
  const models = p => {
    if (job === 'second') return [];
    if (p === 'along') return [];
    const field = p === 'local' ? 'local_model' : 'models', known = variants(job, p), have = p === 'local' ? cfg.asr.local_model : cfg[job].models[p];
    return known.every(m => m === have) ? [] : known.map(m => row({ [job]: { [field]: p === 'local' ? m : { [p]: m } } }, NICK[m] ?? m, m === have, '', true));
  };
  return h('div', { class: `effects${columns.length < 3 ? ' two' : ''}`, role: 'group', 'aria-label': label },
    h('div', { class: 'head' }, h('span', {}, label), columns.map(([, name]) => h('span', {}, name))),
    services.flatMap(p => [row(patch(p), SHORT[p] ?? NAMES[p], p === chosen, ['none', 'off', 'along'].includes(p) ? '' : lack(app, p)), ...(p === chosen ? models(p) : [])]));
}
