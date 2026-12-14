/* Shared behaviour for the static prototypes. Not app code: the React app gets
   these as components (Icon, ThemeToggle, Menu, Toast). Kept dependency-free so
   the HTML files open straight from disk. */
(function () {
  'use strict';

  /* ── Icon sprite: 24x24, 1.75 stroke, currentColor. <svg class="icon"><use href="#i-name"/></svg> ── */
  var S = function (id, body) { return '<symbol id="i-' + id + '" viewBox="0 0 24 24">' + body + '</symbol>'; };
  var sprite =
    '<svg xmlns="http://www.w3.org/2000/svg" style="display:none" aria-hidden="true">' +
    S('menu', '<path d="M4 7h16M4 12h16M4 17h16"/>') +
    S('search', '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>') +
    S('plus', '<path d="M12 5v14M5 12h14"/>') +
    S('x', '<path d="M6 6l12 12M18 6 6 18"/>') +
    S('check', '<path d="m5 12.5 4.5 4.5L19 7.5"/>') +
    S('chevron-down', '<path d="m6 9 6 6 6-6"/>') +
    S('chevron-right', '<path d="m9 6 6 6-6 6"/>') +
    S('arrow-right', '<path d="M5 12h14M13 6l6 6-6 6"/>') +
    S('more', '<circle cx="5" cy="12" r="1.2" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/><circle cx="19" cy="12" r="1.2" fill="currentColor"/>') +
    S('sun', '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6 6 6M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4"/>') +
    S('moon', '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z"/>') +
    S('monitor', '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>') +
    S('home', '<path d="M4 10.5 12 4l8 6.5V20a1 1 0 0 1-1 1h-4.5v-6h-5v6H5a1 1 0 0 1-1-1Z"/>') +
    S('inbox', '<path d="M4 13.5 6.5 5h11l2.5 8.5V19a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1Z"/><path d="M4 13.5h4.5l1.5 2.5h4l1.5-2.5H20"/>') +
    S('board', '<rect x="3.5" y="4" width="17" height="16" rx="2"/><path d="M9.5 4v16M15 4v10"/>') +
    S('ticket', '<path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v2a3 3 0 0 0 0 6v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-2a3 3 0 0 0 0-6Z"/><path d="M14 5v2M14 11v2M14 17v2"/>') +
    S('bell', '<path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15Z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>') +
    S('settings', '<circle cx="12" cy="12" r="3"/><path d="M12 2.5v3M12 18.5v3M4.2 7l2.6 1.5M17.2 15.5l2.6 1.5M4.2 17l2.6-1.5M17.2 8.5 19.8 7"/>') +
    S('users', '<circle cx="9" cy="8.5" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 5.2a3.5 3.5 0 0 1 0 6.6M18.5 14.5a6.5 6.5 0 0 1 3 5.5"/>') +
    S('filter', '<path d="M4 5h16l-6 7.5V19l-4 1.5v-8Z"/>') +
    S('tag', '<path d="M3.5 12.5V4.5a1 1 0 0 1 1-1h8l8 8-9 9Z"/><circle cx="8.5" cy="8.5" r="1.3"/>') +
    S('clock', '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>') +
    S('send', '<path d="M4 12 20 4l-6 16-3-7Z"/><path d="m11 13 3-3"/>') +
    S('reply', '<path d="M10 8 4 13l6 5"/><path d="M4 13h10a6 6 0 0 1 6 6"/>') +
    S('route', '<circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="6" r="2.2"/><path d="M8.2 18H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h6.8"/>') +
    S('spark', '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/>') +
    S('bold', '<path d="M7 5h6a3.5 3.5 0 0 1 0 7H7ZM7 12h7a3.5 3.5 0 0 1 0 7H7Z"/>') +
    S('italic', '<path d="M14 5h-4M14 19h-4M14 5l-4 14M18 5h-4M10 19H6"/>') +
    S('strike', '<path d="M5 12h14M16 7.5A4 3 0 0 0 12 5c-2.5 0-4 1.3-4 3M8 16.5A4 3 0 0 0 12 19c2.5 0 4-1.3 4-3"/>') +
    S('list', '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/>') +
    S('list-ordered', '<path d="M10 6h10M10 12h10M10 18h10M4 5l1.5-1v5M3.5 14.5c0-1 .8-1.5 1.5-1.5s1.5.5 1.5 1.3c0 1.2-3 2.2-3 3.7h3"/>') +
    S('checklist', '<rect x="3.5" y="4.5" width="5" height="5" rx="1"/><path d="m4.7 16.2 1.3 1.3 2.5-2.8M11.5 7h9M11.5 16h9"/>') +
    S('link', '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>') +
    S('code', '<path d="m8.5 7-5 5 5 5M15.5 7l5 5-5 5"/>') +
    S('code-block', '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m9.5 10-2 2 2 2M14.5 10l2 2-2 2"/>') +
    S('quote', '<path d="M6 17c-1.5 0-2.5-1.2-2.5-3 0-3.5 2-6 5-7M15 17c-1.5 0-2.5-1.2-2.5-3 0-3.5 2-6 5-7"/>') +
    S('paperclip', '<path d="m20 11.5-7.8 7.8a5 5 0 0 1-7-7l8.2-8.2a3.3 3.3 0 0 1 4.7 4.7l-8.2 8.2a1.7 1.7 0 0 1-2.4-2.4l7.4-7.4"/>') +
    S('image', '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m20.5 16-5-5L6 19.5"/>') +
    S('file', '<path d="M6 3.5h8l4.5 4.5v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1Z"/><path d="M14 3.5V8h4.5"/>') +
    S('download', '<path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/>') +
    S('undo', '<path d="M9 7 4 12l5 5"/><path d="M4 12h11a5 5 0 0 1 0 10h-2"/>') +
    S('at', '<circle cx="12" cy="12" r="3.5"/><path d="M15.5 12v1.5a2.5 2.5 0 0 0 5 0V12a8.5 8.5 0 1 0-3.3 6.7"/>') +
    /* link plugins */
    S('linear', '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8 12.5 11 15.5 16 9"/>') +
    S('outline', '<path d="M5 4.5h9.5a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3Z"/><path d="M5 17a3 3 0 0 1 3-3h9.5M9 8.5h5"/>') +
    S('github', '<circle cx="6.5" cy="5.5" r="2"/><circle cx="6.5" cy="18.5" r="2"/><circle cx="17.5" cy="18.5" r="2"/><path d="M6.5 7.5v9M17.5 16.5V10a3 3 0 0 0-3-3H11M13 5l-2 2 2 2"/>') +
    S('globe', '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 2.6 3.5 5.4 3.5 8.5s-1 5.9-3.5 8.5c-2.5-2.6-3.5-5.4-3.5-8.5s1-5.9 3.5-8.5Z"/>') +
    /* status: one shape per status, colour from --sc */
    S('st-backlog', '<circle cx="12" cy="12" r="7.5" stroke-dasharray="2.6 2.4"/>') +
    S('st-planned', '<circle cx="12" cy="12" r="7.5"/>') +
    S('st-progress', '<circle cx="12" cy="12" r="7.5"/><path d="M12 7.5a4.5 4.5 0 0 1 0 9Z" fill="currentColor" stroke="none"/>') +
    S('st-review', '<circle cx="12" cy="12" r="7.5"/><path d="M12 7.5a4.5 4.5 0 1 1-4.5 4.5H12Z" fill="currentColor" stroke="none"/>') +
    S('st-done', '<circle cx="12" cy="12" r="8.5" fill="currentColor" stroke="none"/><path d="m8.3 12.3 2.5 2.5 5-5.2" style="stroke:var(--surface)" stroke-width="2.2"/>') +
    /* priority: bars, filled = level */
    S('pr-urgent', '<rect x="3.5" y="3.5" width="17" height="17" rx="4"/><rect x="10.8" y="7" width="2.4" height="6.5" rx="1.2" style="fill:var(--surface)"/><circle cx="12" cy="16.4" r="1.35" style="fill:var(--surface)"/>') +
    S('pr-high', '<rect x="4" y="14" width="4" height="6" rx="1"/><rect x="10" y="9" width="4" height="11" rx="1"/><rect x="16" y="4" width="4" height="16" rx="1"/>') +
    S('pr-medium', '<rect x="4" y="14" width="4" height="6" rx="1"/><rect x="10" y="9" width="4" height="11" rx="1"/><rect x="16" y="4" width="4" height="16" rx="1" opacity=".25"/>') +
    S('pr-low', '<rect x="4" y="14" width="4" height="6" rx="1"/><rect x="10" y="9" width="4" height="11" rx="1" opacity=".25"/><rect x="16" y="4" width="4" height="16" rx="1" opacity=".25"/>') +
    '</svg>';
  document.body.insertAdjacentHTML('afterbegin', sprite);

  /* ── Theme: system → light → dark, remembered per browser ── */
  var root = document.documentElement;
  var KEY = 'crewhub-theme';
  function store(v) { try { v ? localStorage.setItem(KEY, v) : localStorage.removeItem(KEY); } catch (e) {} }
  function read() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  function apply(v) {
    if (v === 'light' || v === 'dark') root.setAttribute('data-theme', v); else root.removeAttribute('data-theme');
    document.querySelectorAll('[data-theme-toggle]').forEach(function (b) {
      var label = v === 'light' ? 'Light' : v === 'dark' ? 'Dark' : 'System';
      b.setAttribute('aria-label', 'Theme: ' + label + '. Switch theme');
      b.title = 'Theme: ' + label;
      var use = b.querySelector('use');
      if (use) use.setAttribute('href', v === 'light' ? '#i-sun' : v === 'dark' ? '#i-moon' : '#i-monitor');
    });
  }
  apply(read());
  document.addEventListener('click', function (e) {
    var t = e.target.closest('[data-theme-toggle]');
    if (!t) return;
    var cur = read();
    var next = cur === null ? 'light' : cur === 'light' ? 'dark' : null;
    store(next); apply(next);
  });

  /* ── Mobile navigation drawer ── */
  var app = document.querySelector('.app');
  function setNav(open) {
    if (!app) return;
    if (open) app.setAttribute('data-nav-open', ''); else app.removeAttribute('data-nav-open');
    document.querySelectorAll('[data-nav-toggle]').forEach(function (b) { b.setAttribute('aria-expanded', open ? 'true' : 'false'); });
    if (open) { var first = document.querySelector('.sidebar a, .sidebar button'); if (first) first.focus(); }
  }
  document.addEventListener('click', function (e) {
    if (e.target.closest('[data-nav-toggle]')) setNav(!app.hasAttribute('data-nav-open'));
    else if (e.target.closest('.scrim')) setNav(false);
  });

  /* ── Menus: <button aria-haspopup="menu" aria-controls="id"> + <div class="menu" id hidden> ── */
  function closeMenus(except) {
    document.querySelectorAll('[aria-haspopup="menu"][aria-expanded="true"]').forEach(function (b) {
      if (b === except) return;
      b.setAttribute('aria-expanded', 'false');
      var m = document.getElementById(b.getAttribute('aria-controls')); if (m) m.hidden = true;
    });
  }
  document.addEventListener('click', function (e) {
    var trigger = e.target.closest('[aria-haspopup="menu"]');
    if (trigger) {
      var menu = document.getElementById(trigger.getAttribute('aria-controls'));
      var open = trigger.getAttribute('aria-expanded') === 'true';
      closeMenus(trigger);
      trigger.setAttribute('aria-expanded', open ? 'false' : 'true');
      if (menu) { menu.hidden = open; if (!open) { var f = menu.querySelector('.menu-item'); if (f) f.focus(); } }
      return;
    }
    var item = e.target.closest('.menu [role^="menuitem"]');
    if (item && item.getAttribute('role') !== 'menuitem') {
      var group = item.closest('.menu');
      if (item.getAttribute('role') === 'menuitemradio') group.querySelectorAll('[role="menuitemradio"]').forEach(function (i) { i.setAttribute('aria-checked', 'false'); });
      item.setAttribute('aria-checked', item.getAttribute('aria-checked') === 'true' && item.getAttribute('role') === 'menuitemcheckbox' ? 'false' : 'true');
      document.dispatchEvent(new CustomEvent('menuchange', { detail: { menu: group, item: item } }));
      return;
    }
    if (!e.target.closest('.menu')) closeMenus();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      var open = document.querySelector('[aria-haspopup="menu"][aria-expanded="true"]');
      if (open) { closeMenus(); open.focus(); }
      if (app && app.hasAttribute('data-nav-open')) { setNav(false); var t = document.querySelector('[data-nav-toggle]'); if (t) t.focus(); }
    }
    var menu = document.activeElement && document.activeElement.closest && document.activeElement.closest('.menu');
    if (menu && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault();
      var items = Array.prototype.slice.call(menu.querySelectorAll('.menu-item'));
      var i = items.indexOf(document.activeElement);
      items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
    }
  });

  /* ── Toasts: window.toast('Title', 'body') ── */
  window.toast = function (title, body) {
    var region = document.querySelector('.toast-region');
    if (!region) return;
    var el = document.createElement('div');
    el.className = 'toast';
    el.innerHTML = '<span class="toast-mark" aria-hidden="true"></span><div class="toast-body"><div class="toast-title"></div><div class="toast-text"></div></div>' +
      '<button class="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Dismiss"><svg class="icon icon-sm" aria-hidden="true"><use href="#i-x"/></svg></button>';
    el.querySelector('.toast-title').textContent = title;
    el.querySelector('.toast-text').textContent = body || '';
    el.querySelector('button').addEventListener('click', function () { el.remove(); });
    region.appendChild(el);
    setTimeout(function () { el.remove(); }, 6000);
  };
})();
