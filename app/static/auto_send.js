'use strict';

/* 自动发行业指标 Grid 的纯视图层：只发 API 请求与渲染，不含业务规则。 */
window.initAutoSend = function ({ $, h, apiFetch, toast }) {
  const API = '/api/auto-send/rules';
  const panel = $('autoSendPanel');
  const grid = $('asGrid');
  const messageEl = $('asMessage');
  const dialog = $('autoSendModal');
  const logDialog = $('autoSendLogModal');
  const form = $('asForm');
  let items = [], industries = [], accounts = [], busy = false, editingId = null;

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
    ? `每天 ${r.run_time}` : `每 ${r.interval_minutes} 分钟`;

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
    message('正在处理…');
    try {
      const text = await work();
      await load(true);
      message(text || okText || '');
      if (okText) notify(okText);
    } catch (e) {
      message(e.message || '操作失败，请重试', true);
      notify(e.message || '操作失败', false);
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
    const accountText = r.account_email || (accounts.find(a => a.is_default)?.email || '默认发件账号');
    return h('article', { class: `as-cell ${active ? 'as-active' : 'as-paused'}` },
      h('header', { class: 'as-cell-head' },
        h('strong', { class: 'as-industry', text: r.industry }),
        h('span', { class: `badge ${active ? 'status-badge status-completed' : 'status-badge status-cancelled'}`,
                    text: active ? '运行中' : '已暂停' })),
      h('div', { class: 'as-metrics' },
        metric('规则预评平均指标', scoreText, `门槛 ≥ ${r.min_score}`),
        metric('已发条数', `${r.sent_count} 条`, `待发候选 ${r.pending_count}`),
        metric('最近一条时间', fmtTime(r.last_sent_at), r.last_sent_at ? 'UTC 转本地时间' : '尚未发送'),
        metric('频率 / 定时', scheduleText(r), `下次 ${active ? fmtTime(r.next_run_at) : '已暂停'}`)),
      h('p', { class: 'as-cell-meta', text: `每轮最多 ${r.batch_size} 条 · 发件：${accountText}` }),
      r.last_error ? h('p', { class: 'as-cell-error', text: `最近异常：${r.last_error}` }) : null,
      h('div', { class: 'as-cell-actions' },
        actionBtn(active ? '暂停' : '恢复', 'btn-outline',
          () => apiFetch(`${API}/${r.id}/${active ? 'pause' : 'resume'}`, { method: 'POST' }),
          false),
        actionBtn('编辑', 'btn-outline', () => openForm(r)),
        actionBtn('记录', 'btn-outline', () => openLogs(r)),
        actionBtn('试跑', 'btn-ghost', () => apiFetch(`${API}/${r.id}/run`, {
          method: 'POST', json: { dry_run: true },
        }).then(res => `试跑：可发 ${res.sent} 条，跳过 ${res.skipped}，异常 ${res.errors}`), false),
        actionBtn('立即发', 'btn-primary', () => {
          if (!confirm(`确认立即按「${r.industry}」规则发送最多 ${r.batch_size} 条达标邮件？`)) {
            return Promise.resolve('已取消立即发送');
          }
          return apiFetch(`${API}/${r.id}/run`, { method: 'POST', json: { dry_run: false } })
            .then(res => `已发送 ${res.sent} 条，跳过 ${res.skipped}，异常 ${res.errors}`);
        }),
        actionBtn('删除', 'btn-ghost-danger', () => {
          if (!confirm(`删除「${r.industry}」自动发格子？发送记录会保留。`)) {
            return Promise.resolve('已取消删除');
          }
          return apiFetch(`${API}/${r.id}`, { method: 'DELETE' }).then(() => '已删除行业格子');
        })));
  }

  function render() {
    $('asCount').textContent = String(items.length);
    $('asIndustries').replaceChildren(...industries.map(name => h('option', { value: name })));
    $('asAccount').replaceChildren(
      h('option', { value: '', text: '默认发件账号' }),
      ...accounts.map(a => h('option', { value: a.id, text: `${a.name || a.email} · ${a.email}` }))
    );
    if (!items.length) {
      grid.replaceChildren(h('p', { class: 'as-empty', text: '暂无行业格子。点击「添加行业格子」为某个行业开启定时自动发送。' }));
      return;
    }
    grid.replaceChildren(...items.map(cell));
  }

  // 添加 / 编辑格子弹窗
  function syncSchedule() {
    const daily = $('asSchedule').value === 'daily';
    $('asIntervalField').hidden = daily;
    $('asRunTimeField').hidden = !daily;
  }
  function openForm(r) {
    editingId = r ? r.id : null;
    $('asFormTitle').textContent = r ? `编辑行业格子 · ${r.industry}` : '添加行业格子';
    $('asIndustry').value = r ? r.industry : '';
    $('asIndustry').readOnly = !!r;
    $('asSchedule').value = r ? r.schedule_type : 'interval';
    $('asInterval').value = r ? r.interval_minutes : 60;
    $('asRunTime').value = r ? r.run_time : '09:00';
    $('asMinScore').value = r ? r.min_score : 80;
    $('asBatch').value = r ? r.batch_size : 1;
    $('asAccount').value = r ? (r.account_id || '') : '';
    $('asFormMsg').textContent = '';
    syncSchedule();
    dialog.showModal();
    $('asIndustry').focus();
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
    };
    act(async () => {
      const url = editingId == null ? API : `${API}/${editingId}`;
      await apiFetch(url, { method: editingId == null ? 'POST' : 'PUT', json: payload });
      dialog.close();
      return editingId == null ? `已添加「${payload.industry}」行业格子` : '已更新行业格子';
    }, editingId == null ? '已添加行业格子' : '已更新行业格子');
  };

  // 发送记录弹窗
  async function openLogs(r) {
    $('asLogTitle').textContent = `自动发记录 · ${r.industry}`;
    $('asLogBody').replaceChildren(h('p', { text: '正在读取…' }));
    logDialog.showModal();
    try {
      const data = await apiFetch(`${API}/${r.id}/logs?limit=100`);
      const logs = data.items || [];
      if (!logs.length) {
        $('asLogBody').replaceChildren(h('p', { text: '暂无发送记录。' }));
        return;
      }
      const statusLabel = { sent: '已发送', skipped: '已跳过', error: '异常' };
      $('asLogBody').replaceChildren(...logs.slice().reverse().map(l => h('div', { class: 'as-log-row' },
        h('div', { class: 'as-log-head' },
          h('span', { class: `as-log-tag as-log-${l.status}`, text: statusLabel[l.status] || l.status }),
          h('strong', { text: l.company || '# ' + l.id }),
          l.score != null ? h('span', { text: `预评 ${l.score}` }) : null,
          h('time', { text: fmtTime(l.ts) })),
        h('p', { text: [l.recipient, l.sent_from ? `发件 ${l.sent_from}` : '', l.message].filter(Boolean).join(' · ') })
      )));
    } catch (e) {
      $('asLogBody').replaceChildren(h('p', { class: 'as-error', text: e.message || '读取失败' }));
    }
  }

  $('asAdd').onclick = () => openForm(null);
  $('asRefresh').onclick = () => act(async () => { await load(true); return '指标已刷新'; });
  $('asCancel').onclick = () => dialog.close();
  $('asCloseIcon').onclick = () => dialog.close();
  $('asSchedule').onchange = syncSchedule;
  $('asLogClose').onclick = () => logDialog.close();
  logDialog.onclick = e => { if (e.target === logDialog) logDialog.close(); };

  window.setInterval(() => {
    if (!document.hidden) load(true).catch(() => {});
  }, 15000);
  load(true).catch(e => message(e.message || '自动发指标加载失败', true));
  return { load };
};
