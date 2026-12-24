'use strict';

window.initMailTask = function ({ $, h, apiFetch, mailtoHref, current, refreshLogs }) {
  const dialog = $('mailTask');
  const ui = key => $('mt' + key);
  const fields = ['recipient', 'subject', 'body', 'solution', 'pitch', 'example'];
  const input = key => ui(key[0].toUpperCase() + key.slice(1));
  const weights = { 匹配度: 25, 可实施性: 20, 商业价值: 20, 案例: 15, 话术: 10, 邀约: 10 };
  const statuses = { new: '未生成', draft: '待审核', approved: '已批准' };
  const feedback = Object.fromEntries([...ui('Feedback').options].map(o => [o.value, o.text]));
  const selected = new Set();
  let task, path, row, incoming, busy, stale;
  let items = [], filtered = [];
  let accounts = [];

  const post = (url, json) => apiFetch(url, { method: 'POST', json });
  const message = (text = '', error = false) => {
    ui('Message').textContent = text;
    ui('Message').classList.toggle('mt-error', error);
  };
  async function run(work) {
    if (busy) return;
    busy = true;
    ui('Content').inert = true;
    dialog.setAttribute('aria-busy', 'true');
    message('正在处理…');
    try {
      const result = await work();
      message(result);
    } catch (e) {
      if (e.status === 409 && row) {
        stale = true;
        controls();
        message('此版本已失效。请复制未保存内容，返回列表刷新名单后重新审核。', true);
      } else message(e.message || '操作失败，请重试', true);
    } finally {
      busy = false;
      ui('Content').inert = false;
      dialog.setAttribute('aria-busy', 'false');
    }
  }

  function view(name, title) {
    for (const panel of ['List', 'Editor', 'Shelf']) ui(panel).hidden = panel !== name;
    ui('Back').hidden = name === 'List';
    ui('Library').hidden = name !== 'List';
    ui('Title').textContent = title;
    ui('Title').focus({ preventScroll: true });
    ui('Content').scrollTop = 0;
    message();
  }

  function list() {
    row = null;
    view('List', `Mail Task · ${task.title}`);
    renderRows();
  }

  async function load() {
    const data = await apiFetch(path);
    items = data.items;
    renderRows();
  }

  /** 读取已配置的发件邮箱账号，供“发件账号”下拉使用。 */
  async function loadAccounts() {
    try {
      const data = await apiFetch('/api/mail/accounts');
      accounts = (data && data.items) || [];
    } catch (e) {
      accounts = [];
    }
    renderSenders();
  }

  function renderSenders() {
    const previous = ui('Sender').value;
    const options = [h('option', {
      value: '',
      text: accounts.length ? '选择发件账号…' : '尚未配置发件邮箱（请在设置中添加）',
    })];
    for (const account of accounts) {
      options.push(h('option', {
        value: account.id,
        text: `${account.name || account.email} · ${account.email}`,
      }));
    }
    ui('Sender').replaceChildren(...options);
    if (accounts.some(account => account.id === previous)) ui('Sender').value = previous;
    else {
      const preferred = accounts.find(account => account.is_default) || accounts[0];
      ui('Sender').value = preferred ? preferred.id : '';
    }
    if (row && row.mail) controls();
  }

  const senderAccount = () => accounts.find(account => account.id === ui('Sender').value) || null;

  function count() {
    ui('Count').textContent = `匹配 ${filtered.length} / ${items.length} 家 · 已选 ${selected.size}`;
    ui('Generate').disabled = !selected.size;
    ui('All').disabled = !filtered.length;
    ui('All').checked = selected.size > 0 && selected.size === Math.min(50, filtered.length);
    ui('All').indeterminate = !!selected.size && !ui('All').checked;
  }

  function renderRows() {
    selected.clear();
    const q = ui('Search').value.trim().toLowerCase();
    const email = ui('Email').value, status = ui('Status').value, rating = ui('Rating').value;
    filtered = items.filter(c =>
      [c.name, c.industry, c.address].join(' ').toLowerCase().includes(q) &&
      (!email || (email === 'yes') === !!c.emails.length) &&
      (!rating || (c.rating != null && c.rating >= Number(rating))) &&
      (!status || status === (c.mail?.status || 'new')));
    const rows = document.createDocumentFragment();
    for (const c of filtered) {
      const box = h('input', { type: 'checkbox', value: c.id, 'aria-label': `选择 ${c.name}` });
      box.onchange = () => {
        if (box.checked && selected.size >= 50) {
          box.checked = false;
          return message('每次最多生成 50 家', true);
        }
        if (box.checked) selected.add(c.id);
        else selected.delete(c.id);
        count();
      };
      const label = h('label', {}, box, h('span', {}, h('strong', { text: c.name }),
        h('small', { text: [c.industry, c.address].filter(Boolean).join(' · ') }),
        h('small', { text: `评分 ${c.rating ?? '—'}（${c.reviews ?? '—'} 条评论） · ${c.emails.join('、') || '无邮箱'}` })));
      const state = c.mail ? `${statuses[c.mail.status]} · 预评 ${c.mail.score} · ${feedback[c.mail.feedback]}` : statuses.new;
      const button = h('button', { class: 'btn btn-outline btn-sm', text: c.mail ? '查看与审核' : '生成并审核' });
      button.onclick = () => run(() => review(c));
      rows.append(h('div', { class: 'mt-row' }, label, h('small', { text: state }), button));
    }
    ui('Rows').replaceChildren(filtered.length ? rows : items.length ? '没有匹配的企业，请调整筛选条件。' : '任务暂无企业，可稍后刷新名单。');
    count();
  }

  async function generate(ids) {
    const result = await post(path, { result_ids: ids });
    const mails = new Map(result.items.map(m => [m.result_id, m]));
    for (const c of items) if (mails.has(c.id)) c.mail = mails.get(c.id);
    renderRows();
  }

  async function review(c, draft, edited) {
    if (!c) throw new Error('未找到该企业，请刷新名单');
    const existed = !!c.mail;
    if (!existed) await generate([c.id]);
    if (!c.mail) throw new Error('未生成稿件，请重试');
    row = c;
    stale = false;
    view('Editor', c.name);
    ui('Addresses').replaceChildren(...c.emails.filter(mailtoHref).map(value => h('option', { value })));
    incoming = draft && Object.keys(draft).some(k => !sameText(draft[k], c.mail[k])) ? draft : null;
    ui('Incoming').hidden = !incoming;
    ui('Incoming').open = false;
    ui('Incoming').querySelector('p').textContent = incoming ? `${draft.recipient}\n${mailText(draft)}` : '';
    renderEditor();
    // Only stage changes on a first visit. Even then, saving requires an explicit edit.
    if (incoming && !existed && edited && c.mail.status === 'draft' && c.mail.version === 1) {
      importDraft();
      return '已载入详情中的修改，请保存并预评。';
    }
    if (incoming && edited) ui('Incoming').open = true;
  }

  function fill(values) {
    for (const [key, value] of Object.entries(values)) input(key).value = value;
  }
  function importDraft() {
    fill(incoming);
    ui('Incoming').hidden = true;
    controls();
  }
  const values = () => Object.fromEntries(fields.map(k => [k, input(k).value]));
  const normalizeLines = text => (text ?? '').replace(/\r\n?/g, '\n');
  const sameText = (a, b) => normalizeLines(a) === normalizeLines(b);
  const changed = () => fields.some(k => !sameText(input(k).value, row.mail[k]));
  const feedbackChanged = () => ui('Feedback').value !== row.mail.feedback || !sameText(ui('Note').value, row.mail.note);
  const mailText = m => `Subject: ${m.subject}\n\n${m.body}`;
  const demo = c => task.mode !== 'live' || ![0, false].includes(c.is_demo);
  function link(m) {
    const address = mailtoHref(m.recipient);
    if (!address || !m.subject.trim() || !m.body.trim() || /[\x00-\x1f\x7f\u2028\u2029]/.test(m.subject)) return null;
    try {
      const url = `${address}?subject=${encodeURIComponent(m.subject)}&body=${encodeURIComponent(m.body.replace(/\r\n?|\n/g, '\r\n'))}`;
      return url.length <= 1800 ? url : null;
    } catch { return null; }
  }

  function controls() {
    const m = row.mail;
    const dirty = changed(), approved = m.status === 'approved';
    const editable = !stale && !feedbackChanged();
    for (const key of fields) input(key).readOnly = !editable;
    ui('Import').disabled = !editable;
    const invalid = !mailtoHref(input('recipient').value) || fields.some(k => !input(k).value.trim());
    ui('Save').disabled = !editable || !dirty;
    ui('Optimize').disabled = !editable || dirty;
    ui('Approve').disabled = stale || dirty || approved || invalid;
    ui('Record').disabled = stale || !approved || dirty;
    ui('Register').disabled = !feedbackChanged();
    ui('Advice').hidden = ui('Feedback').value !== 'negative';
    ui('Open').disabled = stale || dirty || !approved || demo(row) || !link(m);
    const sender = senderAccount();
    ui('Send').disabled = stale || dirty || !approved || invalid || demo(row) || !sender;
    ui('Notice').textContent = [
      demo(row) ? '演示企业禁止外发。' : '',
      stale ? '版本已失效。' : dirty ? '修改未保存，预评分对应上次保存版本。' : !approved ? '待人工审核。' : '',
      invalid ? '请填写全部内容和一个有效邮箱。' : !dirty && !link(m) ? '邮件较长或含特殊字符，本机邮箱打不开时可复制或直接发送。' : '',
      !accounts.length ? '尚未配置发件邮箱，请在设置中添加邮箱账号。' : '',
      !sender && accounts.length ? '请选择用于本次发送的发件账号。' : '',
      m.sent_from ? `本版本已由 ${m.sent_from} 发送过（${m.sent_at || '时间未知'}），再次发送会再发一封。` : '',
      feedbackChanged() ? '反馈尚未登记，请先登记或还原反馈再改稿。' : '',
    ].join('');
  }

  function renderEditor() {
    const m = row.mail;
    ui('Company').replaceChildren(
      h('strong', { text: `${demo(row) ? '演示 · ' : ''}${statuses[m.status]} · v${m.version} · ${row.industry}` }),
      h('p', { text: [row.address, ...row.ai_opportunities].filter(Boolean).join(' · ') }));
    fill(Object.fromEntries(fields.map(k => [k, m[k]])));
    ui('HookUrl').value = row.hook_url || '';
    ui('CopyHook').disabled = !row.hook_url;
    ui('Score').replaceChildren(
      h('strong', { text: `规则预评 ${m.score} / 100 · 非真实成效` }),
      h('div', {}, Object.entries(weights).map(([key, max]) => h('span', { text: `${key} ${m.scores[key]}/${max}` }))),
      h('ul', {}, m.suggestions.map(text => h('li', { text }))));
    ui('Feedback').value = m.feedback;
    ui('Note').value = m.note;
    controls();
  }

  async function update(action, extra = {}) {
    const m = await post(`${path}/${row.id}`, { version: row.mail.version, action, ...extra });
    row.mail = m;
    renderEditor();
    return { edit: '已保存并重新预评', optimize: '已优化，请重新核对', approve: '当前版本已批准', feedback: '已登记反馈' }[action];
  }

  async function openMailbox() {
    controls();
    if (ui('Open').disabled) return;
    // Another tab may have modified, withdrawn or deleted this version.
    const latest = (await apiFetch(path)).items.find(c => c.id === row.id);
    const m = latest?.mail;
    if (!m || demo(latest) || m.status !== 'approved' || m.version !== row.mail.version ||
        fields.some(k => !sameText(m[k], row.mail[k]))) {
      throw Object.assign(new Error(), { status: 409 });
    }
    const url = link(m);
    if (!url || changed() || current()?.id !== task.id || !dialog.open) return '请重新选择任务并核对邮件。';
    window.location.href = url;
    return '已请求打开邮箱，未自动发送。请在客户端手动确认。';
  }

  async function sendMail() {
    controls();
    if (ui('Send').disabled) return;
    const account = senderAccount();
    if (!account) throw new Error('请先选择发件账号');
    if (current()?.id !== task.id || !dialog.open) throw new Error('请重新选择任务并核对邮件。');
    // 后端会校验版本、审核状态与演示限制；过期返回 409。
    try {
      const mail = await post(`${path}/${row.id}/send`, {
        version: row.mail.version,
        account_id: account.id,
      });
      row.mail = mail;
      renderEditor();
      // 发送日志写进任务日志面板，这里刷新一次让用户马上看到。
      refreshLogs?.();
      const session = String(mail.send_log || '').split('\n').filter(Boolean).slice(-12).join('\n');
      return `已用 ${account.name || account.email} 发送，请在客户邮箱确认回信并登记反馈。`
        + (session ? `\n\nSMTP 会话：\n${session}` : '');
    } catch (e) {
      refreshLogs?.();
      throw e;
    }
  }

  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const buffer = h('textarea', { class: 'copy-buffer' });
      buffer.value = text;
      dialog.append(buffer);
      buffer.select();
      try {
        if (!document.execCommand('copy')) throw new Error();
      } catch {
        return message('剪贴板受限，请手动选择复制', true);
      } finally { buffer.remove(); }
    }
    message('已复制到剪贴板');
  }

  async function library() {
    const data = await apiFetch('/api/mail/library');
    view('Shelf', '优选话术库');
    ui('Shelf').replaceChildren(h('p', { text: '仅收录已批准的正式稿件：正向回复、已预约或规则预评 ≥ 85。负向回复即使高分也不收录。人工反馈优先，预评不代表客户回复。' }));
    const entries = data.items.filter(m => m.feedback !== 'negative');
    if (!entries.length) ui('Shelf').append('暂无符合条件的稿件。');
    for (const m of entries) {
      const entry = h('details', {}, h('summary', { text: `${m.name} · v${m.version} · ${m.industry} · 人工登记：${feedback[m.feedback]} · 预评 ${m.score}/100` }));
      for (const [label, text] of [['方案', m.solution], ['话术', m.pitch], ['模拟案例', m.example], ['邮件', mailText(m)]]) {
        entry.append(h('button', { class: 'btn btn-outline btn-sm', text: `复制${label}`, on: { click: () => copy(text) } }),
          h('p', { text }));
      }
      ui('Shelf').append(entry);
    }
  }

  function leave() {
    return !busy && (!row || (!changed() && !feedbackChanged()) || confirm('放弃未保存的修改或反馈？'));
  }
  dialog.oncancel = e => { if (!leave()) e.preventDefault(); };
  ui('Close').onclick = () => { if (leave()) dialog.close(); };
  ui('Back').onclick = () => {
    if (!leave()) return;
    const reload = row && stale;
    list();
    if (reload) run(load);
  };
  ui('Library').onclick = () => run(library);
  ui('Filters').oninput = renderRows;
  ui('Refresh').onclick = () => run(load);
  ui('All').onchange = () => {
    selected.clear();
    ui('Rows').querySelectorAll('input').forEach((box, i) => {
      box.checked = ui('All').checked && i < 50;
      if (box.checked) selected.add(filtered[i].id);
    });
    count();
  };
  ui('Generate').onclick = () => run(async () => {
    const ids = [...selected];
    await generate(ids);
    ui('Status').value = '';
    renderRows();
    if (ids.length === 1) await review(items.find(c => c.id === ids[0]));
    return `已准备 ${ids.length} 份稿件，已有内容保持不变。`;
  });
  ui('Import').onclick = importDraft;
  ui('Editor').oninput = () => {
    if (!stale) message();
    controls();
  };
  ui('Copy').onclick = () => copy(mailText(values()));
  ui('CopyHook').onclick = () => {
    const url = ui('HookUrl').value.trim();
    if (url) copy(url);
  };
  ui('Save').onclick = () => run(() => update('edit', values()));
  ui('Optimize').onclick = () => run(() => update('optimize'));
  ui('Approve').onclick = () => run(() => update('approve'));
  ui('Register').onclick = () => run(() => update('feedback', { feedback: ui('Feedback').value, note: ui('Note').value }));
  ui('Open').onclick = () => run(openMailbox);
  ui('Send').onclick = () => run(sendMail);
  ui('Sender').onchange = () => { if (row && row.mail) controls(); };

  function open(id, draft, edited) {
    task = current();
    if (!task || dialog.open) return;
    path = `/api/tasks/${encodeURIComponent(task.id)}/mail`;
    items = [];
    for (const key of ['Search', 'Email', 'Rating', 'Status']) ui(key).value = '';
    dialog.showModal();
    list();
    run(async () => {
      await loadAccounts();
      await load();
      if (id != null) return review(items.find(c => c.id === id), draft, edited);
    });
  }
  $('mailTaskBtn').onclick = () => open();
  return open;
};
