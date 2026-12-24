/* ==========================================================================
 * MapsLead AI — app.js
 * 原生 JS + fetch，无构建步骤、无第三方依赖。
 * 结构：常量 → 工具函数 → API 封装 → 状态 → Toast/健康状态 → 任务列表 →
 *       详情/结果/日志/导出 → 弹窗 → 事件绑定 → 启动
 * 安全约定：所有来自 API 的文本都通过 textContent / createTextNode 写入，
 *           不把数据拼接进 innerHTML。
 * ========================================================================== */
(function () {
  'use strict';

  // ====================================================================== 常量
  const API = {
    health: '/api/health',
    settings: '/api/settings',
    settingsTest: '/api/settings/test',
    mailAccounts: '/api/mail/accounts',
    mailAccountsTest: '/api/mail/accounts/test',
    tasks: '/api/tasks',
  };

  // 应用挂载前缀：部署在子路径（如 https://host/google/）时自动推导，本地运行为空串。
  // 推导方式：脚本自身路径中 '/static/' 之前的部分。
  const APP_BASE = (function () {
    try {
      const cur = document.currentScript;
      if (cur && cur.src) {
        const p = new URL(cur.src, window.location.href).pathname;
        const i = p.indexOf('/static/');
        if (i > 0) return p.slice(0, i);
      }
    } catch (e) { /* ignore */ }
    return '';
  })();

  /** 给绝对路径补上挂载前缀，避免子路径部署时请求打到站点根目录。 */
  function apiUrl(path) {
    if (!APP_BASE || typeof path !== 'string' || path.charAt(0) !== '/') return path;
    return APP_BASE + path;
  }

  const POLL_MS = 1600;
  const POLL_RETRY_MS = 4000;
  const LOG_LIMIT = 300;
  const HEALTH_REFRESH_MS = 60000;
  const SEARCH_DEBOUNCE_MS = 300;
  const LS_SELECTED_KEY = 'mapslead.selectedTask';

  const STATUS_META = {
    queued: { label: '排队中', cls: 'status-queued', fill: '' },
    running: { label: '运行中', cls: 'status-running', fill: 'fill-running' },
    completed: { label: '已完成', cls: 'status-completed', fill: 'fill-completed' },
    failed: { label: '失败', cls: 'status-failed', fill: 'fill-failed' },
    cancelled: { label: '已取消', cls: 'status-cancelled', fill: 'fill-cancelled' },
  };
  const MODE_META = {
    demo: { label: '离线演示', cls: 'mode-demo' },
    live: { label: '真实抓取', cls: 'mode-live' },
  };
  const ACTIVE_STATUSES = new Set(['queued', 'running']);
  const EXPORT_FORMATS = { csv: 'csv', xlsx: 'xlsx', json: 'json' };

  const SETTINGS_PRESETS = [
    { id: 'intranet', label: '内网 · deepseek-v4.1-flash（免密）', base_url: 'http://10.210.33.99:8000/v1', model: 'deepseek-v4.1-flash' },
    { id: 'astra', label: 'OpenAI · GPT-6.3 Astra', base_url: 'https://api.openai.com/v1', model: 'gpt-6.3-astra' },
    { id: 'deepseek', label: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
    { id: 'openai', label: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
    { id: 'qwen', label: '通义千问', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
    { id: 'custom', label: '自定义', base_url: '', model: '' },
  ];

  const DAY_ORDER = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  const DAY_ZH = {
    Monday: '周一', Tuesday: '周二', Wednesday: '周三', Thursday: '周四',
    Friday: '周五', Saturday: '周六', Sunday: '周日',
  };
  const SOCIAL_FIELDS = [
    ['facebook', 'Facebook'],
    ['instagram', 'Instagram'],
    ['linkedin', 'LinkedIn'],
    ['twitter', 'X (Twitter)'],
    ['youtube', 'YouTube'],
    ['tiktok', 'TikTok'],
  ];
  const LOG_LEVELS = {
    info: { cls: 'log-info', label: 'INFO' },
    debug: { cls: 'log-debug', label: 'DEBUG' },
    success: { cls: 'log-success', label: 'OK' },
    warning: { cls: 'log-warning', label: 'WARN' },
    error: { cls: 'log-error', label: 'ERROR' },
  };

  // ====================================================================== 工具函数
  function $(id) {
    return document.getElementById(id);
  }

  /** 轻量 DOM 构造器：文本子节点一律走 createTextNode，天然防 XSS。 */
  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const key of Object.keys(props)) {
        const val = props[key];
        if (val == null || val === false) continue;
        if (key === 'class') node.className = val;
        else if (key === 'text') node.textContent = val;
        else if (key === 'dataset') Object.assign(node.dataset, val);
        else if (key === 'on') {
          for (const ev of Object.keys(val)) node.addEventListener(ev, val[ev]);
        } else if (key === 'attrs') {
          for (const ak of Object.keys(val)) {
            const av = val[ak];
            if (av == null || av === false) continue;
            node.setAttribute(ak, av === true ? '' : String(av));
          }
        } else if (key !== 'list' && key !== 'form' && key in node && typeof val !== 'string') {
          node[key] = val;
        } else {
          node.setAttribute(key, val === true ? '' : String(val));
        }
      }
    }
    appendChildren(node, children);
    return node;
  }

  function appendChildren(parent, children) {
    for (const child of children) {
      if (child == null || child === false || child === true) continue;
      if (Array.isArray(child)) appendChildren(parent, child);
      else if (child instanceof Node) parent.appendChild(child);
      else parent.appendChild(document.createTextNode(String(child)));
    }
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function asString(v) {
    return v == null ? '' : String(v);
  }

  function asStringList(v) {
    if (Array.isArray(v)) return v.map(function (x) { return asString(x).trim(); }).filter(Boolean);
    if (typeof v === 'string' && v.trim()) return [v.trim()];
    return [];
  }

  function toFiniteNumber(v) {
    if (v === null || v === undefined || v === '') return null;
    const n = typeof v === 'number' ? v : Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fmtInt(v) {
    const n = toFiniteNumber(v);
    return n === null ? '0' : Math.round(n).toLocaleString('zh-CN');
  }

  function clampPercent(v) {
    const n = toFiniteNumber(v);
    if (n === null) return 0;
    return Math.max(0, Math.min(100, n));
  }

  /** 解析关键词/地区多行输入：去空白、去重（忽略大小写）。 */
  function parseLines(text) {
    const out = [];
    const seen = new Set();
    String(text || '').split(/\r?\n/).forEach(function (raw) {
      const s = raw.replace(/\s+/g, ' ').trim();
      if (!s) return;
      const key = s.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(s);
    });
    return out;
  }

  /** 仅允许 http/https 链接，返回规范化 href 或 null。 */
  function safeHttpUrl(raw) {
    if (!raw) return null;
    const s = String(raw).trim();
    if (!s) return null;
    let candidate = s;
    if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(candidate)) candidate = 'https://' + candidate;
    try {
      const u = new URL(candidate);
      if (u.protocol === 'http:' || u.protocol === 'https:') return u.href;
    } catch (e) { /* ignore */ }
    return null;
  }

  function displayDomain(url) {
    const href = safeHttpUrl(url);
    if (!href) return '';
    try {
      const u = new URL(href);
      const host = u.hostname.replace(/^www\./i, '');
      const path = u.pathname && u.pathname !== '/' ? u.pathname.replace(/\/$/, '') : '';
      const shown = host + path;
      return shown.length > 38 ? shown.slice(0, 36) + '…' : shown;
    } catch (e) {
      return String(url);
    }
  }

  function mailtoHref(email) {
    // 仅接受一个常用格式的邮箱，不接受显示名、分隔符或预编码的参数。
    const s = asString(email);
    if (s.length > 254 || !/^[a-z0-9._+-]{1,64}@[a-z0-9.-]+$/i.test(s)) return null;
    const [local, domain] = s.split('@');
    if (/^\.|\.$|\.\./.test(local) || !domain.includes('.')) return null;
    if (domain.split('.').some(label => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))) return null;
    return 'mailto:' + encodeURIComponent(s).replace(/%40/g, '@');
  }

  function telHref(phone) {
    const s = asString(phone).trim();
    if (!s) return null;
    const cleaned = s.replace(/[^\d+]/g, '');
    return cleaned.length >= 5 ? 'tel:' + cleaned : null;
  }

  /** 把后端返回的 ISO 时间解析为 Date；无时区的字符串按 UTC 处理。 */
  function parseDate(iso) {
    if (!iso) return null;
    let s = String(iso).trim();
    if (!s) return null;
    if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?(\.\d+)?$/.test(s)) {
      s = s.replace(' ', 'T') + 'Z';
    }
    const d = new Date(s);
    return isNaN(d.getTime()) ? null : d;
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function fmtDateTime(iso) {
    const d = parseDate(iso);
    if (!d) return '—';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function fmtTime(iso) {
    const d = parseDate(iso);
    if (!d) return '—';
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function normalizeLevel(level) {
    const s = asString(level).toLowerCase();
    if (s === 'warn' || s === 'warning') return 'warning';
    if (s === 'err' || s === 'error' || s === 'critical' || s === 'fatal') return 'error';
    if (s === 'success' || s === 'ok') return 'success';
    if (s === 'debug' || s === 'trace') return 'debug';
    return 'info';
  }

  function safeStoreGet(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }

  function safeStoreSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* ignore */ }
  }

  function safeStoreRemove(key) {
    try { window.localStorage.removeItem(key); } catch (e) { /* ignore */ }
  }

  // ====================================================================== API 封装
  function ApiError(message, status, data) {
    const err = new Error(message);
    err.name = 'ApiError';
    err.status = status;
    err.data = data;
    return err;
  }

  function formatApiError(data, status) {
    if (data && typeof data === 'object') {
      const d = data.detail;
      if (typeof d === 'string' && d.trim()) return d.trim();
      if (Array.isArray(d) && d.length) {
        const parts = d.map(function (item) {
          if (typeof item === 'string') return item;
          if (!item || typeof item !== 'object') return '参数无效';
          const loc = Array.isArray(item.loc) ? item.loc.filter(function (x) { return x !== 'body'; }).join('.') : '';
          return (loc ? loc + '：' : '') + asString(item.msg || '参数无效');
        });
        if (parts.length) return parts.join('；');
      }
      if (typeof data.message === 'string' && data.message.trim()) return data.message.trim();
      if (typeof data.error === 'string' && data.error.trim()) return data.error.trim();
    }
    if (status === 0) return '无法连接后端服务，请确认服务已启动';
    return '请求失败（HTTP ' + status + '）';
  }

  async function apiFetch(path, options) {
    const opts = options || {};
    path = apiUrl(path);
    const init = {
      method: opts.method || 'GET',
      headers: { Accept: 'application/json' },
    };
    if (opts.json !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.json);
    }
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (e) {
      throw ApiError('无法连接后端服务，请确认服务已启动', 0, null);
    }
    const ct = (resp.headers.get('content-type') || '').toLowerCase();
    let data = null;
    if (ct.includes('json')) {
      try { data = await resp.json(); } catch (e) { data = null; }
    } else if (!resp.ok) {
      try {
        const text = await resp.text();
        if (text && text.charAt(0) !== '<') data = { detail: text.slice(0, 300) };
      } catch (e) { data = null; }
    }
    if (!resp.ok) throw ApiError(formatApiError(data, resp.status), resp.status, data);
    return data;
  }

  // ====================================================================== 状态
  const state = {
    health: null,
    settings: null,
    tasks: [],
    taskNodes: new Map(),
    selectedId: null,
    selectedTask: null,
    listVersion: 0,

    // 结果区
    q: '',
    page: 1,
    pageSize: 20,
    total: 0,
    items: [],
    resultsReqSeq: 0,
    resultsLoading: false,
    resultsSyncedTaskId: null,
    resultsSyncedKey: null,
    searchTimer: null,

    // 日志区
    logs: [],
    logsTaskId: null,
    logsSyncedKey: '',
    logsCollapsed: false,

    // 轮询
    pollTimer: null,
    polling: false,
    pollFailures: 0,
    pollErrorToastShown: false,
    healthTimer: null,

    // 其它
    creating: false,
    exporting: null,
    settingsLoaded: false,
    settingsTesting: false,
    settingsSaving: false,
    mailAccounts: [],
    mailAccountsLoaded: false,
    mailAccountDraft: null,
    oauthFlowAccountId: null,
    oauthPollTimer: null,
    oauthFlowDeadline: 0,
    oauthFlowInterval: 5,
    lastFocusBeforeModal: null,
    logsNearBottom: true,
  };

  // DOM 缓存（init 时填充）
  const dom = {};

  function cacheDom() {
    const ids = [
      'googleStatus', 'googleStatusText', 'llmStatus', 'llmStatusText', 'openSettingsBtn',
      'directRoute', 'proxyRoute', 'taskRoute', 'fillProxyBtn',
      'taskForm', 'keywords', 'keywordsError', 'locations', 'queryPreview', 'maxResults', 'enrich',
      'proxy', 'concurrency', 'headless', 'startBtn', 'startBtnText', 'demoBtn', 'demoBtnText',
      'tasksPanel', 'taskCount', 'taskList', 'refreshTasksBtn',
      'welcomeCard', 'welcomeStartBtn',
      'detailPanel', 'detailTitle', 'detailModeBadge', 'detailStatusBadge', 'detailId', 'detailCreated',
      'detailProgress', 'detailProgressFill', 'detailMessage', 'detailPercent', 'detailError',
      'detailErrorText', 'statResults', 'statResultsSub', 'statEmails', 'statEmailsSub',
      'statEnriched', 'statAnalyzed', 'statQueries', 'statQueriesSub',
      'logsToggle', 'logsBody', 'logList', 'logsEmpty', 'logsCount',
      'resultsSection', 'resultsTotal', 'resultSearch', 'pageSize', 'tableWrap', 'resultsBody',
      'resultsEmpty', 'resultsEmptyTitle', 'resultsEmptyDesc', 'clearSearchBtn', 'pagination',
      'detailModal', 'detailModalTitle', 'detailModalBadges', 'detailModalBody',
      'detailModalClose', 'detailModalOk',
      'settingsModal', 'settingsStatus', 'presetSelect', 'baseUrlInput', 'modelInput',
      'apiKeyInput', 'apiKeyHint', 'settingsTestResult', 'settingsTestBtn', 'settingsClearBtn',
      'settingsCancelBtn', 'settingsSaveBtn', 'settingsCloseBtn',
      'maList', 'maForm', 'maName', 'maEmail', 'maProtocol', 'maHost', 'maPort', 'maUsername',
      'maPassword', 'maDefault', 'maAdd', 'maSave', 'maTest', 'maCancel', 'maDelete', 'maTestResult',
      'maApplyAdvice', 'maDiagnosis',
      'maAuth', 'maPasswordField', 'maOAuthBlock', 'maOAuthClientId', 'maOAuthTenant',
      'maOAuthStatus', 'maOAuthAuthorize', 'maOAuthRevoke', 'maOAuthFlow', 'maOAuthLink',
      'maOAuthCode', 'maOAuthCopy', 'maOAuthFlowStatus', 'maOAuthCancel',
      'toastContainer',
    ];
    ids.forEach(function (id) { dom[id] = $(id); });
    dom.exportButtons = Array.prototype.slice.call(document.querySelectorAll('[data-export]'));
  }

  // ====================================================================== Toast
  function toast(message, type, duration) {
    const text = asString(message).trim();
    if (!text) return;
    const kind = type || 'info';
    const node = h('div', { class: 'toast toast-' + kind, attrs: { role: kind === 'error' ? 'alert' : 'status' } },
      h('span', { text: text })
    );
    dom.toastContainer.appendChild(node);
    const timeout = typeof duration === 'number' ? duration : (kind === 'error' ? 5200 : 3600);
    const remove = function () {
      if (!node.parentNode) return;
      node.classList.add('is-leaving');
      window.setTimeout(function () { if (node.parentNode) node.parentNode.removeChild(node); }, 200);
    };
    const timer = window.setTimeout(remove, timeout);
    node.addEventListener('click', function () {
      window.clearTimeout(timer);
      remove();
    });
    // 最多保留 4 条，避免刷屏
    while (dom.toastContainer.children.length > 4) {
      dom.toastContainer.removeChild(dom.toastContainer.firstChild);
    }
  }

  // ====================================================================== 顶栏状态
  function setPill(pillEl, textEl, kind, text, title) {
    pillEl.className = 'pill pill-' + kind;
    textEl.textContent = text;
    if (title) pillEl.setAttribute('title', title);
  }

  const FIXED_PROXY = 'http://127.0.0.1:7890';

  function needsProxy() {
    return state.health?.google_reachable === false && state.health.google_proxy_reachable === true;
  }

  function renderTaskRoute() {
    const value = dom.proxy.value.trim();
    dom.taskRoute.textContent = !value ? '任务表单：未指定代理（可能走系统代理）'
      : value === FIXED_PROXY ? '任务表单：已填入上述代理' : '任务表单：其他代理（未检测）';
    dom.fillProxyBtn.hidden = !needsProxy() || !!value;
  }

  function renderRoutes() {
    const direct = state.health?.google_reachable;
    const proxy = state.health?.google_proxy_reachable;
    const result = ok => ok === true ? '通过' : ok === false ? '未通过' : '未知';
    dom.directRoute.textContent = '直连：' + result(direct);
    dom.proxyRoute.textContent = result(proxy);
    let conclusion = '连通性未知';
    let kind = 'neutral';
    if (direct === true) {
      conclusion = '可直连';
      kind = 'ok';
    } else if (needsProxy()) {
      conclusion = '需代理';
      kind = 'warn';
    } else if (direct === false && proxy === false) {
      conclusion = '两线路均未通过';
      kind = 'err';
    } else if (proxy === true) {
      conclusion = '代理可用，直连未知';
    }
    setPill(dom.googleStatus, dom.googleStatusText, kind, 'Google Maps：' + conclusion);
    renderTaskRoute();
  }

  function renderHealth() {
    const hdata = state.health;
    renderRoutes();
    if (!hdata) {
      setPill(dom.llmStatus, dom.llmStatusText, 'err', 'AI 引擎：未知', '无法获取 /api/health');
      return;
    }
    const label = asString(hdata.llm_engine_label) ||
      (hdata.llm_configured ? ('AI 大模型 · ' + asString(hdata.llm_model || '')) : '本地规则');
    const configured = !!hdata.llm_configured;
    setPill(dom.llmStatus, dom.llmStatusText, configured ? 'ok' : 'info', 'AI 引擎：' + label,
      '模型：' + asString(hdata.llm_model || '—') + (configured ? '' : '（未配置 API Key，使用本地规则分析）'));
  }

  function markBackendOffline() {
    state.health = null;
    renderHealth();
  }

  async function loadHealth(options) {
    const silent = !!(options && options.silent);
    try {
      const data = await apiFetch(API.health);
      state.health = data || {};
      renderHealth();
    } catch (err) {
      state.health = null;
      renderHealth();
      if (!silent) toast('连接探测失败，仍可尝试抓取', 'warning');
    }
  }

  // ====================================================================== 任务列表
  function statusInfo(status) {
    return STATUS_META[status] || { label: asString(status) || '未知', cls: 'status-queued', fill: '' };
  }

  function modeInfo(mode) {
    return MODE_META[mode] || { label: asString(mode) || '未知', cls: 'mode-live' };
  }

  function setBadge(el, meta) {
    el.className = 'badge ' + meta.cls;
    if (meta.cls.indexOf('status-') === 0) el.className = 'badge status-badge ' + meta.cls;
    if (meta.cls.indexOf('mode-') === 0) el.className = 'badge mode-badge ' + meta.cls;
    el.textContent = meta.label;
  }

  function createTaskNode(task) {
    const refs = {};
    refs.title = h('h3', { class: 'task-title' });
    refs.id = h('span', { class: 'task-id' });
    refs.modeBadge = h('span', { class: 'badge mode-badge' });
    refs.statusBadge = h('span', { class: 'badge status-badge' });
    refs.percent = h('span', { class: 'task-percent' });
    refs.fill = h('div', { class: 'progress-fill' });
    refs.progress = h('div', {
      class: 'progress', attrs: { role: 'progressbar', 'aria-label': '任务进度', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '0' },
    }, refs.fill);
    refs.message = h('p', { class: 'task-message' });
    refs.doneQueries = h('b', { class: 'stat-done' });
    refs.totalQueries = h('span', { class: 'stat-total' });
    refs.places = h('b', { class: 'stat-places' });
    refs.emails = h('b', { class: 'stat-emails' });
    refs.error = h('p', { class: 'task-error', hidden: true });
    refs.time = h('time', { class: 'task-time' });
    refs.cancelBtn = h('button', {
      type: 'button', class: 'btn btn-sm btn-ghost-danger', dataset: { action: 'cancel' }, text: '取消', hidden: true,
    });
    refs.deleteBtn = h('button', {
      type: 'button', class: 'btn btn-sm btn-ghost', dataset: { action: 'delete' }, text: '删除',
    });

    const el = h('article', { class: 'task-item', dataset: { taskId: task.id }, tabindex: '0', attrs: { role: 'button', 'aria-pressed': 'false' } },
      h('div', { class: 'task-item-top' },
        h('div', { class: 'task-title-wrap' }, refs.title, refs.id),
        h('div', { class: 'task-badges' }, refs.modeBadge, refs.statusBadge)
      ),
      h('div', { class: 'task-progress-row' }, refs.progress, refs.percent),
      refs.message,
      h('div', { class: 'task-stats' },
        h('span', { class: 'task-stat' }, '关键词 ', refs.doneQueries, '/', refs.totalQueries),
        h('span', { class: 'task-stat' }, '企业 ', refs.places),
        h('span', { class: 'task-stat' }, '有邮箱 ', refs.emails)
      ),
      refs.error,
      h('div', { class: 'task-footer' },
        refs.time,
        h('div', { class: 'task-actions' }, refs.cancelBtn, refs.deleteBtn)
      )
    );

    el.addEventListener('click', function (ev) {
      const actionBtn = ev.target && ev.target.closest ? ev.target.closest('[data-action]') : null;
      if (actionBtn && el.contains(actionBtn)) {
        ev.stopPropagation();
        const current = findTask(task.id);
        if (!current) return;
        if (actionBtn.dataset.action === 'cancel') handleCancel(current, actionBtn);
        else if (actionBtn.dataset.action === 'delete') handleDelete(current);
        return;
      }
      selectTask(task.id, { reselect: true });
    });

    el.addEventListener('keydown', function (ev) {
      if (ev.target !== el) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        selectTask(task.id, { reselect: true });
      }
    });

    return { el: el, refs: refs };
  }

  function updateTaskNode(node, task) {
    const refs = node.refs;
    const st = statusInfo(task.status);
    const mode = modeInfo(task.mode);
    const active = ACTIVE_STATUSES.has(task.status);
    const pct = clampPercent(task.progress);
    const pctText = Math.round(pct) + '%';

    refs.title.textContent = asString(task.title) || '未命名任务';
    refs.title.setAttribute('title', asString(task.title));
    refs.id.textContent = '#' + asString(task.id);
    setBadge(refs.modeBadge, mode);
    setBadge(refs.statusBadge, st);

    refs.fill.style.width = pct + '%';
    refs.fill.className = 'progress-fill' + (st.fill ? ' ' + st.fill : '');
    refs.progress.setAttribute('aria-valuenow', String(Math.round(pct)));
    refs.progress.setAttribute('aria-valuetext', pctText + ' ' + st.label);
    refs.percent.textContent = pctText;

    const msg = asString(task.message) || (active ? '等待中…' : st.label);
    refs.message.textContent = msg;
    refs.message.setAttribute('title', msg);

    refs.doneQueries.textContent = fmtInt(task.done_queries);
    refs.totalQueries.textContent = fmtInt(task.total_queries);
    refs.places.textContent = fmtInt(task.places_found);
    refs.emails.textContent = fmtInt(task.email_count);

    const errText = asString(task.error).trim();
    if (task.status === 'failed' && errText) {
      refs.error.hidden = false;
      refs.error.textContent = '失败原因：' + errText;
    } else {
      refs.error.hidden = true;
      refs.error.textContent = '';
    }

    refs.time.textContent = fmtDateTime(task.created_at);
    if (task.created_at) refs.time.setAttribute('datetime', asString(task.created_at));
    refs.time.setAttribute('title', '创建时间（本地时间）');

    refs.cancelBtn.hidden = !active;
    refs.cancelBtn.disabled = false;
    refs.deleteBtn.title = active ? '任务运行中，需先取消才能删除' : '删除任务及其结果和日志';

    node.el.dataset.status = asString(task.status);
    node.el.dataset.mode = asString(task.mode);
  }

  function syncSelectionStyles() {
    state.taskNodes.forEach(function (node, id) {
      const selected = id === state.selectedId;
      node.el.classList.toggle('is-selected', selected);
      node.el.setAttribute('aria-pressed', selected ? 'true' : 'false');
    });
  }

  function renderTaskList() {
    const list = dom.taskList;
    const seen = new Set();
    state.tasks.forEach(function (task, index) {
      if (!task || !task.id) return;
      seen.add(task.id);
      let node = state.taskNodes.get(task.id);
      if (!node) {
        node = createTaskNode(task);
        state.taskNodes.set(task.id, node);
      }
      updateTaskNode(node, task);
      const current = list.children[index] || null;
      if (current !== node.el) list.insertBefore(node.el, current);
    });
    Array.from(state.taskNodes.keys()).forEach(function (id) {
      if (!seen.has(id)) {
        const node = state.taskNodes.get(id);
        if (node && node.el.parentNode) node.el.parentNode.removeChild(node.el);
        state.taskNodes.delete(id);
      }
    });
    dom.taskCount.textContent = String(state.tasks.length);
    updateWorkspaceVisibility();
    syncSelectionStyles();
  }

  function updateWorkspaceVisibility() {
    const hasTasks = state.tasks.length > 0;
    const hasSelection = !!state.selectedId;
    dom.tasksPanel.hidden = !hasTasks;
    dom.welcomeCard.hidden = hasSelection;
    dom.detailPanel.hidden = !hasSelection;
  }

  function findTask(id) {
    if (state.selectedTask && state.selectedTask.id === id) return state.selectedTask;
    for (const t of state.tasks) if (t && t.id === id) return t;
    return null;
  }

  function updateTaskNodeById(task) {
    const node = state.taskNodes.get(task.id);
    if (node) updateTaskNode(node, task);
  }

  /** 把单个任务更新同步进 state / 列表 / 当前详情。 */
  function upsertTask(task) {
    if (!task || !task.id) return;
    let found = false;
    for (let i = 0; i < state.tasks.length; i++) {
      if (state.tasks[i] && state.tasks[i].id === task.id) { state.tasks[i] = task; found = true; break; }
    }
    if (!found) state.tasks.unshift(task);
    renderTaskList();
    if (state.selectedId === task.id) {
      state.selectedTask = task;
      updateDetailHeader(task);
    }
  }

  async function handleCancel(task, btn) {
    if (!task || !ACTIVE_STATUSES.has(task.status)) return;
    if (task.status === 'running') {
      const ok = window.confirm('确定取消任务「' + asString(task.title) + '」？已采集的结果会保留。');
      if (!ok) return;
    }
    if (btn) btn.disabled = true;
    try {
      const updated = await apiFetch(API.tasks + '/' + encodeURIComponent(task.id) + '/cancel', { method: 'POST' });
      toast('已发送取消请求', 'info');
      if (updated && updated.id) upsertTask(updated);
      ensurePolling(300);
    } catch (err) {
      toast(err.message || '取消任务失败', 'error');
      if (btn) btn.disabled = false;
      if (err && err.status) refreshTasks({ silent: true });
    }
  }

  async function handleDelete(task) {
    if (!task) return;
    if (ACTIVE_STATUSES.has(task.status)) {
      toast('任务正在运行，请先取消后再删除', 'warning');
      return;
    }
    const ok = window.confirm('确定删除任务「' + asString(task.title) + '」及其全部结果和日志？此操作不可恢复。');
    if (!ok) return;
    try {
      await apiFetch(API.tasks + '/' + encodeURIComponent(task.id), { method: 'DELETE' });
      toast('任务已删除', 'success');
      state.listVersion++;
      const wasSelected = state.selectedId === task.id;
      state.tasks = state.tasks.filter(function (t) { return t && t.id !== task.id; });
      renderTaskList();
      if (wasSelected) await selectDefaultTask();
      if (hasActiveTasks()) ensurePolling(200);
    } catch (err) {
      if (err.status === 409) toast('任务正在运行，请先取消后再删除', 'warning');
      else if (err.status === 404) {
        toast('任务已不存在，正在刷新列表', 'info');
        refreshTasks({ silent: true });
      } else {
        toast(err.message || '删除任务失败', 'error');
      }
    }
  }

  // ====================================================================== 选中任务 / 详情
  function resetLogs() {
    state.logs = [];
    state.logsTaskId = null;
    state.logsSyncedKey = '';
    state.logsNearBottom = true;
    clearNode(dom.logList);
    dom.logsEmpty.hidden = false;
    dom.logsCount.textContent = '0 条';
  }

  function resetDetailState() {
    state.q = '';
    state.page = 1;
    state.total = 0;
    state.items = [];
    state.resultsReqSeq += 1;
    state.resultsSyncedTaskId = null;
    state.resultsSyncedKey = null;
    if (state.searchTimer) {
      window.clearTimeout(state.searchTimer);
      state.searchTimer = null;
    }
    resetLogs();
    dom.resultSearch.value = '';
    if (dom.tableWrap) {
      dom.tableWrap.scrollTop = 0;
      dom.tableWrap.scrollLeft = 0;
    }
  }

  function resetTableScroll() {
    if (!dom.tableWrap) return;
    dom.tableWrap.scrollTop = 0;
    dom.tableWrap.scrollLeft = 0;
  }

  function updateDetailHeader(task) {
    if (!task) return;
    const st = statusInfo(task.status);
    const mode = modeInfo(task.mode);
    const pct = clampPercent(task.progress);
    const pctText = Math.round(pct) + '%';
    const active = ACTIVE_STATUSES.has(task.status);

    dom.detailTitle.textContent = asString(task.title) || '未命名任务';
    setBadge(dom.detailModeBadge, mode);
    setBadge(dom.detailStatusBadge, st);
    dom.detailId.textContent = '#' + asString(task.id);
    dom.detailCreated.textContent = '创建于 ' + fmtDateTime(task.created_at);
    if (task.created_at) dom.detailCreated.setAttribute('datetime', asString(task.created_at));
    else dom.detailCreated.removeAttribute('datetime');

    dom.detailProgressFill.style.width = pct + '%';
    dom.detailProgressFill.className = 'progress-fill' + (st.fill ? ' ' + st.fill : '');
    dom.detailProgress.setAttribute('aria-valuenow', String(Math.round(pct)));
    dom.detailProgress.setAttribute('aria-valuetext', pctText + ' ' + st.label);
    dom.detailPercent.textContent = pctText;
    dom.detailMessage.textContent = asString(task.message) || st.label;

    const errText = asString(task.error).trim();
    if (errText && (task.status === 'failed' || task.status === 'cancelled')) {
      dom.detailError.hidden = false;
      dom.detailErrorText.textContent = errText;
      dom.detailError.querySelector('strong').textContent = task.status === 'cancelled' ? '取消说明：' : '失败原因：';
    } else {
      dom.detailError.hidden = true;
      dom.detailErrorText.textContent = '';
    }

    const resultsCount = toFiniteNumber(task.results_count) || 0;
    const emailCount = toFiniteNumber(task.email_count) || 0;
    dom.statResults.textContent = fmtInt(resultsCount);
    dom.statResultsSub.textContent = '共发现 ' + fmtInt(task.places_found) + ' 家';
    dom.statEmails.textContent = fmtInt(emailCount);
    dom.statEmailsSub.textContent = resultsCount > 0 ? ('占线索 ' + Math.round((emailCount / resultsCount) * 100) + '%') : '暂无邮箱';
    dom.statEnriched.textContent = fmtInt(task.enriched_count);
    dom.statAnalyzed.textContent = fmtInt(task.ai_done_count);
    dom.statQueries.textContent = fmtInt(task.done_queries) + '/' + fmtInt(task.total_queries);
    if (active) {
      dom.statQueriesSub.textContent = task.started_at ? ('开始于 ' + fmtTime(task.started_at)) : '等待开始';
    } else if (task.finished_at) {
      dom.statQueriesSub.textContent = '结束于 ' + fmtTime(task.finished_at);
    } else {
      dom.statQueriesSub.textContent = '已停止';
    }

    updateExportButtons();
  }

  function updateExportButtons() {
    const task = state.selectedTask;
    const count = task ? (toFiniteNumber(task.results_count) || 0) : 0;
    const can = !!task && count > 0;
    dom.exportButtons.forEach(function (btn) {
      const fmt = btn.dataset.export;
      const busy = state.exporting === fmt;
      btn.disabled = !can || !!state.exporting;
      btn.setAttribute('aria-busy', busy ? 'true' : 'false');
      const base = fmt === 'xlsx' ? '导出 Excel' : ('导出 ' + fmt.toUpperCase());
      btn.textContent = busy ? '导出中…' : base;
    });
  }

  async function selectTask(id, options) {
    const opts = options || {};
    if (!id) return;
    const sameSelected = state.selectedId === id && !!state.selectedTask && state.selectedTask.id === id;
    if (sameSelected && !opts.force && !opts.reselect) {
      return;
    }
    // 再次点击已选中的任务：强制重新拉取任务详情、结果与日志，但保留当前搜索词与页码
    const keepView = sameSelected && !!opts.reselect && !opts.resetView;
    state.selectedId = id;
    safeStoreSet(LS_SELECTED_KEY, id);
    if (!keepView) {
      state.selectedTask = opts.task || findTask(id) || null;
      resetDetailState();
    }
    syncSelectionStyles();
    updateWorkspaceVisibility();

    if (state.selectedTask) {
      updateDetailHeader(state.selectedTask);
    } else {
      dom.detailTitle.textContent = '加载中…';
      dom.detailModeBadge.textContent = '…';
      dom.detailModeBadge.className = 'badge mode-badge mode-live';
      dom.detailStatusBadge.textContent = '…';
      dom.detailStatusBadge.className = 'badge status-badge status-queued';
      dom.detailError.hidden = true;
    }
    if (!keepView) {
      renderResultsTable();
      renderResultsMeta();
      renderPagination();
      updateResultsEmpty();
    }
    updateExportButtons();

    try {
      const task = opts.task || await apiFetch(API.tasks + '/' + encodeURIComponent(id));
      if (state.selectedId !== id) return;
      if (!task || !task.id) throw ApiError('任务数据为空', 0, null);
      state.selectedTask = task;
      const idx = state.tasks.findIndex(function (t) { return t && t.id === task.id; });
      if (idx >= 0) {
        state.tasks[idx] = task;
        updateTaskNodeById(task);
      }
      updateDetailHeader(task);
      await Promise.all([
        fetchResults({ showLoading: !keepView }),
        fetchLogs({ force: keepView }),
      ]);
      if (state.selectedId !== id) return;
      updateResultsEmpty();
      if (ACTIVE_STATUSES.has(task.status)) ensurePolling(350);
    } catch (err) {
      if (state.selectedId !== id) return;
      if (err.status === 404) {
        toast('任务不存在或已被删除', 'warning');
        clearSelection();
        refreshTasks({ silent: true });
      } else {
        toast(err.message || '加载任务详情失败', 'error');
      }
    }
  }

  function clearSelection() {
    state.selectedId = null;
    state.selectedTask = null;
    resetDetailState();
    syncSelectionStyles();
    updateWorkspaceVisibility();
  }

  // ====================================================================== 结果：拉取 / 渲染
  function setResultsLoading(loading) {
    state.resultsLoading = !!loading;
    if (dom.resultsSection) dom.resultsSection.classList.toggle('results-loading', !!loading);
  }

  /** 结果同步签名：结果数、邮箱数、分析数或状态任一变化都需要重新拉取结果。 */
  function resultsSyncSignature(task) {
    if (!task || !task.id) return '';
    return [
      asString(task.id),
      asString(task.status),
      toFiniteNumber(task.results_count) || 0,
      toFiniteNumber(task.email_count) || 0,
      toFiniteNumber(task.ai_done_count) || 0,
    ].join('|');
  }

  async function fetchResults(options) {
    const opts = options || {};
    const taskId = state.selectedId;
    if (!taskId) return;
    const seq = ++state.resultsReqSeq;
    if (opts.showLoading !== false) setResultsLoading(true);
    try {
      const params = new URLSearchParams();
      params.set('q', state.q);
      params.set('limit', String(state.pageSize));
      params.set('offset', String((state.page - 1) * state.pageSize));
      const data = await apiFetch(API.tasks + '/' + encodeURIComponent(taskId) + '/results?' + params.toString());
      if (seq !== state.resultsReqSeq || state.selectedId !== taskId) return;
      const items = data && Array.isArray(data.items) ? data.items : [];
      const totalNum = data ? toFiniteNumber(data.total) : null;
      const total = totalNum === null ? items.length : Math.max(0, Math.round(totalNum));
      const totalPages = Math.max(1, Math.ceil(total / state.pageSize));
      if (state.page > totalPages) {
        state.page = totalPages;
        await fetchResults({ showLoading: opts.showLoading });
        return;
      }
      state.items = items;
      state.total = total;
      state.resultsSyncedTaskId = taskId;
      state.resultsSyncedKey = resultsSyncSignature(
        state.selectedTask && state.selectedTask.id === taskId ? state.selectedTask : null
      );
      renderResultsTable();
      renderResultsMeta();
      renderPagination();
      updateResultsEmpty();
    } catch (err) {
      if (seq !== state.resultsReqSeq) return;
      if (!opts.silentErrors) toast(err.message || '加载结果失败', 'error');
    } finally {
      if (seq === state.resultsReqSeq && opts.showLoading !== false) setResultsLoading(false);
    }
  }

  function renderResultsMeta() {
    const totalText = fmtInt(state.total);
    if (state.q) {
      const shownQ = state.q.length > 24 ? state.q.slice(0, 24) + '…' : state.q;
      dom.resultsTotal.textContent = '找到 ' + totalText + ' 条 · 搜索“' + shownQ + '”';
    } else {
      dom.resultsTotal.textContent = '共 ' + totalText + ' 条';
    }
  }

  function renderResultsTable() {
    clearNode(dom.resultsBody);
    if (!state.items.length) return;
    const frag = document.createDocumentFragment();
    state.items.forEach(function (r, idx) {
      frag.appendChild(buildResultRow(r || {}, idx));
    });
    dom.resultsBody.appendChild(frag);
  }

  function buildResultRow(r, idx) {
    const name = asString(r.name).trim() || '（未命名企业）';
    const category = asString(r.category).trim();
    const address = asString(r.address).trim();
    const subText = [category, address].filter(Boolean).join(' · ');

    const companyCell = h('td', { class: 'col-company' },
      h('div', { class: 'company-name', text: name }),
      h('div', { class: 'company-sub', text: subText || '—', title: subText })
    );

    const industry = asString(r.industry).trim();
    const industryCell = h('td', {},
      industry ? h('span', { text: industry }) : h('span', { class: 'cell-muted', text: '—' }));

    const phoneText = asString(r.phone).trim();
    let phoneCell;
    if (phoneText) {
      const tel = telHref(phoneText);
      phoneCell = h('td', { class: 'cell-phone' },
        tel ? h('a', { class: 'cell-link', href: tel, text: phoneText }) : h('span', { text: phoneText }));
    } else {
      phoneCell = h('td', { class: 'cell-phone' }, h('span', { class: 'cell-muted', text: '—' }));
    }

    const emails = asStringList(r.emails);
    let emailCell;
    if (emails.length) {
      const first = emails[0];
      const parts = [h('span', { text: first })];
      if (emails.length > 1) {
        parts.push(h('span', {
          class: 'more-chip', text: '+' + (emails.length - 1) + ' 个邮箱', title: emails.join('\n'),
        }));
      }
      emailCell = h('td', {}, h('div', { class: 'cell-email' }, parts));
    } else {
      emailCell = h('td', {}, h('span', { class: 'cell-muted', text: '—' }));
    }

    const siteRaw = asString(r.website).trim();
    let siteCell;
    if (siteRaw) {
      const href = safeHttpUrl(siteRaw);
      siteCell = h('td', {}, href
        ? h('a', { class: 'cell-link', href: href, target: '_blank', rel: 'noopener noreferrer', title: siteRaw },
          displayDomain(siteRaw), h('span', { class: 'ext-mark', text: '↗' }))
        : h('span', { class: 'cell-muted', text: siteRaw }));
    } else {
      siteCell = h('td', {}, h('span', { class: 'cell-muted', text: '—' }));
    }

    const rating = toFiniteNumber(r.rating);
    const reviews = toFiniteNumber(r.reviews);
    let ratingCell;
    if (rating !== null) {
      ratingCell = h('td', { class: 'rating-cell' },
        h('span', { class: 'rating-star', text: '★' }), ' ',
        h('span', { class: 'rating-value', text: rating.toFixed(1) }),
        reviews !== null
          ? h('span', { class: 'rating-count', text: ' (' + Math.round(reviews).toLocaleString('zh-CN') + ')' })
          : null);
    } else if (reviews !== null) {
      ratingCell = h('td', { class: 'rating-cell' },
        h('span', { class: 'rating-count', text: Math.round(reviews).toLocaleString('zh-CN') + ' 条评论' }));
    } else {
      ratingCell = h('td', {}, h('span', { class: 'cell-muted', text: '—' }));
    }

    const opps = asStringList(r.ai_opportunities);
    const positioning = asString(r.positioning).trim();
    const summaryBits = [];
    if (positioning) summaryBits.push(positioning);
    if (opps.length) {
      summaryBits.push('AI 机会（' + opps.length + '）：' + opps[0] + (opps.length > 1 ? ' 等' : ''));
    }
    const summaryText = summaryBits.join(' · ');
    const summaryTitle = [positioning]
      .concat(opps.map(function (o, i) { return (i + 1) + '. ' + o; }))
      .filter(Boolean).join('\n');
    const summaryCell = h('td', { class: 'col-summary' },
      h('div', { class: 'summary-text', text: summaryText || '—', title: summaryTitle }));

    const actionCell = h('td', { class: 'col-actions' },
      h('button', {
        type: 'button', class: 'btn btn-sm btn-outline', text: '详情',
        dataset: { detailIndex: String(idx) }, attrs: { 'aria-label': '查看 ' + name + ' 的详细信息' },
      }));

    return h('tr', {}, companyCell, industryCell, phoneCell, emailCell, siteCell, ratingCell, summaryCell, actionCell);
  }

  function buildPageList(cur, total) {
    const pages = [];
    const add = function (p) { if (p >= 1 && p <= total && pages.indexOf(p) === -1) pages.push(p); };
    add(1);
    for (let p = cur - 1; p <= cur + 1; p++) add(p);
    add(total);
    pages.sort(function (a, b) { return a - b; });
    const out = [];
    let prev = 0;
    pages.forEach(function (p) {
      if (p - prev > 1) out.push('…');
      out.push(p);
      prev = p;
    });
    return out;
  }

  function goToPage(target) {
    const totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
    const page = Math.max(1, Math.min(totalPages, target));
    if (page === state.page) return;
    state.page = page;
    resetTableScroll();
    fetchResults({ showLoading: true });
  }

  function renderPagination() {
    const nav = dom.pagination;
    clearNode(nav);
    const total = state.total;
    if (total <= 0) {
      nav.hidden = true;
      return;
    }
    nav.hidden = false;
    const totalPages = Math.max(1, Math.ceil(total / state.pageSize));
    const buttons = h('div', { class: 'page-buttons' });
    buttons.appendChild(h('button', {
      type: 'button', class: 'page-btn', text: '上一页', disabled: state.page <= 1,
      attrs: { 'aria-label': '上一页' }, on: { click: function () { goToPage(state.page - 1); } },
    }));
    buildPageList(state.page, totalPages).forEach(function (item) {
      if (item === '…') {
        buttons.appendChild(h('span', { class: 'page-ellipsis', text: '…', attrs: { 'aria-hidden': 'true' } }));
        return;
      }
      const isCurrent = item === state.page;
      buttons.appendChild(h('button', {
        type: 'button',
        class: 'page-btn' + (isCurrent ? ' is-current' : ''),
        text: String(item),
        attrs: { 'aria-label': '第 ' + item + ' 页', 'aria-current': isCurrent ? 'page' : null },
        on: { click: function () { if (!isCurrent) goToPage(item); } },
      }));
    });
    buttons.appendChild(h('button', {
      type: 'button', class: 'page-btn', text: '下一页', disabled: state.page >= totalPages,
      attrs: { 'aria-label': '下一页' }, on: { click: function () { goToPage(state.page + 1); } },
    }));
    nav.appendChild(buttons);
    nav.appendChild(h('span', {
      class: 'page-info',
      text: '第 ' + state.page + ' / ' + totalPages + ' 页 · 共 ' + fmtInt(total) + ' 条',
    }));
  }

  function updateResultsEmpty() {
    const task = state.selectedTask;
    if (state.items.length > 0) {
      dom.tableWrap.hidden = false;
      dom.resultsEmpty.hidden = true;
      return;
    }
    dom.tableWrap.hidden = true;
    dom.resultsEmpty.hidden = false;
    dom.clearSearchBtn.hidden = true;

    let title = '正在加载结果…';
    let desc = '';
    const rc = task ? (toFiniteNumber(task.results_count) || 0) : 0;

    if (state.q) {
      title = '没有找到匹配的结果';
      desc = '没有与“' + state.q + '”匹配的线索，试试更换关键词或清空搜索。';
      dom.clearSearchBtn.hidden = false;
    } else if (!task) {
      title = '正在加载结果…';
    } else if (ACTIVE_STATUSES.has(task.status)) {
      title = task.status === 'queued' ? '任务排队中，暂未开始' : '任务进行中，暂未产生结果';
      desc = asString(task.message).trim() || '采集到的企业会实时显示在这里。';
    } else if (rc > 0 && state.resultsSyncedTaskId !== task.id) {
      title = '正在加载结果…';
    } else if (task.status === 'failed') {
      title = '任务失败，未获得结果';
      desc = asString(task.error).trim() || asString(task.message).trim() || '请检查网络、代理或稍后重试。';
    } else if (rc > 0) {
      title = '暂未加载到结果';
      desc = '该任务有 ' + rc + ' 条线索，但当前列表为空，请重新选择任务或稍后刷新。';
    } else if (task.status === 'cancelled') {
      title = '任务已取消，没有结果';
      desc = '任务在产生结果前被取消，可调整关键词后重新创建任务。';
    } else {
      title = '该任务没有采集到结果';
      desc = '可能搜索词过于冷门，或 Google Maps 未返回匹配企业。可调整关键词或地区后重试。';
    }
    dom.resultsEmptyTitle.textContent = title;
    dom.resultsEmptyDesc.textContent = desc;
    dom.resultsEmptyDesc.hidden = !desc;
  }

  // ====================================================================== 日志
  function normalizeLogs(list) {
    if (!Array.isArray(list)) return [];
    return list.map(function (item) {
      const rec = item && typeof item === 'object' ? item : {};
      return {
        id: rec.id,
        ts: rec.ts,
        level: normalizeLevel(rec.level),
        message: asString(rec.message),
      };
    });
  }

  async function fetchLogs(options) {
    const opts = options || {};
    const id = state.selectedId;
    if (!id) return;
    const task = state.selectedTask;
    const status = task ? asString(task.status) : '';
    const active = !task || ACTIVE_STATUSES.has(status);
    const key = id + '|' + status + '|' + (task ? asString(task.finished_at) : '');
    if (!opts.force && !active && state.logsSyncedKey === key && state.logsTaskId === id) return;
    try {
      const data = await apiFetch(API.tasks + '/' + encodeURIComponent(id) + '/logs?limit=' + LOG_LIMIT);
      if (state.selectedId !== id) return;
      state.logsSyncedKey = key;
      applyLogs(id, normalizeLogs(data && data.logs));
    } catch (err) {
      if (err && err.status === 404) return;
      // 日志失败不打断主流程，仅控制台记录
      if (window.console && console.warn) console.warn('加载日志失败：', err && err.message ? err.message : err);
    }
  }

  function logsEqual(a, b) {
    if (a.length !== b.length) return false;
    if (!a.length) return true;
    const aFirst = a[0], aLast = a[a.length - 1];
    const bFirst = b[0], bLast = b[b.length - 1];
    if (aFirst.id !== bFirst.id || aLast.id !== bLast.id) return false;
    // 末尾若干条若 id 相同则内容未变（日志只追加）
    return aLast.message === bLast.message && aLast.level === bLast.level;
  }

  function applyLogs(taskId, logs) {
    if (state.logsTaskId !== taskId) {
      state.logsTaskId = taskId;
      state.logs = [];
      state.logsNearBottom = true;
      clearNode(dom.logList);
      dom.logList.scrollTop = 0;
    }
    if (logsEqual(state.logs, logs)) return;
    const box = dom.logList;
    const nearBottom = state.logs.length === 0 ||
      (box.scrollHeight - box.scrollTop - box.clientHeight) < 56;
    state.logs = logs;
    const frag = document.createDocumentFragment();
    logs.forEach(function (entry) {
      const meta = LOG_LEVELS[entry.level] || LOG_LEVELS.info;
      frag.appendChild(h('div', { class: 'log-row ' + meta.cls },
        h('span', { class: 'log-time', text: fmtTime(entry.ts) }),
        h('span', { class: 'log-badge', text: meta.label }),
        h('span', { class: 'log-msg', text: entry.message })
      ));
    });
    clearNode(box);
    box.appendChild(frag);
    dom.logsCount.textContent = logs.length + ' 条';
    dom.logsEmpty.hidden = logs.length > 0;
    if (!state.logsCollapsed) {
      if (nearBottom || state.logs.length <= 1) box.scrollTop = box.scrollHeight;
      state.logsNearBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 56;
    }
  }

  function setLogsCollapsed(collapsed) {
    state.logsCollapsed = !!collapsed;
    dom.logsBody.hidden = state.logsCollapsed;
    dom.logsToggle.setAttribute('aria-expanded', state.logsCollapsed ? 'false' : 'true');
    if (!state.logsCollapsed) dom.logList.scrollTop = dom.logList.scrollHeight;
  }

  // ====================================================================== 导出
  function filenameFromDisposition(header) {
    if (!header) return null;
    let m = /filename\*\s*=\s*([^']*)''([^;]+)/i.exec(header);
    if (m) {
      let val = m[2].trim().replace(/^"|"$/g, '');
      try { val = decodeURIComponent(val); } catch (e) { /* keep raw */ }
      if (val) return val;
    }
    m = /filename\s*=\s*"([^"]+)"/i.exec(header) || /filename\s*=\s*([^;]+)/i.exec(header);
    if (m) {
      let val = m[1].trim().replace(/^"|"$/g, '');
      try {
        const dec = decodeURIComponent(val);
        if (dec) val = dec;
      } catch (e) { /* keep raw */ }
      if (val) return val;
    }
    return null;
  }

  function defaultExportName(task, format) {
    const ext = EXPORT_FORMATS[format] || 'dat';
    const safeId = asString(task && task.id).replace(/[^a-zA-Z0-9_-]/g, '') || 'task';
    return 'mapslead_' + safeId + '_results.' + ext;
  }

  function triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.rel = 'noopener';
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    window.setTimeout(function () {
      if (a.parentNode) a.parentNode.removeChild(a);
      URL.revokeObjectURL(url);
    }, 1500);
  }

  async function exportResults(format, btn) {
    const task = state.selectedTask;
    if (!task || !format || !EXPORT_FORMATS[format]) return;
    if (state.exporting) return;
    state.exporting = format;
    updateExportButtons();
    try {
      const resp = await fetch(apiUrl(API.tasks + '/' + encodeURIComponent(task.id) + '/export?format=' + encodeURIComponent(format)));
      if (!resp.ok) {
        let msg = '导出失败（HTTP ' + resp.status + '）';
        try {
          const ct = (resp.headers.get('content-type') || '').toLowerCase();
          if (ct.includes('json')) msg = formatApiError(await resp.json(), resp.status);
        } catch (e) { /* ignore */ }
        throw ApiError(msg, resp.status, null);
      }
      const blob = await resp.blob();
      const filename = filenameFromDisposition(resp.headers.get('content-disposition')) || defaultExportName(task, format);
      triggerDownload(blob, filename);
      toast('已开始下载 ' + filename, 'success');
    } catch (err) {
      if (err && err.name === 'ApiError') toast(err.message, 'error');
      else toast('导出失败，请检查网络后重试', 'error');
    } finally {
      state.exporting = null;
      updateExportButtons();
    }
  }

  // ====================================================================== 弹窗通用
  function getOpenModal() {
    if (!dom.settingsModal.hidden) return dom.settingsModal;
    if (!dom.detailModal.hidden) return dom.detailModal;
    return null;
  }

  function openModal(modalEl, focusTarget) {
    if (!modalEl.hidden) return;
    const active = document.activeElement;
    if (active && active !== document.body) state.lastFocusBeforeModal = active;
    modalEl.hidden = false;
    document.body.classList.add('modal-open');
    const target = focusTarget || modalEl.querySelector('.icon-btn') || modalEl.querySelector('.modal-dialog');
    window.requestAnimationFrame(function () {
      if (target && typeof target.focus === 'function' && document.contains(target)) {
        try { target.focus(); } catch (e) { /* ignore */ }
      }
    });
  }

  function closeModal(modalEl) {
    if (!modalEl || modalEl.hidden) return;
    modalEl.hidden = true;
    if (dom.settingsModal.hidden && dom.detailModal.hidden) document.body.classList.remove('modal-open');
    const back = state.lastFocusBeforeModal;
    state.lastFocusBeforeModal = null;
    if (back && typeof back.focus === 'function' && document.contains(back)) {
      try { back.focus(); } catch (e) { /* ignore */ }
    }
  }

  // ====================================================================== 企业详情弹窗
  function valueText(text) {
    const s = asString(text).trim();
    return h('div', { class: 'kv-value' + (s ? '' : ' is-empty'), text: s || '—' });
  }

  function extLink(href, label, title) {
    return h('a', { href: href, target: '_blank', rel: 'noopener noreferrer', text: label, title: title || label });
  }

  function kvRow(label, valueNode, wide) {
    return h('div', { class: 'kv-row' + (wide ? ' kv-wide' : '') },
      h('div', { class: 'kv-label', text: label }),
      valueNode);
  }

  function detailSection(title, ...children) {
    return h('section', { class: 'detail-section' },
      h('h3', { class: 'detail-section-title', text: title }),
      children);
  }

  function buildHoursNode(hours) {
    const entries = [];
    if (hours && typeof hours === 'object' && !Array.isArray(hours)) {
      const seen = new Set();
      DAY_ORDER.forEach(function (day) {
        if (Object.prototype.hasOwnProperty.call(hours, day)) {
          const v = asString(hours[day]).trim();
          if (v) { entries.push([DAY_ZH[day] || day, v]); seen.add(day); }
        }
      });
      Object.keys(hours).forEach(function (k) {
        if (seen.has(k)) return;
        const v = asString(hours[k]).trim();
        if (v) entries.push([k, v]);
      });
    }
    if (!entries.length) return h('div', { class: 'kv-value is-empty', text: '暂无营业时间信息' });
    const dl = h('dl', { class: 'hours-list' });
    entries.forEach(function (pair) {
      dl.appendChild(h('dt', { text: pair[0] }));
      dl.appendChild(h('dd', { text: pair[1] }));
    });
    return h('div', { class: 'kv-value' }, dl);
  }

  // 仅在当前页面内保留用户改过的草稿，不写入存储或提交给服务端。
  const mailDrafts = new Map();

  async function copyOutreach(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const tmp = h('textarea', { class: 'copy-buffer', readOnly: true });
      tmp.value = text;
      const previous = document.activeElement;
      dom.detailModalBody.appendChild(tmp);
      try {
        tmp.select();
        if (!document.execCommand('copy')) throw new Error();
      } catch {
        toast('复制受限，请手动选择文字复制', 'warning');
        return;
      } finally {
        tmp.remove();
        previous?.focus({ preventScroll: true });
      }
    }
    toast('已复制到剪贴板', 'success');
  }

  function buildOutreach(rec, emails) {
    const data = rec.extra?.outreach;
    const field = key => typeof data?.[key] === 'string' ? data[key] : '';
    const root = h('section', { id: 'outreach', class: 'detail-section' });
    if (!['solution', 'pitch', 'subject', 'body'].some(key => field(key).trim())) {
      root.append(h('p', { class: 'prose-block is-empty', text: '暂无 AI 方案、销售话术或英文邮件' }));
      return root;
    }

    function copyButton(id, label, getText) {
      return h('button', { id, type: 'button', class: 'btn btn-outline btn-sm', text: label,
        on: { click: () => copyOutreach(getText()) } });
    }
    for (const [key, title, label] of [['solution', 'AI 方案', '复制方案'], ['pitch', '销售话术', '复制话术']]) {
      const text = field(key);
      root.append(h('div', { class: 'outreach-row' },
        h('h3', { text: title }),
        key === 'solution' && h('span', { id: 'outreachSource', text: field('source') }),
        text && copyButton('copy-' + key, label, () => text)),
      h('div', { id: 'outreach-' + key, class: 'prose-block', text: text || '暂无内容' }));
    }

    const key = rec.id == null ? null : JSON.stringify([rec.task_id, rec.id]);
    const draft = mailDrafts.get(key);
    const choices = [...new Set(emails.filter(mailtoHref))];
    const picker = h('select', { id: 'mailPicker', 'aria-label': '选择企业邮箱', hidden: !choices.length },
      choices.map(email => h('option', { value: email, text: email })),
      h('option', { value: '', text: '手动输入邮箱' }));
    const to = h('input', { id: 'mailTo', type: 'text', inputmode: 'email', autocomplete: 'off',
      placeholder: choices.length ? '输入一个邮箱地址' : '未发现可用邮箱，请手动输入', 'aria-describedby': 'mailHint' });
    const subject = h('input', { id: 'mailSubject', type: 'text', lang: 'en' });
    const body = h('textarea', { id: 'mailBody', rows: 10, lang: 'en' });
    to.value = draft?.to ?? choices[0] ?? '';
    subject.value = draft?.subject ?? field('subject').replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, ' ');
    body.value = draft?.body ?? field('body');
    const hint = h('p', { id: 'mailHint', role: 'status' });
    const open = h('button', { id: 'openMail', type: 'button', class: 'btn btn-primary', text: '进入邮件审核',
      'aria-describedby': 'mailHint mailNotice' });
    const copy = copyButton('copy-mail', '复制邮件', () => `Subject: ${subject.value}\n\n${body.value}`);

    function update() {
      picker.value = choices.includes(to.value) ? to.value : '';
      const address = mailtoHref(to.value);
      const title = subject.value.replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, ' ');
      const plain = body.value.replace(/\r\n?|\n/g, '\r\n');
      const incomplete = !title.trim() || !plain.trim();
      const issues = [];
      if (!address) issues.push('请输入一个有效的收件邮箱。');
      if (incomplete) issues.push('请填写主题和正文。');
      hint.textContent = issues.join('');
      to.setAttribute('aria-invalid', String(Boolean(to.value && !address)));
      open.disabled = !key || !mailTask;
      copy.disabled = incomplete;
    }
    function edited() {
      update();
      if (key) mailDrafts.set(key, { to: to.value, subject: subject.value, body: body.value });
    }
    picker.addEventListener('change', () => {
      to.value = picker.value;
      edited();
      if (!to.value) to.focus();
    });
    for (const input of [to, subject, body]) input.addEventListener('input', edited);
    open.addEventListener('click', () => {
      if (rec.task_id !== state.selectedId) return toast('请重新选择原任务', 'warning');
      mailTask(rec.id, { recipient: to.value, subject: subject.value, body: body.value }, mailDrafts.has(key));
    });
    update();
    root.append(h('h3', { text: '英文邮件 · 方案与邀约' }),
      h('div', { class: 'mail-editor' },
        rec.is_demo && h('strong', { id: 'mailDemo', text: '演示数据：企业和邮箱均为虚构示例，请勿发送。' }),
        h('label', { for: to.id, text: '收件人（仅一个，可手填）' }),
        h('div', { class: 'mail-address' }, picker, to),
        h('label', { for: subject.id, text: '主题' }), subject,
        h('label', { for: body.id, text: '正文' }), body,
        h('p', { id: 'mailNotice', text: '进入审核后保存修改。已有稿件需手动载入详情修改，批准当前版本后才可打开邮箱。' }),
        hint, h('div', { class: 'outreach-row' }, copy, open)));
    return root;
  }

  function buildDetailContent(rec) {
    const frag = document.createDocumentFragment();

    // ---- 基本信息
    const rating = toFiniteNumber(rec.rating);
    const reviews = toFiniteNumber(rec.reviews);
    const phoneText = asString(rec.phone).trim();
    const tel = telHref(phoneText);
    let phoneNode;
    if (phoneText) {
      phoneNode = h('div', { class: 'kv-value' }, tel ? h('a', { href: tel, text: phoneText }) : phoneText);
    } else {
      phoneNode = h('div', { class: 'kv-value is-empty', text: '—' });
    }
    const lat = toFiniteNumber(rec.latitude);
    const lng = toFiniteNumber(rec.longitude);
    let coords = '—';
    if (lat !== null && lng !== null) coords = lat.toFixed(6) + ', ' + lng.toFixed(6);
    else if (lat !== null) coords = '纬度 ' + lat.toFixed(6);
    else if (lng !== null) coords = '经度 ' + lng.toFixed(6);
    const mapsHref = safeHttpUrl(rec.maps_url);
    const mapsNode = mapsHref
      ? h('div', { class: 'kv-value' }, extLink(mapsHref, '在 Google Maps 中查看 ↗', asString(rec.maps_url)))
      : h('div', { class: 'kv-value is-empty', text: '—' });

    const infoGrid = h('div', { class: 'kv-grid' },
      kvRow('行业', valueText(rec.industry)),
      kvRow('Google Maps 类目', valueText(rec.category)),
      kvRow('评分', valueText(rating !== null ? rating.toFixed(1) + ' / 5' : '')),
      kvRow('评论数', valueText(reviews !== null ? Math.round(reviews).toLocaleString('zh-CN') + ' 条' : '')),
      kvRow('价格区间', valueText(rec.price)),
      kvRow('电话', phoneNode),
      kvRow('来源搜索词', valueText(rec.source_query)),
      kvRow('数据来源', valueText(rec.is_demo ? '演示数据（虚构示例）' : 'Google Maps')),
      kvRow('分析方式', valueText(rec.analyzed_by)),
      kvRow('抓取时间', valueText(rec.created_at ? fmtDateTime(rec.created_at) : '')),
      kvRow('经纬度', valueText(coords === '—' ? '' : coords)),
      kvRow('Plus Code', valueText(rec.plus_code)),
      kvRow('Google Maps 链接', mapsNode, true)
    );
    frag.appendChild(detailSection('基本信息', infoGrid));

    // ---- 联系方式
    const emails = asStringList(rec.emails);
    let emailsNode;
    if (emails.length) {
      const list = h('div', { class: 'inline-list' });
      emails.forEach(function (email) {
        list.appendChild(h('span', { text: email }));
      });
      emailsNode = h('div', { class: 'kv-value' }, list);
    } else {
      emailsNode = h('div', { class: 'kv-value is-empty', text: '未发现邮箱' });
    }

    const siteRaw = asString(rec.website).trim();
    const siteHref = safeHttpUrl(siteRaw);
    const siteNode = siteRaw
      ? h('div', { class: 'kv-value' }, siteHref ? extLink(siteHref, siteRaw) : h('span', { text: siteRaw }))
      : h('div', { class: 'kv-value is-empty', text: '—' });

    const socialRows = SOCIAL_FIELDS.map(function (pair) {
      const key = pair[0];
      const label = pair[1];
      const raw = asString(rec[key]).trim();
      const href = safeHttpUrl(raw);
      let valueNode;
      if (raw && href) valueNode = extLink(href, raw, raw);
      else if (raw) valueNode = h('span', { text: raw });
      else valueNode = h('span', { class: 'is-empty', text: '—' });
      return kvRow(label, h('div', { class: 'kv-value' + (raw ? '' : ' is-empty') }, valueNode));
    });
    const socialGrid = h('div', { class: 'social-grid' }, socialRows);

    const contactGrid = h('div', { class: 'kv-grid' },
      kvRow('全部邮箱', emailsNode, true),
      kvRow('网址', siteNode, true)
    );
    frag.appendChild(detailSection('联系方式', contactGrid, h('div', { class: 'kv-grid' }, kvRow('社交媒体', socialGrid, true))));

    // ---- 地址与营业时间
    frag.appendChild(detailSection('地址与营业时间',
      h('div', { class: 'kv-grid' },
        kvRow('地址', valueText(rec.address), true),
        kvRow('营业时间', buildHoursNode(rec.hours), true)
      )
    ));

    // ---- 公司介绍 / 定位 / AI 机会
    const desc = asString(rec.description).trim();
    frag.appendChild(detailSection('公司介绍',
      h('div', { class: 'prose-block' + (desc ? '' : ' is-empty'), text: desc || '暂无公司介绍' })));

    const positioning = asString(rec.positioning).trim();
    frag.appendChild(detailSection('公司定位',
      h('div', { class: 'prose-block' + (positioning ? '' : ' is-empty'), text: positioning || '暂无公司定位' })));

    const opps = asStringList(rec.ai_opportunities);
    let oppsNode;
    if (opps.length) {
      const ol = h('ol', { class: 'opps-list' });
      opps.forEach(function (o) { ol.appendChild(h('li', { text: o })); });
      oppsNode = ol;
    } else {
      oppsNode = h('div', { class: 'prose-block is-empty', text: '暂无 AI 分析建议（未配置大模型时由本地规则生成，可在设置中配置后重试）' });
    }
    frag.appendChild(detailSection('AI 可解决的问题', oppsNode));
    frag.appendChild(buildOutreach(rec, emails));

    return frag;
  }

  function openDetailModal(r) {
    const rec = r && typeof r === 'object' ? r : {};
    const name = asString(rec.name).trim() || '（未命名企业）';
    dom.detailModalTitle.textContent = name;
    clearNode(dom.detailModalBadges);
    dom.detailModalBadges.appendChild(h('span', {
      class: 'badge ' + (rec.is_demo ? 'mode-demo' : 'mode-live'),
      text: rec.is_demo ? '演示数据（虚构示例）' : 'Google Maps 数据',
    }));
    const ind = asString(rec.industry).trim();
    if (ind) dom.detailModalBadges.appendChild(h('span', { text: '行业：' + ind }));
    const cat = asString(rec.category).trim();
    if (cat) dom.detailModalBadges.appendChild(h('span', { text: '类目：' + cat }));
    dom.detailModalBody.replaceChildren(buildDetailContent(rec));
    dom.detailModalBody.scrollTop = 0;
    openModal(dom.detailModal, dom.detailModalClose);
  }

  // ====================================================================== 设置弹窗
  function detectPreset(baseUrl, model) {
    const b = asString(baseUrl).trim().replace(/\/+$/, '');
    const m = asString(model).trim();
    for (let i = 0; i < SETTINGS_PRESETS.length; i++) {
      const p = SETTINGS_PRESETS[i];
      if (p.id === 'custom') continue;
      if (p.base_url.replace(/\/+$/, '') === b && p.model === m) return p.id;
    }
    return 'custom';
  }

  function settingsStatusText(s) {
    if (!s) return '正在读取当前配置…';
    const engine = asString(s.engine_label) || (s.configured ? ('AI 大模型 · ' + asString(s.model)) : '本地规则');
    if (s.configured && !s.api_key_masked) {
      return '当前状态：内网免密 · 引擎：' + engine;
    }
    if (s.configured) {
      return '当前状态：已配置 API Key（' + asString(s.api_key_masked) + '） · 引擎：' + engine;
    }
    return '当前状态：大模型未启用 · 引擎：' + engine;
  }

  function clearSettingsTest() {
    dom.settingsTestResult.hidden = true;
    dom.settingsTestResult.textContent = '';
    dom.settingsTestResult.className = 'settings-test';
  }

  function fillSettingsForm(s) {
    const settings = s || {};
    dom.presetSelect.value = detectPreset(settings.base_url, settings.model);
    dom.baseUrlInput.value = asString(settings.base_url);
    dom.modelInput.value = asString(settings.model);
    dom.apiKeyInput.value = '';
    dom.settingsStatus.textContent = settingsStatusText(settings);
    dom.settingsStatus.className = 'settings-status ' + (settings.configured ? 'is-ok' : 'is-muted');
  }

  function serviceUrl(value) {
    return asString(value).trim().replace(/\/+$/, '');
  }

  function isKeylessService() {
    const url = serviceUrl(dom.baseUrlInput.value);
    const saved = state.settings || {};
    if (url && saved.configured && !saved.api_key_masked && url === serviceUrl(saved.base_url)) return true;
    // 与后端 internal_endpoint 一致：内网主机的其他路径也禁止传入 Key。
    try {
      return new URL(url).host === new URL(SETTINGS_PRESETS[0].base_url).host;
    } catch {
      return false;
    }
  }

  function syncSettingsControls() {
    const busy = !state.settingsLoaded || state.settingsSaving || state.settingsTesting;
    const keyless = isKeylessService();
    const masked = asString(state.settings && state.settings.api_key_masked);
    [dom.presetSelect, dom.baseUrlInput, dom.modelInput, dom.settingsSaveBtn, dom.settingsTestBtn].forEach(function (el) {
      el.disabled = busy;
    });
    dom.apiKeyInput.disabled = busy || keyless;
    dom.settingsClearBtn.disabled = busy || keyless || !masked;
    if (!state.settingsLoaded) {
      dom.apiKeyInput.placeholder = '';
      dom.apiKeyHint.textContent = '';
    } else if (keyless) {
      dom.apiKeyInput.value = '';
      dom.apiKeyInput.placeholder = '内网免密';
      const exact = detectPreset(dom.baseUrlInput.value, dom.modelInput.value) === 'intranet';
      dom.apiKeyHint.textContent = (exact ? '该内网服务不需要 API Key。' : '该内网主机不接受 API Key。请选择内网预设的地址和模型以启用免密分析。') +
        '测试时不会发送密钥，保存会清除旧 Key。';
    } else if (masked && serviceUrl(dom.baseUrlInput.value) !== serviceUrl(state.settings.base_url)) {
      dom.apiKeyInput.placeholder = '请填写新服务的 API Key';
      dom.apiKeyHint.textContent = '服务地址已更改，不会沿用原服务的 Key。留空使用本地规则分析。';
    } else if (masked) {
      dom.apiKeyInput.placeholder = '已保存：' + masked + '（留空保持不变）';
      dom.apiKeyHint.textContent = '已保存 Key：' + masked + '；留空表示保持不变，填写新值将覆盖。';
    } else {
      dom.apiKeyInput.placeholder = '未配置（留空使用本地规则分析）';
      dom.apiKeyHint.textContent = '当前未配置 API Key；不配置时使用本地规则生成行业、定位与 AI 机会建议。';
    }
  }

  function settingsPayload() {
    const payload = { base_url: dom.baseUrlInput.value.trim(), model: dom.modelInput.value.trim() };
    if (!isKeylessService() && dom.apiKeyInput.value.trim()) payload.api_key = dom.apiKeyInput.value.trim();
    return payload;
  }

  async function openSettingsModal() {
    openModal(dom.settingsModal, dom.presetSelect);
    clearSettingsTest();
    dom.settingsStatus.textContent = '正在读取当前配置…';
    dom.settingsStatus.className = 'settings-status';
    state.settingsLoaded = false;
    dom.presetSelect.value = '';
    dom.baseUrlInput.value = dom.modelInput.value = dom.apiKeyInput.value = '';
    closeMailAccountForm();
    loadMailAccounts();
    syncSettingsControls();
    try {
      const s = await apiFetch(API.settings);
      state.settings = s || {};
      if (dom.settingsModal.hidden) return;
      fillSettingsForm(state.settings);
      state.settingsLoaded = true;
    } catch (err) {
      if (dom.settingsModal.hidden) return;
      dom.settingsStatus.textContent = '读取配置失败：' + (err.message || '未知错误');
      dom.settingsStatus.className = 'settings-status is-err';
      toast(err.message || '读取设置失败', 'error');
    } finally {
      syncSettingsControls();
    }
  }

  async function testSettings() {
    if (dom.settingsTestBtn.disabled) return;
    state.settingsTesting = true;
    syncSettingsControls();
    dom.settingsTestBtn.textContent = '测试中…';
    dom.settingsTestResult.hidden = false;
    dom.settingsTestResult.className = 'settings-test is-pending';
    dom.settingsTestResult.textContent = '正在测试连接，请稍候…';
    try {
      const payload = settingsPayload();
      const res = (await apiFetch(API.settingsTest, { method: 'POST', json: payload })) || {};
      const ok = !!res.ok;
      const latency = toFiniteNumber(res.latency_ms);
      const msg = asString(res.message).trim() || (ok ? '模型响应正常' : '未知错误');
      dom.settingsTestResult.className = 'settings-test ' + (ok ? 'is-ok' : 'is-err');
      dom.settingsTestResult.textContent = (ok ? '连接成功' : '连接失败') + '：' + msg +
        (latency !== null ? '（耗时 ' + Math.round(latency) + ' ms）' : '');
      toast(ok ? '连接测试成功' : '连接测试失败', ok ? 'success' : 'error');
    } catch (err) {
      dom.settingsTestResult.className = 'settings-test is-err';
      dom.settingsTestResult.textContent = '测试失败：' + (err.message || '无法连接后端服务');
      toast(err.message || '测试连接失败', 'error');
    } finally {
      state.settingsTesting = false;
      syncSettingsControls();
      dom.settingsTestBtn.textContent = '测试连接';
    }
  }

  async function saveSettings() {
    if (dom.settingsSaveBtn.disabled) return;
    const payload = settingsPayload();
    if (!/^https?:\/\//i.test(payload.base_url)) {
      toast('请填写以 http:// 或 https:// 开头的 Base URL', 'warning');
      dom.baseUrlInput.focus();
      return;
    }
    if (!payload.model) {
      toast('请填写模型名称', 'warning');
      dom.modelInput.focus();
      return;
    }
    state.settingsSaving = true;
    syncSettingsControls();
    dom.settingsSaveBtn.textContent = '保存中…';
    try {
      const s = await apiFetch(API.settings, { method: 'PUT', json: payload });
      state.settings = s || {};
      fillSettingsForm(state.settings);
      clearSettingsTest();
      toast('设置已保存', 'success');
      await loadHealth({ silent: true });
    } catch (err) {
      toast(err.message || '保存设置失败', 'error');
    } finally {
      state.settingsSaving = false;
      syncSettingsControls();
      dom.settingsSaveBtn.textContent = '保存';
    }
  }

  async function clearApiKey() {
    if (dom.settingsClearBtn.disabled) return;
    const configured = !!(state.settings && state.settings.configured);
    if (configured) {
      const ok = window.confirm('确定清除已保存的 API Key？清除后将使用本地规则生成分析建议。');
      if (!ok) return;
    }
    state.settingsSaving = true;
    syncSettingsControls();
    try {
      const s = await apiFetch(API.settings, { method: 'PUT', json: { clear_key: true } });
      state.settings = s || {};
      fillSettingsForm(state.settings);
      clearSettingsTest();
      toast('API Key 已清除，将使用本地规则分析', 'success');
      await loadHealth({ silent: true });
    } catch (err) {
      toast(err.message || '清除 API Key 失败', 'error');
    } finally {
      state.settingsSaving = false;
      syncSettingsControls();
    }
  }

  // ====================================================================== 发件邮箱账号
  const MA_PORTS = { smtps: 465, smtp: 587, smtp_plain: 25 };
  let maLastProtocol = 'smtp';

  function mailAccountPayload() {
    const port = Number(dom.maPort.value);
    const draft = state.mailAccountDraft || {};
    return {
      id: asString(draft.id),
      name: dom.maName.value.trim(),
      email: dom.maEmail.value.trim(),
      auth: dom.maAuth.value === 'oauth' ? 'oauth' : 'password',
      protocol: dom.maProtocol.value,
      host: dom.maHost.value.trim(),
      port: Number.isFinite(port) && port > 0 ? port : null,
      username: dom.maUsername.value.trim(),
      password: dom.maPassword.value,
      oauth_client_id: dom.maOAuthClientId.value.trim(),
      oauth_tenant: dom.maOAuthTenant.value.trim(),
      is_default: !!dom.maDefault.checked,
    };
  }

  function accountStub(account) {
    // 密码留空表示沿用已保存的密码，服务端不会清空。
    return {
      id: asString(account.id), name: asString(account.name), email: asString(account.email),
      auth: account.auth === 'oauth' ? 'oauth' : 'password',
      protocol: asString(account.protocol) || 'smtp', host: asString(account.host),
      port: Number(account.port) || MA_PORTS[account.protocol] || 587,
      username: asString(account.username), password: '',
      oauth_client_id: asString(account.oauth_client_id), oauth_tenant: asString(account.oauth_tenant),
      is_default: !!account.is_default,
    };
  }

  function newAccountId() {
    const bytes = new Uint8Array(8);
    const cryptoObj = window.crypto || window.msCrypto;
    if (cryptoObj && cryptoObj.getRandomValues) {
      cryptoObj.getRandomValues(bytes);
    } else {
      for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    return Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  function hideOAuthFlow() {
    if (state.oauthPollTimer) {
      window.clearTimeout(state.oauthPollTimer);
      state.oauthPollTimer = null;
    }
    state.oauthFlowAccountId = null;
    dom.maOAuthFlow.hidden = true;
    dom.maOAuthFlowStatus.className = 'settings-test is-pending';
    dom.maOAuthFlowStatus.textContent = '';
  }

  function syncMailAuthFields() {
    const isOAuth = dom.maAuth.value === 'oauth';
    dom.maPasswordField.hidden = isOAuth;
    dom.maOAuthBlock.hidden = !isOAuth;
    if (!isOAuth) {
      hideOAuthFlow();
      return;
    }
    const draft = state.mailAccountDraft || {};
    const savedOAuth = !!(draft.id && draft.auth === 'oauth');
    const authorized = !!(savedOAuth && draft.oauth_authorized);
    dom.maOAuthStatus.className = 'ma-oauth-status ' + (authorized ? 'is-ok' : 'is-warn');
    if (authorized) {
      dom.maOAuthStatus.textContent = '已授权（OAuth2 令牌有效）';
      dom.maOAuthRevoke.hidden = false;
    } else {
      dom.maOAuthStatus.textContent = savedOAuth ? '尚未授权，请点击右侧「授权 Outlook 账号」' : '尚未授权（点击授权会先保存账号）';
      dom.maOAuthRevoke.hidden = true;
    }
  }

  function renderMailAccounts() {
    const items = state.mailAccounts || [];
    if (!items.length) {
      dom.maList.replaceChildren(h('p', { class: 'hint', text: '尚未配置发件邮箱账号，发送功能不可用。' }));
      return;
    }
    dom.maList.replaceChildren(...items.map(function (account) {
      const isOAuth = account.auth === 'oauth';
      const detail = [account.email,
        isOAuth ? 'OAuth2' : (account.protocol_label || account.protocol),
        account.host + ':' + account.port,
        isOAuth ? null : account.username].filter(Boolean).join(' · ');
      const warn = isOAuth
        ? (account.oauth_authorized ? null : 'OAuth 未授权，点击编辑后点击「授权 Outlook 账号」')
        : (account.has_password ? null : '未设置密码，将跳过登录');
      return h('div', { class: 'ma-item' },
        h('div', { class: 'ma-item-main' },
          h('strong', { text: account.name || account.email }),
          h('small', { text: detail }),
          warn ? h('small', { class: 'ma-warn', text: warn }) : null,
          account.is_default ? h('span', { class: 'badge', text: '默认' }) : null),
        h('button', {
          class: 'btn btn-outline btn-sm', text: '编辑',
          on: { click: function () { openMailAccountForm(account); } },
        }));
    }));
  }

  function openMailAccountForm(account) {
    state.mailAccountDraft = account ? Object.assign({}, account) : null;
    dom.maName.value = account ? asString(account.name) : '';
    dom.maEmail.value = account ? asString(account.email) : '';
    dom.maAuth.value = account && account.auth === 'oauth' ? 'oauth' : 'password';
    dom.maOAuthClientId.value = account ? asString(account.oauth_client_id) : '';
    dom.maOAuthTenant.value = account ? asString(account.oauth_tenant) : '';
    hideOAuthFlow();
    dom.maProtocol.value = account ? (asString(account.protocol) || 'smtp') : 'smtp';
    maLastProtocol = dom.maProtocol.value;
    dom.maHost.value = account ? asString(account.host) : '';
    dom.maPort.value = account && account.port ? account.port : MA_PORTS[dom.maProtocol.value];
    dom.maUsername.value = account ? asString(account.username) : '';
    dom.maPassword.value = '';
    dom.maDefault.checked = account ? !!account.is_default : !(state.mailAccounts || []).length;
    dom.maDelete.hidden = !(account && account.id);
    dom.maForm.hidden = false;
    dom.maTestResult.hidden = true;
    dom.maTestResult.textContent = '';
    dom.maApplyAdvice.hidden = true;
    dom.maDiagnosis.hidden = true;
    syncMailAuthFields();
    dom.maEmail.focus();
  }

  function closeMailAccountForm() {
    state.mailAccountDraft = null;
    hideOAuthFlow();
    dom.maForm.hidden = true;
    dom.maTestResult.hidden = true;
    dom.maApplyAdvice.hidden = true;
    dom.maDiagnosis.hidden = true;
  }

  async function loadMailAccounts() {
    state.mailAccountsLoaded = false;
    renderMailAccounts();
    try {
      const data = await apiFetch(API.mailAccounts);
      state.mailAccounts = (data && data.items) || [];
    } catch (err) {
      state.mailAccounts = [];
      if (!dom.settingsModal.hidden) toast(err.message || '读取邮箱账号失败', 'error');
    } finally {
      state.mailAccountsLoaded = true;
      renderMailAccounts();
    }
  }

  function mailAccountProblem(payload) {
    if (!payload.email || !/^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/.test(payload.email)) return '请填写有效的发件邮箱。';
    if (payload.auth === 'oauth' && !payload.oauth_client_id) {
      return 'OAuth2 账号需要填写 Azure 应用的客户端 ID（Application (client) ID）。';
    }
    if (!payload.host || /\s/.test(payload.host)) return '请填写 SMTP 服务器地址。';
    if (!payload.port || payload.port < 1 || payload.port > 65535) return '请填写 1–65535 之间的端口。';
    return '';
  }

  // 保存当前表单到服务端并返回保存后的账号（含 id / oauth_authorized）；校验失败返回 null。
  async function persistMailAccount() {
    const payload = mailAccountPayload();
    const problem = mailAccountProblem(payload);
    if (problem) {
      toast(problem, 'warning');
      return null;
    }
    const draft = state.mailAccountDraft || {};
    const id = asString(draft.id) || newAccountId();
    const isOAuth = payload.auth === 'oauth';
    const entry = {
      id: id, name: payload.name, email: payload.email, auth: payload.auth,
      protocol: payload.protocol, host: payload.host, port: payload.port,
      username: payload.username, password: isOAuth ? '' : payload.password,
      oauth_client_id: isOAuth ? payload.oauth_client_id : '',
      oauth_tenant: isOAuth ? payload.oauth_tenant : '',
      is_default: payload.is_default,
    };
    const list = (state.mailAccounts || []).map(accountStub);
    const index = draft.id ? list.findIndex(function (a) { return a.id === draft.id; }) : -1;
    if (index >= 0) list[index] = entry;
    else list.push(entry);
    const data = await apiFetch(API.mailAccounts, { method: 'PUT', json: { accounts: list } });
    state.mailAccounts = (data && data.items) || [];
    const saved = (state.mailAccounts || []).find(function (a) { return a.id === id; }) || null;
    if (saved) state.mailAccountDraft = Object.assign({}, saved);
    return saved;
  }

  async function saveMailAccount() {
    try {
      const saved = await persistMailAccount();
      if (!saved) return;
      closeMailAccountForm();
      renderMailAccounts();
      toast('邮箱账号已保存', 'success');
    } catch (err) {
      toast(err.message || '保存邮箱账号失败', 'error');
    }
  }

  // ---------------------------------------------------------------- OAuth2 设备码授权

  function oauthAccountPath(accountId, suffix) {
    return API.mailAccounts + '/' + encodeURIComponent(accountId) + '/oauth' + (suffix || '');
  }

  async function startMailOAuth() {
    if (dom.maOAuthAuthorize.disabled) return;
    dom.maOAuthAuthorize.disabled = true;
    try {
      const saved = await persistMailAccount();
      if (!saved || !saved.id) return;
      hideOAuthFlow();
      renderMailAccounts();
      syncMailAuthFields();
      const info = (await apiFetch(oauthAccountPath(saved.id, '/start'), { method: 'POST' })) || {};
      openOAuthFlow(saved.id, info);
    } catch (err) {
      toast(err.message || '发起 OAuth 授权失败', 'error');
    } finally {
      dom.maOAuthAuthorize.disabled = false;
    }
  }

  function openOAuthFlow(accountId, info) {
    const uri = asString(info.verification_uri) || 'https://microsoft.com/devicelogin';
    dom.maOAuthLink.href = uri;
    dom.maOAuthLink.textContent = uri;
    dom.maOAuthCode.textContent = asString(info.user_code) || '—';
    dom.maOAuthFlow.hidden = false;
    dom.maOAuthFlowStatus.className = 'settings-test is-pending';
    dom.maOAuthFlowStatus.textContent = asString(info.message) || '等待您在浏览器中完成登录并同意授权…';
    const expires = toFiniteNumber(info.expires_in);
    const interval = toFiniteNumber(info.interval);
    state.oauthFlowAccountId = accountId;
    state.oauthFlowDeadline = Date.now() + (expires !== null ? expires : 900) * 1000;
    state.oauthFlowInterval = Math.max(5, interval !== null ? interval : 5);
    scheduleOAuthPoll(accountId);
  }

  function scheduleOAuthPoll(accountId) {
    if (state.oauthPollTimer) window.clearTimeout(state.oauthPollTimer);
    state.oauthPollTimer = window.setTimeout(function () {
      state.oauthPollTimer = null;
      pollMailOAuth(accountId);
    }, state.oauthFlowInterval * 1000);
  }

  async function pollMailOAuth(accountId) {
    if (state.oauthFlowAccountId !== accountId) return;
    if (Date.now() > state.oauthFlowDeadline) {
      dom.maOAuthFlowStatus.className = 'settings-test is-err';
      dom.maOAuthFlowStatus.textContent = '验证码已过期，请点击「取消等待」后重新点击授权。';
      return;
    }
    try {
      const res = (await apiFetch(oauthAccountPath(accountId, '/poll'), { method: 'POST' })) || {};
      if (state.oauthFlowAccountId !== accountId) return;
      if (res.status === 'success') {
        toast('OAuth 授权成功', 'success');
        hideOAuthFlow();
        await loadMailAccounts();
        const saved = (state.mailAccounts || []).find(function (a) { return a.id === accountId; });
        if (saved) state.mailAccountDraft = Object.assign({}, saved);
        syncMailAuthFields();
        renderMailAccounts();
        return;
      }
      if (res.status === 'pending') {
        const next = Number(res.interval);
        if (Number.isFinite(next) && next > 0) state.oauthFlowInterval = Math.max(5, next);
        dom.maOAuthFlowStatus.textContent = asString(res.message) || '等待您在浏览器中完成登录并同意授权…';
        scheduleOAuthPoll(accountId);
        return;
      }
      dom.maOAuthFlowStatus.className = 'settings-test is-err';
      dom.maOAuthFlowStatus.textContent = asString(res.message) || 'OAuth 授权失败，请重试。';
      toast(dom.maOAuthFlowStatus.textContent, 'error');
    } catch (err) {
      if (state.oauthFlowAccountId !== accountId) return;
      dom.maOAuthFlowStatus.className = 'settings-test is-err';
      dom.maOAuthFlowStatus.textContent = '查询授权状态失败：' + (err.message || '无法连接后端服务');
      state.oauthFlowInterval = Math.min(15, state.oauthFlowInterval + 2);
      scheduleOAuthPoll(accountId);
    }
  }

  async function revokeMailOAuth() {
    const draft = state.mailAccountDraft;
    if (!draft || !draft.id) return;
    if (!window.confirm('确定清除该账号的 OAuth2 授权？清除后需重新点击授权才能发信。')) return;
    try {
      await apiFetch(oauthAccountPath(draft.id, ''), { method: 'DELETE' });
      hideOAuthFlow();
      await loadMailAccounts();
      const saved = (state.mailAccounts || []).find(function (a) { return a.id === draft.id; });
      if (saved) state.mailAccountDraft = Object.assign({}, saved);
      syncMailAuthFields();
      renderMailAccounts();
      toast('已清除 OAuth 授权', 'success');
    } catch (err) {
      toast(err.message || '清除 OAuth 授权失败', 'error');
    }
  }

  async function copyOAuthCode() {
    const code = asString(dom.maOAuthCode.textContent).trim();
    if (!code) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(code);
        toast('验证码已复制', 'success');
        return;
      }
    } catch (e) { /* 退化到选中文本 */ }
    const range = document.createRange();
    range.selectNodeContents(dom.maOAuthCode);
    const selection = window.getSelection();
    if (selection) {
      selection.removeAllRanges();
      selection.addRange(range);
    }
    toast('已选中验证码，请按 Ctrl+C 复制', 'info');
  }

  async function deleteMailAccount() {
    const draft = state.mailAccountDraft;
    if (!draft || !draft.id) return;
    if (!window.confirm('确定删除邮箱账号「' + (draft.name || draft.email) + '」？')) return;
    const list = (state.mailAccounts || []).filter(function (a) { return a.id !== draft.id; }).map(accountStub);
    try {
      const data = await apiFetch(API.mailAccounts, { method: 'PUT', json: { accounts: list } });
      state.mailAccounts = (data && data.items) || [];
      closeMailAccountForm();
      renderMailAccounts();
      toast('邮箱账号已删除', 'success');
    } catch (err) {
      toast(err.message || '删除邮箱账号失败', 'error');
    }
  }

  async function testMailAccount() {
    const payload = mailAccountPayload();
    const problem = mailAccountProblem(payload);
    if (problem) {
      toast(problem, 'warning');
      return;
    }
    dom.maTest.disabled = true;
    dom.maTestResult.hidden = false;
    dom.maTestResult.className = 'settings-test is-pending';
    dom.maTestResult.textContent = '正在测试 SMTP 连接，请稍候…';
    dom.maApplyAdvice.hidden = true;
    dom.maDiagnosis.hidden = true;
    try {
      const res = (await apiFetch(API.mailAccountsTest, { method: 'POST', json: { account: payload } })) || {};
      const ok = !!res.ok;
      const latency = toFiniteNumber(res.latency_ms);
      const msg = asString(res.message).trim() || (ok ? '连接正常' : '未知错误');
      dom.maTestResult.className = 'settings-test ' + (ok ? 'is-ok' : 'is-err');
      dom.maTestResult.textContent = (ok ? '连接成功' : '连接失败') + '：' + msg +
        (latency !== null ? '（耗时 ' + Math.round(latency) + ' ms）' : '');
      // 连不通时展示同主机各端口/协议的诊断结果，并提供一键套用建议组合。
      const diagnosis = res.diagnosis || null;
      const advice = res.advice || null;
      if (diagnosis && Array.isArray(diagnosis.results)) {
        dom.maDiagnosis.replaceChildren(...diagnosis.results.map(function (item) {
          return h('li', {
            class: item.ok ? 'is-ok' : 'is-err',
            text: `${protocolLabel(item.protocol)} · ${item.port} —— ${item.ok ? '可连接' : '不通：' + item.message}`,
          });
        }));
        dom.maDiagnosis.hidden = false;
      }
      if (advice && advice.protocol) {
        dom.maApplyAdvice.textContent = '套用建议：' + asString(advice.label || '');
        dom.maApplyAdvice.dataset.protocol = advice.protocol;
        dom.maApplyAdvice.dataset.port = String(advice.port || '');
        dom.maApplyAdvice.hidden = false;
      }
      toast(ok ? '邮箱连接测试成功' : '邮箱连接测试失败', ok ? 'success' : 'error');
    } catch (err) {
      dom.maTestResult.className = 'settings-test is-err';
      dom.maTestResult.textContent = '测试失败：' + (err.message || '无法连接后端服务');
      toast(err.message || '测试邮箱连接失败', 'error');
    } finally {
      dom.maTest.disabled = false;
    }
  }

  function protocolLabel(protocol) {
    return { smtps: 'SMTPS · SSL/TLS', smtp: 'SMTP · STARTTLS', smtp_plain: 'SMTP · 明文' }[protocol] || asString(protocol);
  }

  // ====================================================================== 轮询
  function hasActiveTasks() {
    if (state.tasks.some(function (t) { return t && ACTIVE_STATUSES.has(t.status); })) return true;
    return !!(state.selectedTask && ACTIVE_STATUSES.has(state.selectedTask.status));
  }

  function scheduleNextPoll(delay) {
    if (state.pollTimer) window.clearTimeout(state.pollTimer);
    state.pollTimer = window.setTimeout(function () {
      state.pollTimer = null;
      pollTick();
    }, delay);
  }

  function ensurePolling(delay) {
    if (state.pollTimer || state.polling) return;
    state.pollTimer = window.setTimeout(function () {
      state.pollTimer = null;
      pollTick();
    }, typeof delay === 'number' ? delay : POLL_MS);
  }

  // 自动选择只考虑真实任务；当前会话中手动打开的演示由调用方保留。
  async function selectDefaultTask() {
    const stored = safeStoreGet(LS_SELECTED_KEY);
    const live = state.tasks.filter(function (t) { return t && t.mode === 'live'; });
    const target = live.find(function (t) { return t.id === stored; }) || live[0];
    if (target) await selectTask(target.id);
    else if (state.selectedId) clearSelection();
    else updateWorkspaceVisibility();
  }

  async function refreshTasks(options) {
    const opts = options || {};
    const version = ++state.listVersion;
    try {
      const data = await apiFetch(API.tasks);
      if (version !== state.listVersion) return;
      const tasks = data && Array.isArray(data.tasks) ? data.tasks : [];
      state.tasks = tasks;
      renderTaskList();
      const current = tasks.find(function (t) { return t && t.id === state.selectedId; });
      if (current) await syncSelectedFromTask(current);
      else await selectDefaultTask();
      if (hasActiveTasks()) ensurePolling(POLL_MS);
    } catch (err) {
      markBackendOffline();
      if (!opts.silent) toast(err.message || '加载任务列表失败', 'error');
      updateWorkspaceVisibility();
      if (opts.bootstrap) ensurePolling(POLL_RETRY_MS);
    }
  }

  async function syncSelectedFromTask(task) {
    if (!task || task.id !== state.selectedId) return;
    const idx = state.tasks.findIndex(function (t) { return t && t.id === task.id; });
    if (idx >= 0) state.tasks[idx] = task;
    updateTaskNodeById(task);
    state.selectedTask = task;
    updateDetailHeader(task);
    // 任务运行期间富化（邮箱/社媒）与 AI 分析只更新计数而不改变 results_count，
    // 因此同步签名必须纳入 email_count / ai_done_count / status，结束时也至少重取一次。
    const sig = resultsSyncSignature(task);
    const stale = state.resultsSyncedTaskId !== task.id || state.resultsSyncedKey !== sig;
    if (stale) await fetchResults({ showLoading: false, silentErrors: true });
    await fetchLogs();
    updateResultsEmpty();
  }

  async function pollTick() {
    if (state.polling) { scheduleNextPoll(POLL_MS); return; }
    state.polling = true;
    let failed = false;
    const version = ++state.listVersion;
    try {
      const data = await apiFetch(API.tasks);
      if (version !== state.listVersion) return;
      const tasks = data && Array.isArray(data.tasks) ? data.tasks : [];
      if (state.pollFailures > 0 || state.pollErrorToastShown) {
        state.pollFailures = 0;
        state.pollErrorToastShown = false;
        loadHealth({ silent: true });
      }
      state.tasks = tasks;
      renderTaskList();
      const id = state.selectedId;
      let fresh = tasks.find(function (t) { return t && t.id === id; });
      if (!fresh) {
        if (id) toast('之前选中的任务已不存在', 'info');
        await selectDefaultTask();
        return;
      }
      try {
        fresh = await apiFetch(API.tasks + '/' + encodeURIComponent(id));
      } catch (err) {
        if (err.status === 404) fresh = null;
        else if (!err.status) throw err;
      }
      if (version !== state.listVersion || id !== state.selectedId) return;
      if (!fresh || !fresh.id) {
        toast('当前任务已不存在', 'warning');
        state.tasks = tasks.filter(function (t) { return t && t.id !== id; });
        renderTaskList();
        await selectDefaultTask();
      } else {
        await syncSelectedFromTask(fresh);
      }
    } catch (err) {
      failed = true;
      state.pollFailures += 1;
      markBackendOffline();
      if (!state.pollErrorToastShown) {
        state.pollErrorToastShown = true;
        toast((err && err.message) || '刷新任务失败，正在重试…', 'error');
      }
    } finally {
      state.polling = false;
      if (failed) scheduleNextPoll(POLL_RETRY_MS);
      else if (hasActiveTasks()) scheduleNextPoll(POLL_MS);
    }
  }

  // ====================================================================== 表单 / 创建任务
  function updateQueryPreview() {
    const kws = parseLines(dom.keywords.value);
    const locs = parseLines(dom.locations.value);
    const el = dom.queryPreview;
    if (!kws.length) {
      el.textContent = '请输入至少一个关键词，例如 coffee shops、dental clinics（每行一个）。';
      el.classList.add('is-muted');
      return;
    }
    el.classList.remove('is-muted');
    if (locs.length) {
      const raw = kws.length * locs.length;
      const count = Math.min(100, raw);
      el.textContent = '将生成 ' + count + ' 个搜索查询（' + kws.length + ' 个关键词 × ' + locs.length + ' 个地区' +
        (raw > 100 ? '，按上限取前 100 个' : '') + '），格式：关键词 in 地区';
    } else {
      el.textContent = '未填写地区：将直接搜索 ' + kws.length + ' 个关键词';
    }
  }

  function setKeywordsError(message) {
    const has = !!message;
    dom.keywordsError.hidden = !has;
    dom.keywordsError.textContent = message || '';
    if (has) dom.keywords.setAttribute('aria-invalid', 'true');
    else dom.keywords.removeAttribute('aria-invalid');
  }

  function setCreating(busy, mode) {
    state.creating = !!busy;
    dom.startBtn.disabled = !!busy;
    dom.demoBtn.disabled = !!busy;
    dom.startBtnText.textContent = busy && mode === 'live' ? '正在创建…' : '开始抓取';
    dom.demoBtnText.textContent = busy && mode === 'demo' ? '正在创建演示…' : '运行离线演示';
  }

  async function createTask(demo) {
    if (state.creating) return;
    let payload;
    if (demo) {
      payload = { demo: true };
    } else {
      const keywords = parseLines(dom.keywords.value);
      const locations = parseLines(dom.locations.value);
      if (!keywords.length) {
        setKeywordsError('请至少输入一个关键词');
        toast('请至少输入一个关键词', 'warning');
        dom.keywords.focus();
        return;
      }
      setKeywordsError('');
      const maxResults = Number(dom.maxResults.value) || 20;
      let concurrency = Number(dom.concurrency.value);
      if (!Number.isFinite(concurrency)) concurrency = 6;
      concurrency = Math.max(1, Math.min(12, Math.round(concurrency)));
      dom.concurrency.value = String(concurrency);
      const proxy = dom.proxy.value.trim();
      payload = {
        keywords: keywords,
        locations: locations,
        max_results: maxResults,
        enrich: !!dom.enrich.checked,
        proxy: proxy || null,
        headless: !!dom.headless.checked,
        concurrency: concurrency,
        demo: false,
      };
    }
    setCreating(true, demo ? 'demo' : 'live');
    try {
      const task = await apiFetch(API.tasks, { method: 'POST', json: payload });
      toast(demo ? '离线演示任务已创建' : '抓取任务已创建', 'success');
      if (task && task.id) {
        state.listVersion++;
        let found = false;
        for (let i = 0; i < state.tasks.length; i++) {
          if (state.tasks[i] && state.tasks[i].id === task.id) { state.tasks[i] = task; found = true; break; }
        }
        if (!found) state.tasks.unshift(task);
        renderTaskList();
        await selectTask(task.id, { force: true, task: task });
        ensurePolling(300);
      } else {
        await refreshTasks({ silent: true });
      }
    } catch (err) {
      toast(err.message || '创建任务失败', 'error');
    } finally {
      setCreating(false, null);
    }
  }

  // ====================================================================== 搜索
  function applySearchFromInput() {
    const value = dom.resultSearch.value.trim();
    if (value === state.q) return;
    state.q = value;
    state.page = 1;
    resetTableScroll();
    fetchResults({ showLoading: true });
  }

  function flushSearchNow() {
    if (state.searchTimer) {
      window.clearTimeout(state.searchTimer);
      state.searchTimer = null;
    }
    applySearchFromInput();
  }

  // ====================================================================== 事件绑定
  function bindEvents() {
    dom.taskForm.addEventListener('submit', function (ev) {
      ev.preventDefault();
      createTask(false);
    });
    dom.demoBtn.addEventListener('click', function () { createTask(true); });
    dom.welcomeStartBtn.addEventListener('click', function () { dom.keywords.focus(); });

    dom.keywords.addEventListener('input', function () {
      if (!dom.keywordsError.hidden) setKeywordsError('');
      updateQueryPreview();
    });
    dom.locations.addEventListener('input', updateQueryPreview);
    // Ctrl/Cmd + Enter 快速提交抓取任务
    [dom.keywords, dom.locations].forEach(function (field) {
      field.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
          ev.preventDefault();
          createTask(false);
        }
      });
    });

    if (window.ResizeObserver) {
      const bar = document.querySelector('.topbar');
      new ResizeObserver(function () {
        document.documentElement.style.setProperty('--topbar-h', bar.offsetHeight + 'px');
      }).observe(bar);
    }
    dom.proxy.addEventListener('input', renderTaskRoute);
    dom.proxy.addEventListener('change', renderTaskRoute);
    dom.fillProxyBtn.addEventListener('click', function () {
      if (!needsProxy() || dom.proxy.value.trim()) return renderTaskRoute();
      dom.proxy.value = FIXED_PROXY;
      dom.proxy.closest('details').open = true;
      renderTaskRoute();
      dom.proxy.focus();
      toast('已将后端固定代理填入任务表单', 'success');
    });

    dom.refreshTasksBtn.addEventListener('click', function () {
      refreshTasks({ silent: false });
      loadHealth({ silent: true });
    });

    dom.exportButtons.forEach(function (btn) {
      btn.addEventListener('click', function () { exportResults(btn.dataset.export, btn); });
    });

    // 结果搜索：输入防抖 300ms
    dom.resultSearch.addEventListener('input', function () {
      if (state.searchTimer) window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(function () {
        state.searchTimer = null;
        applySearchFromInput();
      }, SEARCH_DEBOUNCE_MS);
    });
    dom.resultSearch.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        flushSearchNow();
      } else if (ev.key === 'Escape' && dom.resultSearch.value) {
        ev.preventDefault();
        ev.stopPropagation();
        dom.resultSearch.value = '';
        flushSearchNow();
      }
    });
    dom.clearSearchBtn.addEventListener('click', function () {
      dom.resultSearch.value = '';
      state.q = '';
      state.page = 1;
      resetTableScroll();
      fetchResults({ showLoading: true });
      dom.resultSearch.focus();
    });
    dom.pageSize.addEventListener('change', function () {
      const v = Number(dom.pageSize.value);
      state.pageSize = v === 50 ? 50 : 20;
      state.page = 1;
      resetTableScroll();
      fetchResults({ showLoading: true });
    });

    dom.resultsBody.addEventListener('click', function (ev) {
      const btn = ev.target && ev.target.closest ? ev.target.closest('[data-detail-index]') : null;
      if (!btn) return;
      const idx = Number(btn.dataset.detailIndex);
      const item = state.items[idx];
      if (item) openDetailModal(item);
    });

    dom.logsToggle.addEventListener('click', function () {
      setLogsCollapsed(!state.logsCollapsed);
    });
    dom.logList.addEventListener('scroll', function () {
      state.logsNearBottom = (dom.logList.scrollHeight - dom.logList.scrollTop - dom.logList.clientHeight) < 56;
    }, { passive: true });

    // 详情弹窗
    dom.detailModalClose.addEventListener('click', function () { closeModal(dom.detailModal); });
    dom.detailModalOk.addEventListener('click', function () { closeModal(dom.detailModal); });
    dom.detailModal.addEventListener('click', function (ev) {
      if (ev.target === dom.detailModal) closeModal(dom.detailModal);
    });

    // 设置弹窗
    dom.openSettingsBtn.addEventListener('click', openSettingsModal);
    dom.settingsCloseBtn.addEventListener('click', function () { hideOAuthFlow(); closeModal(dom.settingsModal); });
    dom.settingsCancelBtn.addEventListener('click', function () { hideOAuthFlow(); closeModal(dom.settingsModal); });
    dom.settingsModal.addEventListener('click', function (ev) {
      if (ev.target === dom.settingsModal) { hideOAuthFlow(); closeModal(dom.settingsModal); }
    });
    dom.settingsSaveBtn.addEventListener('click', saveSettings);
    dom.settingsTestBtn.addEventListener('click', testSettings);
    dom.settingsClearBtn.addEventListener('click', clearApiKey);
    dom.maAdd.addEventListener('click', function () { openMailAccountForm(null); });
    dom.maSave.addEventListener('click', saveMailAccount);
    dom.maTest.addEventListener('click', testMailAccount);
    dom.maApplyAdvice.addEventListener('click', function () {
      const protocol = dom.maApplyAdvice.dataset.protocol;
      const port = Number(dom.maApplyAdvice.dataset.port);
      if (!protocol || !port) return;
      dom.maProtocol.value = protocol;
      maLastProtocol = protocol;
      dom.maPort.value = port;
      dom.maApplyAdvice.hidden = true;
      testMailAccount();
    });
    dom.maCancel.addEventListener('click', closeMailAccountForm);
    dom.maDelete.addEventListener('click', deleteMailAccount);
    dom.maProtocol.addEventListener('change', function () {
      const port = Number(dom.maPort.value);
      if (!port || port === MA_PORTS[maLastProtocol]) dom.maPort.value = MA_PORTS[dom.maProtocol.value];
      maLastProtocol = dom.maProtocol.value;
    });
    dom.maAuth.addEventListener('change', function () {
      if (dom.maAuth.value === 'oauth') {
        if (!dom.maHost.value.trim()) dom.maHost.value = 'smtp-mail.outlook.com';
        if (dom.maProtocol.value === 'smtps' || !Number(dom.maPort.value)) {
          dom.maProtocol.value = 'smtp';
          dom.maPort.value = 587;
          maLastProtocol = 'smtp';
        }
      }
      hideOAuthFlow();
      syncMailAuthFields();
    });
    dom.maOAuthAuthorize.addEventListener('click', startMailOAuth);
    dom.maOAuthRevoke.addEventListener('click', revokeMailOAuth);
    dom.maOAuthCopy.addEventListener('click', copyOAuthCode);
    dom.maOAuthCancel.addEventListener('click', function () {
      hideOAuthFlow();
      syncMailAuthFields();
    });

    dom.presetSelect.addEventListener('change', function () {
      const id = dom.presetSelect.value;
      const preset = SETTINGS_PRESETS.find(function (x) { return x.id === id; });
      if (!preset) return;
      if (preset.id !== 'custom') {
        dom.baseUrlInput.value = preset.base_url;
        dom.modelInput.value = preset.model;
        dom.apiKeyInput.value = '';
      }
      syncSettingsControls();
      clearSettingsTest();
    });
    const onSettingsInput = function () {
      dom.presetSelect.value = detectPreset(dom.baseUrlInput.value, dom.modelInput.value);
      syncSettingsControls();
      clearSettingsTest();
    };
    dom.baseUrlInput.addEventListener('input', onSettingsInput);
    dom.modelInput.addEventListener('input', onSettingsInput);
    dom.apiKeyInput.addEventListener('input', clearSettingsTest);

    [dom.baseUrlInput, dom.modelInput, dom.apiKeyInput].forEach(function (input) {
      input.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          saveSettings();
        }
      });
    });

    // 全局键盘：Esc 关闭弹窗，Tab 在弹窗内循环
    document.addEventListener('keydown', function (ev) {
      if ($('mailTask').open) return;
      const modalEl = getOpenModal();
      if (!modalEl) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeModal(modalEl);
        return;
      }
      if (ev.key === 'Tab') {
        const focusables = Array.prototype.slice
          .call(modalEl.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'))
          .filter(function (el) { return !el.disabled && !el.hidden && el.getClientRects().length > 0; });
        if (!focusables.length) {
          ev.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (!modalEl.contains(active)) {
          ev.preventDefault();
          (ev.shiftKey ? last : first).focus();
        } else if (ev.shiftKey && active === first) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && active === last) {
          ev.preventDefault();
          first.focus();
        }
      }
    });

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && hasActiveTasks()) ensurePolling(300);
    });
  }

  // ====================================================================== 启动
  let mailTask;
  function init() {
    cacheDom();
    mailTask = window.initMailTask?.({ $, h, apiFetch, mailtoHref, current: () => state.selectedTask,
      refreshLogs: () => fetchLogs({ force: true }) });
    $('mailTaskBtn').disabled = !mailTask;
    window.initAutoSend?.({ $, h, apiFetch, toast });
    window.initHooks?.({
      $, h, apiFetch, toast,
      openTask: function (id) { selectTask(id, { force: true }); },
    });
    setLogsCollapsed(false);
    updateQueryPreview();
    updateExportButtons();
    bindEvents();
    loadHealth();
    refreshTasks({ silent: false, bootstrap: true });
    state.healthTimer = window.setInterval(function () {
      if (!document.hidden) loadHealth({ silent: true });
    }, HEALTH_REFRESH_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
