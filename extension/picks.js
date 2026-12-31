// Which engines go well together, and what a choice means in accuracy, waiting and money.
//
// Accuracy: the marks out of 100 for a recording, the mean of half an hour each of a making-of, a concert and a radio episode with
// subtitles by people (测试结果-3.4.0最终评分.md). What was not tested itself is put together from its parts and marked as an estimate.
// Waiting: seconds that are enough for three of four pieces of 5 to 10 seconds, or for three lines, one after the other. Money: US
// dollars for an hour of a live stream, by the price lists of December 2026.

import { NAMES, h, translator } from './panel.js';

export const CLIS = ['codex', 'agy'];   // used with an account instead of a key

/** The settings that make up each recommendation. They depend on the graphics card. */
export const PLANS = [
  { id: 'chatgpt', name: 'OpenAI 订阅额度', about: 'gpt-6.3-astra 直出',
    set: () => ({ asr: { provider: 'codex', models: { codex: 'gpt-6.3-astra' }, second: 'off' }, translate: { provider: 'along' } }) },
  { id: 'google', name: 'Gemini 订阅额度', about: 'gemini-helium 直出',
    set: () => ({ asr: { provider: 'agy', models: { agy: 'gemini-helium' }, second: 'off' }, translate: { provider: 'along' } }) },
  { id: 'saver', name: '本地识别 + OpenAI 翻译（省额度）', about: '翻译用 OpenAI 订阅', card: true,
    set: gpu => ({ asr: own(gpu), translate: { provider: 'codex', models: { codex: 'gpt-6.1-terra' } } }) },
  { id: 'thrifty', name: '本地识别 + Gemini 翻译（省额度）', about: '翻译用 Gemini 订阅', card: true,
    set: gpu => ({ asr: own(gpu), translate: { provider: 'agy', models: { agy: 'gemini-helium' } } }) },
  { id: 'cheap', name: '本地识别 + DeepSeek 翻译', about: '需要 DeepSeek API', card: true,
    set: gpu => ({ asr: own(gpu), translate: { provider: 'deepseek', models: { deepseek: 'deepseek-flash' } } }) },
  { id: 'deepseek', name: 'DeepSeek API', about: '识别与翻译均使用 DeepSeek API',
    set: () => ({ asr: { provider: 'deepseek', second: 'off' }, translate: { provider: 'deepseek', models: { deepseek: 'deepseek-flash' } } }) },
  { id: 'offline', name: '免费', about: '识别与翻译均在本地显卡运行', card: true, gb: 10,
    set: gpu => ({ asr: own(gpu), translate: { provider: 'plamo' } }) },
];
let offered = {};   // the models that the accounts have now, as their own programs list them
export const offer = (provider, models) => { offered[provider] = models; };
/** A model that was tested, or the newest of its family once the account does not have it any more. */
export function current(provider, model, hears = false) {
  const there = offered[provider]?.filter(m => !hears || m.hears).map(m => m.name) ?? [];
  if (!there.length || there.includes(model)) return model;
  const family = m => m.match(/[a-z]+$/)?.[0], number = m => +(m.match(/\d+(\.\d+)?/)?.[0] ?? 0);
  return there.filter(m => family(m) === family(model)).sort((a, b) => number(b) - number(a))[0] ?? there[0];
}
for (const p of PLANS) {
  const { set } = p;
  p.set = gpu => {
    const patch = set(gpu);
    for (const job of ['asr', 'translate']) for (const k of CLIS) if (patch[job]?.models?.[k]) patch[job].models[k] = current(k, patch[job].models[k], job === 'asr');
    return patch;
  };
}
/** The larger model only where there is plenty of room. The other is hardly worse, and three times as fast. */
function own(gpu) { return { provider: 'local', local_model: (gpu?.gb ?? 0) > 10 ? 'large-v3' : 'large-v3-turbo', second: 'off' }; }

// Marks when heard once and translated by gpt-6.1-terra; seconds for a piece; dollars an hour.
const EARS = {
  'gemini gemini-helium': [93.9, 1.8, 0.5], 'gemini gemini-4-carbon': [93.9, 5, 1.2], 'gemini gemini-transcribe-1': [85.7, 1.5, 0.2],
  'elevenlabs scribe_v3': [91.7, 0.8, 0.22], 'openai gpt-transcribe': [85.7, 0.7, 0.27], 'deepseek tools/asr': [81.8, 1.1, 0.12],
  'codex gpt-6.3-astra': [96.5, 4.2, 0], 'local large-v3': [88.8, 1.1, 0], 'local large-v3-turbo': [87.5, 0.3, 0], 'agy gemini-helium': [93.9, 6.3, 0],
};
// What the translator makes of it, against gpt-6.1-terra; seconds for three lines; dollars an hour.
const PENS = {
  'openai gpt-6.1-terra': [0, 2.2, 0.4], 'openai gpt-6-luna': [-1.8, 1.6, 0.06], 'openai gpt-6.2-sol': [0.4, 1.8, 0.9],
  'deepseek deepseek-flash': [-3.1, 1.1, 0.1], 'gemini gemini-helium': [0.2, 1.7, 2], 'plamo ': [-6.4, 0.5, 0],
  'codex gpt-6-luna': [-1.8, 1.9, 0], 'codex gpt-6.1-terra': [0, 2.5, 0], 'agy gemini-helium': [0.2, 2.5, 0],
};
// Both in one step by the model that hears.
const ALONG = { 'codex gpt-6.3-astra': [96.5, 5.6, 0], 'agy gemini-helium': [93.6, 8.5, 0] };
// These models of Gemini did not take part. Their marks are those of engines that heard as well as they did in earlier tests.
const PARTLY = /^gemini gemini-(4-carbon|transcribe-1)/;
// Per cent of the five-hour quota of a paid account (Plus, Google AI Pro) that an hour of a live stream takes, as measured.
const QUOTA = {
  ear: { 'codex gpt-6.3-astra': 32, 'agy gemini-helium': 25 }, pen: { 'codex gpt-6.1-terra': 4, 'codex gpt-6-luna': 1, 'agy gemini-helium': 15 },
  along: { 'codex gpt-6.3-astra': 46, 'agy gemini-helium': 30 },
  video: { ear: {}, pen: { 'codex gpt-6.1-terra': 2, 'codex gpt-6-luna': 1, 'agy gemini-helium': 5 }, along: { 'codex gpt-6.3-astra': 25 } },
};
// In a recording one question takes many lines at once, which costs less. Where a service offers it, a better model listens again there.
const VIDEO = { 'openai gpt-6.1-terra': 0.26, 'openai gpt-6-luna': 0.04, 'openai gpt-6.2-sol': 0.53, 'deepseek deepseek-flash': 0.06, 'gemini gemini-helium': 1.2 }, CAREFUL = 2.4;
/** Whether hard parts of a recording are heard once more by a better model of the same service. */
export const careful = ({ asr }) => asr.provider === 'openai' && /transcribe|whisper/.test(asr.models.openai) && asr.careful !== 'off';
/** The same for a whole set of engines, or null where that is not known. */
export function quota(cfg, video = false) {
  const { asr } = cfg, pen = translator(cfg), both = pen === 'along';
  const used = [[both ? 'along' : 'ear', asr.provider, asr.models[asr.provider]], ...(both ? [] : [['pen', pen, cfg.translate.models[pen]]])].filter(([, p]) => CLIS.includes(p));
  const parts = used.map(([job, p, model]) => (video ? QUOTA.video[job] : QUOTA[job])[`${p} ${model}`]);
  return !parts.length || parts.includes(undefined) || used[0][1] !== used.at(-1)[1] ? null : parts.reduce((a, b) => a + b);
}
// Tested as a whole: heard by, once more by, translated by.
const TESTED = {
  'local large-v3|local|openai gpt-6.1-terra': 90.2, 'local large-v3|local|codex gpt-6.1-terra': 90.2, 'local large-v3|local|deepseek deepseek-flash': 85.7,
  'deepseek tools/asr|off|deepseek deepseek-flash': 76.6, 'elevenlabs scribe_v3|off|deepseek deepseek-flash': 89.5, 'local large-v3|off|openai gpt-6.1-terra': 88.8,
  'local large-v3|off|codex gpt-6.1-terra': 88.8, 'local large-v3|off|openai gpt-6.2-sol': 89.2, 'local large-v3|off|openai gpt-6-luna': 87,
  'local large-v3|off|codex gpt-6-luna': 87, 'local large-v3|off|deepseek deepseek-flash': 85.7, 'local large-v3|off|plamo ': 82.4,
  'local large-v3-turbo|off|openai gpt-6.1-terra': 87.5, 'local large-v3-turbo|off|codex gpt-6.1-terra': 87.5, 'elevenlabs scribe_v3|off|openai gpt-6.1-terra': 91.7,
  'elevenlabs scribe_v3|off|codex gpt-6.1-terra': 91.7, 'openai gpt-transcribe|off|openai gpt-6.1-terra': 85.7, 'openai gpt-transcribe|off|codex gpt-6.1-terra': 85.7,
  'deepseek tools/asr|off|openai gpt-6.1-terra': 81.8, 'deepseek tools/asr|off|codex gpt-6.1-terra': 81.8, 'codex gpt-6.3-astra|off|openai gpt-6.1-terra': 96.5,
  'gemini gemini-helium|off|openai gpt-6.1-terra': 93.9, 'gemini gemini-helium|off|codex gpt-6.1-terra': 93.9, 'agy gemini-helium|off|openai gpt-6.1-terra': 93.9,
  'local large-v3|off|gemini gemini-helium': 89, 'local large-v3|off|agy gemini-helium': 89,
};

/** Whether a translator makes use of what a second engine has heard. */
export const compares = pen => !['none', 'plamo', 'along'].includes(pen);

let here = { took: {}, shift: {}, times: {}, lost: [] };   // what the backend has found out about this computer and its connection
export const learn = speeds => { if (speeds) here = speeds; };
/** Whether a service did not answer when the connection was measured. */
export const lost = provider => !!here.lost?.includes(provider);

/** Seconds that an engine takes here: as measured, else the usual ones with the way to the service, or the speed of this computer. */
function takes(job, name, usual) {
  const provider = name.split(' ')[0], known = here.took[`${job} ${name}`];
  if (known !== undefined) return known;
  if (usual === undefined || usual === null) return null;
  return here.times[provider] ? usual * here.times[provider] : Math.max(usual * 0.3, usual + (here.shift[job]?.[provider] ?? 0));
}

/** The usual seconds for hearing and for translating a piece, or nothing where it was not tested. */
export function speed(cfg, gpu) {
  const { asr } = cfg, pen = translator(cfg), local = asr.provider === 'local', heard = `${asr.provider} ${local ? asr.local_model : asr.models[asr.provider]}`;
  if (pen === 'along') return { ear: takes('along', heard, ALONG[heard]?.[1]), pen: 0 };
  const penned = `${pen} ${cfg.translate.models[pen] ?? ''}`, ear = takes('ear', heard, EARS[heard]?.[1]);
  return { ear: local && gpu === null && !here.times.local ? null : ear, pen: pen === 'none' ? 0 : takes('pen', penned, PENS[penned]?.[1]) };
}

/** Seconds of one step by itself. For a model that translates what it hears, translating is what that takes on top of hearing alone. */
export function step(job, cfg, gpu) {
  const all = speed(cfg, gpu), ear = speed(mixed(cfg, { translate: { provider: 'none' } }), gpu).ear;
  if (job === 'asr') return ear;
  return translator(cfg) !== 'along' ? all.pen : all.ear === null || ear === null ? null : Math.max(0, all.ear - ear);
}

/** The models of a service that were tested. */
export const variants = (job, provider) => Object.keys(job === 'asr' ? EARS : PENS).filter(k => k.startsWith(`${provider} `)).map(k => k.slice(provider.length + 1)).filter(Boolean);

const level = (v, steps) => 1 + steps.filter(s => v > s).length;

/** What to expect of the settings: for each of the three a level from 0 to 5 and the figure in words. It costs less in a `video`. */
export function rate(cfg, gpu, video = false) {
  const { asr } = cfg, pen = translator(cfg), local = asr.provider === 'local';
  const heard = `${asr.provider} ${local ? asr.local_model : asr.models[asr.provider]}`, penned = `${pen} ${cfg.translate.models[pen] ?? ''}`;
  const both = pen === 'along', second = compares(pen) && (asr.second !== asr.provider || local) ? asr.second : 'off';
  const ear = (both ? ALONG : EARS)[heard], other = second === 'off' ? null : EARS[`${second} ${second === 'local' ? 'large-v3-turbo' : asr.models[second]}`], hand = both ? [0, 0, 0] : PENS[penned];
  const paid = [asr.provider, second, pen].some(p => CLIS.includes(p)), unknown = { level: 0, text: '暂无评测' };

  let good = both ? ear?.[0] : TESTED[`${heard}|${second}|${penned}`], sure = good !== undefined && !PARTLY.test(heard);
  if (good === undefined && ear && hand) {
    good = ear[0] + hand[0] + (second === 'off' ? 0 : local ? 1.4 : asr.provider === 'openai' ? 3.5 : 0.8);
  }
  const slow = (local && gpu === null), wait = ear && hand && !slow ? takes(both ? 'along' : 'ear', heard, ear[1]) + (both ? 0 : takes('pen', penned, hand[1])) : null;
  const price = ear && hand ? (video && careful(cfg) ? CAREFUL : ear[2]) + (other?.[2] ?? 0) + (video ? VIDEO[penned] ?? hand[2] : hand[2]) : null;
  // The cells go by the figure as it is written, so that equal figures have equal bars.
  const mark = Math.round(good), secs = Math.round(wait), money = price < 0.1 ? price?.toFixed(2) : price?.toFixed(1);
  return {
    good: pen === 'none' ? { level: 0, text: '不翻译' } : good === undefined ? unknown : { level: level(mark, [80, 85, 89, 93]), text: `${sure ? '' : '约 '}${mark} 分`, value: good },
    wait: away(cfg).length ? { level: 0, text: '无法连接', value: null } : pen === 'none' && ear && !slow ? { level: 1, text: `约 ${Math.max(1, Math.round(ear[1]))} 秒` } : wait === null ? { level: slow ? 5 : 0, text: slow ? '无独显，速度较慢' : '暂无评测', value: null }
      : { level: level(secs, [3, 5, 7, 9]), text: `约 ${secs} 秒` },
    cost: pen === 'none' && ear ? { level: level(ear[2], [0, 0.1, 0.4, 0.7, 1]) - 1, text: ear[2] ? `每小时 ${ear[2]} 美元` : '免费', value: ear[2] } : price === null ? { level: 0, text: '按服务商计费' }
      : price < 0.01 ? { level: 0, text: quota(cfg, video) ? `每小时 ${quota(cfg, video)}% 额度` : paid ? '仅消耗订阅额度' : '免费', value: 0 }
      : { level: level(price, [0.1, 0.4, 0.7, 1]), text: `每小时 ${money} 美元${paid ? '，另用订阅额度' : ''}`, value: price },
  };
}

const ROWS = [['good', '准确度'], ['wait', '延迟'], ['cost', '花费']];

/** The three bars, or some of them. */
export const bars = (r, rows = ['good', 'wait', 'cost']) => h('span', { class: 'bars' }, ROWS.filter(([k]) => rows.includes(k)).flatMap(([k, name]) => [
  h('span', {}, name), h('i', { 'data-of': k, 'aria-hidden': 'true' }, Array.from({ length: 5 }, (_, i) => h('b', { class: i < r[k].level ? 'full' : '' }))), h('span', { class: 'figure' }, r[k].text)]));

/** The services that these settings need and that do not answer at the moment, by name. */
export function away(cfg) {
  const pen = translator(cfg), used = new Set([cfg.asr.provider, compares(pen) ? cfg.asr.second : 'off', pen === 'along' ? cfg.asr.provider : pen]);
  return [...used].filter(lost).map(p => NAMES[p].replace(' API', ''));
}

export const KEY = '延迟指识别并翻译一段语音所需的处理时间';

export const mixed = (cfg, patch) => ({ ...cfg, asr: { ...cfg.asr, ...patch.asr, models: { ...cfg.asr.models, ...patch.asr?.models } }, translate: { ...cfg.translate, ...patch.translate, models: { ...cfg.translate.models, ...patch.translate?.models } } });

const holds = (have, want) => Object.entries(want).every(([k, v]) => typeof v === 'object' ? holds(have[k] ?? {}, v) : have[k] === v);
/** The recommendation that is in use, if it is one. */
export const chosen = (cfg, gpu) => PLANS.find(p => holds(cfg, p.set(gpu)))?.id;

/** What a choice takes, and whether it is there: [what, there]. */
export function needs(cfg, view, gpu, cli) {
  const pen = translator(cfg), { asr } = cfg, out = [], used = [...new Set([asr.provider, compares(pen) ? asr.second : 'off', pen])];
  if (asr.provider === 'local' || pen === 'plamo') out.push(['NVIDIA 显卡', gpu === undefined ? true : !!gpu]);
  for (const p of used) {
    if (CLIS.includes(p)) out.push([p === 'codex' ? 'OpenAI 订阅' : 'Gemini 订阅', !!cli?.[p]?.signed]);
    else if (cfg.providers[p]) out.push([p === 'custom' ? '自定义服务' : `${{ openai: 'OpenAI', elevenlabs: 'ElevenLabs', gemini: 'Gemini', deepseek: 'DeepSeek' }[p]} API Key`, p === 'custom' || cfg.providers[p].key_source !== 'none']);
  }
  return out;
}
