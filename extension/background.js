// Remembers which media each tab loads, tells the player page what is being played, and opens that page.

const MEDIA_PATH = /\.(m3u8|mpd|flv)$/i;
const MEDIA_TYPE = /mpegurl|dash\+xml|video\/x-flv/i;
const formOf = type => /mpegurl/i.test(type) ? 'hls' : /dash\+xml/i.test(type) ? 'dash' : /x-flv/i.test(type) ? 'flv' : '';
const KEEP = 12;
const FILTER = { urls: ['http://*/*', 'https://*/*'], types: ['main_frame', 'xmlhttprequest', 'media', 'other'] };

// ------------------------------------------------------------ media seen per tab

// The worker is stopped when idle, so the list lives in session storage. Writes are queued per
// tab because two requests can finish at the same moment.
const queues = new Map();
const keyOf = tabId => `tab${tabId}`;

function change(tabId, fn) {
  const next = (queues.get(tabId) ?? Promise.resolve()).then(async () => {
    const key = keyOf(tabId), list = (await chrome.storage.session.get(key))[key] ?? [];
    const out = fn(list);
    if (out) await chrome.storage.session.set({ [key]: out });
  }).catch(() => {});
  queues.set(tabId, next);
  return next;
}

const mediaOf = async tabId => {
  await queues.get(tabId);
  const key = keyOf(tabId);
  return (await chrome.storage.session.get(key))[key] ?? [];
};

const plain = url => url.split(/[?#]/)[0];
const loaded = new Map(); // tab -> what else it has fetched, as far as the worker was awake. For gather()
const sent = new Map();   // requestId -> the headers the page used; some servers insist on them

function remember(tabId, url, headers, form = '') {
  change(tabId, list => {
    const old = list.find(m => plain(m.url) === plain(url));
    // Live playlists are fetched every few seconds: keep the place in the list, refresh the token.
    if (old) {
      if (old.url === url) return null;
      Object.assign(old, { url, headers }, form && { form });
      return list;
    }
    return [...list, { url, headers, form }].slice(-KEEP);
  });
}

chrome.webRequest.onBeforeSendHeaders.addListener(d => {
  if (d.tabId < 0) return;
  if (d.type === 'main_frame') { loaded.delete(d.tabId); change(d.tabId, () => []); return; }
  const headers = {};
  for (const h of d.requestHeaders ?? []) {
    if (['referer', 'origin', 'user-agent'].includes(h.name.toLowerCase())) headers[h.name] = h.value;
  }
  if (MEDIA_PATH.test(plain(d.url))) remember(d.tabId, d.url, headers);
  else {
    sent.set(d.requestId, headers);
    if (sent.size > 300) sent.delete(sent.keys().next().value);
  }
}, FILTER, ['requestHeaders', 'extraHeaders']);

chrome.webRequest.onHeadersReceived.addListener(d => {
  const headers = sent.get(d.requestId);
  sent.delete(d.requestId);
  if (d.tabId < 0 || d.type === 'main_frame' || !headers) return;
  const type = d.responseHeaders?.find(h => h.name.toLowerCase() === 'content-type')?.value ?? '';
  if (MEDIA_TYPE.test(type)) remember(d.tabId, d.url, headers, formOf(type));
  else if (!/^(image|font)\//i.test(type)) loaded.set(d.tabId, [...(loaded.get(d.tabId) ?? []).filter(r => plain(r.url) !== plain(d.url)), { url: d.url, type }].slice(-80));
}, FILTER, ['responseHeaders']);

chrome.tabs.onRemoved.addListener(tabId => {
  loaded.delete(tabId);
  queues.delete(tabId);
  chrome.storage.session.remove(keyOf(tabId));
});

/** Runs inside the page: pauses what plays, so that nothing is fetched and heard twice. Returns whether something was playing. */
function halt() {
  const all = [];
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      if (el instanceof HTMLMediaElement) all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const playing = all.filter(v => !v.paused && !v.ended);
  // Some sites start again by themselves, or have only begun to load. What the viewer starts goes on.
  const again = e => { if (e.target instanceof HTMLMediaElement && !navigator.userActivation?.isActive) e.target.pause(); };
  const places = [document, ...all];
  for (const x of places) x.addEventListener('play', again, true);
  setTimeout(() => { for (const x of places) x.removeEventListener('play', again, true); }, 15000);
  for (const v of playing) v.pause();
  return playing.length > 0;
}

/** Pauses the tab that a player took over. */
async function pause(tabId) {
  const frames = await within(chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: halt }), 1500);
  return !!frames?.some(f => f.result);
}

// ------------------------------------------------------------ what is playing

/** Runs inside the page: the state of its largest video, and media it loaded before we were listening. */
function inspect() {
  const all = [];
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      if (el instanceof HTMLMediaElement) all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const area = v => v.clientWidth * v.clientHeight;
  const busy = v => !v.paused && !v.ended && v.readyState > 2;
  const v = all.sort((a, b) => busy(b) - busy(a) || area(b) - area(a))[0];
  const loaded = performance.getEntriesByType('resource').map(e => e.name).filter(u => /^https?:[^?#]+\.(m3u8|mpd|flv)([?#]|$)/i.test(u)).slice(-6);
  if (!v) return loaded.length ? { loaded, page: location.href } : null;
  return {
    loaded, page: location.href, playing: busy(v), area: area(v), silent: v.muted || v.volume === 0,
    live: v.duration === Infinity || v.duration > 1e6,
    src: /^https?:/.test(v.currentSrc) ? v.currentSrc : '',
    // Where the viewer is in a recording. The first seconds do not count, nor do advertisements.
    at: v.duration > 90 && v.duration < 1e6 && v.currentTime > 10 && v.currentTime < v.duration - 10 ? v.currentTime : 0,
  };
}

/** Runs inside the page: how it describes the programme it shows. Nothing else is read, such as comments or the viewer's name. */
function programme() {
  // Sites that change videos without loading a page leave the old description behind.
  const own = document.querySelector('link[rel=canonical]')?.href || document.querySelector('meta[property="og:url"]')?.content;
  if (own) {
    let u;
    try { u = new URL(own, location.href); } catch { return null; }
    const here = new URLSearchParams(location.search);
    if (u.pathname.replace(/\/$/, '') !== location.pathname.replace(/\/$/, '') || [...u.searchParams].some(([k, v]) => here.get(k) !== v)) return null;
  }
  const meta = {};
  for (const m of document.querySelectorAll('meta[content]')) {
    const name = (m.getAttribute('property') || m.name).toLowerCase();
    if (/^(og:(title|description|video:\w+)|twitter:(title|description)|description|keywords|author)$/.test(name) && !meta[name]) meta[name] = m.content.slice(0, 5000);
  }
  return { meta, data: [...document.querySelectorAll('script[type="application/ld+json"]')].slice(0, 8).map(s => s.textContent).filter(t => t.length < 200000) };
}

const within = (promise, ms) => Promise.race([promise, new Promise(r => setTimeout(r, ms, null))]);

/** What the frames of a tab say, and the one with the video that is watched. */
async function look(tabId) {
  const frames = await within(chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: inspect }).catch(() => null), 1500) ?? [];
  let best = null;
  for (const f of frames) if (f.result?.area !== undefined && (!best || f.result.playing - best.result.playing || f.result.area - best.result.area) > 0) best = f;
  return { all: frames.map(f => f.result), best: best?.result ?? null, frameId: best?.frameId ?? null };
}

/** Brings to the video of a tab what lays subtitles over it. Returns the frame it is in, or null without a video. */
async function overlay(tabId) {
  const { best, frameId } = await look(tabId);
  if (!best?.area) return null;
  // A page that is still loading is not waited for, and one that does not answer not for ever.
  const done = await within(chrome.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, files: ['draw.js', 'pick.js', 'overlay.js'], injectImmediately: true }), 5000);
  return done ? frameId : null;
}

async function describe(tab) {
  const media = await mediaOf(tab.id);
  let best = null;
  if (!tab.discarded) {
    const seen = await look(tab.id);
    best = seen.best;
    for (const r of seen.all) {
      for (const url of r?.loaded ?? []) {
        if (!media.some(m => plain(m.url) === plain(url))) media.push({ url, headers: { Referer: r.page, 'User-Agent': navigator.userAgent } });
      }
    }
  }
  if (best?.src && !media.some(m => m.url === best.src)) media.unshift({ url: best.src, headers: { Referer: tab.url } });
  return {
    tabId: tab.id, url: tab.url, title: tab.title || tab.url, media,
    playing: !!best?.playing && (best.area > 40000 || !!tab.audible), live: !!best?.live, at: best?.at ?? 0, audible: !!tab.audible, seen: tab.lastAccessed ?? 0,
    has: !!best || media.length > 0 || !!tab.audible,
  };
}

async function pageOf(tabId) {
  const [frame] = await within(chrome.scripting.executeScript({ target: { tabId }, func: programme }).catch(() => []), 1500) ?? [];
  return frame?.result ?? null;
}

// ------------------------------------------------------------ for videos that are hard to get at

/** The part of a host's name that its owner has registered, as in signin.py. */
function siteOf(url) {
  const host = new URL(url).hostname, parts = host.split('.');
  if (/^[\d.]+$|:/.test(host)) return host;
  return parts.slice(/^(co|com|net|org|ne|or|ac|ed|go|gov|edu)\.[a-z]{2}$/.test(parts.slice(-2).join('.')) ? -3 : -2).join('.');
}

/** The cookies of the sites that these addresses are on. The backend, on this computer, uses them for what only members may watch. */
async function cookies(urls) {
  const sites = new Set();
  for (const u of urls) { try { sites.add(siteOf(u)); } catch { /* not an address */ } }
  const all = await Promise.all([...sites].slice(0, 6).map(domain =>
    chrome.cookies.getAll({ domain, partitionKey: {} }).catch(() => chrome.cookies.getAll({ domain }))));   // older ones know no partitions
  return all.flat().map(({ name, value, domain, path, secure, hostOnly, expirationDate }) => ({ name, value, domain, path, secure, hostOnly, expirationDate }));
}

/** Runs inside the page: its source as it is now, and what it has loaded. */
function source() {
  return {
    url: location.href, title: document.title, html: document.documentElement.outerHTML.slice(0, 1_200_000),
    requests: performance.getEntriesByType('resource').filter(e => !['img', 'css', 'link', 'beacon', 'image'].includes(e.initiatorType) && /^https?:/.test(e.name) && !/\.(png|jpe?g|gif|webp|svg|css|woff2?)([?#]|$)/i.test(e.name))
      .slice(-60).map(e => ({ url: e.name, type: e.initiatorType })),
  };
}

/** Runs inside a page that was opened only to be looked at: most load their video no sooner than it plays. */
function begin() {
  for (const v of document.querySelectorAll('video')) if (v.paused) { v.muted = true; v.play().catch(() => {}); }
}

const bare = url => (url ?? '').split('#')[0].replace(/\/$/, '');
const rest = ms => new Promise(r => setTimeout(r, ms));

/** All that can be known about a page without knowing the site. It is opened for a moment if it is not open. */
async function gather({ url, tabId }) {
  let tab = Number.isInteger(tabId) ? await chrome.tabs.get(tabId).catch(() => null) : null;
  if (bare(tab?.url) !== bare(url)) tab = (await chrome.tabs.query({})).find(t => bare(t.url) === bare(url) && !t.discarded);
  const visit = !tab;
  if (visit) {
    const here = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    tab = await chrome.tabs.create({ url, index: here[0] ? here[0].index + 1 : undefined });   // pages in the background load no video
    await chrome.tabs.update(tab.id, { muted: true });
    for (let i = 0; i < 24 && (await chrome.tabs.get(tab.id)).status !== 'complete'; i++) await rest(500);
    for (let i = 0; i < 6 && !(await mediaOf(tab.id)).length; i++) {
      await rest(1000);
      await within(chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, func: begin }).catch(() => null), 1000);
    }
  }
  try {
    const read = target => within(chrome.scripting.executeScript({ target: { tabId: tab.id, ...target }, func: source, injectImmediately: true }).catch(() => null), 4000);
    const frames = (await read({ allFrames: true }) ?? await read({}) ?? []).map(f => f.result).filter(Boolean);   // one frame that hangs holds up all of them
    frames.sort((a, b) => (bare(b.url) === bare(url)) - (bare(a.url) === bare(url)) || b.html.length - a.html.length);
    const { media, title, url: now } = await describe(await chrome.tabs.get(tab.id)), seen = new Map();
    for (const r of [...frames.flatMap(f => f.requests), ...loaded.get(tab.id) ?? []]) seen.set(r.url, r);
    return { url, title, media, frames: frames.slice(0, 5).map(({ url: u, html }) => ({ url: u, html: html.slice(0, u === now ? 1_200_000 : 400_000) })), requests: [...seen.values()].slice(-120) };
  } finally {
    if (visit) await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

async function tabs() {
  const all = (await chrome.tabs.query({})).filter(t => /^https?:/.test(t.url ?? ''));
  const list = (await Promise.all(all.map(describe))).filter(t => t.has);
  const rank = t => (t.playing ? 4 : 0) + (t.audible ? 2 : 0) + (t.live ? 1 : 0);
  return list.sort((a, b) => rank(b) - rank(a) || b.seen - a.seen);
}

// ------------------------------------------------------------ the player page

const PLAYER = chrome.runtime.getURL('player.html');

// Straight after it was added to Chrome the player page comes up, with the guide for new viewers. The installer waits for that, too.
// So it does after the player had the extension loaded anew, see loadAnew() in app.js, which closes all of its pages.
chrome.runtime.onInstalled.addListener(async ({ reason }) => {
  const { renewal } = await chrome.storage.local.get('renewal');
  if (reason === 'install') chrome.tabs.create({ url: PLAYER });
  else if (renewal?.open) {
    await chrome.storage.local.set({ renewal: { ...renewal, open: false } });
    chrome.tabs.create({ url: Number.isInteger(renewal.tab) ? `${PLAYER}?tab=${renewal.tab}` : PLAYER });
  }
});

chrome.action.onClicked.addListener(async tab => {
  if (tab.url?.startsWith(PLAYER)) return;
  const wanted = /^https?:/.test(tab.url ?? '') ? tab.id : null;
  const open = (await chrome.runtime.getContexts({ contextTypes: ['TAB'] })).find(c => c.documentUrl?.startsWith(PLAYER));
  if (!open) {
    chrome.tabs.create({ url: wanted === null ? PLAYER : `${PLAYER}?tab=${wanted}`, index: tab.index + 1 });
    return;
  }
  const show = async () => {
    await chrome.tabs.update(open.tabId, { active: true });
    await chrome.windows.update(open.windowId, { focused: true });
  };
  // The player stays in the background, as the web page goes on playing itself. It comes up by itself should there be something to do.
  if (wanted === null) await show();
  if (wanted !== null) chrome.runtime.sendMessage({ cmd: 'open', to: open.tabId, tabId: wanted }).catch(show);
});

chrome.runtime.onMessage.addListener(({ cmd, tabId, url, urls }, _sender, reply) => {
  const run = {
    tabs,
    tab: async () => describe(await chrome.tabs.get(tabId)),
    page: () => pageOf(tabId),
    pause: () => pause(tabId),
    overlay: () => overlay(tabId),
    cookies: () => cookies(urls),
    gather: () => gather({ url, tabId }),
  }[cmd];
  if (!run) return;
  run().then(reply, () => reply(null));
  return true;
});
