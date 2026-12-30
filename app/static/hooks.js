'use strict';

/* 客户意向回调通知：轮询未读数、toast、点击铃铛查看回调列表并标记已读。 */
window.initHooks = function ({ $, h, apiFetch, toast, openTask }) {
  const tr = (key, vars) => window.I18N.t(key, vars);
  const API = '/api/hooks/events';
  const dialog = $('hookModal');
  const listEl = $('hookList');
  const badge = $('hookBadge');
  let events = [];
  let maxId = 0;
  let primed = false;

  const fmtTime = iso => {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const p = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  };

  function setBadge(n) {
    const count = Math.max(0, Number(n) || 0);
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.hidden = count === 0;
    $('hookBell').classList.toggle('hook-has-unread', count > 0);
  }

  function row(e) {
    const title = e.task_title || tr('app.hooks.task.deleted');
    return h('article', { class: `hook-row${e.seen ? '' : ' hook-row-new'}` },
      h('div', { class: 'hook-row-head' },
        h('strong', { text: e.company || tr('app.hooks.company.unknown') }),
        h('span', { class: 'hook-tag', text: e.seen ? tr('app.hooks.seen') : tr('app.hooks.new.intent') }),
        h('time', { text: fmtTime(e.ts) })),
      h('p', { class: 'hook-line', text: tr('app.hooks.from.task', { title, id: e.task_id }) }),
      h('p', { class: 'hook-line', text: tr('app.hooks.recipient', { recipient: e.recipient || '—' }) }),
      e.subject ? h('p', { class: 'hook-line', text: tr('app.hooks.subject', { subject: e.subject }) }) : null,
      h('p', { class: 'hook-meta', text: [
        e.result_id != null ? tr('app.hooks.meta.company', { id: e.result_id }) : '',
        e.ip ? tr('app.hooks.meta.ip', { ip: e.ip }) : '',
        e.referer ? tr('app.hooks.meta.referer', { referer: e.referer }) : '',
        e.user_agent ? tr('app.hooks.meta.ua', { ua: e.user_agent }) : '',
      ].filter(Boolean).join(' · ') }),
      e.task_exists ? h('div', { class: 'hook-row-actions' },
        h('button', {
          type: 'button', class: 'btn btn-outline btn-sm', text: tr('app.hooks.view.task'),
          on: { click: () => { dialog.close(); if (typeof openTask === 'function') openTask(e.task_id); } },
        })) : null);
  }

  function render() {
    if (!events.length) {
      listEl.replaceChildren(h('p', { class: 'hook-empty', text: tr('app.hooks.empty') }));
      return;
    }
    listEl.replaceChildren(...events.map(row));
  }

  async function refresh(manual) {
    try {
      const data = await apiFetch(`${API}?limit=100`);
      const previous = maxId;
      events = data.items || [];
      maxId = events.reduce((m, e) => Math.max(m, e.id), maxId);
      setBadge(data.unseen);
      if (primed && previous) {
        const fresh = events.filter(e => e.id > previous && !e.seen);
        if (fresh.length && typeof toast === 'function') {
          toast(tr('app.hooks.toast.new', { n: fresh.length }), 'success');
        }
      }
      primed = true;
      if (dialog.open || manual) render();
    } catch (e) {
      if (manual) listEl.replaceChildren(h('p', { class: 'hook-error', text: e.message || tr('app.hooks.read.failed') }));
    }
  }

  async function markSeen() {
    try {
      const data = await apiFetch(`${API}/seen`, { method: 'POST', json: {} });
      events = events.map(e => ({ ...e, seen: true }));
      setBadge(data.unseen);
      render();
    } catch (e) { /* 下次打开再标记 */ }
  }

  async function open() {
    dialog.showModal();
    listEl.replaceChildren(h('p', { class: 'hook-empty', text: tr('app.hooks.loading') }));
    await refresh(true);
    if (events.some(e => !e.seen)) await markSeen();
  }

  $('hookBell').onclick = open;
  $('hookClose').onclick = () => dialog.close();
  dialog.onclick = e => { if (e.target === dialog) dialog.close(); };
  window.setInterval(() => { if (!document.hidden) refresh(); }, 8000);
  refresh();
  return { refresh };
};
