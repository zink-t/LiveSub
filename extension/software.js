import { VERSION, extensionsPage, api } from './backend.js';
import { h } from './panel.js';

export class Software {
  constructor($, toast) {
    this.$ = $;
    this.toast = toast;
    this.controls = h('div', {},
      this.note = h('p', { class: 'note', role: 'status' }),
      h('div', { class: 'inline' },
        this.check = h('button', { class: 'btn', type: 'button', onclick: () => this.request('check') }, '检查更新'),
        this.install = h('button', { class: 'btn primary', type: 'button', hidden: true, onclick: () => this.request('install') }, '一键更新'),
        h('a', { class: 'link', href: 'https://github.com/zink-t/LiveSub/releases/latest', target: '_blank', rel: 'noopener' }, '发布说明')));
    $('upgradeNow').onclick = () => this.request('install');
    $('upgradeLater').onclick = () => { this.dismissed = this.info.latest; $('upgrade').hidden = true; };
  }

  show(info) {
    if (!info || this.reloading) return;
    this.info = info;
    const { state, latest, message } = info;
    const busy = ['downloading', 'installing', 'ready'].includes(state);
    const label = {
      idle: '启动时自动检查更新', checking: '正在检查更新…', current: '已是最新正式版',
      available: '发现 LiveSub v' + latest + '，更新后自动重启。请保持开发者模式开启。',
      downloading: '正在下载 v' + latest + '…', installing: '正在校验并安装 v' + latest + '，请勿关闭…',
      ready: '已安装 v' + latest + '，正在重启 LiveSub…', error: message,
    }[state];
    this.note.textContent = 'LiveSub v' + VERSION + ' · ' + label;
    this.note.className = 'note' + (state === 'error' ? ' bad' : state === 'current' ? ' good' : '');
    this.check.disabled = busy || state === 'checking';
    this.install.hidden = !latest || busy;
    this.$('upgrade').hidden = !busy && (!latest || latest === this.dismissed);
    this.$('upgradeNote').textContent = label;
    this.$('upgradeNow').hidden = this.$('upgradeLater').hidden = busy;
    if (state === 'ready') {
      this.reloading = true;
      // Let the old server relinquish its lock. The background worker reopens the player.
      setTimeout(async () => {
        try {
          await chrome.storage.local.set({ renewal: { to: latest, open: true, tab: null } });
          chrome.runtime.reload();
        } catch {
          this.$('upgradeNote').textContent = '已更新，请在 ' + extensionsPage + ' 刷新 LiveSub。';
        }
      }, 1100);
    }
  }

  async request(action) {
    if (this.pending || this.reloading) return;
    this.pending = true;
    this.dismissed = '';
    try {
      const body = action === 'check' ? { action } : { action, version: this.info.latest };
      const info = await api('POST', '/api/update', body);
      this.show(info);
      if (info.state === 'error') this.toast(info.message);
    } catch (e) {
      if (!this.reloading) this.toast(e.message);
    } finally { this.pending = false; }
  }
}
