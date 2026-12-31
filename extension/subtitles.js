import './draw.js';

export const { UI_DEFAULTS, FONTS, Subtitles, withGaps } = globalThis.livesubDraw;

/** The subtitles as a file, with the lines up for as long as in the player: until they are read, or the next one comes. */
export function toSrt(cues, mode, { marks, order } = {}) {
  const f = t => {
    const ms = Math.max(0, Math.round(t * 1000)), p = (n, w = 2) => String(n).padStart(w, '0');
    return `${p(Math.floor(ms / 3600000))}:${p(Math.floor(ms / 60000) % 60)}:${p(Math.floor(ms / 1000) % 60)},${p(ms % 1000, 3)}`;
  };
  return cues.filter(Subtitles.visible).map((c, i, all) => {
    const zh = marks === 'gaps' ? withGaps(c.zh ?? '', ' ') : c.zh, both = order === 'src-first' ? [c.src, zh] : [zh, c.src];
    const text = mode === 'both' && zh && zh !== c.src ? both.join('\n') : mode !== 'src' && zh || c.src;
    const end = Math.max(c.s + 0.5, Math.min(Subtitles.until(c), all[i + 1]?.s ?? Infinity));
    return `${i + 1}\n${f(c.s)} --> ${f(end)}\n${text}\n`;
  }).join('\n');
}
