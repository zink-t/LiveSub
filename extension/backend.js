// The local program that fetches the stream, recognises speech and translates. Chrome starts it for
// us through native messaging; it ends by itself once no player page is left.

const HOST = 'com.livesub.host';
export const VERSION = '3.9.12';   // of the backend these pages belong to
export const extensionsPage = /\bEdg\//.test(navigator.userAgent) ? 'edge://extensions' : 'chrome://extensions';
let base = '';

async function answers(port) {
  try {
    const r = await fetch(`http://127.0.0.1:${port}/api/ping`, { signal: AbortSignal.timeout(1500) });
    const { app, version } = await r.json();
    return app === 'livesub' && version === VERSION;
  } catch { return false; }
}

/** Makes sure the backend runs. The error has `missing` set if it was never installed. */
export async function start() {
  let { port } = await chrome.storage.session.get('port');
  if (!port || !await answers(port)) {
    let reply;
    try { reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: 'start' }); }
    catch (e) { throw Object.assign(new Error(e.message), { missing: /not found|forbidden/i.test(e.message) }); }
    if (!reply?.port) throw new Error(reply?.error || '后端无响应');
    port = reply.port;
    await chrome.storage.session.set({ port });
  }
  base = `http://127.0.0.1:${port}`;
}

let line;
export const socket = () => line = new WebSocket(`${base.replace('http', 'ws')}/ws`);
/** Says something to the program, if it is there. */
export const tell = what => { if (line?.readyState === 1) line.send(JSON.stringify(what)); };
export const playlist = sid => `${base}/hls/${sid}/index.m3u8`;

export async function api(method, path, body) {
  let r;
  try {
    r = await fetch(base + path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) });
  } catch { throw new Error('后端无响应，请稍后重试'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `请求失败（${r.status}）`);
  return data;
}
