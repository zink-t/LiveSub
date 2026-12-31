// What this page notices, for finding out what went wrong. The program keeps it with its own record; where that does not run, the page
// has at least its own part to give away.

import { VERSION, api, tell } from './backend.js';

const MOST = 400;
const lines = [];

/** Writes something down, with the time. */
export function note(...what) {
  if (lines.length >= MOST) return;   // the beginning says more than the thousandth time
  const text = what.map(x => x instanceof Error ? x.stack || x.message : typeof x === 'object' ? JSON.stringify(x) : String(x)).join(' ').slice(0, 2000);
  lines.push(`${new Date().toLocaleTimeString('zh-CN', { hour12: false })} ${text}`);
  tell({ type: 'note', text });
}

/** Everything as a file. `more` is what the page is doing now. */
export async function exportLog(more) {
  const own = { ...more, browser: navigator.userAgent, extension: VERSION, screen: `${screen.width}x${screen.height}, ${devicePixelRatio}` };
  let text;
  try { ({ text } = await api('POST', '/api/log', { page: own, lines })); }
  catch (e) { text = `======== LiveSub 日志 ========\n后台没有运行：${e.message}\n${Object.entries(own).map(([k, v]) => `${k}：${typeof v === 'object' ? JSON.stringify(v) : v}`).join('\n')}\n\n${lines.join('\n')}\n`; }
  const now = new Date(), two = n => String(n).padStart(2, '0');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + text], { type: 'text/plain' }));
  a.download = `LiveSub日志-${VERSION}-${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}.txt`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  return a.download;
}

addEventListener('error', e => note('页面出错', e.error ?? `${e.message} ${e.filename}:${e.lineno}`));
addEventListener('unhandledrejection', e => note('页面出错', e.reason ?? ''));
for (const kind of ['warn', 'error']) {
  const real = console[kind];
  console[kind] = (...what) => { real.apply(console, what); note(...what); };
}
