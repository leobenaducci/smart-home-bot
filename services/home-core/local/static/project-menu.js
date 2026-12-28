/* Managing projects: the ⋯ beside each one in the history and at the top of the
   open one -- rename, fork, delete, and thirty days to change your mind.

   For every space that has projects (`manages` in chat.html, LASTING_SPACES in
   app.py). The page lends what it knows how to do (`on`); the words are its own,
   in window.PROJECT_T. */
window.ProjectMenu = function (on) {
  'use strict';
  var T = window.PROJECT_T, open = null, top = document.getElementById('proj-more'), shown = null;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function say(key, name) { return T[key].replace('{name}', name); }

  function call(path, body, method) {
    return fetch(path, { method: method || 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': on.csrf },
      body: body && JSON.stringify(body) })
      .catch(function () { throw new Error(T.away); })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) throw new Error(d.error || T.away);
          return d;
        });
      });
  }
  function about(s, more) { return Object.assign({ space: on.space, conv: s.start }, more); }

  /* What just happened, for a few seconds, with one thing to do about it. */
  var bar = null, barTimer = null;
  function tell(text, action, act, stay) {
    clearTimeout(barTimer);
    if (!bar) { bar = el('div', 'pm-bar'); bar.setAttribute('role', 'status'); document.body.appendChild(bar); }
    bar.textContent = '';
    bar.appendChild(el('span', '', text));
    if (action) {
      var b = el('button', '', action); b.type = 'button';
      b.addEventListener('click', function () { bar.hidden = true; act(); });
      bar.appendChild(b);
    }
    bar.hidden = false;
    if (!stay) barTimer = setTimeout(function () { bar.hidden = true; }, 12000);
  }
  function failed(e) { tell(T.failed + ' ' + e.message); }

  /* --- the menu --- */
  function close(back) {
    if (!open) return;
    var was = open; open = null;
    was.menu.remove();
    was.from.setAttribute('aria-expanded', 'false');
    if (back) was.from.focus();
  }
  function show(from, items) {
    var again = open && open.from === from;
    close();
    if (again) return;
    var menu = el('div', 'pm-menu'); menu.setAttribute('role', 'menu');
    items.forEach(function (i) {
      var b = el('button', i.danger ? 'pm-danger' : ''); b.type = 'button';
      b.setAttribute('role', 'menuitem');
      var icon = el('span', 'pm-icon', i.icon); icon.setAttribute('aria-hidden', 'true');
      b.appendChild(icon); b.appendChild(el('span', '', i.text));
      if (i.hint) b.title = i.hint;
      b.addEventListener('click', function (e) { e.stopPropagation(); close(true); i.act(); });
      menu.appendChild(b);
    });
    menu.addEventListener('keydown', function (e) {
      var all = Array.prototype.slice.call(menu.children), at = all.indexOf(document.activeElement);
      var to = { ArrowDown: at + 1, ArrowUp: at - 1 + all.length, Home: 0, End: all.length - 1 }[e.key];
      if (to != null) { e.preventDefault(); all[to % all.length].focus(); }
      else if (e.key === 'Escape') { e.stopPropagation(); close(true); }
      else if (e.key === 'Tab') close();
    });
    document.body.appendChild(menu);
    var r = from.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + 'px';
    menu.style.top = (r.bottom + h + 8 > innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + 'px';
    from.setAttribute('aria-expanded', 'true');
    open = { menu: menu, from: from };
    menu.firstChild.focus({ preventScroll: true });
  }
  document.addEventListener('click', function (e) { if (open && !open.menu.contains(e.target)) close(); });
  document.addEventListener('scroll', function () { close(); }, true);
  window.addEventListener('resize', function () { close(); });

  function more(label, items) {
    var b = el('button', 'pm-more', '⋯'); b.type = 'button';
    b.title = T.menu; b.setAttribute('aria-label', T.menu + ': ' + label);
    b.setAttribute('aria-haspopup', 'menu'); b.setAttribute('aria-expanded', 'false');
    b.addEventListener('click', function (e) { e.stopPropagation(); show(b, items()); });
    return b;
  }

  /* --- a new name --- */
  var dlg = null;
  function rename(name, save) {
    if (!dlg) {
      dlg = el('dialog', 'pm-dlg');
      var form = el('form'); form.method = 'dialog';
      var label = el('label', '', T.name), input = el('input'); input.type = 'text'; input.maxLength = 60;
      input.setAttribute('autocomplete', 'off');
      label.appendChild(input); form.appendChild(label);
      var why = el('p', 'pm-why'); why.setAttribute('role', 'alert'); form.appendChild(why);
      var row = el('div', 'pm-row'), no = el('button', '', T.cancel), yes = el('button', 'pm-yes', T.save);
      no.type = 'button'; yes.type = 'submit';
      no.addEventListener('click', function () { dlg.close(); });
      row.appendChild(no); row.appendChild(yes); form.appendChild(row); dlg.appendChild(form);
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        yes.disabled = true; why.textContent = '';
        dlg.save(input.value).then(function () { dlg.close(); on.refresh(); })
          .catch(function (err) { why.textContent = err.message; input.focus(); })
          .then(function () { yes.disabled = false; });
      });
      dlg.input = input; dlg.why = why;
      dlg.setAttribute('aria-label', T.rename);
      document.body.appendChild(dlg);
    }
    dlg.save = save; dlg.why.textContent = ''; dlg.input.value = name;
    dlg.showModal(); dlg.input.select();
  }

  /* --- what can be done with one conversation --- */
  function fork(s) {
    tell(T.copying, null, null, true);
    call('/chat/project/fork', about(s)).then(function (d) {
      tell(say('copied', d.name));
      return on.open(d.date, d.conv);
    }).catch(failed);
  }
  function putBack(conv, name) {
    call('/chat/project/undelete', { space: on.space, conv: conv }).then(function (d) {
      tell(say('restored', name));
      return on.open(d.date, d.conv);
    }).catch(failed);
  }
  function remove(s) {
    var name = on.name(s), n = (s.design || {}).files || 0;
    var what = T.code ? T.delete_code : n > 1 ? T.delete_files.replace('{n}', n) : n ? T.delete_file : T.delete_chat;
    on.ask(say('delete_q', name), what + ' ' + T.delete_keep, T['delete']).then(function (yes) {
      if (!yes) return;
      return call('/chat/project/delete', about(s)).then(function () {
        tell(say('deleted', name), T.undo, function () { putBack(s.start, name); });
        return on.gone(s);
      }).catch(failed);
    });
  }
  function choices(s) {
    return [
      { icon: '✎', text: T.rename, act: function () {
        rename(on.name(s), function (v) { return call('/chat/project/rename', about(s, { name: v })); }); } },
      { icon: '⑂', text: T.fork, hint: T.code ? T.fork_hint_code : T.fork_hint, act: function () { fork(s); } },
      { icon: '🗑', text: T['delete'], danger: true, act: function () { remove(s); } }];
  }

  if (top) top.addEventListener('click', function (e) { e.stopPropagation(); if (shown) show(top, choices(shown)); });

  return {
    /* The conversation on screen; nothing said yet, nothing to manage. */
    showing: function (s) { shown = s || null; if (top) top.hidden = !s; },
    button: function (s) { return more(on.name(s), function () { return choices(s); }); },
    /* A project of the registry, for whoever may change it. */
    heading: function (slug, name) {
      var at = '/projects/api/' + encodeURIComponent(slug);
      return more(name, function () {
        return [
          { icon: '✎', text: T.rename, act: function () {
            rename(name, function (v) { return call(at + '/name', { name: v }); }); } },
          { icon: '✕', text: T.unlist, danger: true, act: function () {
            on.ask(say('unlist_q', name), T.unlist_text, T.unlist).then(function (yes) {
              if (yes) call(at, null, 'DELETE').then(on.refresh).catch(failed);
            }); } }];
      });
    },
    /* The deleted ones, folded at the end of the history. */
    deleted: function (list) {
      fetch('/chat/project/bin?space=' + encodeURIComponent(on.space), { credentials: 'same-origin' })
        .then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; })
        .then(function (d) {
          var old = list.querySelector('.pm-bin'); if (old) old.remove();
          if (!(d.deleted || []).length) return;
          var box = on.group('#deleted', T.bin, d.deleted.length, false);
          box.classList.add('pm-bin');
          d.deleted.forEach(function (p) {
            var row = el('div', 'pm-gone'), said = el('div');
            said.appendChild(el('b', '', p.name));
            said.appendChild(el('small', '', p.days === 1 ? T.left_one : T.left.replace('{n}', p.days)));
            var b = el('button', '', T.restore); b.type = 'button';
            b.setAttribute('aria-label', T.restore + ': ' + p.name);
            b.addEventListener('click', function () { b.disabled = true; putBack(p.conv, p.name); });
            row.appendChild(said); row.appendChild(b); box.lastChild.appendChild(row);
          });
          list.appendChild(box);
        });
    }
  };
};
