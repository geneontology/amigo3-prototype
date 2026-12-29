/* Sequence annotation: exact UniProtKB matches, or InterProScan placement for new sequences
   (PANTHER subfamily and TreeGrafter graft node), with PAN-GO / InterPro2GO terms and confidence.
   A run is a stored query (/sequences/q/{id}); its result is the twin at /api/queries/{id}/result.
   While searches run (at EMBL-EBI or on this server) the page re-reads the result every POLL_MS. */
const {esc, number, api, latestOnly} = AmigoCommon;
let POLL_MS = 10000;
let WHERE = 'at EMBL-EBI';  // Where new sequences are searched (the form's search_where).
const BASIS = {
  exact: 'identical UniProtKB protein',
  graft: 'grafted into the PANTHER tree',
  subfamily: 'PANTHER subfamily by HMM score',
  family: 'PANTHER family by HMM score',
  domain: 'InterPro domains only',
};
const STATE = {queued: 'queued', submitted: 'running', done: 'done', failed: 'failed'};
const METHOD = {interproscan: 'InterProScan', blast: 'BLAST against Swiss-Prot'};
const $ = id => document.getElementById(id);
// Three paths: human p53 (in UniProtKB, matched exactly); p53 with three substitutions (not in
// UniProtKB: InterProScan grafts it into PANTHER); GFP with four substitutions (no PANTHER family:
// InterPro domains only).
const EXAMPLE = `>sp|P04637|P53_HUMAN Cellular tumor antigen p53
MEEPQSDPSVEPPLSQETFSDLWKLLPENNVLSPLPSQAMDDLMLSPDDIEQWFTEDPGPDEAPRMPEAAPPVAPAPAAPTPAAPAPAPSWPLSSSVPSQKTYQGSYGFRLGFLHSGTAKSVTCTYSPALNKMFCQLAKTCPVQLWVDSTPPPGTRVRAMAIYKQSQHMTEVVRRCPHHERCSDSDGLAPPQHLIRVEGNLRVEYLDDRNTFRHSVVVPYEPPEVGSDCTTIHYNYMCNSSCMGGMNRRPILTIITLEDSSGNLLGRNSFEVRVCACPGRDRRTEEENLRKKGEPHHELPPGSTKRALPNNTSSSPQPKKKPLDGEYFTLQIRGRERFEMFRELNEALELKDAQAGKEPGGSRAHSSHLKSKKGQSTSRHKKLMFKTEGPDSD
>p53 variant (S6T V10I R181K; not in UniProtKB)
MEEPQTDPSIEPPLSQETFSDLWKLLPENNVLSPLPSQAMDDLMLSPDDIEQWFTEDPGPDEAPRMPEAAPPVAPAPAAPTPAAPAPAPSWPLSSSVPSQKTYQGSYGFRLGFLHSGTAKSVTCTYSPALNKMFCQLAKTCPVQLWVDSTPPPGTRVRAMAIYKQSQHMTEVVRRCPHHEKCSDSDGLAPPQHLIRVEGNLRVEYLDDRNTFRHSVVVPYEPPEVGSDCTTIHYNYMCNSSCMGGMNRRPILTIITLEDSSGNLLGRNSFEVRVCACPGRDRRTEEENLRKKGEPHHELPPGSTKRALPNNTSSSPQPKKKPLDGEYFTLQIRGRERFEMFRELNEALELKDAQAGKEPGGSRAHSSHLKSKKGQSTSRHKKLMFKTEGPDSD
>GFP variant (V61I S65A N159D I161L; not in UniProtKB)
MSKGEELFTGVVPILVELDGDVNGHKFSVSGEGEGDATYGKLTLKFICTTGKLPVPWPTLITTFAYGVQCFSRYPDHMKQHDFFKSAMPEGYVQERTIFFKDDGNYKTRAEVKFEGDTLVNRIELKGIDFKEDGNILGHKLEYNYNSHNVYIMADKQKDGLKVNFKIRHNIEDGSVQLADHYQQNTPIGDGPVLLPDNHYLSTQSALSKDPNEKRDHMVLLEFVTAAGITHGMDELYK`;
const ASPECTS = {F: 'Molecular function', P: 'Biological process', C: 'Cellular component'};
const DOMAIN_ROWS = ['family', 'domain', 'homologous_superfamily', 'repeat', 'conserved_site', 'active_site', 'binding_site', 'ptm'];
let result = null, timer = null, failures = 0;
// A failed re-read of a pending run is retried, waiting longer each time up to this long.
const MAX_RETRY_MS = 60000;

const queryId = () => (location.pathname.match(/^\/sequences\/q\/([a-z2-7]{20})$/) || [])[1];
const uniprot = accession => `https://www.uniprot.org/uniprotkb/${encodeURIComponent(accession)}/entry`;
const interpro = accession => `https://www.ebi.ac.uk/interpro/entry/InterPro/${encodeURIComponent(accession)}/`;
const familyHref = id => `/panther/${encodeURIComponent(id)}`;

function showError(message) {
  $('error').textContent = message;
  $('error').hidden = !message;
}

const submitting = latestOnly(), reading = latestOnly();

async function run(identifier, quiet = false) {
  const current = reading();
  clearTimeout(timer);
  showError('');
  if (!quiet) $('status').textContent = 'Looking up sequences in UniProt and InterPro…';
  $('annotate').disabled = true;
  try {
    const answer = await api(`/api/queries/${identifier}/result`);
    if (!current()) return;  // Another run was submitted meanwhile.
    result = answer;
    failures = 0;
    render();
    $('status').textContent = result.complete ? '' : progress();
    if (!result.complete) timer = setTimeout(() => run(identifier, true), POLL_MS);
  } catch (error) {
    if (!current()) return;
    if (quiet && result) {
      // A re-read of a pending run failed (e.g. the server restarted): keep what is shown and retry.
      failures += 1;
      const wait = Math.min(POLL_MS * 2 ** failures, MAX_RETRY_MS);
      $('status').textContent = `Could not reach the server (${error.message}); trying again in ${Math.round(wait / 1000)} s. The searches continue on the server.`;
      timer = setTimeout(() => run(identifier, true), wait);
    } else {
      $('status').textContent = '';
      showError(error.message);
    }
  } finally {
    if (current()) $('annotate').disabled = false;
  }
}

async function submit(event) {
  event.preventDefault();
  showError('');
  const current = submitting();
  try {
    const params = {fasta: $('fasta').value, ...($('blast').checked ? {blast: true} : {})};
    const record = await api('/api/queries', {kind: 'sequences', params});
    if (!current()) return;
    history.pushState(null, '', record.url);
    await run(record.id);
  } catch (error) {
    if (current()) showError(error.message);
  }
}

function progress() {
  const pending = result.sequences.filter(s => s.status === 'pending');
  return `Searching ${number(pending.length)} new sequence${pending.length === 1 ? '' : 's'} ${WHERE}. This page updates every ${Math.round(POLL_MS / 1000)} s; searches usually take a few minutes, and you can leave and come back to this link.`;
}

function render() {
  const {counts} = result;
  $('sequence-stats').innerHTML = [
    [counts.sequences, 'sequences'], [counts.matched, 'identical to UniProtKB'], [counts.predicted, 'predicted'],
    ...(counts.pending ? [[counts.pending, 'searching']] : []), [counts.with_terms, 'with GO terms'],
  ].map(([n, label]) => `<div><strong>${number(n)}</strong><span>${label}</span></div>`).join('');
  $('sequences').innerHTML = result.sequences.map(card).join('');
  const s = result.sources;
  $('sources').innerHTML = `UniProt release ${esc(s.uniprot_release || '—')} · PANTHER ${esc(s.panther_release || '—')} (PAINT node file in this build) · AmiGO build ${esc(result.build_id)}`
    + (s.pango ? '' : ' · <strong>This build has no PAN-GO terms; rebuild to add them.</strong>');
  $('json-link').href = `${location.pathname}?format=json`;
  $('tsv').href = `/api/queries/${queryId()}/terms.tsv`;
  $('build').textContent = 'Build ' + result.build_id;
  $('results').hidden = false;
  applyBroader();
}

function jobs(seq) {
  const items = Object.entries(seq.jobs).map(([method, job]) => `<li data-method="${esc(method)}">${esc(METHOD[method] || method)}: <strong>${esc(STATE[job.state] || job.state)}</strong>${job.external_id && job.external_id !== 'local' ? ` <span class="fine">${esc(job.external_id)}</span>` : ''}${job.error ? ` <span class="fine">${esc(job.error)}</span>` : ''}</li>`).join('');
  return items ? `<ul class="jobs">${items}</ul>` : '';
}

function card(seq, index) {
  const head = `<header><h2 id="seq-${index}">${esc(seq.label)}</h2><span class="fine">${number(seq.length)} aa · MD5 ${esc(seq.checksum)}</span>${seq.basis ? `<span class="basis basis-${esc(seq.basis)}">${esc(BASIS[seq.basis])}</span>` : ''}</header>`;
  const open = `<section class="sequence-card" data-status="${esc(seq.status)}" aria-labelledby="seq-${index}">${head}`;
  if (seq.status === 'error') return `${open}<p class="notice">${esc(seq.error)}</p></section>`;
  if (seq.status === 'pending') {
    return `${open}<p class="match">No identical protein in UniProtKB. Searching ${esc(WHERE)}…</p>${jobs(seq)}</section>`;
  }
  if (seq.status === 'no_match') {
    const why = seq.error ? `The search failed: ${esc(seq.error)}` : esc(result.methods.interproscan.reason || '');
    return `${open}<p class="notice">No identical protein in UniProtKB${seq.uniparc ? ` (UniParc ${esc(seq.uniparc)} has no active UniProtKB entry)` : ''}. ${why}</p>${jobs(seq)}</section>`;
  }
  if (seq.status === 'predicted') {
    return `${open}<p class="match">No identical protein in UniProtKB. Predicted from ${esc(seq.search || '')}.</p>
      ${family(seq.family)}${domains(seq)}${unintegrated(seq)}${terms(seq)}${homologs(seq)}${jobs(seq)}</section>`;
  }
  const lead = seq.entries[0];
  return `${open}
    <p class="match">Identical to <a href="${uniprot(lead.accession)}">UniProtKB ${esc(lead.accession)}</a> ${lead.reviewed ? '<span class="badge">reviewed</span>' : ''}
      ${esc(lead.protein)}${lead.organism ? ` · <em>${esc(lead.organism)}</em>` : ''}</p>
    ${seq.gene ? `<p class="match">Loaded gene: <a class="gene-link" href="/genes/${encodeURIComponent(seq.gene.id)}">${esc(seq.gene.symbol || seq.gene.id)}</a> ${esc(seq.gene.name || '')} · ${number(seq.gene.annotation_count)} annotations · <a href="/genes/${encodeURIComponent(seq.gene.id)}#evolution">Evolution</a></p>` : ''}
    ${family(seq.family)}
    ${domains(seq)}
    ${terms(seq)}
    ${entries(seq)}
    ${homologs(seq)}
  </section>`;
}

function family(f) {
  if (!f) return '<p class="family">No PANTHER family for this protein.</p>';
  const href = f.record_id ? `/families/${encodeURIComponent(f.record_id)}#tree` : familyHref(f.family_id);
  const sub = f.subfamily_id ? ` › <a href="${familyHref(f.subfamily_id)}">${esc(f.subfamily_id)}</a> ${esc(f.subfamily_name)}` : '';
  const node = f.graft_node
    ? `<p class="graft">Grafted at <a class="graft-link" href="${familyHref(f.graft_node.ptn)}">${esc(f.graft_node.ptn)}</a>${f.graft_node.leaf ? ` (beside leaf ${esc(f.graft_node.leaf)})` : ''} by TreeGrafter; its PAN-GO terms are the ones PANTHER assigns at that node.</p>`
    : (f.graft_point ? `<p class="graft fine">Graft point ${esc(f.graft_point)} is not in this build's PANTHER trees, so subfamily-wide terms are shown.</p>` : '');
  const score = f.score != null ? ` · HMM score ${esc(f.score)}, E-value ${esc(f.evalue)}` : '';
  return `<p class="family">PANTHER family: <a class="family-link" href="${href}">${esc(f.family_id)}</a> ${esc(f.family_name)}${sub} <span class="fine">(${esc(f.source)}${score})</span></p>${node}`;
}

function unintegrated(seq) {
  if (!seq.unintegrated?.length) return '';
  const items = seq.unintegrated.map(u => `<li>${esc(u.library)} ${esc(u.accession)} ${esc(u.name)} <span class="fine">${u.locations.map(l => `${l.start}–${l.end}`).join(', ')}</span></li>`).join('');
  return `<details class="entries"><summary>Signatures not in InterPro entries (${number(seq.unintegrated.length)})</summary><ul>${items}</ul></details>`;
}

function homologs(seq) {
  if (!seq.homologs) return '';
  if (!seq.homologs.length) return '<p class="fine">BLAST found no Swiss-Prot protein (E ≤ 1e-5).</p>';
  const rows = seq.homologs.map(h => `<tr><td><a href="${uniprot(h.accession)}">${esc(h.accession)}</a> ${esc(h.entry_name)}${h.gene_id ? ` · <a href="/genes/${encodeURIComponent(h.gene_id)}">loaded gene</a>` : ''}</td><td>${esc(h.description)} <em>${esc(h.organism)}</em></td><td>${esc(h.identity)}%</td><td>${h.query_coverage ?? ''}%</td><td>${esc(h.evalue)}</td></tr>`).join('');
  return `<h3>Nearest Swiss-Prot proteins <span class="fine">BLAST at EMBL-EBI, for context; no terms are transferred from them</span></h3>
    <div class="table-wrap"><table class="term-table homologs"><thead><tr><th>Protein</th><th>Description</th><th>Identity</th><th>Query coverage</th><th>E-value</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

// Overlapping hits go on separate lanes: each hit takes the first lane it does not overlap.
function lanes(hits) {
  const result = [];
  for (const h of [...hits].sort((a, b) => a[1].start - b[1].start)) {
    const lane = result.find(l => l.at(-1)[1].end < h[1].start);
    if (lane) lane.push(h); else result.push([h]);
  }
  return result;
}

function domains(seq) {
  if (!seq.domains.length) return '<p class="fine">No InterPro entries.</p>';
  const width = seq.length;
  const rows = DOMAIN_ROWS.map(type => [type, seq.domains.filter(d => d.type === type)]).filter(([, ds]) => ds.length);
  const other = seq.domains.filter(d => !DOMAIN_ROWS.includes(d.type));
  if (other.length) rows.push(['other', other]);
  const hit = (type, d, l) => `<a class="track-hit track-${esc(type)}" href="${interpro(d.accession)}" style="left:${(l.start - 1) / width * 100}%;width:${Math.max(0.5, (l.end - l.start + 1) / width * 100)}%" title="${esc(`${d.accession} ${d.name} (${l.start}–${l.end})`)}">${esc(d.name)}</a>`;
  const bars = rows.flatMap(([type, ds]) => lanes(ds.flatMap(d => d.locations.map(l => [d, l]))).map((lane, i) =>
    `<div class="track-row"><span class="track-label">${i ? '' : esc(type.replace(/_/g, ' '))}</span><div class="track">${lane.map(([d, l]) => hit(type, d, l)).join('')}</div></div>`)).join('');
  return `<details class="domains" open><summary>InterPro entries (${seq.domains.length})</summary><div class="tracks">${bars}<div class="track-row"><span class="track-label"></span><div class="track-axis"><span>1</span><span>${number(width)}</span></div></div></div></details>`;
}

function terms(seq) {
  if (!seq.terms.length) return '<p class="fine">No predicted GO terms.</p>';
  const rows = seq.terms.map(t => {
    const pango = !t.pango ? '' : t.pango.basis === 'graft'
      ? `<span class="pango" title="${esc(`PAN-GO term at graft node ${t.pango.node}`)}"><span class="meter"><span style="width:100%"></span></span>graft node</span>`
      : `<span class="pango" title="${esc(`${t.pango.nodes} of ${t.pango.of} tree nodes in ${t.pango.group}`)}"><span class="meter"><span style="width:${t.pango.nodes / t.pango.of * 100}%"></span></span>${t.pango.nodes === t.pango.of ? 'all nodes' : `${t.pango.nodes}/${t.pango.of} nodes`}</span>`;
    const ipr = t.interpro2go.map(a => `<a href="${interpro(a)}">${esc(a)}</a>`).join(', ');
    const label = t.known ? `<a href="/terms/${encodeURIComponent(t.id)}">${esc(t.label)}</a>` : `${esc(t.id)} <span class="fine">(not in this build's ontology)</span>`;
    return `<tr class="${t.broader ? 'broader' : ''}" data-term="${esc(t.id)}"><td>${label}<small>${esc(t.id)}${t.obsolete ? ' · obsolete' : ''}${t.broader ? ' · implied by a more specific term' : ''}</small></td><td>${esc(ASPECTS[t.aspect] || '')}</td><td>${pango}</td><td>${ipr}</td><td><span class="confidence confidence-${esc(t.confidence)}">${esc(t.confidence)}</span></td></tr>`;
  }).join('');
  const hidden = seq.terms.filter(t => t.broader).length;
  return `<h3>Predicted GO terms <span class="fine">${number(seq.terms.length)}${hidden ? `, ${number(hidden)} broader terms folded` : ''}</span></h3>
    <div class="table-wrap"><table class="term-table"><thead><tr><th>GO term</th><th>Aspect</th><th>PAN-GO <small>${esc(seq.family?.subfamily_id || seq.family?.family_id || '')}</small></th><th>InterPro2GO</th><th>Confidence</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="fine">PAN-GO terms come from PANTHER's TreeGrafter annotations: at the graft node for a grafted sequence, otherwise counted over the subfamily's tree nodes (a term at every node holds wherever in the subfamily a sequence is placed). Confidence is <strong>high</strong> at a graft node or at every node for an identical protein, <strong>medium</strong> for a subfamily assigned by HMM score or a term at only some nodes, and <strong>low</strong> for a domain's InterPro2GO term alone. <a href="/help/sequence-annotation#evidence-and-confidence">More</a>. These are electronic predictions, separate from this AmiGO build's annotations.</p>`;
}

function entries(seq) {
  const items = seq.entries.map(e => `<li><a href="${uniprot(e.accession)}">${esc(e.accession)}</a> ${esc(e.entry_name)} ${e.reviewed ? '<span class="badge">reviewed</span>' : ''} <em>${esc(e.organism)}</em>${e.gene_id ? ` · <a href="/genes/${encodeURIComponent(e.gene_id)}">loaded gene</a>` : ''}</li>`).join('');
  const more = seq.entry_total > seq.entries.length ? `<p class="fine">and ${number(seq.entry_total - seq.entries.length)} more in <a href="https://www.uniprot.org/uniparc/${encodeURIComponent(seq.uniparc)}/entry">UniParc ${esc(seq.uniparc)}</a></p>` : '';
  return `<details class="entries"><summary>Identical UniProtKB entries (${number(seq.entry_total)})</summary><ul>${items}</ul>${more}</details>`;
}

function applyBroader() {
  document.querySelector('.sequences-page').classList.toggle('show-broader', $('show-broader').checked);
}

async function upload(event) {
  const [file] = event.target.files;
  if (file) $('fasta').value = await file.text();
}

async function init() {
  const form = await api('/api/sequences');
  $('limits').textContent = `FASTA, or one bare sequence · up to ${form.limits.sequences} sequences, ${number(form.limits.residues_per_run)} residues`;
  $('build').textContent = 'Build ' + form.build_id;
  $('sequence-form').addEventListener('submit', submit);
  $('example').addEventListener('click', () => { $('fasta').value = EXAMPLE; });
  $('upload').addEventListener('change', upload);
  $('show-broader').addEventListener('change', applyBroader);
  POLL_MS = form.poll_seconds * 1000;
  WHERE = form.search_where;
  const ips = form.available.interproscan, blast = form.available.blast;
  $('blast').disabled = !blast.available;
  $('blast-label').title = blast.reason || '';
  $('search-note').textContent = ips.available
    ? `Sequences not in UniProtKB are searched with InterProScan ${WHERE}, which takes a few minutes.`
    : `Sequences not in UniProtKB are not searched on this server: ${ips.reason}.`;
  window.addEventListener('popstate', () => location.reload());
  const identifier = queryId();
  if (identifier) {
    const record = await api(`/api/queries/${identifier}`);
    $('fasta').value = record.params.sequences.map(s => `>${s.label}\n${s.sequence.match(/.{1,60}/g).join('\n')}`).join('\n');
    $('blast').checked = Boolean(record.params.blast);
    await run(identifier);
  }
}

init().catch(error => showError(error.message));
