// Plays the delayed HLS copy of a stream and keeps it on the session's global timeline.
/* global Hls */

import { api, playlist } from './backend.js';

const TS_WRAP = 2 ** 33 / 90000;
const CUSHION = 1.5;   // seconds of picture that are enough
const LANDING = 5000;  // ms to wait at most for the picture at the place to go to
const STUCK = 6000;    // ms without a new picture, although there is more to play, until playing is set up anew
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));

export class Player extends EventTarget {
  constructor(video, still) {
    super();
    this.video = video;
    this.still = still;     // shows the last picture during a jump
    this.reset();
    this.timer = setInterval(() => this.tick(), 200);
    video.addEventListener('waiting', () => { this.stalled = true; this.emit('state'); });
    video.addEventListener('playing', () => { this.stalled = false; this.emit('state'); });
    video.addEventListener('pause', () => this.emit('state'));
    video.addEventListener('play', () => this.emit('state'));
    video.addEventListener('seeked', () => this.emit('state'));
    video.addEventListener('error', () => { if (this.hls && video.error?.code === MediaError.MEDIA_ERR_DECODE && this.status?.live) this.skipDamage(); });
  }

  emit(name) { this.dispatchEvent(new Event(name)); }

  reset() {
    this.unload();
    this.sid = null;
    this.status = null;
    this.skew = null;
    this.follow = true;     // keep the chosen distance to the live moment
    this.paused = false;    // paused by the viewer
    this.delay = 0;
    this.delayAt = 0;
    this.lastSeek = 0;
    this.goal = null;       // where a recording is to continue, until it does
    this.again = null;      // where a live stream is to continue after playing was set up anew, if not at the live moment
    this.rescues = 0;
    this.rescuedAt = -1e9;
    this.damaged = null;    // a live stream cannot be decoded from here to the next key frame
    this.damages = 0;
    this.damagedAt = -1e9;
    this.epoch = 0;         // of the backend; it counts the jumps that needed a new download
    this.jumping = false;
    clearTimeout(this.jumpTimer);
    this.resync = false;    // the viewer changed the delay: jumping back is fine
    this.fault = '';
    this.sync = this.sync ?? { mode: 'calm', total: 15 };
    this.elsewhere = null;  // the time on screen where a web page shows the picture itself, as that page tells it
    this.stops = 0;         // how often a picture close to the live moment has run dry
  }

  /** Forgets the present playlist, but not what the viewer chose. */
  unload() {
    this.hls?.destroy();
    this.hls = null;
    this.initPts = {};
    this.started = false;   // playback has begun
    this.holding = false;   // paused by us until subtitles catch up
    this.filling = false;   // paused by us until there is enough of the picture to go on without stopping again
    this.holdSince = 0;
    this.holdGrace = 0;
    this.landedAt = -1e9;
    this.landing = null;    // the place in a live stream to go to as soon as its picture is there
    this.stalled = false;
    this.beganWaiting = this.movedAt = performance.now();
    this.movedTo = -1;
    this.recoveries = 0;
  }

  setStatus(st) {
    if (st.sid !== this.sid) {
      this.reset();
      this.still.hidden = true;
      this.sid = st.sid;
      this.epoch = st.epoch;
      this.video.removeAttribute('src');
      this.video.load();
    } else if (st.epoch > this.epoch) {
      this.unload();
      this.epoch = st.epoch;
      this.goal = null;
    }
    if (st.live) this.goal = null;
    else if (!this.started && !this.jumping && !st.aside) this.goal = st.begin;
    this.status = st;
    const skew = Date.now() / 1000 - st.now;   // includes the delivery time, so the minimum is best
    this.skew = this.skew === null ? skew : Math.min(this.skew, skew);
    this.updateDelay();
  }

  // ------------------------------------------------------------ time mapping

  frag(t) {
    const list = this.hls?.latestLevelDetails?.fragments ?? this.hls?.levels?.[this.hls.currentLevel]?.details?.fragments;
    if (!list?.length) return null;
    return list.find(f => t >= f.start && t < f.start + f.duration) ?? (t < list[0].start ? list[0] : list[list.length - 1]);
  }

  /** hls.js time 0 corresponds to initPTS in the file, and file time 0 to the run's offset. */
  shift(t) {
    const cc = this.frag(t)?.cc;
    const run = this.status?.runs.find(r => r.cc === cc);
    if (!run || !(cc in this.initPts)) return null;
    return run.offset + this.initPts[cc];
  }

  /** The global time now on screen, or null before the first picture. */
  get time() {
    if (this.status?.aside) return this.elsewhere;
    const s = this.shift(this.video.currentTime);
    return s === null ? null : this.video.currentTime + s;
  }

  /** Whether the viewer wants to be as close to the live moment as possible: then the picture never waits for the subtitles. */
  get fast() { return this.sync.mode === 'near' && !!this.status?.live; }

  /** Seconds of picture to have before going on after a standstill. Very close to the live moment there are never that many. */
  get cushion() { return Math.min(CUSHION, Math.max(0.6, this.delay * 0.4)); }

  /** Seconds of picture that are at hand after the present one. */
  get ahead() {
    const t = this.video.currentTime, b = this.video.buffered;
    for (let i = b.length - 1; i >= 0; i--) if (b.start(i) <= t + 0.3) return Math.max(0, b.end(i) - t);
    return 0;
  }

  /** Where the viewer is, or will be once a jump has been carried out. */
  get position() { return this.goal ?? this.landing ?? this.time; }

  /** End of what is at hand. A copied picture begins at the key frame before the point asked for, which the backend cannot tell. */
  get playable() {
    const st = this.status, first = this.hls?.latestLevelDetails?.fragments[0];
    const start = first && st.first > 0 && !st.live ? this.shift(first.start) : null;
    return st.playable - (start === null ? 0 : clamp(st.first - start - first.start, 0, 15));
  }

  get liveMoment() {
    const st = this.status;
    return st?.line == null ? null : Date.now() / 1000 - this.skew + st.line;
  }

  get behind() {
    const t = this.time, l = this.liveMoment;
    return t === null || l === null ? null : l - t;
  }

  // ------------------------------------------------------------ delay

  updateDelay() {
    const st = this.status, now = performance.now();
    const want = st.suggested;
    // Grow at once, since subtitles would be late otherwise; shrink rarely, to avoid restless speed changes.
    const less = want < this.delay - 0.4 && now - this.delayAt > (this.fast ? 20000 : 45000);
    if (!this.started && !(st.aside && this.delay) || want > this.delay + 0.4 || less) {
      this.delay = want;
      this.delayAt = now;
    }
  }

  setSync(sync) {
    const changed = sync.mode !== this.sync.mode || sync.total !== this.sync.total;
    this.sync = { ...sync };
    this.delayAt = -1e9;
    if (this.status && changed) { this.updateDelay(); this.resync = this.started; }
  }

  // ------------------------------------------------------------ main loop

  /** Progress towards the first picture, 0..1. */
  get warmup() {
    const st = this.status;
    if (!st) return 0;
    if (!st.playable) return 0;
    return clamp((st.ready - this.startAt + 0.01) / this.startMargin, 0.05, 1);
  }

  get startAt() {
    const st = this.status;
    if (!st.live) return clamp(this.goal ?? st.first, st.first, Math.max(st.first, st.playable - 1));
    if (this.again !== null) return clamp(this.again, st.first, Math.max(st.first, st.playable - 1.5));
    return clamp(this.liveMoment - this.delay, st.first, Math.max(st.first, st.playable - (this.fast ? 1.5 : 3)));
  }

  get startMargin() { return this.status.live ? 1.5 : 3; }

  tick() {
    const st = this.status;
    if (!st || st.aside || this.epoch !== st.epoch) return;
    if (!this.started) {
      if (this.damaged !== null && !this.pastDamage()) return;
      if (st.state === 'error' || !st.playable || this.fault || performance.now() < this.rescuedAt + 1000 * this.rescues) return;
      const waited = (performance.now() - this.beganWaiting) / 1000;
      const at = this.startAt;
      const media = st.playable - (this.goal ?? at) >= (this.fast ? 1.5 : Math.min(4, st.segment + 1)) || st.state === 'ended';
      const subs = st.ready >= at + this.startMargin || st.problem || st.state === 'ended' || waited > this.delay + (this.fast ? 4 : 15);
      // A stream without backlog must first build up the chosen delay.
      const room = !st.live || st.edge - st.first >= Math.min(this.delay, 10) || waited > this.delay;
      if (media && subs && room) this.begin(at);
      return;
    }
    const t = this.time;
    this.lastTime = t ?? this.lastTime;
    if (this.stuck(t)) { this.rescue(); return; }
    if (t === null) return;
    if (this.landing !== null) { this.land(t); return; }
    if (this.goal !== null) {
      if (!this.video.currentTime || this.video.seeking) return;   // hls.js has yet to go to its start position
      if (Math.abs(this.goal - t) > 0.2) this.video.currentTime += this.goal - t;
      this.goal = null;
      this.jumping = false;
      this.emit('state');
      return;
    }
    if (this.paused || this.video.seeking) { this.video.playbackRate = 1; return; }
    if (st.quick && this.stalled && this.crossGap()) return;

    const live = this.liveMoment;
    if (this.fast) { this.keepClose(t, live, st); return; }
    this.filling = false;
    if (this.follow) this.holdForSubtitles(t, st);
    if (this.holding) return;
    if (this.video.paused && !this.video.ended) this.play();

    if (live === null || !this.follow || st.state !== 'running') { this.video.playbackRate = 1; return; }
    const diff = live - this.delay - t;        // > 0: too far behind, < 0: too close to live
    const now = performance.now();
    // Right after a reconnect the live moment is briefly underestimated, so jumping back is
    // reserved for the viewer asking for a different delay.
    if ((diff > 8 || (diff < -3 && this.resync)) && now - this.lastSeek > (this.resync ? 0 : 6000)) {
      this.resync = false;
      const goal = clamp(t + diff, st.first + 0.5, st.playable - 1.5);
      if (Math.abs(goal - t) > 3) { this.seek(goal, true); return; }
    }
    const rate = this.video.playbackRate;
    if (diff > 3 && st.ready > t + 2) this.video.playbackRate = 1.12;
    else if (diff > 0.8 || (rate > 1 && diff > 0.15)) this.video.playbackRate = st.ready > t + 1 ? 1.05 : 1;
    else if (diff < -0.8 || (rate < 1 && diff < -0.15)) this.video.playbackRate = diff < -3 ? 0.94 : 0.97;
    else this.video.playbackRate = 1;
  }

  /** Whether a live picture stands still although the backend has more of it. */
  stuck(t) {
    const { video, status: st } = this, now = performance.now(), at = video.currentTime;
    const idle = this.paused || this.holding || this.blocked || !st.live || st.state !== 'running' || t !== null && st.playable < t + 3;
    if (idle || Math.abs(at - this.movedTo) > 0.05 || this.has(at) && !this.stalled && !this.landing) { this.movedTo = at; this.movedAt = now; }
    if (now - this.rescuedAt > 60000) this.rescues = 0;
    return now - this.movedAt > STUCK;
  }

  /** Sets playing up anew at the live moment, or where the viewer was. Something in the picture has confused the browser. */
  rescue() {
    console.warn('playing was stuck', this.video.currentTime);
    this.rescuedAt = performance.now();
    if (this.rescues++ > 5) { this.fault = '播放卡顿，请重新打开直播'; this.movedAt = Infinity; this.emit('state'); return; }
    this.again = this.follow ? null : this.position;
    this.freeze();
    this.unload();
    this.emit('state');
  }

  /**
   * Some pictures got lost between the broadcaster and the site. Graphics cards refuse to decode what depends on them, which is
   * everything up to the next key frame, so trying again there, as hls.js does, would only mean to stop again and again.
   */
  skipDamage() {
    const now = performance.now(), t = this.time ?? this.lastTime ?? null;
    if (now - this.damagedAt > 20000) this.damages = 0;
    this.damagedAt = now;
    if (++this.damages > 15) { this.fault = '视频解码失败，请尝试切换清晰度'; this.unload(); this.emit('state'); return; }
    console.warn('the picture cannot be decoded', t);
    const list = this.status.quick ? null : this.hls.latestLevelDetails?.fragments, shift = this.shift(this.video.currentTime);
    this.freeze();
    this.damaged = t;
    this.damagedTo = null;
    if (list?.length && shift !== null) {   // every piece begins with a key frame
      const last = list[list.length - 1];
      this.damagedTo = (list.find(f => f.start + shift > t + 0.05)?.start ?? last.start + last.duration) + shift;
    }
    this.unload();
    this.emit('state');
  }

  /** Whether there is a key frame after the damage, with enough behind it to go on from there. */
  pastDamage() {
    const st = this.status, to = this.damagedTo ?? st.keys?.find(k => k > this.damaged + 0.05) ?? null;
    if ((to === null || to > st.playable - 1.5) && performance.now() - this.damagedAt < 12000) return false;
    this.again = to;
    this.damaged = null;
    return true;
  }

  /** The last moment before `t` at which the picture can begin, where that is not simply every piece. */
  keyBefore(t) {
    const { keys = [] } = this.status;
    return keys.findLast(k => k <= t) ?? keys[0] ?? null;
  }

  has(at) {
    const b = this.video.buffered;
    for (let i = 0; i < b.length; i++) if (b.start(i) <= at && b.end(i) > at + 0.2) return true;
    return false;
  }

  /** Where loading went on after a jump, the picture up to the next key frame is missing. */
  crossGap() {
    const { video } = this, t = video.currentTime, b = video.buffered;
    if (this.has(t)) return false;
    for (let i = 0; i < b.length; i++) if (b.start(i) > t && b.start(i) < t + 10) { video.currentTime = b.start(i) + 0.05; return true; }
    return false;
  }

  landAt(t) {
    this.landing = t;
    this.landSince = performance.now();
    this.nudged = false;
  }

  /** Goes to the wanted place once its picture is there. Loading had to begin at a key frame before it. */
  land(t) {
    const { video } = this;
    if (this.follow) this.landing = Math.max(this.landing, this.startAt);   // the live moment moves on in the meantime
    let at = video.currentTime + this.landing - t;
    const waited = performance.now() - this.landSince, b = video.buffered;
    // The key frame comes a little later in its piece, or what came after it was lost and there is only something further on.
    const far = waited > 800 && !this.has(at) ? 8 : 0.6;
    for (let i = b.length - 1; i >= 0; i--) if (b.start(i) > at && b.start(i) < at + far && (far < 1 || b.end(i) > b.start(i) + 0.5)) at = b.start(i) + 0.02;
    if (!this.has(at) && waited < LANDING && this.status.state === 'running') {
      if (waited > LANDING / 3 && !this.nudged) { this.nudged = true; this.hls.startLoad(video.currentTime); }
      return;
    }
    this.landing = null;
    this.landedAt = performance.now();
    if (Math.abs(at - video.currentTime) > 0.05) video.currentTime = Math.max(0, at);
    if (!this.paused) this.play();
    this.emit('state');
  }

  /** Stays close to the live moment without running dry. */
  keepClose(t, live, st) {
    const { video, ahead } = this, now = performance.now();
    this.holding = false;
    if (this.filling) {
      // Going on with the first bit that arrives would only mean to stop again a moment later.
      if (ahead < this.cushion && now - this.fillSince < 8000 && st.state === 'running') return;
      this.filling = false;
      this.emit('state');
    } else if (ahead < 0.08 && this.stalled && st.state === 'running') {
      this.filling = true;
      this.fillSince = now;
      this.stops++;
      video.pause();
      this.emit('state');
      return;
    }
    if (video.paused && !video.ended) this.play();
    if (live === null || !this.follow || st.state !== 'running') { video.playbackRate = 1; return; }
    const diff = live - this.delay - t, rate = video.playbackRate;   // > 0: too far behind
    // At first the live moment is still being found out, as what the site keeps in store arrives in one go. Then a jump is over sooner than a chase.
    const early = now - this.landedAt < 15000 && diff > 1.5 && this.has(video.currentTime + diff + 1);
    if (early) { this.landedAt = now - 7000; this.seek(t + diff, true); return; }
    if ((diff > 6 || diff < -3 && this.resync) && now - this.lastSeek > (this.resync ? 0 : 6000)) {
      const goal = clamp(t + diff, st.first + 0.5, st.playable - this.cushion);
      this.resync = false;
      if (Math.abs(goal - t) > 3) { this.seek(goal, true); return; }
    }
    if (diff > 3 && ahead > this.cushion + 1) video.playbackRate = 1.12;
    else if ((diff > 0.6 || rate > 1 && diff > 0.1) && ahead > this.cushion) video.playbackRate = 1.05;
    else if (diff < -0.2 || rate < 1 && diff < -0.05 || diff < 0.6 && ahead < 0.5) video.playbackRate = diff < -2 ? 0.94 : 0.97;
    else video.playbackRate = 1;
  }

  /** The picture does not run past the point where subtitles are final, except close to the live moment. */
  holdForSubtitles(t, st) {
    const now = performance.now();
    if (this.holding) {
      const enough = st.ready > t + 1.2 || st.state === 'ended' || st.problem;
      if (enough || now - this.holdSince > (st.live ? 8000 : 25000)) {
        this.holding = false;
        this.holdGrace = enough ? 0 : now + 60000;
        this.play();
        this.emit('state');
      }
    } else if (t + 0.25 > st.ready && !st.problem && st.state === 'running' && now > this.holdGrace) {
      this.holding = true;
      this.holdSince = now;
      this.video.pause();
      this.emit('state');
    }
  }

  begin(at) {
    this.started = true;
    this.again = null;
    const { quick } = this.status, key = this.keyBefore(at);
    if (key !== null) this.landAt(at);
    const hls = this.hls = new Hls({
      // The first playlist starts at hls.js time 0. The controller corrects any remaining error.
      startPosition: Math.max(0, (key ?? at) - this.status.first) + 0.05,
      // Pieces that do not begin with a key frame would send it back from one to the next, up to the very first.
      forceKeyFrameOnDiscontinuity: !quick,
      workerPath: 'vendor/hls.worker.js',   // extensions may not start workers from generated code
      lowLatencyMode: !!quick,   // asks for the next piece at once, and the backend answers as soon as there is one
      liveDurationInfinity: true,
      maxLiveSyncPlaybackRate: 1,     // the speed is controlled here, not by hls.js
      liveSyncDuration: 6,
      liveMaxLatencyDuration: 1e6,
      maxBufferLength: 40,
      maxMaxBufferLength: 90,
      backBufferLength: 90,
      manifestLoadingMaxRetry: 6,
      levelLoadingMaxRetry: 8,
      fragLoadingMaxRetry: 8,
    });
    hls.on(Hls.Events.INIT_PTS_FOUND, (_, d) => {
      // After a reconnect the value is negative, which hls.js reports wrapped around the 33-bit MPEG-TS clock.
      const s = d.initPTS / d.timescale;
      this.initPts[d.frag.cc] = s > TS_WRAP / 2 ? s - TS_WRAP : s;
    });
    hls.once(Hls.Events.FRAG_BUFFERED, () => { if (!this.paused && this.landing === null) this.play(); this.emit('state'); });
    hls.on(Hls.Events.ERROR, (_, e) => this.onError(e));
    hls.loadSource(playlist(this.sid));
    hls.attachMedia(this.video);
    this.emit('state');
  }

  onError(e) {
    if (!e.fatal) return;
    console.warn('hls.js', e.type, e.details, e.reason ?? '');
    if (e.type === Hls.ErrorTypes.MEDIA_ERROR && this.status.live) {
      this.skipDamage();
    } else if (this.recoveries++ > 8) {
      this.fault = `播放出错：${e.details}`;
      this.emit('state');
    } else if (e.type === Hls.ErrorTypes.MEDIA_ERROR) {
      this.hls.recoverMediaError();
      this.play();
    } else {
      setTimeout(() => this.hls?.startLoad(), 1000);
    }
  }

  async play() {
    try { await this.video.play(); this.blocked = false; }
    catch (e) {
      if (e.name !== 'NotAllowedError') return;
      // Browsers refuse sound before the first click. Start silently and say so.
      this.blocked = true;
      this.video.muted = true;
      try { await this.video.play(); } catch { /* the viewer can still press play */ }
      this.emit('blocked');
    }
  }

  toggle() {
    if (!this.started && !this.jumping) return;
    if (this.video.ended && !this.status.live) {   // from the beginning once more
      this.paused = false;
      this.seek(this.status.seekable ? 0 : this.status.first);
      return;
    }
    this.paused = !this.paused;
    if (this.paused) { this.holding = this.filling = false; this.video.pause(); }
    else {
      if (this.behind !== null && this.behind - this.delay > 3) this.follow = false;
      if (this.landing === null) this.play();
    }
    this.emit('state');
  }

  /** Jump to a global time. A jump by the viewer stops following the live moment. */
  seek(t, own = false) {
    const st = this.status, cur = this.time;
    if (!this.started && !this.jumping) return;
    const last = Math.max(st.first + 0.1, this.playable - (st.state === 'ended' ? 0.3 : 1));
    if (st.seekable) {
      t = clamp(t, 0, Math.max(0, st.duration - 1));
      const near = st.state === 'ended' && t > last && st.duration - last < 5;
      if (this.jumping || cur === null || t < st.first || t > last && !near) { this.jump(t); return; }
    }
    if (cur === null) return;
    const goal = clamp(t, st.first + 0.1, last);
    this.lastSeek = performance.now();
    if (!own) this.follow = this.liveMoment !== null && Math.abs(this.liveMoment - this.delay - goal) < 2;
    this.holding = this.filling = false;
    this.goal = this.landing = null;
    const at = Math.max(0, this.video.currentTime + goal - cur), key = this.has(at) ? null : this.keyBefore(goal);
    if (key !== null) {
      this.freeze();
      this.video.pause();
      this.landAt(goal);
      this.video.currentTime = Math.max(0, at + key - goal + 0.05);
    } else {
      this.video.currentTime = at;
      if (!this.paused) this.play();
    }
    this.emit('state');
  }

  /** Keeps what is on screen, which would be black until the new place has arrived. */
  freeze() {
    const { video, still } = this;
    if (video.readyState < 2 || !video.videoWidth) return;   // nothing new to keep, such as during another jump
    still.width = video.videoWidth;
    still.height = video.videoHeight;
    still.getContext('2d').drawImage(video, 0, 0);
    still.hidden = false;
  }

  /** Continues a recording at a moment that has not been fetched. */
  jump(t) {
    this.freeze();
    this.unload();
    this.jumping = true;
    this.goal = t;
    this.epoch = Infinity;   // of no use until the backend has turned to the new place
    clearTimeout(this.jumpTimer);
    // Repeated key presses add up to one jump.
    this.jumpTimer = setTimeout(async () => {
      const sid = this.sid;
      try {
        const { epoch } = await api('POST', '/api/seek', { sid, t });
        if (sid === this.sid && this.goal === t) this.epoch = epoch;
      } catch (e) {
        if (sid === this.sid) { this.fault = e.message; this.emit('state'); }
      }
    }, 250);
    this.emit('state');
  }

  goLive() {
    this.follow = true;
    this.paused = false;
    this.landing = null;
    this.lastSeek = 0;
    this.play();
    this.emit('state');
  }
}
