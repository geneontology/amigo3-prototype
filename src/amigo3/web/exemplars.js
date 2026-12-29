/* Featured examples from docs/exemplars.yaml, shared by help, search and record pages. */
window.AmigoExemplars = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let request;
  // One request per page; a failure leaves each page's static content in place.
  const load = () => request ??= fetch('/api/exemplars').then(r => r.ok ? r.json() : null).catch(() => null);
  const anchor = e => 'ex-' + String(e.id || e.title).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  const modified = event => event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0;

  const identifier = e => e.id && e.id !== e.label ? ` <span class="mono">${esc(e.id)}</span>` : '';
  const missing = e => e.available ? '' : ` <span class="exemplar-missing">${esc(e.missing_reason)}</span>`;
  const target = e => `<a href="${esc(e.href)}">${esc(e.label)}</a>${identifier(e)}${missing(e)}`;

  /** A full card, for the featured examples page. */
  function card(e) {
    const docs = e.docs.length ? `<p class="exemplar-docs">Explained in ${e.docs.map(d => `<a href="${esc(d.href)}">${esc(d.title)}</a>`).join(', ')}</p>` : '';
    return `<article class="exemplar-card${e.available ? '' : ' is-missing'}" id="${esc(anchor(e))}">
      <h3><a href="${esc(e.href)}">${esc(e.title)}</a></h3>
      <p class="exemplar-target">${target(e)}</p>
      ${e.why_html ? `<p>${e.why_html}</p>` : ''}
      ${e.look_at_html ? `<p class="exemplar-look"><strong>Look at:</strong> ${e.look_at_html}</p>` : ''}
      ${docs}
    </article>`;
  }

  /** A compact list item, for help pages that explain the feature. */
  function item(e) {
    return `<li${e.available ? '' : ' class="is-missing"'}><a href="${esc(e.href)}">${esc(e.title)}</a>: ${esc(e.label)}${identifier(e)}${missing(e)} <a class="exemplar-why" href="/help/exemplars#${esc(anchor(e))}">Why?</a></li>`;
  }

  /** The search page's "Try" row: the first available examples of the open collection. */
  async function tryRow(el, collection, onSearch) {
    const data = await load();
    if (!data || !el) return;
    const shown = data.exemplars.filter(e => e.collection === collection && e.available && e.kind !== 'view').slice(0, 4);
    el.replaceChildren('Try');
    for (const e of shown) {
      const link = document.createElement('a');
      link.href = e.href; link.textContent = e.label; link.title = e.title;
      if (e.kind === 'search' && onSearch) link.addEventListener('click', event => {
        if (modified(event)) return;
        event.preventDefault(); onSearch(e.href);
      });
      el.append(link);
    }
    const more = document.createElement('a');
    more.className = 'examples-more';
    more.href = '/help/exemplars' + (shown.length ? '#group-' + collection : '');
    more.textContent = shown.length ? 'More examples →' : 'Featured examples →';
    el.append(more);
  }

  /** On a featured record's page: what it shows and where to look. */
  async function note(el, collection, id) {
    const data = await load();
    const e = data?.exemplars.find(x => x.collection === collection && x.id === id);
    if (!e || !el) return;
    el.innerHTML = `<span class="exemplar-note-label">Featured example</span> <strong>${esc(e.title)}</strong>${e.look_at_html ? `<span class="exemplar-note-look">Look at: ${e.look_at_html}</span>` : ''}<a href="/help/exemplars#${esc(anchor(e))}">Why this example?</a>`;
    el.hidden = false;
  }

  return {load, anchor, card, item, tryRow, note};
})();
