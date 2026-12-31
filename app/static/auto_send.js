'use strict';

/* 自动发行业指标 Grid 的纯视图层：只发 API 请求与渲染，不含业务规则。 */
window.initAutoSend = function ({ $, h, apiFetch, toast }) {
  const tr = (key, vars) => window.I18N.t(key, vars);
  const API = '/api/auto-send/rules';
  const KW_API = '/api/auto-send/keywords';
  const CAL_API = '/api/auto-send/calendar';
  const panel = $('autoSendPanel');
  const grid = $('asGrid');
  const messageEl = $('asMessage');
  const dialog = $('autoSendModal');
  const logDialog = $('autoSendLogModal');
  const form = $('asForm');
  let items = [], industries = [], accounts = [], busy = false, editingId = null;
  let kwTimer = null, kwSeq = 0, kwLast = '';

  const message = (text = '', error = false) => {
    messageEl.textContent = text;
    messageEl.classList.toggle('as-error', error);
  };
  const notify = (text, ok = true) => {
    if (typeof toast === 'function') toast(text, ok ? 'success' : 'error');
  };
  const fmtTime = iso => {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const p = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const scheduleText = r => r.schedule_type === 'daily'
    ? tr('app.autosend.schedule.daily', { time: r.run_time })
    : tr('app.autosend.schedule.interval', { n: r.interval_minutes });

  async function refreshAccounts() {
    try {
      const data = await apiFetch('/api/mail/accounts');
      accounts = (data && data.items) || [];
    } catch (e) { /* 读取失败时保留上次缓存，不阻断弹窗 */ }
  }

  function renderAccounts(selected) {
    const select = $('asAccount');
    const keep = selected !== undefined ? selected : select.value;
    select.replaceChildren(
      h('option', {
        value: '',
        text: accounts.length ? tr('app.autosend.account.default.option') : tr('app.autosend.account.none'),
      }),
      ...accounts.map(a => h('option', {
        value: a.id,
        text: `${a.name || a.email} · ${a.email}${a.is_default ? tr('app.autosend.account.default.badge') : ''}`,
      }))
    );
    select.value = accounts.some(a => a.id === keep) ? keep : '';
    const empty = !accounts.length;
    $('asAccountEmpty').hidden = !empty;
    $('asAccountHint').hidden = empty;
  }

  function resetKeywords(text) {
    kwLast = '';
    $('asKwStatus').textContent = text || '';
    $('asKwList').replaceChildren();
    $('asKwList').hidden = true;
    $('asKwLinks').replaceChildren();
    $('asKwLinks').hidden = true;
  }

  function markCurrentChip() {
    const q = $('asIndustry').value.trim().toLowerCase();
    Array.from($('asKwList').children).forEach(btn => {
      btn.classList.toggle('is-current', btn.textContent.trim().toLowerCase() === q);
    });
  }

  function renderKeywords(data) {
    const words = data.keywords || [];
    $('asKwStatus').textContent = data.note || '';
    $('asKwList').replaceChildren(...words.map(w => h('button', {
      type: 'button',
      class: 'as-kw-chip',
      text: w,
      title: tr('app.autosend.kw.title'),
      on: {
        click: () => {
          $('asIndustry').value = w;
          markCurrentChip();
          $('asKwStatus').textContent = tr('app.autosend.kw.filled', { word: w });
        },
      },
    })));
    markCurrentChip();
    $('asKwList').hidden = !words.length;
    const linkEls = (data.links || []).map(link => h('a', {
      class: 'as-kw-link', href: link.url, target: '_blank', rel: 'noopener noreferrer',
      text: link.label, title: link.note || link.label,
    }));
    $('asKwLinks').replaceChildren(...linkEls);
    $('asKwLinks').hidden = !linkEls.length;
  }

  async function findKeywords(force) {
    const q = $('asIndustry').value.trim();
    if (!q) {
      resetKeywords(tr('app.autosend.kw.hint'));
      return;
    }
    if (!force && q === kwLast) return;
    const seq = ++kwSeq;
    $('asKwStatus').textContent = tr('app.autosend.kw.loading');
    try {
      const data = await apiFetch(`${KW_API}?q=${encodeURIComponent(q)}`);
      if (seq !== kwSeq) return;
      kwLast = q;
      renderKeywords(data);
    } catch (e) {
      if (seq !== kwSeq) return;
      $('asKwStatus').textContent = e.message || tr('app.autosend.kw.failed');
      $('asKwList').hidden = true;
      $('asKwLinks').hidden = true;
    }
  }

  async function load(silent) {
    if (busy && !silent) return;
    const data = await apiFetch(API);
    items = data.items || [];
    industries = data.industries || [];
    accounts = data.accounts || [];
    render();
  }

  async function act(work, okText) {
    if (busy) return;
    busy = true;
    panel.setAttribute('aria-busy', 'true');
    message(tr('app.autosend.busy'));
    try {
      const text = await work();
      await load(true);
      await refreshCalendar();
      message(text || okText || '');
      if (okText) notify(okText);
    } catch (e) {
      message(e.message || tr('app.autosend.action.failed'), true);
      notify(e.message || tr('app.autosend.action.failed.short'), false);
    } finally {
      busy = false;
      panel.setAttribute('aria-busy', 'false');
    }
  }

  function metric(label, value, sub) {
    return h('div', { class: 'as-metric' },
      h('span', { class: 'as-metric-label', text: label }),
      h('strong', { class: 'as-metric-value', text: value }),
      sub ? h('small', { text: sub }) : null);
  }

  function actionBtn(text, cls, fn, disabled) {
    return h('button', {
      type: 'button', class: `btn btn-sm ${cls}`, text, disabled: !!disabled,
      on: { click: () => act(fn) },
    });
  }

  function cell(r) {
    const active = r.status === 'active';
    const scoreText = r.avg_score == null ? '—' : `${r.avg_score} / 100`;
    const accountText = r.account_email || (accounts.find(a => a.is_default)?.email || tr('app.autosend.account.default.fallback'));
    return h('article', { class: `as-cell ${active ? 'as-active' : 'as-paused'}` },
      h('header', { class: 'as-cell-head' },
        h('strong', { class: 'as-industry', text: r.industry }),
        h('span', { class: `badge ${active ? 'status-badge status-completed' : 'status-badge status-cancelled'}`,
                    text: active ? tr('app.autosend.status.running') : tr('app.autosend.status.paused') })),
      h('div', { class: 'as-metrics' },
        metric(tr('app.autosend.metric.avgscore'), scoreText, tr('app.autosend.metric.threshold', { n: r.min_score })),
        metric(tr('app.autosend.metric.sent'), tr('app.autosend.metric.sent.value', { n: r.sent_count }), tr('app.autosend.metric.pending', { n: r.pending_count })),
        metric(tr('app.autosend.metric.last'), fmtTime(r.last_sent_at), r.last_sent_at ? tr('app.autosend.metric.utc') : tr('app.autosend.metric.none')),
        metric(tr('app.autosend.metric.schedule'), scheduleText(r), tr('app.autosend.metric.next', { time: active ? fmtTime(r.next_run_at) : tr('app.autosend.status.paused') }))),
      h('p', { class: 'as-cell-meta', text: tr('app.autosend.cell.meta', { n: r.batch_size, account: accountText }) }),
      r.last_error ? h('p', { class: 'as-cell-error', text: tr('app.autosend.cell.error', { error: r.last_error }) }) : null,
      h('div', { class: 'as-cell-actions' },
        actionBtn(active ? tr('app.autosend.action.pause') : tr('app.autosend.action.resume'), 'btn-outline',
          () => apiFetch(`${API}/${r.id}/${active ? 'pause' : 'resume'}`, { method: 'POST' }),
          false),
        actionBtn(tr('app.autosend.action.edit'), 'btn-outline', () => openForm(r)),
        actionBtn(tr('app.autosend.action.logs'), 'btn-outline', () => openLogs(r)),
        actionBtn(tr('app.autosend.action.dryrun'), 'btn-ghost', () => apiFetch(`${API}/${r.id}/run`, {
          method: 'POST', json: { dry_run: true },
        }).then(res => tr('app.autosend.dryrun.result', { sent: res.sent, skipped: res.skipped, errors: res.errors })), false),
        actionBtn(tr('app.autosend.action.sendnow'), 'btn-primary', () => {
          if (!confirm(tr('app.autosend.confirm.send', { industry: r.industry, n: r.batch_size }))) {
            return Promise.resolve(tr('app.autosend.cancelled.send'));
          }
          return apiFetch(`${API}/${r.id}/run`, { method: 'POST', json: { dry_run: false } })
            .then(res => tr('app.autosend.send.result', { sent: res.sent, skipped: res.skipped, errors: res.errors }));
        }),
        actionBtn(tr('app.autosend.action.delete'), 'btn-ghost-danger', () => {
          if (!confirm(tr('app.autosend.confirm.delete', { industry: r.industry }))) {
            return Promise.resolve(tr('app.autosend.cancelled.delete'));
          }
          return apiFetch(`${API}/${r.id}`, { method: 'DELETE' }).then(() => tr('app.autosend.deleted'));
        })));
  }

  function render() {
    $('asCount').textContent = String(items.length);
    $('asIndustries').replaceChildren(...industries.map(name => h('option', { value: name })));
    renderAccounts();
    if (!items.length) {
      grid.replaceChildren(h('p', { class: 'as-empty', text: tr('app.autosend.empty') }));
      return;
    }
    grid.replaceChildren(...items.map(cell));
  }

  // ------------------------------------------------------------ 发送日历
  function calChip(text) {
    return h('span', { class: 'cal-chip', text: text });
  }
  // 文案里带 {n} 占位就替换占位，否则把数值拼在文案后面。
  function calChipValue(label, value) {
    const text = /\{/.test(label)
      ? label.replace(/\{n\}/g, String(value))
      : `${label} ${value}`;
    return h('span', { class: 'cal-chip', text });
  }
  function windowLabel(win) {
    if (win === 'na') return tr('app.autosend.calendar.window.na');
    if (win === 'cn') return tr('app.autosend.calendar.window.cn');
    return tr('app.autosend.calendar.window.any');
  }

  function calRule(r) {
    const limit = Number(r.daily_limit || 0);
    const sent = Number(r.sent || 0);
    const times = Array.isArray(r.planned) ? r.planned : [];
    return h('div', { class: 'cal-rule' },
      h('strong', { class: 'cal-rule__name', text: r.industry || '' }),
      h('div', { class: 'cal-rule__meta' },
        calChip(`${windowLabel(r.send_window)} · ${r.timezone || ''}`),
        calChipValue(tr('app.autosend.calendar.sent'), sent),
        // 上限：daily_limit = 0 表示不限
        limit > 0
          ? calChipValue(tr('app.autosend.calendar.limit'), limit)
          : calChip(tr('app.autosend.calendar.unlimited')),
        // 剩余额度只在设了上限时才有意义
        limit > 0
          ? calChipValue(tr('app.autosend.calendar.remaining'), Number(r.remaining || 0))
          : null),
      h('div', { class: 'cal-rule__times' },
        calChip(tr('app.autosend.calendar.planned')),
        ...(times.length ? times.map(time => calChip(time)) : [calChip('—')])));
  }

  function calDay(day) {
    const rules = Array.isArray(day.rules) ? day.rules : [];
    return h('div', { class: `cal-day${day.is_today ? ' cal-day--today' : ''}` },
      h('div', { class: 'cal-day__date' },
        h('span', { text: day.date || '' }),
        day.is_today ? calChip(tr('app.autosend.calendar.today')) : null),
      h('div', { class: 'cal-day__sent',
                 text: `${tr('app.autosend.calendar.sent')} ${Number(day.sent_total || 0)}` }),
      h('div', { class: 'cal-day__rules' }, ...rules.map(calRule)));
  }

  function renderCalendar(data) {
    const grid = $('asCalGrid');
    const days = (data && data.days) || [];
    if (!days.length || !days.some(day => (day.rules || []).length)) {
      grid.replaceChildren(h('p', { class: 'cal-empty', text: tr('app.autosend.calendar.empty') }));
      return;
    }
    grid.replaceChildren(...days.map(calDay));
  }

  async function refreshCalendar() {
    const grid = $('asCalGrid');
    const days = Number($('asCalDays').value) || 7;
    try {
      const data = await apiFetch(`${CAL_API}?days=${days}`);
      renderCalendar(data);
    } catch (e) {
      grid.replaceChildren(h('p', { class: 'cal-empty',
                                    text: e.message || tr('app.autosend.calendar.empty') }));
    }
  }

  // 添加 / 编辑格子弹窗
  function syncSchedule() {
    const daily = $('asSchedule').value === 'daily';
    $('asIntervalField').hidden = daily;
    $('asRunTimeField').hidden = !daily;
  }
  async function openForm(r) {
    editingId = r ? r.id : null;
    $('asFormTitle').textContent = r
      ? tr('app.autosend.form.title.edit', { industry: r.industry })
      : tr('app.autosend.form.title.add');
    $('asIndustry').value = r ? r.industry : '';
    $('asIndustry').readOnly = !!r;
    $('asSchedule').value = r ? r.schedule_type : 'interval';
    $('asInterval').value = r ? r.interval_minutes : 60;
    $('asRunTime').value = r ? r.run_time : '09:00';
    $('asMinScore').value = r ? r.min_score : 80;
    $('asBatch').value = r ? r.batch_size : 1;
    $('asStrategy').value = r ? (r.pick_strategy || 'sequential') : 'sequential';
    $('asWindow').value = r ? (r.send_window || 'any') : 'any';
    $('asAntiBan').checked = !!(r && r.anti_ban);
    $('asDailyLimit').value = r && r.daily_limit != null ? r.daily_limit : 0;
    $('asKwBox').hidden = !!r;
    resetKeywords(r ? '' : tr('app.autosend.kw.hint'));
    $('asFormMsg').textContent = '';
    renderAccounts(r ? (r.account_id || '') : '');
    syncSchedule();
    dialog.showModal();
    await refreshAccounts();
    renderAccounts(r ? (r.account_id || '') : '');
    if (!r) $('asIndustry').focus();
  }
  form.onsubmit = e => {
    e.preventDefault();
    const payload = {
      industry: $('asIndustry').value.trim(),
      schedule_type: $('asSchedule').value,
      interval_minutes: Number($('asInterval').value),
      run_time: $('asRunTime').value,
      min_score: Number($('asMinScore').value),
      batch_size: Number($('asBatch').value),
      account_id: $('asAccount').value,
      pick_strategy: $('asStrategy').value,
      send_window: $('asWindow').value,
      anti_ban: $('asAntiBan').checked,
      daily_limit: Math.min(500, Math.max(0, Number($('asDailyLimit').value) || 0)),
    };
    act(async () => {
      const url = editingId == null ? API : `${API}/${editingId}`;
      await apiFetch(url, { method: editingId == null ? 'POST' : 'PUT', json: payload });
      dialog.close();
      return editingId == null
        ? tr('app.autosend.form.added', { industry: payload.industry })
        : tr('app.autosend.form.updated');
    }, editingId == null ? tr('app.autosend.form.added.short') : tr('app.autosend.form.updated'));
  };

  // 发送记录弹窗
  async function openLogs(r) {
    $('asLogTitle').textContent = tr('app.autosend.logs.title', { industry: r.industry });
    $('asLogBody').replaceChildren(h('p', { text: tr('app.autosend.loading') }));
    logDialog.showModal();
    try {
      const data = await apiFetch(`${API}/${r.id}/logs?limit=100`);
      const logs = data.items || [];
      if (!logs.length) {
        $('asLogBody').replaceChildren(h('p', { text: tr('app.autosend.logs.empty') }));
        return;
      }
      const statusLabel = {
        sent: 'app.autosend.log.status.sent',
        skipped: 'app.autosend.log.status.skipped',
        error: 'app.autosend.log.status.error',
      };
      $('asLogBody').replaceChildren(...logs.slice().reverse().map(l => h('div', { class: 'as-log-row' },
        h('div', { class: 'as-log-head' },
          h('span', { class: `as-log-tag as-log-${l.status}`, text: statusLabel[l.status] ? tr(statusLabel[l.status]) : l.status }),
          h('strong', { text: l.company || '# ' + l.id }),
          l.score != null ? h('span', { text: tr('app.autosend.log.score', { score: l.score }) }) : null,
          h('time', { text: fmtTime(l.ts) })),
        h('p', { text: [l.recipient, l.sent_from ? tr('app.autosend.log.from', { sender: l.sent_from }) : '', l.message].filter(Boolean).join(' · ') })
      )));
    } catch (e) {
      $('asLogBody').replaceChildren(h('p', { class: 'as-error', text: e.message || tr('app.autosend.logs.failed') }));
    }
  }

  $('asAdd').onclick = () => openForm(null);
  $('asRefresh').onclick = () => act(async () => { await load(true); return tr('app.autosend.refreshed'); });
  $('asCalRefresh').onclick = () => refreshCalendar();
  $('asCalDays').onchange = () => refreshCalendar();
  $('asCancel').onclick = () => dialog.close();
  $('asCloseIcon').onclick = () => dialog.close();
  $('asSchedule').onchange = syncSchedule;
  $('asLogClose').onclick = () => logDialog.close();
  logDialog.onclick = e => { if (e.target === logDialog) logDialog.close(); };
  dialog.addEventListener('close', () => window.clearTimeout(kwTimer));
  $('asFindKeywords').onclick = () => {
    window.clearTimeout(kwTimer);
    findKeywords(true);
  };
  $('asIndustry').addEventListener('input', () => {
    if ($('asIndustry').readOnly) return;
    window.clearTimeout(kwTimer);
    kwTimer = window.setTimeout(() => findKeywords(false), 500);
  });
  $('asGoAccounts').onclick = () => {
    dialog.close();
    const settingsBtn = $('openSettingsBtn');
    if (settingsBtn) settingsBtn.click();
  };

  window.setInterval(() => {
    if (!document.hidden) load(true).catch(() => {});
  }, 15000);
  load(true).catch(e => message(e.message || tr('app.autosend.load.failed'), true));
  refreshCalendar();
  return { load };
};
