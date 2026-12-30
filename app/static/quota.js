'use strict';

/* 用量与配额：概览统计卡片、计费周期、任务配额策略与审计事件。
 * 视图只调用 /api/quota* 接口，不承载业务规则；所有文本经 h()/textContent 写入。 */
window.initQuota = function ({ $, h, apiFetch, toast }) {
  const API = '/api/quota';
  const cardsEl = $('quotaCards');
  const eventsEl = $('quotaEvents');
  const gateTag = $('quotaGateTag');
  const periodEl = $('quotaPeriod');
  const barRow = $('quotaBarRow');
  const barLabel = $('quotaBarLabel');
  const barFill = $('quotaBarFill');
  const barRemain = $('quotaBarRemain');
  const enabledEl = $('quotaEnabled');
  const totalEl = $('quotaTotal');
  const subEl = $('quotaSubType');
  const eventCount = $('quotaEventCount');

  const SUB_LABEL = { MONTHLY: '自然月', QUARTERLY: '自然季', YEARLY: '自然年' };
  const EVENT_LABEL = {
    GRANT: '发放额度', QUOTA_RESET: '额度重置', POLICY_UPDATE: '策略更新',
    PAYWALL_DENY: '配额拦截',
  };
  let formDirty = false;

  const num = v => Number(v || 0).toLocaleString('zh-CN');
  const shortTime = s => (s ? String(s).replace('T', ' ').slice(0, 19) : '—');

  function card(label, value, hint) {
    return h('div', { class: 'quota-card' },
      h('span', { class: 'quota-card-k', text: label }),
      h('strong', { class: 'quota-card-v', text: value }),
      hint ? h('small', { class: 'quota-card-hint', text: hint }) : null);
  }

  function renderEvents(items) {
    eventCount.textContent = String(items.length);
    if (!items.length) {
      eventsEl.replaceChildren(h('p', { class: 'quota-empty', text: '暂无审计事件。启用配额、重置额度或调整策略后会记录在这里。' }));
      return;
    }
    eventsEl.replaceChildren(...items.map(ev => h('div', { class: 'quota-event' },
      h('span', { class: 'quota-event-kind', text: EVENT_LABEL[ev.kind] || ev.kind }),
      h('span', { class: 'quota-event-detail', text: ev.detail || '—' }),
      h('time', { class: 'quota-event-time', text: shortTime(ev.created_at) }))));
  }

  function render(data) {
    const stats = data.stats || {};
    const usage = data.usage || {};
    const policy = data.policy || {};
    const events = data.events || [];
    const active = !!policy.enabled && Number(policy.quota_total) > 0;
    const total = Number(policy.quota_total) || 0;
    const used = Number(usage.quota_used) || 0;
    const remain = usage.quota_remain == null ? null : Number(usage.quota_remain);

    cardsEl.replaceChildren(
      card('任务总数', num(stats.tasks_total), `已完成 ${num(stats.tasks_completed)} · 运行中 ${num(stats.tasks_running)}`),
      card('线索总数', num(stats.places_total), `含邮箱 ${num(stats.emails_total)}`),
      card('已发送邮件', num(stats.sent_total), `自动发规则 ${num(stats.rules_active)} 个生效`),
      card('周期真实任务', num(usage.live_tasks), `演示 ${num(usage.demo_tasks)} 次（豁免）`),
      card('周期线索 / 邮箱', `${num(usage.places)} / ${num(usage.emails)}`, '当前计费窗口内'),
      card('周期额度', active ? `${num(used)} / ${num(total)}` : '未启用', active ? `剩余 ${num(remain)}` : '可按需启用限额'));

    gateTag.textContent = active
      ? `已启用 · ${SUB_LABEL[policy.sub_type] || policy.sub_type} ${num(total)} 次`
      : '未启用限额';
    gateTag.classList.toggle('quota-tag-on', active);
    periodEl.textContent = `计费窗口：${shortTime(usage.period_start)} ~ ${shortTime(usage.period_end)}`;

    if (active) {
      const pct = total ? Math.min(100, Math.round(used / total * 100)) : 0;
      barRow.hidden = false;
      barLabel.textContent = `已用 ${num(used)} / ${num(total)}（${pct}%）`;
      barFill.style.width = pct + '%';
      barFill.classList.toggle('quota-bar-full', remain === 0);
      barRemain.textContent = remain === 0 ? '额度已用完' : `剩余 ${num(remain)}`;
    } else {
      barRow.hidden = true;
    }

    if (!formDirty) {
      enabledEl.checked = active;
      totalEl.value = String(total);
      subEl.value = policy.sub_type || 'MONTHLY';
    }
    renderEvents(events);
  }

  async function load() {
    try {
      const data = await apiFetch(`${API}?limit=50`);
      render(data);
    } catch (e) {
      gateTag.textContent = '读取失败';
      toast(e.message || '用量与配额读取失败', 'error');
    }
  }

  async function save() {
    const quotaTotal = Number(totalEl.value);
    if (!Number.isFinite(quotaTotal) || quotaTotal < 0 || quotaTotal > 1000000) {
      toast('周期任务额度需为 0–1000000 的整数', 'error');
      return;
    }
    try {
      await apiFetch(`${API}/policy`, {
        method: 'PUT',
        json: { enabled: enabledEl.checked, quota_total: Math.floor(quotaTotal), sub_type: subEl.value },
      });
      formDirty = false;
      toast('配额策略已保存', 'success');
      await load();
    } catch (e) {
      toast(e.message || '保存失败', 'error');
    }
  }

  async function reset() {
    if (!window.confirm('重置周期额度？将重开一个计费窗口，本窗口已用任务数立即归零。')) return;
    try {
      await apiFetch(`${API}/reset`, { method: 'POST', json: {} });
      formDirty = false;
      toast('周期额度已重置', 'success');
      await load();
    } catch (e) {
      toast(e.message || '重置失败', 'error');
    }
  }

  [enabledEl, totalEl, subEl].forEach(el => {
    el.addEventListener('input', () => { formDirty = true; });
    el.addEventListener('change', () => { formDirty = true; });
  });
  $('quotaRefresh').addEventListener('click', () => load());
  $('quotaSave').addEventListener('click', save);
  $('quotaReset').addEventListener('click', reset);

  window.setInterval(() => { if (!document.hidden) load(); }, 60000);
  load();
  return { refresh: load };
};
