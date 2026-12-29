/* The view profile this page was served with, and the header control that changes it.
   The server prepends AMIGO_PROFILE (see /profile.js and docs/profiles.md). Views only
   hide things; access is decided by login. */
window.AmigoProfile = (() => {
  const view = typeof AMIGO_PROFILE === 'object' ? AMIGO_PROFILE : null;
  const hidden = Object.fromEntries(Object.entries(view?.hidden || {}).map(([kind, names]) => [kind, new Set(names)]));
  const COOKIE = 'amigo3_profile';
  const valid = /^[+-]?[a-z][a-z0-9_]*(?:[+-][a-z][a-z0-9_]*)*$/;

  // Without a profile (e.g. a page outside the app), everything is shown.
  const has = feature => !view || view.features.includes(feature);
  const shows = (kind, name) => !hidden[kind]?.has(name);

  function reload() {
    const url = new URL(location.href);
    url.searchParams.delete('profile');  // A link's ?profile= would otherwise win again.
    location.assign(url);
  }
  function choose(expression) {
    if (!valid.test(expression)) return;
    // Not a credential: readable by scripts, and validated again by the server.
    document.cookie = `${COOKIE}=${expression}; Path=/; Max-Age=31536000; SameSite=Lax${location.protocol === 'https:' ? '; Secure' : ''}`;
    reload();
  }
  function reset() {
    document.cookie = `${COOKIE}=; Path=/; Max-Age=0; SameSite=Lax`;
    reload();
  }

  function picker() {
    const nav = document.querySelector('.site-nav');
    if (!view || !nav) return;
    const {profiles, features} = view.choices;
    const base = profiles.find(p => view.id === p.id || view.id.startsWith(p.id + '+') || view.id.startsWith(p.id + '-')) || profiles[0];
    const text = (tag, value, className) => { const el = document.createElement(tag); el.textContent = value; if (className) el.className = className; return el; };
    const option = (type, name, value, checked, label, description) => {
      const row = document.createElement('label'); row.className = 'profile-option';
      const input = document.createElement('input'); input.type = type; input.name = name; input.value = value; input.checked = checked;
      const body = document.createElement('span'); body.append(text('strong', label));
      if (description) body.append(text('small', description));
      row.append(input, body);
      return row;
    };

    const details = document.createElement('details'); details.className = 'profile-picker';
    const summary = document.createElement('summary');
    summary.setAttribute('aria-label', `View: ${view.label}. Change what this site shows`);
    summary.append(text('span', 'View', 'profile-kicker'), text('span', view.label, 'profile-chip'));
    summary.lastChild.dataset.profile = base.id;
    const menu = document.createElement('div'); menu.className = 'profile-menu';

    const presets = document.createElement('fieldset'); presets.append(text('legend', 'View'));
    for (const p of profiles) presets.append(option('radio', 'amigo-profile', p.id, p.id === view.id, p.label, p.description));
    presets.onchange = event => choose(event.target.value);

    const custom = document.createElement('fieldset'); custom.append(text('legend', 'Show'));
    for (const f of features) custom.append(option('checkbox', 'amigo-feature', f.id, has(f.id), f.label, f.description));
    custom.onchange = () => {
      const on = new Set([...custom.querySelectorAll('input:checked')].map(input => input.value));
      const start = new Set(base.features);
      const added = features.filter(f => on.has(f.id) && !start.has(f.id)).map(f => '+' + f.id);
      const removed = features.filter(f => !on.has(f.id) && start.has(f.id)).map(f => '-' + f.id);
      choose(base.id + added.join('') + removed.join(''));  // The server names known combinations.
    };

    // Users choose freely; the server only says where a new visitor (or account) starts.
    const origin = {account: 'with your account', default: 'on this site'}[view.default_source];
    const isDefault = view.id === view.default;
    const note = text('p', isDefault ? `This is where you start ${origin}. Changes are remembered in this browser.` : `Remembered in this browser. You start in ${view.default_label}.`, 'profile-note');
    menu.append(presets, custom, note);
    if (!isDefault) {
      const back = text('button', `Back to ${view.default_label}`); back.type = 'button'; back.className = 'text-button';
      back.onclick = reset;
      menu.append(back);
    }
    menu.append(text('p', 'Views change what pages show, not what you can access.', 'profile-note'));
    details.append(summary, menu);
    document.addEventListener('click', event => { if (details.open && !details.contains(event.target)) details.open = false; });
    details.addEventListener('keydown', event => { if (event.key === 'Escape') { details.open = false; summary.focus(); } });
    nav.append(details);
  }
  picker();
  return {view, has, shows, choose, reset};
})();
