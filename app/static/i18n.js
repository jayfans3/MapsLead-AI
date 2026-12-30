/* ==========================================================================
 * MapsLead AI — i18n.js
 * 轻量多语言运行时：无构建步骤、无第三方依赖。
 * 约定：
 *   - 每个语言包调用 I18N.register(lang, dict) 注册一个扁平字典（key -> 文案）。
 *   - 文案里用 {name} 占位，t(key, vars) 会替换。
 *   - HTML 静态文案：元素上加 data-i18n="key"（替换 textContent），
 *     或 data-i18n-attr="placeholder:key;title:key2"（替换属性）。
 *     注意：data-i18n 会覆盖元素全部子节点，
 *     所以带图标/子元素的控件必须把文案放进单独的 <span data-i18n="..."> 里。
 * ========================================================================== */
(function (global) {
  'use strict';

  const STORAGE_KEY = 'mapslead.lang';
  const FALLBACK = 'zh-CN';

  const dicts = Object.create(null);
  const listeners = [];

  /** zh / zh-CN / zh_CN → zh-CN；en / en-US → en-US；其它语言原样保留（便于后续扩展）。 */
  function normalize(lang) {
    const raw = String(lang || '').trim();
    if (!raw) return '';
    const lower = raw.toLowerCase().replace(/_/g, '-');
    if (lower === 'zh' || lower.startsWith('zh-')) return 'zh-CN';
    if (lower === 'en' || lower.startsWith('en-')) return 'en-US';
    return raw;
  }

  function register(lang, dict) {
    const key = normalize(lang);
    if (!key || !dict || typeof dict !== 'object') return;
    dicts[key] = Object.assign(dicts[key] || {}, dict);
  }

  function available() {
    return Object.keys(dicts).sort();
  }

  function stored() {
    try {
      return normalize(global.localStorage ? global.localStorage.getItem(STORAGE_KEY) : '');
    } catch (e) {
      return '';
    }
  }

  function store(lang) {
    try {
      if (global.localStorage) global.localStorage.setItem(STORAGE_KEY, lang);
    } catch (e) { /* 隐私模式下忽略 */ }
  }

  let current = stored() || FALLBACK;

  function getLang() {
    return current;
  }

  function lookup(lang, key) {
    const dict = dicts[lang];
    if (!dict) return undefined;
    return Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : undefined;
  }

  /** 取文案：当前语言 → 回退语言（zh-CN）→ 键名本身。 */
  function t(key, vars) {
    const name = String(key || '');
    let text = lookup(current, name);
    if (text === undefined) text = lookup(FALLBACK, name);
    if (text === undefined) return name;
    text = String(text);
    if (vars) {
      text = text.replace(/\{(\w+)\}/g, function (match, name2) {
        const value = vars[name2];
        return value === undefined || value === null ? match : String(value);
      });
    }
    return text;
  }

  /** 把 DOM 上的 data-i18n / data-i18n-attr 标记应用到当前语言。 */
  function apply(root) {
    const scope = root || global.document;
    if (!scope || typeof scope.querySelectorAll !== 'function') return;
    scope.querySelectorAll('[data-i18n]').forEach(function (el) {
      el.textContent = t(el.getAttribute('data-i18n'));
    });
    scope.querySelectorAll('[data-i18n-attr]').forEach(function (el) {
      String(el.getAttribute('data-i18n-attr') || '').split(';').forEach(function (pair) {
        const parts = pair.split(':');
        const attr = (parts[0] || '').trim();
        const key = (parts[1] || '').trim();
        if (attr && key) el.setAttribute(attr, t(key));
      });
    });
  }

  function setLang(lang, options) {
    const opts = options || {};
    const next = normalize(lang) || FALLBACK;
    current = next;
    if (opts.persist !== false) store(next);
    if (global.document && global.document.documentElement) {
      global.document.documentElement.lang = next;
    }
    apply(global.document);
    listeners.forEach(function (fn) {
      try { fn(next); } catch (e) { /* ignore */ }
    });
    return next;
  }

  function onChange(fn) {
    if (typeof fn === 'function') listeners.push(fn);
  }

  /** 首次访问：优先用浏览器里记住的语言，其次用服务端设置的默认语言。 */
  function init(defaultLang) {
    const saved = stored();
    const lang = saved || normalize(defaultLang) || FALLBACK;
    current = lang;
    if (global.document && global.document.documentElement) {
      global.document.documentElement.lang = lang;
    }
    apply(global.document);
    return lang;
  }

  global.I18N = {
    register: register,
    t: t,
    apply: apply,
    init: init,
    setLang: setLang,
    getLang: getLang,
    onChange: onChange,
    available: available,
    normalize: normalize,
    storageKey: STORAGE_KEY,
    fallback: FALLBACK,
    // 供测试与调试读取已注册的语言包
    _dicts: dicts,
  };
})(window);
