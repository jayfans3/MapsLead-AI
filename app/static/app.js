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

  // ====================================================================== 翻译
  /** 取当前语言的界面文案；vars 用于替换 {name} 占位。 */
  const tr = (key, vars) => (window.I18N ? window.I18N.t(key, vars) : key);
  /** 语言名固定映射（不随界面语言变化）。 */
  const LANG_NAMES = { 'zh-CN': '中文', 'en-US': 'English' };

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
    queued: { labelKey: 'app.task.status.queued', cls: 'status-queued', fill: '' },
    running: { labelKey: 'app.task.status.running', cls: 'status-running', fill: 'fill-running' },
    completed: { labelKey: 'app.task.status.completed', cls: 'status-completed', fill: 'fill-completed' },
    failed: { labelKey: 'app.task.status.failed', cls: 'status-failed', fill: 'fill-failed' },
    cancelled: { labelKey: 'app.task.status.cancelled', cls: 'status-cancelled', fill: 'fill-cancelled' },
  };
  const MODE_META = {
    demo: { labelKey: 'app.task.mode.demo', cls: 'mode-demo' },
    live: { labelKey: 'app.task.mode.live', cls: 'mode-live' },
  };
  const ACTIVE_STATUSES = new Set(['queued', 'running']);
  const EXPORT_FORMATS = { csv: 'csv', xlsx: 'xlsx', json: 'json' };

  const SETTINGS_PRESETS = [
    { id: 'intranet', labelKey: 'app.settings.presetOption.intranet', base_url: 'http://10.210.33.99:8000/v1', model: 'deepseek-v4.1-flash' },
    { id: 'astra', labelKey: 'app.settings.presetOption.astra', base_url: 'https://api.openai.com/v1', model: 'gpt-6.3-astra' },
    { id: 'deepseek', labelKey: 'app.settings.presetOption.deepseek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
    { id: 'openai', labelKey: 'app.settings.presetOption.openai', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
    { id: 'qwen', labelKey: 'app.settings.presetOption.qwen', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
    { id: 'custom', labelKey: 'app.settings.presetOption.custom', base_url: '', model: '' },
  ];

  /** 服务商预设的显示文案（按当前语言实时求值）。 */
  function presetLabel(preset) {
    return preset && preset.labelKey ? tr(preset.labelKey) : '';
  }

  const DAY_ORDER = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  const DAY_KEYS = {
    Monday: 'app.day.monday', Tuesday: 'app.day.tuesday', Wednesday: 'app.day.wednesday',
    Thursday: 'app.day.thursday', Friday: 'app.day.friday', Saturday: 'app.day.saturday',
    Sunday: 'app.day.sunday',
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
          if (!item || typeof item !== 'object') return tr('app.error.invalidParams');
          const loc = Array.isArray(item.loc) ? item.loc.filter(function (x) { return x !== 'body'; }).join('.') : '';
          return (loc ? loc + '：' : '') + asString(item.msg || tr('app.error.invalidParams'));
        });
        if (parts.length) return parts.join('；');
      }
      if (typeof data.message === 'string' && data.message.trim()) return data.message.trim();
      if (typeof data.error === 'string' && data.error.trim()) return data.error.trim();
    }
    if (status === 0) return tr('app.error.backendUnreachable');
    return tr('app.error.requestFailed', { status: status });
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
      throw ApiError(tr('app.error.backendUnreachable'), 0, null);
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
    uiLanguage: '',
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
      'langSelect', 'settingsLangSelect', 'taskLangSelect',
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
    dom.taskRoute.textContent = !value ? tr('app.proxy.form.noProxy')
      : value === FIXED_PROXY ? tr('app.proxy.form.sameProxy') : tr('app.proxy.form.otherProxy');
    dom.fillProxyBtn.hidden = !needsProxy() || !!value;
  }

  function renderRoutes() {
    const direct = state.health?.google_reachable;
    const proxy = state.health?.google_proxy_reachable;
    const result = ok => ok === true ? tr('app.route.pass') : ok === false ? tr('app.route.fail') : tr('app.route.unknown');
    dom.directRoute.textContent = tr('app.route.direct', { result: result(direct) });
    dom.proxyRoute.textContent = result(proxy);
    let conclusion = tr('app.route.conclusion.unknown');
    let kind = 'neutral';
    if (direct === true) {
      conclusion = tr('app.route.conclusion.direct');
      kind = 'ok';
    } else if (needsProxy()) {
      conclusion = tr('app.route.conclusion.proxyNeeded');
      kind = 'warn';
    } else if (direct === false && proxy === false) {
      conclusion = tr('app.route.conclusion.bothFail');
      kind = 'err';
    } else if (proxy === true) {
      conclusion = tr('app.route.conclusion.proxyOnly');
    }
    setPill(dom.googleStatus, dom.googleStatusText, kind, tr('app.route.googleMaps', { conclusion: conclusion }));
    renderTaskRoute();
  }

  function renderHealth() {
    const hdata = state.health;
    renderRoutes();
    if (!hdata) {
      setPill(dom.llmStatus, dom.llmStatusText, 'err', tr('app.health.aiUnknown'), tr('app.health.fetchFailed'));
      return;
    }
    const label = asString(hdata.llm_engine_label) ||
      (hdata.llm_configured ? tr('app.health.aiModel', { model: asString(hdata.llm_model || '') }) : tr('app.health.localRules'));
    const configured = !!hdata.llm_configured;
    setPill(dom.llmStatus, dom.llmStatusText, configured ? 'ok' : 'info', tr('app.health.aiEngine', { label: label }),
      configured ? tr('app.health.modelTitle', { model: asString(hdata.llm_model || '—') })
        : tr('app.health.modelTitleNoKey', { model: asString(hdata.llm_model || '—') }));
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
      if (!silent) toast(tr('app.health.probeFailed'), 'warning');
    }
  }

  // ====================================================================== 任务列表
  function statusInfo(status) {
    const meta = STATUS_META[status];
    if (meta) return { label: tr(meta.labelKey), cls: meta.cls, fill: meta.fill };
    return { label: asString(status) || tr('app.common.unknown'), cls: 'status-queued', fill: '' };
  }

  function modeInfo(mode) {
    const meta = MODE_META[mode];
    if (meta) return { label: tr(meta.labelKey), cls: meta.cls };
    return { label: asString(mode) || tr('app.common.unknown'), cls: 'mode-live' };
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
      class: 'progress', attrs: { role: 'progressbar', 'aria-label': tr('app.task.progressAria'), 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '0' },
    }, refs.fill);
    refs.message = h('p', { class: 'task-message' });
    refs.doneQueries = h('b', { class: 'stat-done' });
    refs.totalQueries = h('span', { class: 'stat-total' });
    refs.places = h('b', { class: 'stat-places' });
    refs.emails = h('b', { class: 'stat-emails' });
    refs.error = h('p', { class: 'task-error', hidden: true });
    refs.time = h('time', { class: 'task-time' });
    refs.cancelBtn = h('button', {
      type: 'button', class: 'btn btn-sm btn-ghost-danger', dataset: { action: 'cancel' }, text: tr('app.task.action.cancel'), hidden: true,
    });
    refs.deleteBtn = h('button', {
      type: 'button', class: 'btn btn-sm btn-ghost', dataset: { action: 'delete' }, text: tr('app.task.action.delete'),
    });

    const el = h('article', { class: 'task-item', dataset: { taskId: task.id }, tabindex: '0', attrs: { role: 'button', 'aria-pressed': 'false' } },
      h('div', { class: 'task-item-top' },
        h('div', { class: 'task-title-wrap' }, refs.title, refs.id),
        h('div', { class: 'task-badges' }, refs.modeBadge, refs.statusBadge)
      ),
      h('div', { class: 'task-progress-row' }, refs.progress, refs.percent),
      refs.message,
      h('div', { class: 'task-stats' },
        h('span', { class: 'task-stat' }, tr('app.task.stat.keywords'), refs.doneQueries, '/', refs.totalQueries),
        h('span', { class: 'task-stat' }, tr('app.task.stat.places'), refs.places),
        h('span', { class: 'task-stat' }, tr('app.task.stat.emails'), refs.emails)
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

    refs.title.textContent = asString(task.title) || tr('app.task.untitled');
    refs.title.setAttribute('title', asString(task.title));
    refs.id.textContent = '#' + asString(task.id);
    setBadge(refs.modeBadge, mode);
    setBadge(refs.statusBadge, st);

    refs.fill.style.width = pct + '%';
    refs.fill.className = 'progress-fill' + (st.fill ? ' ' + st.fill : '');
    refs.progress.setAttribute('aria-valuenow', String(Math.round(pct)));
    refs.progress.setAttribute('aria-valuetext', pctText + ' ' + st.label);
    refs.percent.textContent = pctText;

    const msg = asString(task.message) || (active ? tr('app.task.waiting') : st.label);
    refs.message.textContent = msg;
    refs.message.setAttribute('title', msg);

    refs.doneQueries.textContent = fmtInt(task.done_queries);
    refs.totalQueries.textContent = fmtInt(task.total_queries);
    refs.places.textContent = fmtInt(task.places_found);
    refs.emails.textContent = fmtInt(task.email_count);

    const errText = asString(task.error).trim();
    if (task.status === 'failed' && errText) {
      refs.error.hidden = false;
      refs.error.textContent = tr('app.task.failReason') + errText;
    } else {
      refs.error.hidden = true;
      refs.error.textContent = '';
    }

    refs.time.textContent = fmtDateTime(task.created_at);
    if (task.created_at) refs.time.setAttribute('datetime', asString(task.created_at));
    refs.time.setAttribute('title', tr('app.task.createdTitle'));

    refs.cancelBtn.hidden = !active;
    refs.cancelBtn.disabled = false;
    refs.deleteBtn.title = active ? tr('app.task.deleteBlocked') : tr('app.task.deleteTitle');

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
      const ok = window.confirm(tr('app.task.confirmCancel', { title: asString(task.title) }));
      if (!ok) return;
    }
    if (btn) btn.disabled = true;
    try {
      const updated = await apiFetch(API.tasks + '/' + encodeURIComponent(task.id) + '/cancel', { method: 'POST' });
      toast(tr('app.task.cancelRequested'), 'info');
      if (updated && updated.id) upsertTask(updated);
      ensurePolling(300);
    } catch (err) {
      toast(err.message || tr('app.task.cancelFailed'), 'error');
      if (btn) btn.disabled = false;
      if (err && err.status) refreshTasks({ silent: true });
    }
  }

  async function handleDelete(task) {
    if (!task) return;
    if (ACTIVE_STATUSES.has(task.status)) {
      toast(tr('app.task.runningCannotDelete'), 'warning');
      return;
    }
    const ok = window.confirm(tr('app.task.confirmDelete', { title: asString(task.title) }));
    if (!ok) return;
    try {
      await apiFetch(API.tasks + '/' + encodeURIComponent(task.id), { method: 'DELETE' });
      toast(tr('app.task.deleted'), 'success');
      state.listVersion++;
      const wasSelected = state.selectedId === task.id;
      state.tasks = state.tasks.filter(function (t) { return t && t.id !== task.id; });
      renderTaskList();
      if (wasSelected) await selectDefaultTask();
      if (hasActiveTasks()) ensurePolling(200);
    } catch (err) {
      if (err.status === 409) toast(tr('app.task.runningCannotDelete'), 'warning');
      else if (err.status === 404) {
        toast(tr('app.task.goneRefreshing'), 'info');
        refreshTasks({ silent: true });
      } else {
        toast(err.message || tr('app.task.deleteFailed'), 'error');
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
    dom.logsCount.textContent = tr('app.logs.entries', { n: 0 });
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

  /** 任务详情：展示该任务的内容语言（后端 params.lang）。 */
  function renderDetailLangBadge(task) {
    const host = dom.detailCreated && dom.detailCreated.parentNode;
    if (!host) return;
    if (!dom.detailLangBadge) {
      dom.detailLangBadge = h('span', { class: 'badge lang-badge' });
      host.appendChild(dom.detailLangBadge);
    }
    const lang = asString(task && task.params && task.params.lang).trim();
    if (!lang) {
      dom.detailLangBadge.hidden = true;
      dom.detailLangBadge.textContent = '';
      return;
    }
    dom.detailLangBadge.hidden = false;
    dom.detailLangBadge.textContent = tr('app.task.contentLang', { lang: LANG_NAMES[lang] || lang });
  }

  function updateDetailHeader(task) {
    if (!task) return;
    const st = statusInfo(task.status);
    const mode = modeInfo(task.mode);
    const pct = clampPercent(task.progress);
    const pctText = Math.round(pct) + '%';
    const active = ACTIVE_STATUSES.has(task.status);

    dom.detailTitle.textContent = asString(task.title) || tr('app.task.untitled');
    setBadge(dom.detailModeBadge, mode);
    setBadge(dom.detailStatusBadge, st);
    dom.detailId.textContent = '#' + asString(task.id);
    dom.detailCreated.textContent = tr('app.detail.created', { time: fmtDateTime(task.created_at) });
    if (task.created_at) dom.detailCreated.setAttribute('datetime', asString(task.created_at));
    else dom.detailCreated.removeAttribute('datetime');
    renderDetailLangBadge(task);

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
      dom.detailError.querySelector('strong').textContent = task.status === 'cancelled' ? tr('app.detail.cancelReason') : tr('app.detail.failReason');
    } else {
      dom.detailError.hidden = true;
      dom.detailErrorText.textContent = '';
    }

    const resultsCount = toFiniteNumber(task.results_count) || 0;
    const emailCount = toFiniteNumber(task.email_count) || 0;
    dom.statResults.textContent = fmtInt(resultsCount);
    dom.statResultsSub.textContent = tr('app.detail.foundTotal', { n: fmtInt(task.places_found) });
    dom.statEmails.textContent = fmtInt(emailCount);
    dom.statEmailsSub.textContent = resultsCount > 0 ? tr('app.detail.emailRatio', { n: Math.round((emailCount / resultsCount) * 100) }) : tr('app.detail.noEmails');
    dom.statEnriched.textContent = fmtInt(task.enriched_count);
    dom.statAnalyzed.textContent = fmtInt(task.ai_done_count);
    dom.statQueries.textContent = fmtInt(task.done_queries) + '/' + fmtInt(task.total_queries);
    if (active) {
      dom.statQueriesSub.textContent = task.started_at ? tr('app.detail.startedAt', { time: fmtTime(task.started_at) }) : tr('app.detail.waitingStart');
    } else if (task.finished_at) {
      dom.statQueriesSub.textContent = tr('app.detail.endedAt', { time: fmtTime(task.finished_at) });
    } else {
      dom.statQueriesSub.textContent = tr('app.detail.stopped');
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
      const base = fmt === 'xlsx' ? tr('app.export.excel') : tr('app.export.format', { fmt: fmt.toUpperCase() });
      btn.textContent = busy ? tr('app.export.inProgress') : base;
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
      dom.detailTitle.textContent = tr('app.detail.loading');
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
      if (!task || !task.id) throw ApiError(tr('app.error.emptyTask'), 0, null);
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
        toast(tr('app.error.taskNotFound'), 'warning');
        clearSelection();
        refreshTasks({ silent: true });
      } else {
        toast(err.message || tr('app.error.loadTaskFailed'), 'error');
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
      if (!opts.silentErrors) toast(err.message || tr('app.error.loadResultsFailed'), 'error');
    } finally {
      if (seq === state.resultsReqSeq && opts.showLoading !== false) setResultsLoading(false);
    }
  }

  function renderResultsMeta() {
    const totalText = fmtInt(state.total);
    if (state.q) {
      const shownQ = state.q.length > 24 ? state.q.slice(0, 24) + '…' : state.q;
      dom.resultsTotal.textContent = tr('app.results.foundWithQuery', { n: totalText, q: shownQ });
    } else {
      dom.resultsTotal.textContent = tr('app.results.totalCount', { n: totalText });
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
    const name = asString(r.name).trim() || tr('app.result.untitled');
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
          class: 'more-chip', text: tr('app.result.moreEmails', { n: emails.length - 1 }), title: emails.join('\n'),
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
        h('span', { class: 'rating-count', text: tr('app.result.reviewsCount', { n: Math.round(reviews).toLocaleString('zh-CN') }) }));
    } else {
      ratingCell = h('td', {}, h('span', { class: 'cell-muted', text: '—' }));
    }

    const opps = asStringList(r.ai_opportunities);
    const positioning = asString(r.positioning).trim();
    const summaryBits = [];
    if (positioning) summaryBits.push(positioning);
    if (opps.length) {
      summaryBits.push(tr('app.result.aiOpps', { n: opps.length, first: opps[0] }) + (opps.length > 1 ? tr('app.result.aiOppsMore') : ''));
    }
    const summaryText = summaryBits.join(' · ');
    const summaryTitle = [positioning]
      .concat(opps.map(function (o, i) { return (i + 1) + '. ' + o; }))
      .filter(Boolean).join('\n');
    const summaryCell = h('td', { class: 'col-summary' },
      h('div', { class: 'summary-text', text: summaryText || '—', title: summaryTitle }));

    const actionCell = h('td', { class: 'col-actions' },
      h('button', {
        type: 'button', class: 'btn btn-sm btn-outline', text: tr('app.result.detailButton'),
        dataset: { detailIndex: String(idx) }, attrs: { 'aria-label': tr('app.result.detailAria', { name: name }) },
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
      type: 'button', class: 'page-btn', text: tr('app.pagination.prev'), disabled: state.page <= 1,
      attrs: { 'aria-label': tr('app.pagination.prev') }, on: { click: function () { goToPage(state.page - 1); } },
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
        attrs: { 'aria-label': tr('app.pagination.pageAria', { n: item }), 'aria-current': isCurrent ? 'page' : null },
        on: { click: function () { if (!isCurrent) goToPage(item); } },
      }));
    });
    buttons.appendChild(h('button', {
      type: 'button', class: 'page-btn', text: tr('app.pagination.next'), disabled: state.page >= totalPages,
      attrs: { 'aria-label': tr('app.pagination.next') }, on: { click: function () { goToPage(state.page + 1); } },
    }));
    nav.appendChild(buttons);
    nav.appendChild(h('span', {
      class: 'page-info',
      text: tr('app.pagination.info', { page: state.page, pages: totalPages, n: fmtInt(total) }),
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

    let title = tr('app.results.emptyLoading');
    let desc = '';
    const rc = task ? (toFiniteNumber(task.results_count) || 0) : 0;

    if (state.q) {
      title = tr('app.results.emptyNoMatchTitle');
      desc = tr('app.results.emptyNoMatchDesc', { q: state.q });
      dom.clearSearchBtn.hidden = false;
    } else if (!task) {
      title = tr('app.results.emptyLoading');
    } else if (ACTIVE_STATUSES.has(task.status)) {
      title = task.status === 'queued' ? tr('app.results.emptyQueued') : tr('app.results.emptyRunning');
      desc = asString(task.message).trim() || tr('app.results.emptyRealtime');
    } else if (rc > 0 && state.resultsSyncedTaskId !== task.id) {
      title = tr('app.results.emptyLoading');
    } else if (task.status === 'failed') {
      title = tr('app.results.emptyFailedTitle');
      desc = asString(task.error).trim() || asString(task.message).trim() || tr('app.results.emptyFailedDesc');
    } else if (rc > 0) {
      title = tr('app.results.emptyNotLoadedTitle');
      desc = tr('app.results.emptyNotLoadedDesc', { n: rc });
    } else if (task.status === 'cancelled') {
      title = tr('app.results.emptyCancelledTitle');
      desc = tr('app.results.emptyCancelledDesc');
    } else {
      title = tr('app.results.emptyNoneTitle');
      desc = tr('app.results.emptyNoneDesc');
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
    dom.logsCount.textContent = tr('app.logs.entries', { n: logs.length });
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
        let msg = tr('app.export.failedHttp', { status: resp.status });
        try {
          const ct = (resp.headers.get('content-type') || '').toLowerCase();
          if (ct.includes('json')) msg = formatApiError(await resp.json(), resp.status);
        } catch (e) { /* ignore */ }
        throw ApiError(msg, resp.status, null);
      }
      const blob = await resp.blob();
      const filename = filenameFromDisposition(resp.headers.get('content-disposition')) || defaultExportName(task, format);
      triggerDownload(blob, filename);
      toast(tr('app.export.downloadStarted', { file: filename }), 'success');
    } catch (err) {
      if (err && err.name === 'ApiError') toast(err.message, 'error');
      else toast(tr('app.export.failedNetwork'), 'error');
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
          if (v) { entries.push([DAY_KEYS[day] ? tr(DAY_KEYS[day]) : day, v]); seen.add(day); }
        }
      });
      Object.keys(hours).forEach(function (k) {
        if (seen.has(k)) return;
        const v = asString(hours[k]).trim();
        if (v) entries.push([k, v]);
      });
    }
    if (!entries.length) return h('div', { class: 'kv-value is-empty', text: tr('app.detail.noHours') });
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
        toast(tr('app.copy.restricted'), 'warning');
        return;
      } finally {
        tmp.remove();
        previous?.focus({ preventScroll: true });
      }
    }
    toast(tr('app.copy.done'), 'success');
  }

  function buildOutreach(rec, emails) {
    const data = rec.extra?.outreach;
    const field = key => typeof data?.[key] === 'string' ? data[key] : '';
    const root = h('section', { id: 'outreach', class: 'detail-section' });
    if (!['solution', 'pitch', 'subject', 'body'].some(key => field(key).trim())) {
      root.append(h('p', { class: 'prose-block is-empty', text: tr('app.mail.noOutreach') }));
      return root;
    }

    function copyButton(id, label, getText) {
      return h('button', { id, type: 'button', class: 'btn btn-outline btn-sm', text: label,
        on: { click: () => copyOutreach(getText()) } });
    }
    for (const [key, title, label] of [['solution', tr('app.mail.solutionTitle'), tr('app.mail.copySolution')], ['pitch', tr('app.mail.pitchTitle'), tr('app.mail.copyPitch')]]) {
      const text = field(key);
      root.append(h('div', { class: 'outreach-row' },
        h('h3', { text: title }),
        key === 'solution' && h('span', { id: 'outreachSource', text: field('source') }),
        text && copyButton('copy-' + key, label, () => text)),
      h('div', { id: 'outreach-' + key, class: 'prose-block', text: text || tr('app.mail.noContent') }));
    }

    const key = rec.id == null ? null : JSON.stringify([rec.task_id, rec.id]);
    const draft = mailDrafts.get(key);
    const choices = [...new Set(emails.filter(mailtoHref))];
    const picker = h('select', { id: 'mailPicker', 'aria-label': tr('app.mail.pickerAria'), hidden: !choices.length },
      choices.map(email => h('option', { value: email, text: email })),
      h('option', { value: '', text: tr('app.mail.manualEmail') }));
    const to = h('input', { id: 'mailTo', type: 'text', inputmode: 'email', autocomplete: 'off',
      placeholder: choices.length ? tr('app.mail.placeholderEmail') : tr('app.mail.placeholderNoEmail'), 'aria-describedby': 'mailHint' });
    const subject = h('input', { id: 'mailSubject', type: 'text', lang: 'en' });
    const body = h('textarea', { id: 'mailBody', rows: 10, lang: 'en' });
    to.value = draft?.to ?? choices[0] ?? '';
    subject.value = draft?.subject ?? field('subject').replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, ' ');
    body.value = draft?.body ?? field('body');
    const hint = h('p', { id: 'mailHint', role: 'status' });
    const open = h('button', { id: 'openMail', type: 'button', class: 'btn btn-primary', text: tr('app.mail.openReview'),
      'aria-describedby': 'mailHint mailNotice' });
    const copy = copyButton('copy-mail', tr('app.mail.copyMail'), () => `Subject: ${subject.value}\n\n${body.value}`);

    function update() {
      picker.value = choices.includes(to.value) ? to.value : '';
      const address = mailtoHref(to.value);
      const title = subject.value.replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, ' ');
      const plain = body.value.replace(/\r\n?|\n/g, '\r\n');
      const incomplete = !title.trim() || !plain.trim();
      const issues = [];
      if (!address) issues.push(tr('app.mail.errRecipient'));
      if (incomplete) issues.push(tr('app.mail.errSubjectBody'));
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
      if (rec.task_id !== state.selectedId) return toast(tr('app.mail.reselectTask'), 'warning');
      mailTask(rec.id, { recipient: to.value, subject: subject.value, body: body.value }, mailDrafts.has(key));
    });
    update();
    root.append(h('h3', { text: tr('app.mail.sectionTitle') }),
      h('div', { class: 'mail-editor' },
        rec.is_demo && h('strong', { id: 'mailDemo', text: tr('app.mail.demoWarning') }),
        h('label', { for: to.id, text: tr('app.mail.recipientLabel') }),
        h('div', { class: 'mail-address' }, picker, to),
        h('label', { for: subject.id, text: tr('app.mail.subjectLabel') }), subject,
        h('label', { for: body.id, text: tr('app.mail.bodyLabel') }), body,
        h('p', { id: 'mailNotice', text: tr('app.mail.notice') }),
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
    else if (lat !== null) coords = tr('app.detail.latitude', { v: lat.toFixed(6) });
    else if (lng !== null) coords = tr('app.detail.longitude', { v: lng.toFixed(6) });
    const mapsHref = safeHttpUrl(rec.maps_url);
    const mapsNode = mapsHref
      ? h('div', { class: 'kv-value' }, extLink(mapsHref, tr('app.detail.openInMaps'), asString(rec.maps_url)))
      : h('div', { class: 'kv-value is-empty', text: '—' });

    const infoGrid = h('div', { class: 'kv-grid' },
      kvRow(tr('app.detail.industry'), valueText(rec.industry)),
      kvRow(tr('app.detail.category'), valueText(rec.category)),
      kvRow(tr('app.detail.rating'), valueText(rating !== null ? rating.toFixed(1) + ' / 5' : '')),
      kvRow(tr('app.detail.reviews'), valueText(reviews !== null ? tr('app.detail.reviewsCount', { n: Math.round(reviews).toLocaleString('zh-CN') }) : '')),
      kvRow(tr('app.detail.price'), valueText(rec.price)),
      kvRow(tr('app.detail.phone'), phoneNode),
      kvRow(tr('app.detail.sourceQuery'), valueText(rec.source_query)),
      kvRow(tr('app.detail.dataSource'), valueText(rec.is_demo ? tr('app.dataSource.demo') : 'Google Maps')),
      kvRow(tr('app.detail.analysisMethod'), valueText(rec.analyzed_by)),
      kvRow(tr('app.detail.crawledAt'), valueText(rec.created_at ? fmtDateTime(rec.created_at) : '')),
      kvRow(tr('app.detail.coords'), valueText(coords === '—' ? '' : coords)),
      kvRow('Plus Code', valueText(rec.plus_code)),
      kvRow(tr('app.detail.mapsLink'), mapsNode, true)
    );
    frag.appendChild(detailSection(tr('app.detail.sectionBasic'), infoGrid));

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
      emailsNode = h('div', { class: 'kv-value is-empty', text: tr('app.detail.noEmailsFound') });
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
      kvRow(tr('app.detail.allEmails'), emailsNode, true),
      kvRow(tr('app.detail.website'), siteNode, true)
    );
    frag.appendChild(detailSection(tr('app.detail.sectionContact'), contactGrid, h('div', { class: 'kv-grid' }, kvRow(tr('app.detail.social'), socialGrid, true))));

    // ---- 地址与营业时间
    frag.appendChild(detailSection(tr('app.detail.sectionHours'),
      h('div', { class: 'kv-grid' },
        kvRow(tr('app.detail.address'), valueText(rec.address), true),
        kvRow(tr('app.detail.hours'), buildHoursNode(rec.hours), true)
      )
    ));

    // ---- 公司介绍 / 定位 / AI 机会
    const desc = asString(rec.description).trim();
    frag.appendChild(detailSection(tr('app.detail.sectionIntro'),
      h('div', { class: 'prose-block' + (desc ? '' : ' is-empty'), text: desc || tr('app.detail.noIntro') })));

    const positioning = asString(rec.positioning).trim();
    frag.appendChild(detailSection(tr('app.detail.sectionPositioning'),
      h('div', { class: 'prose-block' + (positioning ? '' : ' is-empty'), text: positioning || tr('app.detail.noPositioning') })));

    const opps = asStringList(rec.ai_opportunities);
    let oppsNode;
    if (opps.length) {
      const ol = h('ol', { class: 'opps-list' });
      opps.forEach(function (o) { ol.appendChild(h('li', { text: o })); });
      oppsNode = ol;
    } else {
      oppsNode = h('div', { class: 'prose-block is-empty', text: tr('app.detail.noOpps') });
    }
    frag.appendChild(detailSection(tr('app.detail.sectionOpps'), oppsNode));
    frag.appendChild(buildOutreach(rec, emails));

    return frag;
  }

  function openDetailModal(r) {
    const rec = r && typeof r === 'object' ? r : {};
    const name = asString(rec.name).trim() || tr('app.result.untitled');
    dom.detailModalTitle.textContent = name;
    clearNode(dom.detailModalBadges);
    dom.detailModalBadges.appendChild(h('span', {
      class: 'badge ' + (rec.is_demo ? 'mode-demo' : 'mode-live'),
      text: rec.is_demo ? tr('app.dataSource.demo') : tr('app.dataSource.maps'),
    }));
    const ind = asString(rec.industry).trim();
    if (ind) dom.detailModalBadges.appendChild(h('span', { text: tr('app.detail.badgeIndustry', { v: ind }) }));
    const cat = asString(rec.category).trim();
    if (cat) dom.detailModalBadges.appendChild(h('span', { text: tr('app.detail.badgeCategory', { v: cat }) }));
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
    if (!s) return tr('app.settings.loadingConfig');
    const engine = asString(s.engine_label) || (s.configured ? tr('app.settings.aiModel', { model: asString(s.model) }) : tr('app.settings.localRules'));
    if (s.configured && !s.api_key_masked) {
      return tr('app.settings.statusKeyless', { engine: engine });
    }
    if (s.configured) {
      return tr('app.settings.statusConfigured', { masked: asString(s.api_key_masked), engine: engine });
    }
    return tr('app.settings.statusDisabled', { engine: engine });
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
    if (dom.settingsLangSelect) {
      dom.settingsLangSelect.value = asString(settings.ui_language) || state.uiLanguage || 'zh-CN';
    }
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
      dom.apiKeyInput.placeholder = tr('app.settings.keyPlaceholderKeyless');
      const exact = detectPreset(dom.baseUrlInput.value, dom.modelInput.value) === 'intranet';
      dom.apiKeyHint.textContent = (exact ? tr('app.settings.keyHintKeylessExact') : tr('app.settings.keyHintKeylessOther')) +
        tr('app.settings.keyHintNoSend');
    } else if (masked && serviceUrl(dom.baseUrlInput.value) !== serviceUrl(state.settings.base_url)) {
      dom.apiKeyInput.placeholder = tr('app.settings.keyPlaceholderNew');
      dom.apiKeyHint.textContent = tr('app.settings.keyHintNew');
    } else if (masked) {
      dom.apiKeyInput.placeholder = tr('app.settings.keyPlaceholderSaved', { masked: masked });
      dom.apiKeyHint.textContent = tr('app.settings.keyHintSaved', { masked: masked });
    } else {
      dom.apiKeyInput.placeholder = tr('app.settings.keyPlaceholderEmpty');
      dom.apiKeyHint.textContent = tr('app.settings.keyHintEmpty');
    }
  }

  function settingsPayload() {
    const payload = { base_url: dom.baseUrlInput.value.trim(), model: dom.modelInput.value.trim() };
    if (!isKeylessService() && dom.apiKeyInput.value.trim()) payload.api_key = dom.apiKeyInput.value.trim();
    if (dom.settingsLangSelect) payload.ui_language = dom.settingsLangSelect.value || '';
    return payload;
  }

  async function openSettingsModal() {
    openModal(dom.settingsModal, dom.presetSelect);
    clearSettingsTest();
    dom.settingsStatus.textContent = tr('app.settings.loadingConfig');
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
      dom.settingsStatus.textContent = tr('app.settings.readFailed', { error: err.message || tr('app.settings.unknownError') });
      dom.settingsStatus.className = 'settings-status is-err';
      toast(err.message || tr('app.settings.readFailedToast'), 'error');
    } finally {
      syncSettingsControls();
    }
  }

  async function testSettings() {
    if (dom.settingsTestBtn.disabled) return;
    state.settingsTesting = true;
    syncSettingsControls();
    dom.settingsTestBtn.textContent = tr('app.settings.testing');
    dom.settingsTestResult.hidden = false;
    dom.settingsTestResult.className = 'settings-test is-pending';
    dom.settingsTestResult.textContent = tr('app.settings.testingHint');
    try {
      const payload = settingsPayload();
      const res = (await apiFetch(API.settingsTest, { method: 'POST', json: payload })) || {};
      const ok = !!res.ok;
      const latency = toFiniteNumber(res.latency_ms);
      const msg = asString(res.message).trim() || (ok ? tr('app.settings.modelOk') : tr('app.settings.unknownError'));
      dom.settingsTestResult.className = 'settings-test ' + (ok ? 'is-ok' : 'is-err');
      dom.settingsTestResult.textContent = (ok ? tr('app.settings.testOk') : tr('app.settings.testFail')) + '：' + msg +
        (latency !== null ? tr('app.settings.testLatency', { n: Math.round(latency) }) : '');
      toast(ok ? tr('app.settings.testOkToast') : tr('app.settings.testFailToast'), ok ? 'success' : 'error');
    } catch (err) {
      dom.settingsTestResult.className = 'settings-test is-err';
      dom.settingsTestResult.textContent = tr('app.settings.testFailed', { error: err.message || tr('app.error.backendUnreachableShort') });
      toast(err.message || tr('app.settings.testFailToast'), 'error');
    } finally {
      state.settingsTesting = false;
      syncSettingsControls();
      dom.settingsTestBtn.textContent = tr('app.settings.testButton');
    }
  }

  async function saveSettings() {
    if (dom.settingsSaveBtn.disabled) return;
    const payload = settingsPayload();
    if (!/^https?:\/\//i.test(payload.base_url)) {
      toast(tr('app.settings.errBaseUrl'), 'warning');
      dom.baseUrlInput.focus();
      return;
    }
    if (!payload.model) {
      toast(tr('app.settings.errModel'), 'warning');
      dom.modelInput.focus();
      return;
    }
    state.settingsSaving = true;
    syncSettingsControls();
    dom.settingsSaveBtn.textContent = tr('app.settings.saving');
    try {
      const s = await apiFetch(API.settings, { method: 'PUT', json: payload });
      state.settings = s || {};
      fillSettingsForm(state.settings);
      clearSettingsTest();
      toast(tr('app.settings.saved'), 'success');
      await loadHealth({ silent: true });
      // 全局默认界面语言变了：本浏览器也切过去并重新渲染。
      if (payload.ui_language && window.I18N && typeof window.I18N.setLang === 'function'
          && window.I18N.getLang() !== payload.ui_language) {
        window.I18N.setLang(payload.ui_language);
        window.location.reload();
      }
    } catch (err) {
      toast(err.message || tr('app.settings.saveFailed'), 'error');
    } finally {
      state.settingsSaving = false;
      syncSettingsControls();
      dom.settingsSaveBtn.textContent = tr('app.settings.saveButton');
    }
  }

  async function clearApiKey() {
    if (dom.settingsClearBtn.disabled) return;
    const configured = !!(state.settings && state.settings.configured);
    if (configured) {
      const ok = window.confirm(tr('app.settings.confirmClearKey'));
      if (!ok) return;
    }
    state.settingsSaving = true;
    syncSettingsControls();
    try {
      const s = await apiFetch(API.settings, { method: 'PUT', json: { clear_key: true } });
      state.settings = s || {};
      fillSettingsForm(state.settings);
      clearSettingsTest();
      toast(tr('app.settings.keyCleared'), 'success');
      await loadHealth({ silent: true });
    } catch (err) {
      toast(err.message || tr('app.settings.clearFailed'), 'error');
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
      dom.maOAuthStatus.textContent = tr('app.mailAccount.oauthAuthorized');
      dom.maOAuthRevoke.hidden = false;
    } else {
      dom.maOAuthStatus.textContent = savedOAuth ? tr('app.mailAccount.oauthNotAuthorized') : tr('app.mailAccount.oauthNotAuthorizedHint');
      dom.maOAuthRevoke.hidden = true;
    }
  }

  function renderMailAccounts() {
    const items = state.mailAccounts || [];
    if (!items.length) {
      dom.maList.replaceChildren(h('p', { class: 'hint', text: tr('app.mailAccount.none') }));
      return;
    }
    dom.maList.replaceChildren(...items.map(function (account) {
      const isOAuth = account.auth === 'oauth';
      const detail = [account.email,
        isOAuth ? 'OAuth2' : (account.protocol_label || account.protocol),
        account.host + ':' + account.port,
        isOAuth ? null : account.username].filter(Boolean).join(' · ');
      const warn = isOAuth
        ? (account.oauth_authorized ? null : tr('app.mailAccount.warnOAuth'))
        : (account.has_password ? null : tr('app.mailAccount.warnNoPassword'));
      return h('div', { class: 'ma-item' },
        h('div', { class: 'ma-item-main' },
          h('strong', { text: account.name || account.email }),
          h('small', { text: detail }),
          warn ? h('small', { class: 'ma-warn', text: warn }) : null,
          account.is_default ? h('span', { class: 'badge', text: tr('app.mailAccount.defaultBadge') }) : null),
        h('button', {
          class: 'btn btn-outline btn-sm', text: tr('app.mailAccount.edit'),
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
      if (!dom.settingsModal.hidden) toast(err.message || tr('app.mailAccount.readFailed'), 'error');
    } finally {
      state.mailAccountsLoaded = true;
      renderMailAccounts();
    }
  }

  function mailAccountProblem(payload) {
    if (!payload.email || !/^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/.test(payload.email)) return tr('app.mailAccount.errEmail');
    if (payload.auth === 'oauth' && !payload.oauth_client_id) {
      return tr('app.mailAccount.errOAuthClientId');
    }
    if (!payload.host || /\s/.test(payload.host)) return tr('app.mailAccount.errHost');
    if (!payload.port || payload.port < 1 || payload.port > 65535) return tr('app.mailAccount.errPort');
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
      toast(tr('app.mailAccount.saved'), 'success');
    } catch (err) {
      toast(err.message || tr('app.mailAccount.saveFailed'), 'error');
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
      toast(err.message || tr('app.mailAccount.oauthStartFailed'), 'error');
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
    dom.maOAuthFlowStatus.textContent = asString(info.message) || tr('app.mailAccount.oauthWaiting');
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
      dom.maOAuthFlowStatus.textContent = tr('app.mailAccount.oauthExpired');
      return;
    }
    try {
      const res = (await apiFetch(oauthAccountPath(accountId, '/poll'), { method: 'POST' })) || {};
      if (state.oauthFlowAccountId !== accountId) return;
      if (res.status === 'success') {
        toast(tr('app.mailAccount.oauthSuccess'), 'success');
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
        dom.maOAuthFlowStatus.textContent = asString(res.message) || tr('app.mailAccount.oauthWaiting');
        scheduleOAuthPoll(accountId);
        return;
      }
      dom.maOAuthFlowStatus.className = 'settings-test is-err';
      dom.maOAuthFlowStatus.textContent = asString(res.message) || tr('app.mailAccount.oauthFailed');
      toast(dom.maOAuthFlowStatus.textContent, 'error');
    } catch (err) {
      if (state.oauthFlowAccountId !== accountId) return;
      dom.maOAuthFlowStatus.className = 'settings-test is-err';
      dom.maOAuthFlowStatus.textContent = tr('app.mailAccount.oauthPollFailed', { error: err.message || tr('app.error.backendUnreachableShort') });
      state.oauthFlowInterval = Math.min(15, state.oauthFlowInterval + 2);
      scheduleOAuthPoll(accountId);
    }
  }

  async function revokeMailOAuth() {
    const draft = state.mailAccountDraft;
    if (!draft || !draft.id) return;
    if (!window.confirm(tr('app.mailAccount.confirmRevoke'))) return;
    try {
      await apiFetch(oauthAccountPath(draft.id, ''), { method: 'DELETE' });
      hideOAuthFlow();
      await loadMailAccounts();
      const saved = (state.mailAccounts || []).find(function (a) { return a.id === draft.id; });
      if (saved) state.mailAccountDraft = Object.assign({}, saved);
      syncMailAuthFields();
      renderMailAccounts();
      toast(tr('app.mailAccount.revoked'), 'success');
    } catch (err) {
      toast(err.message || tr('app.mailAccount.revokeFailed'), 'error');
    }
  }

  async function copyOAuthCode() {
    const code = asString(dom.maOAuthCode.textContent).trim();
    if (!code) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(code);
        toast(tr('app.mailAccount.codeCopied'), 'success');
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
    toast(tr('app.mailAccount.codeSelected'), 'info');
  }

  async function deleteMailAccount() {
    const draft = state.mailAccountDraft;
    if (!draft || !draft.id) return;
    if (!window.confirm(tr('app.mailAccount.confirmDelete', { name: draft.name || draft.email }))) return;
    const list = (state.mailAccounts || []).filter(function (a) { return a.id !== draft.id; }).map(accountStub);
    try {
      const data = await apiFetch(API.mailAccounts, { method: 'PUT', json: { accounts: list } });
      state.mailAccounts = (data && data.items) || [];
      closeMailAccountForm();
      renderMailAccounts();
      toast(tr('app.mailAccount.deleted'), 'success');
    } catch (err) {
      toast(err.message || tr('app.mailAccount.deleteFailed'), 'error');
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
    dom.maTestResult.textContent = tr('app.mailAccount.testing');
    dom.maApplyAdvice.hidden = true;
    dom.maDiagnosis.hidden = true;
    try {
      const res = (await apiFetch(API.mailAccountsTest, { method: 'POST', json: { account: payload } })) || {};
      const ok = !!res.ok;
      const latency = toFiniteNumber(res.latency_ms);
      const msg = asString(res.message).trim() || (ok ? tr('app.mailAccount.connected') : tr('app.settings.unknownError'));
      dom.maTestResult.className = 'settings-test ' + (ok ? 'is-ok' : 'is-err');
      dom.maTestResult.textContent = (ok ? tr('app.settings.testOk') : tr('app.settings.testFail')) + '：' + msg +
        (latency !== null ? tr('app.settings.testLatency', { n: Math.round(latency) }) : '');
      // 连不通时展示同主机各端口/协议的诊断结果，并提供一键套用建议组合。
      const diagnosis = res.diagnosis || null;
      const advice = res.advice || null;
      if (diagnosis && Array.isArray(diagnosis.results)) {
        dom.maDiagnosis.replaceChildren(...diagnosis.results.map(function (item) {
          return h('li', {
            class: item.ok ? 'is-ok' : 'is-err',
            text: `${protocolLabel(item.protocol)} · ${item.port} —— ${item.ok ? tr('app.mailAccount.diagOk') : tr('app.mailAccount.diagFail', { message: item.message })}`,
          });
        }));
        dom.maDiagnosis.hidden = false;
      }
      if (advice && advice.protocol) {
        dom.maApplyAdvice.textContent = tr('app.mailAccount.applyAdvice', { label: asString(advice.label || '') });
        dom.maApplyAdvice.dataset.protocol = advice.protocol;
        dom.maApplyAdvice.dataset.port = String(advice.port || '');
        dom.maApplyAdvice.hidden = false;
      }
      toast(ok ? tr('app.mailAccount.testOkToast') : tr('app.mailAccount.testFailToast'), ok ? 'success' : 'error');
    } catch (err) {
      dom.maTestResult.className = 'settings-test is-err';
      dom.maTestResult.textContent = tr('app.settings.testFailed', { error: err.message || tr('app.error.backendUnreachableShort') });
      toast(err.message || tr('app.mailAccount.testFailToastErr'), 'error');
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
      if (!opts.silent) toast(err.message || tr('app.error.loadTasksFailed'), 'error');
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
        if (id) toast(tr('app.task.selectionGone'), 'info');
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
        toast(tr('app.task.currentGone'), 'warning');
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
        toast((err && err.message) || tr('app.error.refreshFailed'), 'error');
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
      el.textContent = tr('app.form.hintKeywords');
      el.classList.add('is-muted');
      return;
    }
    el.classList.remove('is-muted');
    if (locs.length) {
      const raw = kws.length * locs.length;
      const count = Math.min(100, raw);
      el.textContent = tr('app.form.previewCount', {
        n: count,
        k: kws.length,
        l: locs.length,
        extra: raw > 100 ? tr('app.form.previewCapped') : '',
      });
    } else {
      el.textContent = tr('app.form.previewNoLocation', { n: kws.length });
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
    dom.startBtnText.textContent = busy && mode === 'live' ? tr('app.form.creating') : tr('app.form.startButton');
    dom.demoBtnText.textContent = busy && mode === 'demo' ? tr('app.form.creatingDemo') : tr('app.form.demoButton');
  }

  async function createTask(demo) {
    if (state.creating) return;
    let payload;
    const taskLang = dom.taskLangSelect ? (dom.taskLangSelect.value || '') : '';
    if (demo) {
      payload = { demo: true, lang: taskLang };
    } else {
      const keywords = parseLines(dom.keywords.value);
      const locations = parseLines(dom.locations.value);
      if (!keywords.length) {
        setKeywordsError(tr('app.form.errKeywords'));
        toast(tr('app.form.errKeywords'), 'warning');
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
        lang: taskLang,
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
      toast(demo ? tr('app.form.demoCreated') : tr('app.form.created'), 'success');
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
      toast(err.message || tr('app.error.createFailed'), 'error');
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
      toast(tr('app.proxy.filled'), 'success');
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
    if (dom.langSelect) {
      dom.langSelect.addEventListener('change', function () {
        const lang = dom.langSelect.value;
        if (!window.I18N || typeof window.I18N.setLang !== 'function') return;
        window.I18N.setLang(lang);
        window.location.reload();
      });
    }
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

  /** 初始化界面语言：优先浏览器记住的语言，其次服务端默认语言，最后回退 zh-CN。 */
  async function initLanguage() {
    let defaultLang = '';
    try {
      // 后端不可用时不能卡住首屏，最多等 3 秒。
      const s = await Promise.race([
        apiFetch(API.settings),
        new Promise(function (resolve) { window.setTimeout(function () { resolve(null); }, 3000); }),
      ]);
      defaultLang = asString(s && s.ui_language);
    } catch (err) {
      defaultLang = '';
    }
    state.uiLanguage = defaultLang;
    try {
      if (window.I18N && typeof window.I18N.init === 'function') window.I18N.init(defaultLang);
    } catch (err) { /* i18n 运行时不可用时保持中文兜底 */ }
    const lang = (window.I18N && typeof window.I18N.getLang === 'function') ? window.I18N.getLang() : 'zh-CN';
    if (dom.langSelect) dom.langSelect.value = lang;
  }

  async function init() {
    cacheDom();
    await initLanguage();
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
