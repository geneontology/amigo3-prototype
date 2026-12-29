/* In-app help: the repository docs (docs/*.md, README.md) and the featured examples. */
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const slug = decodeURIComponent(location.pathname.replace(/^\/help\/?/, '')).replace(/\/$/, '');

async function api(path) {
  const response = await fetch(path);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Help is unavailable');
  return result;
}

function contents(items, heading = 'On this page') {
  return `<strong>${esc(heading)}</strong>` + items.map(x => `<a href="#${esc(x.id)}" class="toc-level-${x.level || 2}">${esc(x.label)}</a>`).join('');
}

function show({eyebrow = 'Help', title, lead, source, toc, article}) {
  document.title = title + ' · AmiGO 3';
  $('#help-eyebrow').textContent = eyebrow;
  $('#help-title').textContent = title;
  $('#help-lead').hidden = !lead; $('#help-lead').innerHTML = lead || '';
  $('#help-source').innerHTML = source || '';
  $('#help-contents').innerHTML = toc;
  $('#help-article').innerHTML = article;
  $('#help-loading').hidden = true; $('#help-content').hidden = false;
  if (location.hash) {
    let id; try { id = decodeURIComponent(location.hash.slice(1)); } catch { id = ''; }
    document.getElementById(id)?.scrollIntoView();
  }
}

const sourceLine = page => `From <code>${esc(page.source)}</code> · <a href="${esc(page.source_url)}" rel="noopener noreferrer">View on GitHub ↗</a>`;
const allHelp = '<a class="help-back" href="/help">← All help</a>';

function groupLinks(data) {
  const counts = data.groups.map(g => [g, data.exemplars.filter(e => e.group === g.name).length]);
  return `<ul class="exemplar-groups">${counts.map(([g, n]) => `<li><a href="/help/exemplars#group-${esc(g.name)}">${esc(g.label)} <span>${n}</span></a></li>`).join('')}</ul>`;
}

async function indexPage() {
  const [page, examples] = await Promise.all([api('/api/help'), AmigoExemplars.load()]);
  const featured = examples ? `<section class="help-callout help-featured" aria-labelledby="featured-heading"><h2 id="featured-heading">Featured examples</h2><p>Good records to demonstrate each feature, checked against this build.</p>${groupLinks(examples)}</section>` : '';
  const guides = '<strong>Also</strong><a href="/help/exemplars">Featured examples</a><a href="/help/network-enrichment">Network enrichment guide</a><a href="/docs">API reference</a>';
  show({
    title: page.title, source: sourceLine(page),
    toc: contents(page.toc) + guides,
    article: featured + page.html,
  });
}

async function docPage() {
  const [page, examples] = await Promise.all([api('/api/help/' + encodeURIComponent(slug)), AmigoExemplars.load()]);
  const related = (examples?.exemplars || []).filter(e => e.docs.some(d => d.slug === slug));
  const tryIt = related.length ? `<aside class="help-callout help-try" aria-labelledby="try-heading"><h2 id="try-heading">Try it in this build</h2><ul>${related.map(AmigoExemplars.item).join('')}</ul></aside>` : '';
  show({
    title: page.title, source: sourceLine(page),
    toc: allHelp + contents([...(related.length ? [{id: 'try-heading', label: 'Try it in this build'}] : []), ...page.toc]),
    article: tryIt + page.html,
  });
}

async function exemplarsPage() {
  const data = await AmigoExemplars.load();
  if (!data) throw new Error('Featured examples are unavailable');
  const present = data.exemplars.filter(e => e.available).length;
  const sections = data.groups.map(g => {
    const cards = data.exemplars.filter(e => e.group === g.name).map(AmigoExemplars.card).join('');
    return `<section id="group-${esc(g.name)}"><h2>${esc(g.label)}</h2>${g.loaded ? '' : '<p class="fine">Not loaded in this build.</p>'}<div class="exemplar-cards">${cards}</div></section>`;
  }).join('');
  const wanted = data.wanted.length ? `<section id="wanted"><h2>Wanted</h2><p>Features still without a good example. <a href="${esc(data.edit_url)}" rel="noopener noreferrer">Add one ↗</a></p><ul>${data.wanted.map(w => `<li><strong>${esc(w.label)}:</strong> ${esc(w.want)}</li>`).join('')}</ul></section>` : '';
  show({
    title: 'Featured examples',
    lead: `Records, searches and views that show AmiGO 3's features off well, with what to look at once you are there. ${present} of ${data.exemplars.length} are present in snapshot <code>${esc(data.build_id)}</code>.`,
    source: `From <code>${esc(data.source)}</code> · <a href="${esc(data.source_url)}" rel="noopener noreferrer">View on GitHub ↗</a> · <a href="${esc(data.edit_url)}" rel="noopener noreferrer">Suggest an example ↗</a>`,
    toc: allHelp + contents([...data.groups.map(g => ({id: 'group-' + g.name, label: g.label})), ...(wanted ? [{id: 'wanted', label: 'Wanted'}] : [])], 'Examples'),
    article: sections + wanted,
  });
}

(async () => {
  try {
    await (slug === '' ? indexPage() : slug === 'exemplars' ? exemplarsPage() : docPage());
    const examples = await AmigoExemplars.load();
    if (examples) $('#build').textContent = 'Snapshot ' + examples.build_id;
  } catch (e) {
    $('#help-loading').hidden = true; $('#help-error').hidden = false;
    $('#help-error').innerHTML = `${esc(e.message)}. <a href="/help">All help pages</a>`;
  }
})();
