'use strict';

window.initMailTask = function ({ $, h, apiFetch, mailtoHref, current, refreshLogs }) {
  const tr = (key, vars) => window.I18N.t(key, vars);
  const dialog = $('mailTask');
  const ui = key => $('mt' + key);
  const fields = ['recipient', 'subject', 'body', 'solution', 'pitch', 'example'];
  const input = key => ui(key[0].toUpperCase() + key.slice(1));
  const weights = { 匹配度: 25, 可实施性: 20, 商业价值: 20, 案例: 15, 话术: 10, 邀约: 10 };
  // 后端契约：weights 的中文键是 scores 的 key，不可翻译；仅显示层用 SCORE_LABELS 映射到 i18n 键。
  const SCORE_LABELS = {
    '匹配度': 'app.mail.score.match',
    '可实施性': 'app.mail.score.feasibility',
    '商业价值': 'app.mail.score.value',
    '案例': 'app.mail.score.example',
    '话术': 'app.mail.score.pitch',
    '邀约': 'app.mail.score.invite',
  };
  const statuses = { new: 'app.mail.status.new', draft: 'app.mail.status.draft', approved: 'app.mail.status.approved' };
  // 列表分页：候选企业可能上千家，一次只拉一页，筛选交给后端做。
  const PAGE_SIZE = 100;
  // 反馈文案来自筛选下拉的 option 文本（由 index.html 语言包维护），每次读取以跟随语言切换。
  const feedback = () => Object.fromEntries([...ui('Feedback').options].map(o => [o.value, o.text]));
  const selected = new Set();
  let task, path, row, incoming, busy, stale;
  let items = [], filtered = [];
  let accounts = [];
  let page = 0, total = 0, allCount = 0, filterTimer = null, loadSeq = 0;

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
    message(tr('app.mail.busy'));
    try {
      const result = await work();
      message(result);
    } catch (e) {
      if (e.status === 409 && row) {
        stale = true;
        controls();
        message(tr('app.mail.stale.notice'), true);
      } else message(e.message || tr('app.mail.action.failed'), true);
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
    view('List', `${tr('app.mail.heading')} · ${task.title}`);
    renderRows();
  }

  async function load(offset = 0) {
    const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
    const q = ui('Search').value.trim();
    if (q) params.set('q', q);
    if (ui('Email').value) params.set('email', ui('Email').value);
    if (ui('Status').value) params.set('status', ui('Status').value);
    if (ui('Rating').value) params.set('rating', ui('Rating').value);
    const seq = ++loadSeq;
    const data = await apiFetch(`${path}?${params}`);
    if (seq !== loadSeq) return;  // 已有更新的请求在飞，丢弃这次过期响应
    items = data.items || [];
    total = data.total == null ? items.length : data.total;
    allCount = data.all == null ? total : data.all;
    page = Math.floor(offset / PAGE_SIZE);
    renderRows();
  }

  /** 翻页/筛选触发的重新拉取：不走 run()，否则请求在飞时会被直接丢掉。 */
  function reload(offset) {
    load(offset).catch(e => message(e.message || tr('app.mail.action.failed'), true));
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
      text: accounts.length ? tr('app.mail.sender.placeholder') : tr('app.mail.sender.empty'),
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
    ui('Count').textContent = tr('app.mail.count', { matched: total, total: allCount, selected: selected.size });
    ui('Generate').disabled = !selected.size;
    ui('All').disabled = !filtered.length;
    ui('All').checked = selected.size > 0 && selected.size === Math.min(50, filtered.length);
    ui('All').indeterminate = !!selected.size && !ui('All').checked;
  }

  function renderRows() {
    selected.clear();
    // 筛选在服务端做，这里拿到的是当前页的命中项。
    filtered = items;
    const rows = document.createDocumentFragment();
    const feedbackMap = feedback();
    for (const c of filtered) {
      const box = h('input', { type: 'checkbox', value: c.id, 'aria-label': tr('app.mail.select.aria', { name: c.name }) });
      box.onchange = () => {
        if (box.checked && selected.size >= 50) {
          box.checked = false;
          return message(tr('app.mail.limit.50'), true);
        }
        if (box.checked) selected.add(c.id);
        else selected.delete(c.id);
        count();
      };
      const label = h('label', {}, box, h('span', {}, h('strong', { text: c.name }),
        h('small', { text: [c.industry, c.address].filter(Boolean).join(' · ') }),
        h('small', { text: `${tr('app.mail.rating', { rating: c.rating ?? '—', reviews: c.reviews ?? '—' })} · ${c.emails.join('、') || tr('app.mail.no.email')}` })));
      const state = c.mail
        ? `${tr(statuses[c.mail.status])} · ${tr('app.mail.score.brief', { score: c.mail.score })} · ${feedbackMap[c.mail.feedback]}`
        : tr(statuses.new);
      const button = h('button', { class: 'btn btn-outline btn-sm', text: c.mail ? tr('app.mail.action.review') : tr('app.mail.action.generate') });
      button.onclick = () => run(() => review(c));
      rows.append(h('div', { class: 'mt-row' }, label, h('small', { text: state }), button));
    }
    ui('Rows').replaceChildren(filtered.length ? rows : items.length ? tr('app.mail.empty.filter') : tr('app.mail.empty.task'));
    count();
    renderPager();
  }

  /** 分页条：只有一页时隐藏；翻页走服务端筛选后的结果集。 */
  function renderPager() {
    const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    ui('Page').textContent = tr('app.mail.page.info', { page: page + 1, pages, total });
    ui('Prev').disabled = page <= 0;
    ui('Next').disabled = page + 1 >= pages;
    ui('Pager').hidden = pages <= 1;
  }

  async function generate(ids) {
    const result = await post(path, { result_ids: ids });
    const mails = new Map(result.items.map(m => [m.result_id, m]));
    for (const c of items) if (mails.has(c.id)) c.mail = mails.get(c.id);
    renderRows();
  }

  async function review(c, draft, edited) {
    if (!c) throw new Error(tr('app.mail.error.notfound'));
    const existed = !!c.mail;
    if (!existed) await generate([c.id]);
    if (!c.mail) throw new Error(tr('app.mail.error.nodraft'));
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
      return tr('app.mail.import.done');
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
      demo(row) ? tr('app.mail.notice.demo') : '',
      stale ? tr('app.mail.notice.stale') : dirty ? tr('app.mail.notice.dirty') : !approved ? tr('app.mail.notice.pending') : '',
      invalid ? tr('app.mail.notice.invalid') : !dirty && !link(m) ? tr('app.mail.notice.longmail') : '',
      !accounts.length ? tr('app.mail.notice.noaccount') : '',
      !sender && accounts.length ? tr('app.mail.notice.nosender') : '',
      m.sent_from ? tr('app.mail.notice.sent', { sender: m.sent_from, time: m.sent_at || tr('app.mail.time.unknown') }) : '',
      feedbackChanged() ? tr('app.mail.notice.feedback') : '',
    ].join('');
  }

  function renderEditor() {
    const m = row.mail;
    ui('Company').replaceChildren(
      h('strong', { text: `${demo(row) ? tr('app.mail.demo.prefix') : ''}${tr(statuses[m.status])} · v${m.version} · ${row.industry}` }),
      h('p', { text: [row.address, ...row.ai_opportunities].filter(Boolean).join(' · ') }));
    fill(Object.fromEntries(fields.map(k => [k, m[k]])));
    ui('HookUrl').value = row.hook_url || '';
    ui('CopyHook').disabled = !row.hook_url;
    ui('Score').replaceChildren(
      h('strong', { text: tr('app.mail.score.title', { score: m.score }) }),
      h('div', {}, Object.entries(weights).map(([key, max]) => h('span', { text: `${tr(SCORE_LABELS[key] || key)} ${m.scores[key]}/${max}` }))),
      h('ul', {}, m.suggestions.map(text => h('li', { text }))));
    ui('Feedback').value = m.feedback;
    ui('Note').value = m.note;
    controls();
  }

  async function update(action, extra = {}) {
    const m = await post(`${path}/${row.id}`, { version: row.mail.version, action, ...extra });
    row.mail = m;
    renderEditor();
    return {
      edit: tr('app.mail.update.edit'),
      optimize: tr('app.mail.update.optimize'),
      approve: tr('app.mail.update.approve'),
      feedback: tr('app.mail.update.feedback'),
    }[action];
  }

  async function openMailbox() {
    controls();
    if (ui('Open').disabled) return;
    // Another tab may have modified, withdrawn or deleted this version.
    const latest = await apiFetch(`${path}/${row.id}`);
    const m = latest?.mail;
    if (!m || demo(latest) || m.status !== 'approved' || m.version !== row.mail.version ||
        fields.some(k => !sameText(m[k], row.mail[k]))) {
      throw Object.assign(new Error(), { status: 409 });
    }
    const url = link(m);
    if (!url || changed() || current()?.id !== task.id || !dialog.open) return tr('app.mail.reselect');
    window.location.href = url;
    return tr('app.mail.opened');
  }

  async function sendMail() {
    controls();
    if (ui('Send').disabled) return;
    const account = senderAccount();
    if (!account) throw new Error(tr('app.mail.sender.missing'));
    if (current()?.id !== task.id || !dialog.open) throw new Error(tr('app.mail.reselect'));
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
      return tr('app.mail.sent.ok', { account: account.name || account.email })
        + (session ? `\n\n${tr('app.mail.smtp.session')}\n${session}` : '');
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
        return message(tr('app.mail.copy.restricted'), true);
      } finally { buffer.remove(); }
    }
    message(tr('app.mail.copy.done'));
  }

  async function library() {
    const data = await apiFetch('/api/mail/library');
    view('Shelf', tr('app.mail.library.title'));
    ui('Shelf').replaceChildren(h('p', { text: tr('app.mail.library.note') }));
    const entries = data.items.filter(m => m.feedback !== 'negative');
    if (!entries.length) ui('Shelf').append(tr('app.mail.library.empty'));
    for (const m of entries) {
      const entry = h('details', {}, h('summary', {
        text: tr('app.mail.library.summary', {
          name: m.name,
          version: m.version,
          industry: m.industry,
          feedback: feedback()[m.feedback] || '',
          score: m.score,
        }),
      }));
      for (const [labelKey, text] of [
        ['app.mail.field.solution', m.solution],
        ['app.mail.field.pitch', m.pitch],
        ['app.mail.field.example', m.example],
        ['app.mail.field.mail', mailText(m)],
      ]) {
        entry.append(h('button', {
          class: 'btn btn-outline btn-sm',
          text: tr('app.mail.copy.item', { label: tr(labelKey) }),
          on: { click: () => copy(text) },
        }), h('p', { text }));
      }
      ui('Shelf').append(entry);
    }
  }

  function leave() {
    return !busy && (!row || (!changed() && !feedbackChanged()) || confirm(tr('app.mail.confirm.discard')));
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
  // 筛选交给服务端：输入停顿一下再拉第一页，避免每敲一个字发一次请求。
  ui('Filters').oninput = () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => reload(0), 300);
  };
  ui('Refresh').onclick = () => reload(page * PAGE_SIZE);
  ui('Prev').onclick = () => reload(Math.max(0, page - 1) * PAGE_SIZE);
  ui('Next').onclick = () => reload((page + 1) * PAGE_SIZE);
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
    return tr('app.mail.generate.done', { n: ids.length });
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
