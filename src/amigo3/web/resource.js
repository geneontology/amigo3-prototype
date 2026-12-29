const $ = s => document.querySelector(s);
const {esc, number, api, latestOnly} = AmigoCommon;
const humanize = s => String(s || '').replaceAll('_',' ');
const titles = {cell_types:'Cell type',chemicals:'Chemical',reactions:'Reaction',terms:'Ontology term',gocams:'GO-CAM',modules:'Module',families:'PANTHER family',rules:'Rule / mapping',go_rules:'GO rule'};
const collection = location.pathname.split('/')[1];
let data, record, labels={}, geneLinks={}, loadedSpecies=[], relatedTabs=[], ontologyViewer;
function url(type,id) { return '/'+type+'/'+encodeURIComponent(id); }
function browse(type,field,value) {
  return '/?'+new URLSearchParams({collection:type,filters:JSON.stringify([{id:'context',field,values:[value]}])});
}
function ref(id,label) {
  if(!id) return '—';
  id=String(id);label=label || labels[id] || id;
  const text=esc(label);
  if(id.startsWith('RULE:')) return `<a href="${url('rules',id)}">${text}</a>`;
  if(id.startsWith('PROJECT:')) return `<a href="${url('projects',id)}">${text}</a>`;
  if(id.startsWith('REPORT:')) return `<a href="${url('reports',id)}">${text}</a>`;
  if(id.startsWith('GO:')) return `<a href="${url('terms',id)}">${text}</a>${label!==id?' <small class="mono muted">'+esc(id)+'</small>':''}`;
  if(id.startsWith('MODULE:')) return `<a href="${url('modules',id)}">${text}</a>`;
  if(id.startsWith('gomodel:')) {
    const [model,activity]=id.split('/');
    const kind=data?.documents?.model?.molecules?.some(m=>m.id===id)?'molecule':'activity';
    return `<a href="${url('gocams',model)}${activity?'#'+kind+'-'+encodeURIComponent(id):''}">${text}</a>`;
  }
  if(id.startsWith('PANTHER:PTHR')) {
    const parent=id.split(':').slice(0,2).join(':');
    return `<a href="${url('families',parent)}${id!==parent?'#subfamilies':''}">${text}</a>`;
  }
  if(geneLinks[id]?.length) return geneLinks[id].map(g=>`<a href="${url('genes',g.id)}">${text} <small>(${esc(g.symbol)})</small></a>`).join(' / ');
  if(id.startsWith('UniProtKB:')) return `<a href="https://www.uniprot.org/uniprotkb/${encodeURIComponent(id.slice(10))}" target="_blank" rel="noopener">${text} ↗</a>`;
  if(/^(RO|BFO):/.test(id)) return `<a href="https://purl.obolibrary.org/obo/${encodeURIComponent(id.replace(':','_'))}" target="_blank" rel="noopener">${text} ↗</a>`;
  if(id.startsWith('InterPro:')) return `<a href="https://www.ebi.ac.uk/interpro/entry/InterPro/${encodeURIComponent(id.split(':')[1])}" target="_blank" rel="noopener">${text} ↗</a>`;
  if(id.startsWith('Pfam:')) return `<a href="https://www.ebi.ac.uk/interpro/entry/pfam/${encodeURIComponent(id.split(':')[1])}" target="_blank" rel="noopener">${text} ↗</a>`;
  if(id.startsWith('RHEA:')) return `<a href="https://www.rhea-db.org/rhea/${encodeURIComponent(id.split(':')[1])}" target="_blank" rel="noopener">${text} ↗</a>`;
  if(id.startsWith('CL:')) return `<a href="${url('cell_types',id)}">${text}</a>`;
  if(/^(CHEBI|GENERIC|POLYMER):/.test(id)) return `<a href="${url('chemicals',id)}">${text}</a>`;
  if(id.startsWith('NCBITaxon:')) return `<a href="https://www.ncbi.nlm.nih.gov/Taxonomy/Browser/wwwtax.cgi?id=${encodeURIComponent(id.slice(10))}" target="_blank" rel="noopener">${text} ↗</a>${label!==id?' <small class="mono muted">'+esc(id)+'</small>':''}`;
  if(id.startsWith('PMID:')) return `<a href="https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(id.slice(5))}/" target="_blank" rel="noopener">${text} ↗</a>`;
  return `<span>${text}</span>`;
}
function tree(value) {
  if(value===null || value===undefined || value==='') return '<span class="muted">—</span>';
  if(Array.isArray(value)) return value.length?'<ul class="structured-list">'+value.map(v=>'<li>'+tree(v)+'</li>').join('')+'</ul>':'<span class="muted">None recorded</span>';
  if(typeof value==='object' && value.id && Object.keys(value).every(k=>['id','label'].includes(k))) return ref(value.id,value.label);
  if(typeof value==='object' && value.term?.id && (value.preferred_term || value.description)) {
    const {preferred_term,term,description,...rest}=value;
    return `<div class="descriptor">${preferred_term?'<strong>'+esc(preferred_term)+'</strong>':''}<div>${ref(term.id,term.label)}</div>${description?'<p>'+esc(description)+'</p>':''}${Object.keys(rest).length?tree(rest):''}</div>`;
  }
  if(typeof value==='object') return '<dl class="structured">'+Object.entries(value).map(([k,v])=>`<dt>${esc(humanize(k))}</dt><dd>${k==='supporting_text'?'<blockquote>'+esc(v)+'</blockquote>':k==='template'&&typeof v==='string'?ref('MODULE:'+v.replace(/^MODULE:|^modules\//,'').replace(/\.yaml$/,'').split('#')[0],v):tree(v)}</dd>`).join('')+'</dl>';
  if(typeof value==='string' && /^(CL:|CHEBI:|GENERIC:|POLYMER:|GO:|PANTHER:PTHR|MODULE:|gomodel:|UniProtKB:|PMID:)[^\s]+$/.test(value)) return ref(value);
  return `<span class="preserve-lines">${esc(value)}</span>`;
}
function table(headers,rows) { return rows.length?`<div class="table-scroll"><table class="record-table"><thead><tr>${headers.map(x=>'<th scope="col">'+esc(x)+'</th>').join('')}</tr></thead><tbody>${rows.map(r=>'<tr>'+r.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`:'<p class="section-note">None recorded in this snapshot.</p>'; }
function section(id,title,html) { return `<section class="gene-section" id="${id}"><h2>${esc(title)}</h2>${html}</section>`; }
// Keep section IDs as permanent deep links, even when several sections share a tab.
function resourceTabs() {
  const common=[...relatedTabs,...(collection==='terms'?[['metadata','Metadata']]:[]),['sources','Sources',['terms','chemicals','cell_types','reactions'].includes(collection)?1:(data.sources || []).length,['sources','structure-source','mapping-fields','rule-record','mapping-set']]];
  const module=data.documents?.module, family=data.documents;
  const subfamilies=document.querySelectorAll('#subfamilies tbody tr').length;
  const groups={
    cell_types:[['overview','Overview'],['go-patterns','GO terms',data.patterns?.exact?.total],['differentiation','Differentiation',data.differentiations?.exact?.total],['ontology','Ontology',data.parents?.length+data.children?.length]],
    chemicals:[['overview','Overview',undefined,['overview','index-status']],['go-patterns','GO terms',data.patterns?.exact?.total],['reactions','Reactions',data.reactions?.total],['chemical-ontology','Ontology',(data.chebi?.parents.length || 0)+(data.chebi?.children.length || 0)]],
    reactions:[['overview','Overview'],['go-terms','GO terms',record.associations?.length],['neighbors','Neighbors',data.neighbors?.total],['annotations','Annotations',(data.annotations || []).reduce((n,a)=>n+a.annotation_count,0)],['classification','Classification'],['pathways','Pathways',Object.values(data.pathways || {}).reduce((n,g)=>n+g.total,0)]],
    terms:[['overview','Overview'],['ontology','Ontology',data.parents?.length+data.children?.length],['annotations','Annotations',data.counts?.annotation_count]],
    gocams:[['graph','Pathway'],['activities','Activities',record.activity_count,['activities','connections','molecules']],['review','Review',data.documents?.review?.activity_reviews?.length,undefined,!data.documents?.review],['neighbors','Neighboring models'],['overview','Overview']],
    modules:[['structure','Structure',record.node_count],['satisfiability','Species satisfiability'],['dynamics','Dynamics'],['overview','Overview'],['evidence','Evidence',undefined,undefined,![module?.evidence,module?.references,module?.knowledge_gaps].some(value=>value && (typeof value!=='object' || Object.keys(value).length))]],
    families:[['tree','Tree',record.tree_leaf_count,undefined,!record.has_tree],['members','Members',record.member_count,undefined,!familyCached()],['subfamilies','Subfamilies',subfamilies,undefined,!subfamilies],['assessments','Review',undefined,undefined,!family?.review],['paint','Ancestral annotations',family?.paint?.length,undefined,!family?.paint?.length],['overview','Overview']],
    go_rules:[['overview','Overview'],['violations','Violations',record.violation_count,['violations','violation-sample'],!record.is_checked],['check','AmiGO check'],['upstream','go-site source']],
    rules:[['mapping','Mapping',undefined,['mapping','interpretation']],['conditions','Conditions & conclusions',undefined,['conditions','conclusions']],['review','Review'],['overview','Overview'],['terms','GO terms',record.term_ids?.length]],
  }[collection];
  const tabs=[];
  for(const [id,title,count,ids=[id],omit=false] of [...groups,...common]) {
    const contents=ids.map(id=>document.getElementById(id)).filter(Boolean);
    if(omit) {contents.forEach(element=>element.remove());continue;}
    if(!contents.length) continue;
    const panel=document.createElement('div');
    panel.id='panel-'+id;panel.hidden=true;
    $('#resource-body').append(panel);panel.append(...contents);
    tabs.push({id,label:title,count,panel});
  }
  return tabs;
}
function disclosures(value,label='Evidence & complete record') { return `<details class="record-details"><summary>${esc(label)}</summary>${tree(value)}</details>`; }
function inlineTermValues(values,links=false) {
  if(!values?.length)return '<span class="muted">None recorded</span>';
  return '<ul class="term-values">'+values.map(value=>`<li>${links?ref(value):esc(value)}</li>`).join('')+'</ul>';
}
function mappingPredicate(mapping) {
  const id=mapping.predicate_id || '';
  const labels={'skos:exactMatch':'Exact match','skos:closeMatch':'Close match','skos:broadMatch':'Broad match','skos:narrowMatch':'Narrow match','skos:relatedMatch':'Related match'};
  const key=id.replace('http://www.w3.org/2004/02/skos/core#','skos:');
  const label=labels[key] || mapping.predicate_label;
  const modifier=mapping.predicate_modifier;
  return `<div class="mapping-predicate">${modifier?`<strong class="mapping-modifier">${esc(modifier.toLowerCase()==='not'?'NOT':modifier)}</strong> `:''}${label?`<strong>${esc(label)}</strong>`:''}<code>${esc(id || 'Not recorded')}</code></div>`;
}
function mappingEndpoint(mapping,side) {
  const id=mapping[side+'_id'],label=mapping[side+'_label'];
  if(id==='sssom:NoTermFound')return '<strong>No term found</strong>';
  if(!id)return esc(label || 'Not recorded');
  return ref(id,label)+(label && label!==id && !id.startsWith('GO:')?`<small class="mono mapping-id">${esc(id)}</small>`:'');
}
function relatedRules(items) {
  const mappings=items.filter(item=>item.kind==='SSSOM mapping');
  const rules=items.filter(item=>item.kind!=='SSSOM mapping');
  let html='';
  if(mappings.length)html+='<h3>SSSOM mappings</h3><div class="mapping-table">'+table(['Subject','Predicate','Object','Record'],mappings.map(item=>[
    mappingEndpoint(item,'subject'),mappingPredicate(item),mappingEndpoint(item,'object'),
    `<a href="${url('rules',item.id)}">Mapping details →</a><small class="mapping-id">${esc(item.rule_source || '')}</small>`
  ]))+'</div>';
  if(rules.length)html+='<h3>Rules & other mappings</h3><ul>'+rules.map(item=>`<li>${ref(item.id,item.label)} <small class="muted">${esc(item.kind)}</small>${item.predicate_id?mappingPredicate(item):''}</li>`).join('')+'</ul>';
  return html;
}
function related() {
  const names={gocams:'GO-CAMs',modules:'Modules',families:'Families',reports:'Reports',projects:'Projects',rules:'Rules & mappings'};
  return [
    ['related-pathways','Pathways',['gocams','modules']],
    ['related-evolution','Evolution',['families']],
    ['related-reports','Reports',['reports']],
    ['related-projects','Projects',['projects']],
    ['related-rules','Rules & mappings',['rules']]
  ].map(([id,label,collections])=>{
    const groups=collections.filter(type=>data.related?.[type]?.total && AmigoProfile.shows('collections',type));
    if(!groups.length)return '';
    relatedTabs.push([id,label,groups.reduce((total,type)=>total+data.related[type].total,0)]);
    return section(id,label,groups.map(type=>{
      const group=data.related[type];
      return `${type==='rules'?relatedRules(group.items):`<h3>${esc(names[type])} (${number(group.total)})</h3><ul>${group.items.map(item=>`<li>${ref(item.id,item.label)}</li>`).join('')}</ul>`}${group.total>group.items.length?`<a href="${esc(browse(type,group.field,group.value))}">Browse all ${number(group.total)} →</a>`:''}`;
    }).join(''));
  }).join('');
}
function sources() {
  return section('sources','Source snapshots',(data.sources || []).map(s=>`<article class="review-source"><h3>${esc(humanize(s.role))}</h3><p>${esc(s.path)}</p><p class="checksum">SHA-256: ${esc(s.sha256)}</p><a href="/api/snapshots/${encodeURIComponent(s.sha256)}" target="_blank" rel="noopener">Open original source ↗</a></article>`).join(''));
}
function structureFigure(chemical, coefficient='') {
  const structure=chemical.structure;
  return `<figure class="chemical-figure">${coefficient?'<span class="structure-coefficient">'+esc(coefficient)+'</span>':''}${structure?`<button class="structure-expand" data-structure="${esc(structure.url)}" data-label="${esc(chemical.label)}" aria-label="Expand structure of ${esc(chemical.label)}"><img src="${esc(structure.url)}" alt="2D structure of ${esc(chemical.label)}" loading="lazy"></button>`:'<div class="structure-unavailable">No structure in this snapshot</div>'}<figcaption>${esc(chemical.label)}<small>${esc(chemical.id)}</small></figcaption></figure>`;
}
function structureDialog() {
  const dialog=document.createElement('dialog');dialog.className='structure-dialog';
  dialog.innerHTML='<form method="dialog"><button aria-label="Close structure">Close ×</button></form><h2></h2><div class="structure-full"><img alt=""></div><a target="_blank" rel="noopener">Open SVG ↗</a>';
  document.body.append(dialog);
  document.querySelectorAll('[data-structure]').forEach(button=>button.onclick=()=>{
    const img=dialog.querySelector('img');img.src=button.dataset.structure;img.alt='2D structure of '+button.dataset.label;
    dialog.querySelector('h2').textContent=button.dataset.label;dialog.querySelector('a').href=button.dataset.structure;dialog.showModal();
  });
  dialog.addEventListener('click',e=>{if(e.target===dialog)dialog.close();});
}
function differentiationCards() {
  if(!data.differentiations?.length)return '';
  return '<div class="term-differentiation"><h2>Cell differentiation</h2>'+data.differentiations.map(d=>{
    const source=data.differentiation_sources?.[d.source_id];
    return `<article class="differentiation-card" id="differentiation-${esc(d.id)}"><span class="capability-label">Results in acquisition of features of</span><h3>${ref(d.target_cell_type.id,d.target_cell_type.label)}</h3><p class="mono">${esc(d.target_cell_type.id)}</p><details class="reaction-provenance"><summary>Ontology source</summary><p>${source?'<a href="'+esc(source.url)+'">GO-plus snapshot</a>':esc(d.source_id)} · ${esc(d.predicate)}</p><p class="checksum">SHA-256: ${esc(d.source_sha256)}</p><p>${d.axiom_kinds.map(humanize).map(esc).join(' · ')}</p></details></article>`;
  }).join('')+'</div>';
}
// --- GO term patterns: biology.yaml's pattern classes applied to GO-plus logical definitions ---
let patternClasses=null;
async function loadPatternClasses() {
  if(!patternClasses) patternClasses=Object.fromEntries((await api('/api/patterns')).classes.map(c=>[c.name,c]));
  return patternClasses;
}
const patternTitle=name=>patternClasses?.[name]?.title || String(name).replace(/([a-z])([A-Z])/g,'$1 $2');
const slotVerbs={reaction:'catalyzes',direction:'direction'};
function named(f) {
  if(!String(f.id).includes(':')) return esc(f.label || f.id);
  if(f.id.startsWith('RHEA:')) return `<a href="${url('reactions',f.id)}">${esc(f.label && f.label!==f.id?f.label:f.id)}</a> <small class="mono muted">${esc(f.id)}</small>`;
  if(/^(UBERON|PR|PO|SO|NCBITaxon):/.test(f.id)) return `<a href="https://purl.obolibrary.org/obo/${encodeURIComponent(f.id.replace(':','_'))}" target="_blank" rel="noopener">${esc(f.label || f.id)} ↗</a> <small class="mono muted">${esc(f.id)}</small>`;
  return ref(f.id,f.label)+(f.id.startsWith('GO:') || f.label===f.id?'':` <small class="mono muted">${esc(f.id)}</small>`);
}
// Genus "that" differentiae, in the relations' own words: one generic rendering for every class.
function patternSentence(p,specs) {
  const genera=p.slots.genus || [];
  const order=[...Object.keys(specs || {}),...Object.keys(p.slots)].filter((slot,i,all)=>slot!=='genus' && p.slots[slot] && all.indexOf(slot)===i);
  const clauses=order.map(slot=>[slot,p.slots[slot]]).map(([slot,values])=>{
    const spec=specs?.[slot] || {};
    return `<span class="pattern-clause"><span class="pattern-relation"${spec.relation?` title="${esc(spec.relation)}"`:''}>${esc(spec.relation_label || slotVerbs[slot] || humanize(slot))}</span> ${values.map(named).join(' <span class="pattern-and">and</span> ')}</span>`;
  });
  return `${genera.map(named).join(' <span class="pattern-and">and</span> ')} <span class="pattern-that">that</span> ${clauses.join('<span class="pattern-and">, </span>')}`;
}
function patternCard(p) {
  const source=p.source_kind==='reaction_association'?'GO–reaction associations':'GO-plus logical definition';
  const assertions=p.assertions?.length?table(['Asserted Rhea ID','Direction','Predicate','Source'],p.assertions.map(a=>[ref(a.rhea_id),esc(directionLabel(a.direction)),esc(a.predicate),a.rule_id?ref(a.rule_id):`${esc(a.source_id)}${a.source_sha256?`<br><small class="checksum">SHA-256: ${esc(a.source_sha256)}</small>`:''}`])):'';
  const unmapped=p.unmapped.length?`<p class="section-note">Also asserted, not claimed by a slot of this class: ${p.unmapped.map(u=>`${esc(u.relation_label)} ${named(u)}`).join('; ')}</p>`:'';
  const nested=(p.nested || []).map(n=>`<div class="pattern-nested">${AmigoGlyphs.svg(n.glyph,{size:28,label:n.title})}<div><span class="capability-label">${ref(n.go_term_id,n.label)} is itself a <strong>${esc(n.title)}</strong></span><p class="pattern-sentence">${patternSentence(n,n.slot_specs)}</p></div></div>`).join('');
  return `<article class="pattern-card" id="pattern-${esc(p.id)}"><div class="reaction-heading"><span class="capability-label pattern-lineage">${p.lineage_titles.map(esc).join(' › ')}</span><a class="pattern-badge" href="${esc(browse('terms','pattern_lineage',p.pattern_type))}" title="Browse every ${esc(p.title)} term">${AmigoGlyphs.svg(p.glyph,{size:18})}${esc(p.title)}</a></div><div class="pattern-body">${AmigoGlyphs.svg(p.glyph,{size:52,label:p.title,className:'pattern-glyph-large'})}<div class="pattern-text"><p class="pattern-sentence">${patternSentence(p,p.slot_specs)}</p>${nested}</div></div>${unmapped}<details class="reaction-provenance"><summary>Pattern class &amp; source</summary><p>${esc(p.description)}</p>${assertions || `<p>${esc(source)} · <span class="mono">${esc(p.source_id)}</span></p><p class="checksum">SHA-256: ${esc(p.source_sha256)}</p>`}<p><a href="${esc(browse('terms','pattern_lineage',p.pattern_type))}">Every ${esc(p.title)} term →</a> · <a href="/api/patterns">Pattern classes and coverage</a></p></details></article>`;
}
function definitionCards() {
  const defs=data.definition || [];
  if(!defs.length) return '';
  // Earlier differentiation anchors (#differentiation-GO:…/differentiation/CL:…) still land here.
  const anchors=(data.differentiations || []).map(d=>`<span class="anchor" id="differentiation-${esc(d.id)}"></span>`).join('');
  return `<div class="term-definition" id="definition-patterns"><h2>Logical definition</h2>${anchors}${defs.map(patternCard).join('')}</div>`;
}
function patternSection(noun) {
  const c=data.patterns;
  if(!c) return '';
  return section('go-patterns','GO terms about this '+noun,`<p class="section-note">GO terms whose own logical definition names this ${esc(noun)}, grouped by pattern class. <em>Including subtypes</em> adds terms that name a more specific ${esc(noun)}${collection==='chemicals'?' (ChEBI is_a, across conjugate acid/base and zwitterion forms)':' (Cell Ontology is_a)'}. Regulation terms reach it through the term they regulate.</p><div class="pattern-controls" role="radiogroup" aria-label="Which terms"><label><input type="radio" name="pattern-scope" value="exact" checked> This ${esc(noun)} (${number(c.exact.total)})</label><label><input type="radio" name="pattern-scope" value="subtypes"> Including subtypes (${number(c.subtypes.total)})</label></div><div class="pattern-chips" id="pattern-chips" role="group" aria-label="Pattern classes"></div><p id="pattern-status" role="status"></p><div id="pattern-results"></div><div class="pagination"><button id="pattern-prev" disabled>← Previous</button><span id="pattern-page"></span><button id="pattern-next" disabled>Next →</button></div><p><a id="pattern-browse" href="#">Open these GO terms in search →</a></p>`);
}
const patternState={scope:'exact',type:'',cursors:[null],next:null}, loadingPatterns=latestOnly();
// `cursors` lead to the page to show; they replace the shown page's only once its rows are here.
async function loadPatterns(cursors=[null]) {
  const status=$('#pattern-status');status.textContent='Loading GO terms…';
  // Only the latest selection may draw: an older, slower response is dropped.
  const current=loadingPatterns();
  try {
    await loadPatternClasses();
    const scope=data.patterns[patternState.scope];
    const filters=[{id:'entity',field:scope.field,values:[scope.value]}];
    if(patternState.type) filters.push({id:'type',field:'pattern_lineage',values:[patternState.type]});
    const result=await api('/api/query',{collection:'term_patterns',view:data.build_id,filters,facets:{lineage:{field:'pattern_lineage',limit:100,exclude_filters:patternState.type?['type']:[]}},sort:[{field:'label'}],page:{size:25,cursor:cursors.at(-1)}});
    if(!current()) return;
    const counts=Object.fromEntries(result.facets.lineage.buckets.map(b=>[b.value,b.count]));
    const chip=(name,label,count,depth=0)=>`<button type="button" class="pattern-chip depth-${depth}" data-pattern="${esc(name)}" aria-pressed="${patternState.type===name}">${AmigoGlyphs.svg(patternClasses[name]?.glyph,{size:16})}${esc(label)} <span>${number(count)}</span></button>`;
    $('#pattern-chips').innerHTML=chip('','All',scope.total)+Object.values(patternClasses).filter(c=>counts[c.name]).map(c=>chip(c.name,c.title,counts[c.name],c.lineage.length-1)).join('');
    document.querySelectorAll('[data-pattern]').forEach(b=>b.onclick=()=>{patternState.type=b.dataset.pattern;loadPatterns();});
    status.textContent=`${number(result.total)} GO ${result.total===1?'term pattern':'term patterns'}`;
    $('#pattern-results').innerHTML=table(['GO term','Pattern','Definition'],result.hits.map(row=>{
      const p={...row,...JSON.parse(row.slots_json)};
      return [ref(row.go_term_id,row.label),`<span class="pattern-badge small">${AmigoGlyphs.svg(p.glyph,{size:16})}${esc(patternTitle(row.pattern_type))}</span>`,`<span class="pattern-sentence compact">${patternSentence(p,patternClasses[row.pattern_type]?.slots)}</span>`];
    }));
    patternState.cursors=cursors;patternState.next=result.next_cursor;$('#pattern-next').disabled=!result.next_cursor;$('#pattern-prev').disabled=cursors.length===1;
    $('#pattern-page').textContent='Page '+cursors.length;
    // The GO terms tab carries each term's patterns (amigo3.patterns.TERM_FACETS).
    const termField={chemical_form_ids:'pattern_chemical_ids',chemical_closure:'pattern_chemical_closure',cell_type_ids:'pattern_cell_type_ids',cell_type_closure:'pattern_cell_type_closure'}[scope.field];
    const termFilters=[{id:'entity',field:termField,values:[scope.value]},...(patternState.type?[{id:'type',field:'pattern_lineage',values:[patternState.type]}]:[])];
    $('#pattern-browse').href='/?'+new URLSearchParams({collection:'terms',filters:JSON.stringify(termFilters)});
  } catch(e) {if(current()) status.textContent=e.message;}
}
function mountPatterns() {
  if(!$('#pattern-results')) return;
  document.querySelectorAll('[name=pattern-scope]').forEach(r=>r.onchange=()=>{patternState.scope=r.value;loadPatterns();});
  $('#pattern-next').onclick=()=>{if(patternState.next) loadPatterns([...patternState.cursors,patternState.next]);};
  $('#pattern-prev').onclick=()=>{if(patternState.cursors.length>1) loadPatterns(patternState.cursors.slice(0,-1));};
  loadPatterns();
}
function cellTypePage() {
  let html=section('overview','Cell type',`<p>${record.obsolete?'Obsolete cell type. ':''}${esc(record.definition)}</p>`+table(['Property','Value'],[['Identifier',esc(record.id)],['Synonyms',inlineTermValues(record.synonyms)]]));
  html+=patternSection('cell type');
  if(!data.patterns) html+=section('differentiation','Differentiation processes',['exact','subtypes'].map(key=>{
    const g=data.differentiations[key];
    return `<h3>${key==='exact'?'This exact cell type':'This cell type and its subtypes'} (${number(g.total)})</h3>`+table(['GO process','Target cell'],g.items.map(d=>[ref(d.go_term_id,d.label),ref(d.target_cell_type_id)]))+`<p><a href="${esc(browse('differentiations',g.field,g.value))}">Browse ${key==='exact'?'exact targets':'targets including subtypes'} →</a></p>`;
  }).join('')+'<p class="section-note">These links describe differentiation targets. They do not assert precursor lineage or expression in these cells.</p>');
  const list=rows=>rows.length?'<ul>'+rows.map(r=>'<li>'+ref(r.id,r.label)+'</li>').join('')+'</ul>':'<p class="section-note">None recorded.</p>';
  html+=section('ontology','Cell type hierarchy','<div class="neighborhood"><div><h3>Parent types</h3>'+list(data.parents)+'</div><div><h3>Subtypes</h3>'+list(data.children)+'</div></div>');
  html+=section('sources','Cell Ontology source',`<p>${data.source?'<a href="'+esc(data.source.url)+'">Cell Ontology snapshot</a>':esc(record.source_id)}</p><p class="checksum">SHA-256: ${esc(record.source_sha256)}</p><p class="section-note">Cell type labels and hierarchy come from CL. Differentiation descriptions come from the separately pinned GO-plus snapshot.</p>`);
  return html;
}
const reactionDirections={unspecified:['=','Direction unspecified'],left_to_right:['→','Left to right'],right_to_left:['←','Right to left'],bidirectional:['⇌','Bidirectional']};
function directionLabel(direction) { return (reactionDirections[direction] || ['?',humanize(direction)])[1]; }
// A reaction is undirected; a single associated direction (e.g. a term's LR mapping) orients the arrow.
function reactionCard(r,{heading=true,links=''}={}) {
  const directions=[...new Set(r.associations.map(a=>a.direction))];
  const [arrow,direction]=reactionDirections[directions.length===1?directions[0]:'unspecified'];
  function participant(p) {
    const coefficient=p.stoichiometry_expression || (p.stoichiometry===1?'':p.stoichiometry);
    const location=p.compartment?` <small class="reaction-location">[${esc(p.compartment.split('/').at(-1))}]</small>`:'';
    return `<span class="reaction-participant">${coefficient?'<strong>'+esc(coefficient)+' </strong>':''}${ref(p.chemical.id,p.chemical.label)}${location}</span>`;
  }
  const side=name=>r[name].map(participant).join(' <span class="reaction-plus" aria-label="plus">+</span> ');
  const figures=name=>r[name].map(p=>structureFigure(p.chemical,p.stoichiometry_expression || (p.stoichiometry===1?'':p.stoichiometry))).join('<span class="structure-plus" aria-label="plus">+</span>');
  const structures=r.left.concat(r.right).some(p=>p.chemical.structure)?`<details class="reaction-structures" open><summary>Chemical structures</summary><div class="structure-equation"><div class="structure-side">${figures('left')}</div><span class="reaction-arrow" aria-label="${esc(direction)}">${arrow}</span><div class="structure-side">${figures('right')}</div></div></details>`:'';
  const badge=directions.length>1?directions.map(directionLabel).join(' · '):direction;
  return `<article class="reaction-card" id="reaction-${esc(r.id)}">${heading?`<div class="reaction-heading"><h3><a href="${url('reactions',r.id)}">${esc(r.id)}</a></h3><span class="reaction-direction">${esc(badge)}</span></div>`:''}<div class="reaction-equation" aria-label="Reaction equation"><div class="reaction-side">${side('left')}</div><span class="reaction-arrow" aria-label="${esc(direction)}">${arrow}</span><div class="reaction-side">${side('right')}</div></div>${structures}${links}</article>`;
}
function associationRows(associations,withTerm) {
  return associations.map(a=>[...(withTerm?[ref(a.go_term_id,a.go_term_label)]:[]),ref(a.rhea_id),esc(directionLabel(a.direction)),esc(a.predicate),a.rule_id?ref(a.rule_id):esc(a.source_id)]);
}
function reactionCards() {
  if(!data.reactions?.length) return '';
  return '<div class="term-reactions"><h2>Reactions</h2>'+data.reactions.map(r=>{
    const source=data.reaction_sources?.[r.source_id];
    const links=`<p class="fine"><a href="${url('reactions',r.id)}">Reaction page</a> · <a href="${esc(browse('reactions','go_term_ids',record.id))}">Browse this term’s reactions</a> · <a href="/api/reactions/${encodeURIComponent(r.id)}">Structured data</a></p><details class="reaction-provenance"><summary>Reaction source &amp; association</summary><p>${source?'<a href="'+esc(source.url)+'">Rhea snapshot</a>':esc(r.source_id)} · <span class="mono">SHA-256 ${esc(r.source_sha256)}</span></p>${table(['Asserted Rhea ID','Direction','Predicate','Source'],associationRows(r.associations,false))}</details>`;
    return reactionCard(r,{links});
  }).join('')+'</div>';
}
// GO's own taxon constraints (GO-plus), as GORULE:0000013 applies them through is_a/part_of.
// One entry per type and taxon: the same constraint is often asserted on several ancestors.
function groupConstraints(list) {
  const groups=new Map();
  for(const c of list) {
    const key=c.constraint_type+' '+c.taxon_id;
    if(!groups.has(key)) groups.set(key,{...c,sources:[]});
    groups.get(key).sources.push(c);
  }
  return [...groups.values()];
}
function goConstraint(g,{lower=false}={}) {
  const kind=g.constraint_type==='only_in'?'Only in':'Never in';
  const inherited=g.sources.filter(s=>s.inherited), n=inherited.length, own=n<g.sources.length;
  const where=!n?'':own?`also on ${n} ${n===1?'ancestor':'ancestors'}`:`on ${ref(inherited[0].term_id,inherited[0].term_label)}${n>1?` and ${n-1} more`:''}`;
  return `${lower?kind.toLowerCase():kind} ${ref(g.taxon_id,g.taxon_label)}${where?` <span class="muted" title="${esc(inherited.map(s=>s.term_id+' '+s.term_label).join('\n'))}">(${where})</span>`:''}`;
}
function goTaxonConstraints() {
  const t=data.taxon_constraints;
  if(!t?.constraints.length) return '';
  const violating=[{id:'go-rule',field:'rule_violation_groups',values:['GORULE:0000013']},{id:'context',field:'isa_partof_closure',values:[record.id]}];
  const n=t.violation_count;
  const violations=n?`<a href="${esc(annotationBrowse(violating))}">${number(n)} ${n===1?'annotation violates':'annotations violate'} these →</a>`:'No loaded annotation violates these';
  return `<p class="go-taxon-constraints" id="go-taxon-constraints"><strong>GO taxon constraints</strong> ${groupConstraints(t.constraints).map(g=>goConstraint(g)).join(' · ')}<br><span class="fine">${violations} · <a href="${url('go_rules','GORULE:0000013')}">GORULE:0000013</a>; constraints on an ancestor apply through is_a/part_of.</span></p>`;
}
const goRelations={duplicate:'Duplicates',implied:'Already implied by',tightens:'Would tighten',conflicts:'Conflicts with'};
// Computed from GO-plus, not from the proposal's own existing_go_constraint field, which may be stale.
function goComparison(item) {
  const g=item.go_constraints, recorded=item.proposal.existing_go_constraint;
  const note=recorded?` <span class="muted">The proposal records GO’s constraint as: ${esc(typeof recorded==='string'?recorded:JSON.stringify(recorded))}.</span>`:'';
  if(!g) return `<p class="section-note">GO taxon constraints are not loaded in this build, so this proposal is not compared with them.${note}</p>`;
  if(!g.length) return `<p class="section-note">GO currently has no taxon constraint on ${item.inherited?ref(item.go_term_id,item.go_term_label):'this term'} or its ancestors.${note}</p>`;
  return `<ul class="go-constraint-comparison">${groupConstraints(g).map(c=>`<li>${goRelations[c.relation] || 'Compare with'} GO’s ${goConstraint(c,{lower:true})}</li>`).join('')}</ul>${note?'<p class="section-note">'+note+'</p>':''}`;
}
// AIGR proposals, not GO constraints: kept visibly separate from the ontology and never applied.
function taxonLabel(t) { return `${esc(t.label || t.id)}${t.label?' <small class="mono muted">'+esc(t.id)+'</small>':''}`; }
function annotationLink(a,text) { return `<a href="${url('genes',a.gene_id)}#annotation-${encodeURIComponent(a.id)}">${esc(text)}</a>`; }
function proposalProvenance(item,label) {
  return `<p class="fine"><span class="mono">${esc(item.source_path)}</span> · <a href="/api/snapshots/${encodeURIComponent(item.source_sha256)}" target="_blank" rel="noopener">Source snapshot ↗</a></p>${disclosures(item.proposal,label)}`;
}
function proposalHeading(item,kind,badge) {
  return `<div class="reaction-heading"><span class="capability-label">${esc(kind)} ${esc(item.id)}${item.inherited?` · proposed on ${ref(item.go_term_id,item.go_term_label)}, applies here through is_a/part_of`:''}</span><span class="annotation-badge badge-muted">${esc(badge)}</span></div>`;
}
function constraintCard(item) {
  const p=item.proposal, never=p.constraint==='never_in_taxon', c=item.conflicts;
  const listed=new Set(item.blocks.flatMap(b=>b.loaded_annotations.map(a=>a.id)));
  const where=never?`from ${esc(p.taxon.label)}`:`from outside ${esc(p.taxon.label)}`;
  const conflicts=c.total===null?`<p class="section-note">Loaded annotations could not be checked: the build does not say which taxa ${esc(p.taxon.label)} covers.</p>`:c.total?`<details class="reaction-provenance"><summary>${number(c.total)} loaded ${c.total===1?'annotation':'annotations'} to this term or a descendant ${c.total===1?'is':'are'} ${where} (${c.species.map(s=>esc(AmigoSpecies.label(s.value))+' '+number(s.count)).join(', ')})</summary>${table(['Gene','Species','Term','Evidence','Listed block'],c.sample.map(a=>[annotationLink(a,a.gene_symbol || a.gene_id),esc(AmigoSpecies.label(a.species)),ref(a.ontology_class_id,a.term_label),esc(a.evidence_code),listed.has(a.id)?'Yes':'<span class="muted">No</span>']))}${c.total>c.sample.length?`<p class="section-note">First ${number(c.sample.length)} shown.</p>`:''}</details>`:`<p class="section-note">No loaded annotation to this term or a descendant is ${where}.</p>`;
  const blocks=item.blocks.map(b=>[
    b.gene?`<strong>${esc(b.gene)}</strong> ${ref(b.protein)}`:b.protein?ref(b.protein):`${esc(b.description || '')}${b.proteins?'<br>'+b.proteins.map(x=>ref(x)).join(', '):''}`,
    esc(b.organism || (b.organisms || []).join('; ')),ref(b.term || p.go_term.id),esc(b.evidence),esc(b.source_node || ''),
    b.loaded_annotations.length?b.loaded_annotations.map(a=>annotationLink(a,`${a.gene_symbol || a.gene_id} (${a.evidence_code})`)).join('<br>'):'<span class="muted">Not loaded</span>'
  ]);
  const wrong=(p.would_wrongly_block || []).map(w=>{const [id,...label]=String(w.term).split(' ');return `<li>${/^GO:/.test(id)?ref(id,label.join(' ').replace(/^\(|\)$/g,'') || id):esc(w.term)}<p>${esc(w.reason)}</p></li>`;}).join('');
  return `<article class="taxon-proposal-card" id="taxon-proposal-${esc(item.id)}">${proposalHeading(item,'Proposed addition',humanize(p.status).toLowerCase())}<h3>${never?'Never in':'Only in'} ${taxonLabel(p.taxon)}</h3><p class="section-note">A proposal, not a GO taxon constraint.</p>${goComparison(item)}${(p.evidence || []).map(e=>`<blockquote>${esc(e.supporting_text)} <cite>${ref(e.reference_id)}</cite></blockquote>`).join('')}${conflicts}<details class="reaction-provenance"><summary>Would block ${number(blocks.length)} listed ${blocks.length===1?'annotation':'annotations'}</summary>${table(['Annotation','Organism','Term','Evidence','Source node','Loaded rows'],blocks)}</details>${wrong?`<h4>Would wrongly block</h4><ul class="taxon-wrong-blocks">${wrong}</ul>`:''}${proposalProvenance(item,'Complete proposal record')}</article>`;
}
function familyLink(family,loaded) {
  return loaded.includes('PANTHER:'+family)?ref('PANTHER:'+family,family):`<a href="https://www.pantherdb.org/panther/family.do?clsAccession=${encodeURIComponent(family)}" target="_blank" rel="noopener">${esc(family)} ↗</a>`;
}
function signatureCard(item) {
  const p=item.proposal, taxon=id=>taxonLabel({id,label:item.taxon_labels[id]});
  const families=[...(p.panther || []).map(f=>familyLink(f,item.loaded_families)),...(p.interpro || []).map(f=>ref('InterPro:'+f,f))].join(' · ');
  return `<article class="taxon-proposal-card" id="taxon-signature-${esc(item.id)}">${proposalHeading(item,'Obligate-component signature','expected '+String(p.expected).toLowerCase())}<h3>Requires ${esc(p.obligate_component)}</h3><dl class="structured"><dt>Family oracles</dt><dd>${families || '<span class="muted">None recorded</span>'}</dd><dt>Target genome</dt><dd>${taxon(p.target_taxon)}</dd><dt>Control genome</dt><dd>${taxon(p.control_taxon)}</dd><dt>Rationale</dt><dd>${esc(p.rationale)}</dd><dt>Corroboration</dt><dd>${esc(p.corroboration)}</dd></dl>${proposalProvenance(item,'Complete signature record')}</article>`;
}
function taxonProposalCards() {
  const {constraints=[],signatures=[]}=data.taxon_proposals || {};
  if(!constraints.length && !signatures.length) return '';
  return `<div class="term-taxon-proposals" id="taxon-proposals"><h2>Proposed taxon constraints</h2><p class="section-note">Curated in the ai-gene-review repository. Loaded annotations are compared with each proposal but never removed or changed.</p>${constraints.map(constraintCard).join('')}${signatures.length?'<h3>Obligate components</h3>'+signatures.map(signatureCard).join(''):''}</div>`;
}
// Term-scoped reaction IDs (GO:…/reaction/RHEA:…) predate shared reactions; keep their anchors working.
function legacyReactionAnchors() {
  return Object.fromEntries((data.reactions || []).flatMap(r=>[r.id,...r.alt_ids].map(id=>['reaction-'+record.id+'/reaction/'+id,'reaction-'+r.id])));
}
function sharedBadge(s) {
  const where={opposite:'opposite side',same:'same side',both:'both sides'}[s.relation];
  return `<span class="shared-chemical shared-${esc(s.relation)}" title="Here: ${esc(s.sides_here.join(' and '))}; there: ${esc(s.sides_there.join(' and '))}">${ref(s.chemical_id,s.label)} <small>${esc(where)}</small></span>`;
}
function neighborRows(items) {
  return table(['Reaction','Shared chemicals','GO terms'],items.map(n=>[`<a href="${url('reactions',n.id)}">${esc(n.label)}</a><br><small class="mono muted">${esc(n.id)}${n.is_transport?' · transport':''}</small>`,n.shared.map(sharedBadge).join(' '),n.go_terms.length?n.go_terms.map(t=>ref(t.id,t.label)).join('<br>'):'<span class="muted">None</span>']));
}
const loadingNeighbors=latestOnly();
function renderNeighbors(n) {
  const el=$('#reaction-neighbors');
  if(!el || !n) return;
  const chips=n.currency.map(c=>`<button type="button" class="currency-chip" data-currency="${esc(c.id)}" aria-pressed="${c.included}" title="${esc(c.reasons.map(r=>r==='curated'?'on the curated currency list':'in '+number(c.reaction_count)+' reactions').join('; '))}">${c.included?'✓ Hopping':'Hop'} via ${esc(c.label)} <span>${number(c.reaction_count-1)}</span></button>`).join('');
  const groups=n.groups.map((g,i)=>`<details class="neighbor-group"${i<2 && g.total?' open':''}><summary>Via <strong>${esc(g.chemical.label)}</strong> <small class="muted">${esc(g.chemical.sides.join(' and '))} here · ${number(g.total)} ${g.total===1?'reaction':'reactions'}, ${number(g.with_go_term)} with a GO term</small></summary>${g.items.length?neighborRows(g.items):'<p class="section-note">No other reaction uses this chemical.</p>'}${g.total>g.items.length?`<a href="${esc(browse('reactions','chemical_ids',g.chemical.id))}">Browse all ${number(g.total+1)} reactions with ${esc(g.chemical.label)} →</a>`:''}</details>`).join('');
  el.innerHTML=`<p class="section-note">Computed now from this snapshot’s participants: ${number(n.total)} ${n.total===1?'reaction shares':'reactions share'} a chemical with this one, ${number(n.with_go_term)} of them associated with a GO term. Currency chemicals (curated cofactors, or any chemical in at least ${number(n.connectivity_threshold)} reactions) are not hopped over; switch one on to add its reactions. Left and right are equation sides, so a chemical on the opposite side can link consecutive steps in either direction.</p><div class="neighbor-controls">${chips?'<div class="currency-chips" role="group" aria-label="Currency chemicals">'+chips+'</div>':''}<label><input type="checkbox" id="neighbors-go"${n.only_go?' checked':''}> Only reactions with a GO term</label></div><h3>Most connected</h3>${n.ranked.length?neighborRows(n.ranked):'<p class="section-note">Every chemical here is treated as currency, or no other reaction uses it. Switch on a currency chemical above to hop through it.</p>'}<h3>By shared chemical</h3>${groups}`;
  const reload=async()=>{
    const include=[...el.querySelectorAll('[data-currency][aria-pressed=true]')].map(b=>b.dataset.currency);
    const params=new URLSearchParams({only_go:$('#neighbors-go').checked});include.forEach(id=>params.append('include',id));
    const current=loadingNeighbors();
    el.setAttribute('aria-busy','true');
    try {
      const neighbors=await api('/api/reaction-neighbors/'+encodeURIComponent(record.id)+'?'+params);
      // Drawing an earlier answer would switch off the choices made since.
      if(current()) renderNeighbors(neighbors);
    } catch(e){if(current()) el.insertAdjacentHTML('afterbegin',`<p role="alert">${esc(e.message)}</p>`);} finally {if(current()) el.removeAttribute('aria-busy');}
  };
  el.querySelectorAll('[data-currency]').forEach(b=>b.onclick=()=>{b.setAttribute('aria-pressed',String(b.getAttribute('aria-pressed')!=='true'));reload();});
  $('#neighbors-go').onchange=reload;
}
function reactionAnnotations() {
  if(!data.annotations?.length) return '';
  return section('annotations','Annotations through GO terms','<p class="section-note">Genes and products annotated to an associated GO term or one of its is_a descendants: a more specific activity is still an instance of this reaction. An activity that is only part of it (part_of) is not counted. Nothing comes from ancestor terms, which map to many reactions. NOT annotations are left out; direction is the association’s.</p>'+data.annotations.map(a=>{
    const browseAll=annotationBrowse([{id:'context',field:'is_a_closure',values:[a.go_term.id]},{id:'negation',field:'negation',values:[false]}]);
    return `<article class="reaction-annotations"><h3>${ref(a.go_term.id,a.go_term.label)} <small class="reaction-direction">${esc(a.directions.map(directionLabel).join(' · '))}</small></h3><p>${number(a.annotation_count)} ${a.annotation_count===1?'annotation':'annotations'} across ${number(a.gene_count)} genes/products${a.species.length?' · '+a.species.map(s=>esc(AmigoSpecies.label(s))).join(', '):''}</p>${a.genes.length?table(['Gene / product','Species','Evidence','Annotated term'],a.genes.map(g=>[`<a href="${url('genes',g.gene_id)}">${esc(g.symbol || g.gene_id)}</a>`,esc(AmigoSpecies.label(g.species)),esc(g.evidence.join(', ')),g.terms.map(t=>ref(t.id,t.label)).join('<br>')])):''}${a.annotation_count?`<a href="${esc(browseAll)}">Browse all ${number(a.annotation_count)} annotations →</a>`:''}</article>`;
  }).join(''));
}
function reactionClassification() {
  if(!data.classification?.length) return '';
  return section('classification','Classification','<p class="section-note">Rhea has no hierarchy of its own; this reaction sits in GO through each associated term. Ancestors follow GO-basic is_a, most general first.</p>'+data.classification.map(c=>{
    const constraints=c.taxon_constraints?.length?`<p class="go-taxon-constraints"><strong>GO taxon constraints</strong> ${groupConstraints(c.taxon_constraints).map(g=>goConstraint(g)).join(' · ')}</p>`:'';
    return `<article class="classification-card"><h3>${ref(c.go_term.id,c.go_term.label)}</h3><ol class="classification-chain">${c.ancestors.map(a=>'<li>'+ref(a.id,a.label)+'</li>').join('')}<li aria-current="true"><strong>${esc(c.go_term.label)}</strong></li></ol>${constraints}</article>`;
  }).join(''));
}
function reactionPathways() {
  const names={gocams:'GO-CAMs',modules:'Modules'};
  const groups=Object.entries(data.pathways || {});
  if(!groups.length) return '';
  return section('pathways','Pathways using these GO terms',groups.map(([type,g])=>`<h3>${esc(names[type])} (${number(g.total)})</h3><ul>${g.items.map(item=>`<li>${ref(item.id,item.label)}</li>`).join('')}</ul>${g.total>g.items.length?`<a href="/?${new URLSearchParams({collection:type,filters:JSON.stringify([{id:'context',field:g.field,values:g.values}])})}">Browse all ${number(g.total)} →</a>`:''}`).join(''));
}
function reactionPage() {
  const r=record,source=data.sources?.[r.source_id];
  let html=section('overview','Reaction',reactionCard({...r,associations:[]},{heading:false})+table(['Property','Value'],[['Rhea ID',ref(r.id)],['Directional Rhea IDs',r.alt_ids.length?r.alt_ids.map(id=>ref(id)).join(' · '):'<span class="muted">None recorded</span>'],['Transport',r.is_transport?'Yes':'No']])+'<p class="section-note">This is Rhea’s undirected reaction. Left and right are equation sides; a GO term’s mapping may name one direction, which is recorded on that association.</p>');
  html+=section('go-terms','Associated GO terms',r.associations.length?table(['GO term','Asserted Rhea ID','Direction','Predicate','Source'],associationRows(r.associations,true)):'<p class="section-note">No GO term is associated with this reaction in this snapshot.</p>');
  if(data.neighbors) html+=section('neighbors','Neighboring reactions','<div id="reaction-neighbors"></div>');
  html+=reactionAnnotations()+reactionClassification()+reactionPathways();
  html+=section('sources','Reaction source',`<p>${source?'<a href="'+esc(source.url)+'">Rhea snapshot</a>':esc(r.source_id)}</p><p class="checksum">SHA-256: ${esc(r.source_sha256)}</p><p><a href="/api/reactions/${encodeURIComponent(r.id)}">Structured data</a></p>`);
  return html;
}
function chemicalPage() {
  const chebi=record.id.startsWith('CHEBI:')?`<a href="https://www.ebi.ac.uk/chebi/searchId.do?chebiId=${encodeURIComponent(record.id)}" target="_blank" rel="noopener">View in ChEBI ↗</a>`:'';
  const metadata=table(['Property','Value'],[['Identifier',esc(record.id)],['Formula',esc(record.formula || 'Not supplied')],['Charge',esc(record.charge || 'Not supplied')],...(record.underlying_chebi_id?[['Underlying ChEBI class',esc(record.underlying_chebi_id)]]:[]),...(record.polymerization_index?[['Polymerization index',esc(record.polymerization_index)]]:[])]);
  let html=section('overview','Chemical information',(data.chebi?.definition?`<p>${esc(data.chebi.definition)}</p>`:'')+'<div class="chemical-overview">'+structureFigure({...record,structure:data.structure})+'<div>'+metadata+'</div></div>'+`<p>${chebi}</p>`);
  html+=patternSection('chemical');
  const r=data.reactions;
  const rows=r.items.map(item=>[`<a href="${url('reactions',item.id)}">${esc(item.label)}</a>`,ref(item.id),item.go_terms.length?item.go_terms.map(t=>ref(t.id,t.label)).join('<br>'):'<span class="muted">None</span>',esc(item.on_left && item.on_right?'Both sides':item.on_left?'Left':'Right')]);
  html+=section('reactions','Reactions',`<p class="section-note">${number(r.total)} Rhea reactions, ${number(r.go_associated_count)} of them associated with a GO term. Left and right are equation sides, not directions.</p>`+table(['Reaction','Rhea','GO terms','Side'],rows)+(r.total>r.items.length?`<a href="${esc(browse('reactions','chemical_ids',record.id))}">Browse all ${number(r.total)} reactions →</a>`:''));
  if(data.chebi) {
    const list=rows=>rows.length?'<ul>'+rows.map(r=>'<li>'+ref(r.id,r.label)+' <small class="mono muted">'+esc(r.id)+'</small></li>').join('')+'</ul>':'<p class="section-note">None recorded.</p>';
    html+=section('chemical-ontology','ChEBI hierarchy',`<div class="neighborhood"><div><h3>Parent classes</h3>${list(data.chebi.parents)}</div><div><h3>Subclasses</h3>${list(data.chebi.children)}</div><div><h3>Conjugate acid/base and zwitterion forms</h3>${list(data.chebi.forms)}</div></div><p class="section-note">From the ChEBI classes GO-plus imports. Rhea uses the major microspecies at pH 7.3 (for an amino acid, its zwitterion) and GO names either that or the parent compound; GO terms about one form are shown on the pages of all.</p>`);
  }
  html+=related();
  if(!data.knowledge_links_available)html+=section('index-status','Model links','<p class="section-note">This snapshot predates chemical links to GO-CAMs and modules. Rebuild the data to enable them.</p>');
  const sourceLink=record.source_id.startsWith('knowledge:')?'/api/snapshots/'+encodeURIComponent(record.source_sha256):data.source?.url;
  html+=section('sources','Chemical source',`<p>${esc(record.source_id)}</p><p class="mono">${esc(record.source_uri)}</p><p class="checksum">SHA-256: ${esc(record.source_sha256)}</p>${sourceLink?'<a href="'+esc(sourceLink)+'" target="_blank" rel="noopener">Open source ↗</a>':''}<p class="section-note">GO-CAM and module links use explicit chemical identifiers in their source records. Sharing a mapped function alone does not establish chemical participation.</p>`);
  if(data.structure)html+=section('structure-source','Structure provenance',`<p>${esc(data.structure.renderer)}</p><p>Source: ${esc(data.structure.source_id)}</p><p class="checksum">Source SHA-256: ${esc(data.structure.source_sha256)}</p><p class="checksum">Molfile SHA-256: ${esc(data.structure.mol_sha256)}</p>`);
  return html;
}
function termPage() {
  let html='<section class="gene-section term-overview" id="overview" aria-label="Ontology overview">'+goTaxonConstraints()+(definitionCards() || differentiationCards())+reactionCards()+AmigoOntology.shell(loadedSpecies)+taxonProposalCards()+'</section>';
  html+=section('metadata','Term metadata',`<dl class="structured"><dt>Aspect</dt><dd>${esc({F:'Molecular function',P:'Biological process',C:'Cellular component'}[record.aspect] || record.aspect)}</dd><dt>GO subsets / slims</dt><dd>${record.subsets?.length?record.subsets.map(subset=>`<a href="${esc(browse('terms','subsets',subset))}">${esc(subset)}</a>`).join(', '):'None recorded'}</dd><dt>Synonyms</dt><dd>${inlineTermValues(record.synonyms)}</dd><dt>Alternate IDs</dt><dd>${inlineTermValues(record.alt_ids,true)}</dd><dt>Status</dt><dd>${record.obsolete?'Obsolete':'Current'}</dd></dl>`);
  const relations = rows => table(['Relationship','Term'],rows.map(e=>[esc(humanize(e.predicate)),ref(e.id,e.label)]));
  html+=section('ontology','Ontology neighborhood',`<div class="neighborhood"><div><h3>Parents / outgoing relationships</h3>${relations(data.parents)}</div><div><h3>Children / incoming relationships</h3>${relations(data.children)}</div></div><p class="section-note">Relationship types are preserved. Descendant annotation browsing follows is_a and part_of; it does not traverse regulatory relationships.</p>`);
  html+=section('annotations','Annotations',`<p class="section-note">${number(data.counts.direct_annotation_count)} rows use this exact term; ${number(data.counts.annotation_count)} use it or an is_a/part_of descendant, across ${number(data.counts.gene_count)} genes/products. This includes ${number(data.counts.negated_annotation_count)} NOT rows. These are source annotation counts, not inferred assertions.</p><div class="annotation-controls"><select id="term-scope" aria-label="Annotation term scope"><option value="isa_partof_closure">Term and descendants</option><option value="ontology_class_id">Exact term only</option></select><select id="term-species" aria-label="Annotation species"><option value="">All loaded species</option>${loadedSpecies.map(s=>`<option value="${esc(s)}">${esc(AmigoSpecies.label(s))}</option>`).join('')}</select><select id="term-evidence" aria-label="Annotation evidence"><option value="">All evidence</option></select><label><input type="checkbox" id="include-not" checked> Include NOT</label></div><p id="term-annotation-status" role="status"></p><div id="term-annotations"></div><div class="pagination"><button id="term-prev" disabled>← Previous</button><span id="term-page"></span><button id="term-next" disabled>Next →</button></div>`);
  html+=related();
  html+=section('sources','Ontology source','<p>This term and its relationships come from the GO-basic ontology pinned in this build.</p><a href="/api/manifest">View ontology version and source checksum →</a>');
  return html;
}
// GoCamReview (ai-gene-review): per-activity verdicts, QC flags and gene-review
// consistency. Enum wording follows the source schema; findings stay attributed.
const gocamVerdicts={OK:['retain','Well supported and follows GO-CAM best practice'],UNCERTAIN:['reconsider','Defensible but imprecise or under-supported'],WRONG:['reject','Contradicts the evidence or violates a hard best-practice rule']};
const gocamConsistency={CONSISTENT:['badge-core-exact','Matches an accepted core function in the gene review'],MORE_SPECIFIC:['badge-core-close','More specific than the gene review'],MORE_GENERAL:['badge-core-close','More general than the gene review'],RELATED:['badge-core-close','Same general area as the gene review'],CONFLICT:['badge-qc','Asserts a function the gene review removed, negated or marked over-annotated'],NOT_IN_REVIEW:['badge-muted','Function not represented in the gene review (candidate gap)'],NO_GENE_REVIEW:['badge-muted','No gene review exists yet for this gene product']};
const gocamFlags={BINDING_AS_FUNCTION:'Bare binding term used as the molecular function',GENERIC_MF:'Overly generic molecular function',HAS_INPUT_MISUSE:'has input used incorrectly',DIRECT_VS_INDIRECT_CAUSAL:'Direct regulation asserted for an indirect mechanism, or vice versa',INCORRECT_DIRECTIONALITY:'Causal edge direction appears reversed',MISSING_LOCATION:'No occurs in cellular component',MISSING_PROCESS:'Not part of a biological process',ORPHAN_ACTIVITY:'No causal connections to the rest of the model',MISSING_EVIDENCE:'Activity or relationship lacks evidence',COMPLEX_SUBUNIT_REPRESENTATION:'Complex vs active subunit representation'};
// Flags that describe this activity's outgoing causal edges rather than the activity itself.
const causalFlags=['DIRECT_VS_INDIRECT_CAUSAL','INCORRECT_DIRECTIONALITY'];
function activityReviews() { return new Map((data.documents.review?.activity_reviews || []).map(r=>[r.activity_id,r])); }
function verdictBadge(verdict) {
  const [style,title]=gocamVerdicts[verdict] || ['pending','Not yet assessed'];
  return `<span class="action ${style}" title="${esc(title)}">${esc(humanize(verdict || 'PENDING'))}</span>`;
}
function flagBadges(flags) { return (flags || []).map(f=>`<span class="annotation-badge badge-qc" title="${esc(gocamFlags[f] || f)}">${esc(humanize(f))}</span>`).join(''); }
function reviewBadges(r) {
  const [style,title]=gocamConsistency[r.consistency] || ['badge-muted',''];
  return `<div class="term-box-badges">${verdictBadge(r.verdict)}${r.consistency?`<span class="annotation-badge ${style}" title="${esc(title)}">${esc(humanize(r.consistency))}</span>`:''}${flagBadges(r.qc_flags)}</div>`;
}
function reviewLink(id,text='Review finding →') { return `<a class="review-finding-link" href="#activity-review-${encodeURIComponent(id)}">${esc(text)}</a>`; }
function modelReview(model,review) {
  const activities=new Map((model.activities || []).map(a=>[a.id,a]));
  const items=review.activity_reviews || [];
  const tally=Object.keys(gocamVerdicts).map(v=>[v,items.filter(r=>r.verdict===v).length]).filter(([,n])=>n);
  const cards=items.map(r=>{
    const a=activities.get(r.activity_id);
    const name=ref(r.gene_product || a?.enabled_by?.term);
    const context=[['Function',r.molecular_function],['Part of',r.biological_process],['Occurs in',r.cellular_component]].filter(([,v])=>v).map(([k,v])=>`<strong>${k} </strong>${ref(v)}`).join('<br>');
    const extra=Object.fromEntries(['supporting_text','evidence'].filter(k=>r[k]?.length).map(k=>[k,r[k]]));
    return `<article class="activity-card review-finding" id="activity-review-${esc(r.activity_id)}"><div class="activity-heading"><h3>${name}</h3>${a?`<a class="mono" href="#activity-${encodeURIComponent(r.activity_id)}">Activity ${esc(r.activity_id.split('/').at(-1))}</a>`:`<span class="mono muted" title="Not in the cached model">${esc(r.activity_id)}</span>`}</div>${reviewBadges(r)}<div class="activity-context">${context}</div>${r.notes?`<p class="preserve-lines">${esc(r.notes)}</p>`:''}${r.gene_review?`<p class="section-note">Compared with gene review <span class="mono">${esc(r.gene_review.replace(/^file:/,''))}</span></p>`:''}${Object.keys(extra).length?disclosures(extra,'Evidence & supporting text'):''}</article>`;
  }).join('');
  return `<dl class="structured"><dt>Review status</dt><dd>${esc(humanize(review.status || 'not specified'))}</dd><dt>Activity verdicts</dt><dd>${tally.length?tally.map(([v,n])=>verdictBadge(v)+' '+number(n)).join(' &nbsp; '):'None recorded'}</dd></dl><p class="section-note">Repository assessment of this model against GO-CAM best practice and the gene reviews. Findings are reviewer judgments; they do not change the model.</p>${review.summary?`<h3>Assessment</h3><p class="preserve-lines">${esc(review.summary)}</p>`:''}${items.length?'<h3>Activity findings</h3>'+cards:''}${review.notes?`<h3>Notes</h3><p class="preserve-lines">${esc(review.notes)}</p>`:''}${review.references?.length?'<h3>References</h3><ul>'+review.references.map(x=>`<li>${ref(x.id,x.title || x.id)}${x.title?` <small class="mono muted">${esc(x.id)}</small>`:''}</li>`).join('')+'</ul>':''}${disclosures(review,'Complete review record')}`;
}
function modelPage() {
  const model=data.documents.model,review=data.documents.review,findings=activityReviews();
  let html=section('overview','Model overview',`<dl class="structured"><dt>Status</dt><dd>${esc(model.status)}</dd><dt>Taxon</dt><dd>${esc(model.taxon)}</dd><dt>Modified</dt><dd>${esc(model.date_modified)}</dd></dl>${review?'<p><a href="#review">Read the repository review →</a></p>':''}${disclosures({comments:model.comments,provenances:model.provenances},'Model provenance & comments')}`);
  html+=section('graph','Activity connections',AmigoGraph.shell(model));
  if(review) html+=section('review','Model review',modelReview(model,review));
  html+=section('neighbors','Neighboring models','<p>Extend this model through shared activities or matching chemical outputs and inputs.</p><button id="open-neighbors" class="primary-button">Explore neighboring models</button><div id="model-neighborhood" class="model-neighborhood"></div>');
  html+=section('activities','Activities',`<p class="section-note">An enabled_by participant is distinguished from molecules used as inputs or outputs. Links to local gene pages are available for identifiers in the loaded catalogs.</p>`+(model.activities || []).map(a=>{const r=findings.get(a.id);return `<article class="activity-card" id="activity-${esc(a.id)}"><div class="activity-heading"><h3>${ref(a.enabled_by?.term)}</h3><span class="mono">${esc(a.id.split('/').at(-1))}</span></div>${r?`<div class="activity-review">${reviewBadges(r)}${reviewLink(a.id)}</div>`:''}<p>${ref(a.molecular_function?.term)}</p><div class="activity-context">${a.part_of?'<strong>Part of </strong>'+ref(a.part_of.term):''}${a.occurs_in?'<br><strong>Occurs in </strong>'+ref(a.occurs_in.term):''}</div>${disclosures(a)}</article>`;}).join(''));
  // The review schema flags activities, not edges: surface causal flags on that activity's outgoing edges.
  const edgeFlags=id=>{const flags=(findings.get(id)?.qc_flags || []).filter(f=>causalFlags.includes(f));return flags.length?`<div class="term-box-badges">${flagBadges(flags)}${reviewLink(id,'Review →')}</div>`:'';};
  const activityName=id=>{const a=model.activities.find(a=>a.id===id);return a?(labels[a.enabled_by?.term] || a.enabled_by?.term || id):id;};
  html+=section('connections','Causal relationships',table(['Source activity','Predicate','Target activity','Evidence'],model.activities.flatMap(a=>(a.causal_associations || []).map(e=>[`<a href="#activity-${encodeURIComponent(a.id)}">${esc(activityName(a.id))}</a>`,ref(e.predicate)+edgeFlags(a.id),`<a href="#activity-${encodeURIComponent(e.downstream_activity)}">${esc(activityName(e.downstream_activity))}</a>`,disclosures(e)]))));
  html+=section('molecules','Molecules & participant roles',table(['Molecule instance','Entity'],(model.molecules || []).map(m=>[`<span id="molecule-${esc(m.id)}">${esc(m.id)}</span>`,ref(m.term)]))+table(['Activity','Predicate','Molecule'],model.activities.flatMap(a=>(a.molecular_associations || []).map(e=>[esc(activityName(a.id)),ref(e.predicate),ref((model.molecules || []).find(m=>m.id===e.molecule)?.term || e.molecule)]))));
  return html+related()+sources();
}
// The diagram and the tree share path keys (m, m-p0, m-v0-1, ...) so a diagram node can open its tree entry.
function moduleNodeId(path) { return 'module-node-'+path; }
const MODULE_DIAGRAM_DEPTH=3, MODULE_SELECTION={ONE:'one of',ONE_OR_MORE:'one or more of',ZERO_OR_MORE:'any of (optional)'};
// Compact and/or overview: parts left to right in step order, variant sets as bracketed
// "one of" stacks, optional steps dashed. Deeper levels collapse to a count; the tree has the rest.
function moduleDiagramNode(node,path,depth,optional=false,step) {
  const parts=(node.parts || []).map((p,i)=>({...p,i})).sort((a,b)=>((a.order ?? Infinity)-(b.order ?? Infinity)) || a.i-b.i);
  const sets=node.variant_sets || [], inner=parts.length+sets.length;
  const collapsed=inner && depth>=MODULE_DIAGRAM_DEPTH;
  const box=`<button type="button" class="md-node${optional && (!inner || collapsed)?' md-optional':''}" data-module-node="${path}" title="Show in structure tree">${step!==undefined?'<span class="md-step">Step '+esc(step)+(optional?' · optional':'')+'</span>':optional?'<span class="md-step">optional</span>':''}<span class="md-label">${esc(node.label || node.id)}</span>${node.module_type?'<small>'+esc(humanize(node.module_type).toLowerCase())+'</small>':''}${collapsed?'<span class="md-more">+'+inner+' inside</span>':''}</button>`;
  if(!inner || collapsed) return box;
  const items=[...parts.map(p=>({order:p.order,html:moduleDiagramNode(p.node || {},path+'-p'+p.i,depth+1,p.optional,p.order)})),
    ...sets.map((set,si)=>({html:moduleDiagramChoice(set,path+'-v'+si,depth+1)}))];
  const flow=items.map((item,i)=>(i?`<span class="md-join" title="${item.order!==undefined && items[i-1].order!==undefined?'then':'and'}">${item.order!==undefined && items[i-1].order!==undefined?'→':'+'}</span>`:'')+item.html).join('');
  return `<div class="md-cluster${optional?' md-optional':''}">${box}<div class="md-flow">${flow}</div></div>`;
}
function moduleDiagramChoice(set,path,depth) {
  const selection=MODULE_SELECTION[set.selection] || 'one of';
  return `<div class="md-choice${set.selection==='ZERO_OR_MORE'?' md-optional':''}" role="group" aria-label="${esc((set.label || set.id || 'Alternatives')+': '+selection)}"><span class="md-choice-label">${esc(selection)}${set.label?' · '+esc(set.label):''}</span><div class="md-choice-options">${(set.variants || []).map((v,vi)=>moduleDiagramNode(v,path+'-'+vi,depth)).join('<span class="md-or">or</span>')}</div></div>`;
}
function moduleDiagram(root) {
  if(!root?.parts?.length && !root?.variant_sets?.length) return '';
  return `<figure class="module-diagram"><figcaption><strong>Overview</strong><span>→ then</span><span>+ also required</span><span><span class="md-key-choice">[ ]</span> alternatives</span><span><span class="md-key-optional"></span> optional</span><span>Select a box to open it below</span></figcaption><div class="md-scroll">${moduleDiagramNode(root,'m',0)}</div></figure>`;
}
function showModuleNode(path) {
  const target=document.getElementById(moduleNodeId(path));
  if(!target) return;
  for(let el=target;el;el=el.parentElement) if(el.tagName==='DETAILS') el.open=true;
  target.scrollIntoView({block:'start'});
  target.classList.remove('module-node-flash');void target.offsetWidth;target.classList.add('module-node-flash');
  target.querySelector(':scope > summary')?.focus({preventScroll:true});
}
function moduleNode(node,depth=0,role='',path='m') {
  return `<details class="module-node" id="${moduleNodeId(path)}" ${depth<2?'open':''}><summary><strong>${esc(node.label || node.id)}</strong> <span class="muted">${esc(node.module_type || '')}</span>${role?' · '+esc(role):''}</summary><div class="module-node-body"><p class="mono">${esc(node.id)}</p>${node.description?'<p>'+esc(node.description)+'</p>':''}${node.concepts?.length?'<h4>Concepts</h4>'+tree(node.concepts):''}${node.context?disclosures(node.context,'Context'):''}${(node.annotons || []).map(a=>`<article class="annoton-card"><h4>${esc(a.label || a.id)}</h4>${a.role_description?'<p>'+esc(a.role_description)+'</p>':''}${tree({participant:a.participant,function:a.function,processes:a.processes,locations:a.locations})}${disclosures({gocam_associations:a.gocam_associations,evidence:a.evidence,notes:a.notes},'GO-CAM grounding & evidence')}</article>`).join('')}${(node.parts || []).map((p,i)=>moduleNode(p.node,depth+1,`${p.order!==undefined?'Step '+p.order+' · ':''}${p.role || ''}${p.optional?' (optional)':''}`,path+'-p'+i)).join('')}${(node.variant_sets || []).map((v,si)=>`<fieldset class="module-variants"><legend>${esc(v.label || v.id)} · alternatives</legend><p class="section-note">Axis: ${esc(v.axis || 'not specified')} · selection: ${esc(v.selection || 'not specified')}</p>${(v.variants || []).map((n,vi)=>moduleNode(n,depth+1,'',path+'-v'+si+'-'+vi)).join('')}${v.notes?'<p>'+esc(v.notes)+'</p>':''}</fieldset>`).join('')}${node.connections?.length?'<h4>Connections</h4>'+tree(node.connections):''}${node.gocam_associations?.length?'<h4>GO-CAM grounding</h4>'+tree(node.gocam_associations):''}${node.conforms_to?.length?'<h4>Template conformance</h4>'+tree(node.conforms_to):''}${node.notes?'<p class="section-note">'+esc(node.notes)+'</p>':''}${node.evidence?.length?disclosures(node.evidence,'Node evidence'):''}</div></details>`;
}
// A module with a CONSTRAINT_BASED model opens on the flux engine; the Boolean engine stays one click away.
function dynamicsShell() {
  const fba=Boolean(record.has_fba_model);
  const engine=fba && new URLSearchParams(location.search).get('engine')!=='boolean'?'fba':'boolean';
  const button=(id,text)=>`<button type="button" data-engine="${id}" aria-pressed="${engine===id}">${text}</button>`;
  return `${fba?`<div class="seg dyn-engine" role="group" aria-label="Simulation engine">${button('fba','Flux balance (FBA)')}${button('boolean','Boolean network')}</div>`:''}
    <div id="fba-pane"${engine==='fba'?'':' hidden'}>${fba?AmigoFba.shell():''}</div><div id="bool-pane"${engine==='boolean'?'':' hidden'}>${AmigoBoolean.shell()}</div>`;
}
function mountDynamics() {
  const report=(id,e)=>{const s=$(id);if(s)s.textContent=e.message;};
  const show=engine=>{
    $('#fba-pane').hidden=engine!=='fba';$('#bool-pane').hidden=engine!=='boolean';
    document.querySelectorAll('[data-engine]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.engine===engine)));
    if(engine==='fba') AmigoFba.mount({el:$('#fba-pane'),record,api}).catch(e=>report('#fba-status',e));
    else AmigoBoolean.mount({el:$('#bool-pane'),record,api}).catch(e=>report('#bool-status',e));
  };
  document.querySelectorAll('[data-engine]').forEach(b=>b.onclick=()=>{
    const p=new URLSearchParams(location.search);p.set('engine',b.dataset.engine);
    history.replaceState(null,'',location.pathname+'?'+p+location.hash);show(b.dataset.engine);
  });
  show($('#fba-pane').hidden?'boolean':'fba');
}
function modulePage() {
  const doc=data.documents.module;
  return section('overview','Module overview',`<p class="section-note">Status: ${esc(doc.status || 'not specified')} · scope: ${esc(doc.scope || 'not specified')}. Concepts ground the module; representative proteins illustrate roles and are not exhaustive member lists.</p>${doc.notes?disclosures(doc.notes,'Module notes'):''}`)+section('structure','Module structure',moduleDiagram(doc.module)+moduleNode(doc.module))+section('satisfiability','Species satisfiability & gap filling',AmigoSatisfiability.shell())+section('dynamics','Dynamics: simulate and perturb',dynamicsShell())+section('evidence','Evidence & open questions',tree({evidence:doc.evidence,references:doc.references,knowledge_gaps:doc.knowledge_gaps}))+related()+sources();
}
function rulePage() {
  const d=data.documents;
  let html=section('overview','Rule / mapping overview',`<dl class="structured"><dt>Record type</dt><dd>${esc(record.kind)}</dd><dt>Source collection</dt><dd>${esc(record.rule_source)}</dd><dt>Source review status</dt><dd>${esc(record.review_status || 'No structured status recorded')}</dd><dt>Source review action</dt><dd>${esc(record.review_action || '—')}</dd><dt>Propagation scope</dt><dd>${esc(record.mapping_scope || 'Not specified')}</dd></dl><p class="section-note">These are source assertions and assessments. Browsing them does not apply rules to genes or create annotations.</p>`);
  if(d.mapping) {
    const m=d.mapping;
    html+=section('mapping','Mapping assertion',table(['Subject','Relation','Object'],[[ref(m.subject_id,m.subject_label),mappingPredicate(m),m.object_id==='sssom:NoTermFound'?'<strong>No term found</strong>':ref(m.object_id,m.object_label)]]));
    html+=section('interpretation','Source interpretation',`<p class="section-note">Read the mapping-set description alongside the predicate. Some AIGR sets use SKOS predicates as local propagation verdicts. A mapping modifier is not a NOT annotation on a gene.</p>${tree({description:d.mapping_set.mapping_set_description || d.mapping_set.description,comment:m.comment,mapping_justification:m.mapping_justification})}`);
    html+=section('mapping-fields','SSSOM fields',disclosures(d.effective_mapping,'All mapping fields (including inherited SSSOM defaults)')+disclosures(d.mapping_set,'Mapping-set metadata and prefix definitions'));
  }
  if(d.rule) {
    const groups=d.rule.condition_sets || [];
    html+=section('conditions','Conditions',groups.length?`<p>Match <strong>any one</strong> of these groups (OR). Within a group, <strong>all</strong> conditions must hold (AND). Negated conditions remain explicit.</p>${groups.map((group,i)=>`<article class="activity-card"><h3>Group ${esc(group.number ?? i+1)} · AND</h3>${(group.conditions || []).length?table(['Condition','Value','Polarity'],group.conditions.map(c=>[esc(c.condition_type),ref(c.curie || c.value,c.label),c.negated?'<strong>NOT</strong>':'Positive'])):'<p class="section-note">Conditions not captured for this group; no unconditional match is inferred.</p>'}${disclosures(group,'Condition details and overlap evidence')}</article>`).join('<p class="logic-or"><strong>OR</strong></p>')}`:'<p class="section-note">Antecedent not captured in this review snapshot. The source rule may have conditions which were omitted here; this is not an unconditional rule.</p>');
    html+=section('conclusions','Predicted annotations',tree(d.rule.go_annotations || []));
    html+=section('review','Rule review',`<p class="section-note">Assessment reproduced from the repository review, including its evidence and confidence.</p>${tree(d.review)}`);
    html+=section('rule-record','Complete embedded rule',disclosures(d.rule,'Entries, relationships, counts and original rule fields'));
  }
  if(d.curation) {
    const c=d.curation;
    html+=section('conditions','Source subject and context',tree({subject_code:c.subject_code,subject_level:c.subject_level,conditions:c.conditions,excluded_subjects:c.excluded_subjects}));
    html+=section('conclusions','Target and scope',tree({target_term:c.target_term,mapping_scope:c.mapping_scope,curation_status:c.curation_status}));
    html+=section('review','Mapping review',tree(c));
    html+=section('mapping-set','Mapping set',disclosures(d.mapping_set,'Source context and references'));
  }
  if(d.proposal) {
    html+=section('conditions','Family membership',`<p>Membership in ${esc(record.subject_id)} is the proposed premise. Supporting proteins and counterexamples below retain their source roles.</p>${tree(d.entry)}`);
    html+=section('review','Annotation proposal and review',tree(d.proposal));
  }
  if(record.term_ids.length) html+=section('terms','Referenced GO terms',tree(record.term_ids));
  return html+related()+sources();
}

function annotationBrowse(filters,dashboard) {
  const params=new URLSearchParams({collection:'annotations',filters:JSON.stringify(filters)});
  if(dashboard) Object.entries({view:'dashboard',...dashboard}).forEach(([k,v])=>params.set(k,v));
  return '/?'+params;
}
function goRulePage() {
  const violating=[{id:'go-rule',field:'rule_violation_groups',values:[record.id]}];
  const counts=rows=>table(['Value','Violations'],rows.map(r=>[esc(r.value || '—'),number(r.count)]));
  const differs=record.is_checked && record.fail_mode!==record.upstream_fail_mode;
  const links=record.is_checked?`<p><a href="${esc(annotationBrowse(violating))}">Browse ${number(record.violation_count)} failing annotations →</a> · <a href="${esc(annotationBrowse(violating,{group:'assigned_by',split:'species'}))}">Dashboard by contributor and species →</a> · <a href="${esc(annotationBrowse([{id:'any-rule',field:'has_rule_violation',values:[true]}],{group:'rule_violation_groups',split:'species'}))}">All GO rule violations →</a></p>`:'';
  let html=section('overview','GO rule overview',`<dl class="structured"><dt>Fail mode</dt><dd>${esc(record.fail_mode || 'Not specified')}${differs?` <small class="muted">(go-site metadata: ${esc(record.upstream_fail_mode)}; the GO pipeline runs it as ${esc(record.fail_mode)})</small>`:''}</dd><dt>Rule type</dt><dd>${esc(record.rule_type || '—')}</dd><dt>go-site status</dt><dd>${esc(record.upstream_status || '—')}</dd><dt>Checked by AmiGO</dt><dd>${record.is_checked?`Yes · ${number(record.violation_count)} annotations on ${number(record.violating_gene_count)} genes fail`:'No'}</dd>${record.violating_species.length?`<dt>Species with violations</dt><dd>${record.violating_species.map(s=>esc(AmigoSpecies.label(s))).join(' · ')}</dd>`:''}</dl>${links}<p class="section-note">${{hard:'The GO pipeline filters hard failures before release, so violations in released files usually point to a difference between this check and the pipeline, or to a source outside the pipeline.',mixed:'The GO pipeline filters failing non-experimental annotations and only reports experimental ones; see the evidence breakdown.'}[record.fail_mode] || 'Soft failures are reported by the GO pipeline and remain in released files.'} Violations are an overlay: no annotation is hidden or changed.</p>`);
  if(record.is_checked) {
    const b=data.breakdowns;
    html+=section('violations','Violations in this snapshot',`<div class="rule-breakdowns"><div><h3>By species</h3>${counts(b.species.map(r=>({...r,value:AmigoSpecies.label(r.value)})))}</div><div><h3>By contributor</h3>${counts(b.assigned_by)}</div><div><h3>By evidence</h3>${counts(b.evidence_code)}</div></div>`);
    html+=section('violation-sample','Failing annotations (first 25)',table(['Gene','Annotation','Evidence','With / from','Contributor','References'],data.sample.map(a=>[`<a href="/genes/${encodeURIComponent(a.gene_id)}">${esc(a.gene_symbol)}</a> <small class="muted">${esc(AmigoSpecies.label(a.species))}</small>`,`${a.negation?'<span class="negative">NOT</span> ':''}${esc(humanize(a.relation))} ${ref(a.ontology_class_id,a.term_label)}`,esc(a.evidence_code),esc(a.with_or_from || '—'),esc(a.assigned_by),esc(a.references.join(' · '))])));
  }
  html+=section('check','AmiGO check',record.is_checked?`${record.check_note?'<p>'+esc(record.check_note)+'</p>':''}<p class="section-note">Run over the integrated annotations at build time; returns the IDs of failing annotations.</p><pre class="rule-sql"><code>${esc(record.check_sql)}</code></pre>`:'<p class="section-note">AmiGO does not check this rule yet. Its go-site description is shown above.</p>');
  html+=section('upstream','go-site source',`<p>Rule metadata from <a href="${esc(record.source_url)}" target="_blank" rel="noopener">go-site ↗</a> at commit <span class="mono">${esc(record.upstream_commit.slice(0,12))}</span>.</p>`);
  return html;
}

// Optional PANTHER IDs (member/review subfamilies) without the prefix; missing values become ''.
const pantherLocal=id=>String(id ?? '').replace(/^PANTHER:/,'');
// Tree-only family records have no cached repository inventory or review.
function familyCached() { const d=data.documents || {};return Boolean((d.entries || []).length || d.review || d.metadata || (d.paint || []).length); }
function familyPage() {
  const docs=data.documents,meta=docs.metadata?.metadata || {},review=docs.review;
  const treeNote=record.has_tree?`<p class="section-note">The Tree tab shows PANTHER's gene tree pruned to the loaded species: ${number(record.tree_leaf_count)} genes.</p>`:'';
  const treeSection=record.has_tree?section('tree','Gene tree',`<p class="section-note">PANTHER's reconciled gene tree, pruned to the species loaded in AmiGO. Internal nodes show speciation, duplication or horizontal transfer. Columns show upstream GO annotations of each gene; ● columns are terms GO's PAINT models placed at ancestral nodes, which IBA annotations cite. Click a column to see where it was gained or lost.</p><div id="family-tree"><p role="status">Loading tree…</p></div>`):'';
  if(!familyCached()) return treeSection+section('overview','Family overview',`<dl class="structured"><dt>PANTHER family name</dt><dd>${esc(record.label)}</dd><dt>Source</dt><dd>${esc(record.scope)}</dd><dt>PANTHER</dt><dd><a href="https://www.pantherdb.org/panther/family.do?clsAccession=${encodeURIComponent(pantherLocal(record.id))}" target="_blank" rel="noopener">${esc(pantherLocal(record.id))} at PANTHER ↗</a></dd></dl><p class="section-note">No cached inventory or family review exists for this family; its record comes from the PANTHER tree alone.</p>`)+related()+sources();
  let html=treeSection+section('overview','Family overview',`<dl class="structured"><dt>Official family name</dt><dd>${esc(record.label)}</dd><dt>Preferred review name</dt><dd>${esc(review?.preferred_name || '—')}</dd><dt>Review status</dt><dd>${esc(record.status)}</dd><dt>Functional coherence</dt><dd>${esc(review?.functional_coherence || 'Not assessed')}</dd></dl>${review?.coherence_reason?'<p>'+esc(review.coherence_reason)+'</p>':''}<p class="section-note">${number(record.member_count)} members in the cached inventory. ${meta.counters?.proteins != null?'The source metadata reports '+number(record.reported_protein_count)+' proteins across its full catalog.':'The full catalog count is unavailable in this snapshot.'} These counts describe different source scopes; cached members are not a complete family census.</p>${treeNote}${disclosures(meta,'Source metadata')}`);
  const subfamilies=new Map();
  for(const m of docs.entries || []) if(m.subfamily) { const id='PANTHER:'+pantherLocal(m.subfamily);const s=subfamilies.get(id) || {id,label:m.subfamily_name || id,count:0};s.count++;subfamilies.set(id,s); }
  // Review groupings may lack a subfamily_id (e.g. "members without resolved subfamily placement").
  (review?.subfamilies || []).forEach((s,i)=>{const id=s.subfamily_id;subfamilies.set(id || 'review-group-'+i,{...(id && subfamilies.get(id)),...s,...(id && {id})});});
  const placed=[...subfamilies.values()].filter(s=>s.id);
  html+=section('subfamilies','Subfamilies',table(['Subfamily','Cached members','Review'],[...subfamilies.values()].map(s=>[s.id?`<button class="text-button subfamily-link" data-subfamily="${esc(pantherLocal(s.id))}">${esc(s.label || s.id)}</button><br><span class="mono">${esc(s.id)}</span>`:esc(s.label || 'Unnamed grouping'),number(s.count || 0),s.description?'<p>'+esc(s.description)+'</p>'+disclosures(s):'No assessment recorded'])));
  html+=section('members','Cached family members',`<div class="annotation-controls"><input id="member-search" type="search" aria-label="Filter family members" placeholder="Gene, protein or organism…"><select id="member-subfamily" aria-label="Filter by subfamily"><option value="">All subfamilies</option>${placed.map(s=>`<option value="${esc(pantherLocal(s.id))}">${esc(s.id)}</option>`).join('')}</select></div><p id="member-status" role="status"></p><div id="family-members"></div><div class="pagination"><button id="member-prev">← Previous</button><span id="member-page"></span><button id="member-next">Next →</button></div>`);
  html+=section('assessments','Function & ancestral-node assessments',review?tree({term_assessments:review.term_assessments,node_assessments:review.node_assessments,residue_sites:review.residue_sites,notes:review.notes,references:review.references}):'<p>No structured family review in this snapshot.</p>');
  const paintNode=node=>record.has_tree && node?`<a href="/panther/${encodeURIComponent(pantherLocal(node))}">${esc(node)}</a>`:esc(node);
  html+=section('paint','PAINT ancestral assertions',`<p class="section-note">These are the cached PAINT rows, including evidence codes, ancestral node IDs, negation and seeds. They do not assert that every family member has every function.${record.has_tree?' Node IDs open their place in the Tree tab.':' No phylogenetic topology is reconstructed from this table.'}</p>`+table(['Node','GO term','Evidence','NOT','Taxon','Seeds'],(docs.paint || []).map(p=>[paintNode(p.node),ref(p.go_id),esc(p.evidence),esc(p.negated),esc(p.taxon),esc(p.seeds)])));
  return html+related()+sources();
}
let termCursors=[null],termNext=null,termRequest,termBack,termShown=[null];
async function loadTermAnnotations(reset=false) {
  if(reset) termCursors=[null];
  // A failed page turn returns to the page still on screen.
  const restore=reset?null:termBack;termBack=null;
  const filters=[{id:'term',field:$('#term-scope').value,values:[record.id]}];
  if($('#term-species').value) filters.push({id:'species',field:'species',values:[$('#term-species').value]});
  if($('#term-evidence').value) filters.push({id:'evidence',field:'evidence_code',values:[$('#term-evidence').value]});
  if(!$('#include-not').checked) filters.push({id:'negation',field:'negation',values:[false]});
  const token=Symbol();termRequest=token;
  $('#term-annotation-status').textContent='Loading annotations…';$('#term-next').disabled=true;$('#term-prev').disabled=true;
  try {
    const result=await api('/api/query',{collection:'annotations',view:data.build_id,filters,page:{size:25,cursor:termCursors.at(-1)}});
    if(termRequest!==token) return;
    $('#term-annotation-status').textContent=`${number(result.total)} matching annotations`;
    $('#term-annotations').innerHTML=table(['Gene / product','Annotation','Evidence / reference'],result.hits.map(a=>[`<a href="${url('genes',a.gene_id)}">${esc(a.gene_symbol)}</a><br><small>${esc(a.db_object_id)}</small>`,`${a.negation?'<span class="negative">NOT</span> ':''}${esc(humanize(a.relation))}<br>${ref(a.ontology_class_id,a.term_label)}<details class="source-row" data-source="${esc(a.id)}"><summary>Original annotation &amp; provenance</summary><div></div></details>`,`${esc(a.evidence_code)}${a.method?' · '+esc(a.method):''} · ${esc(a.assigned_by)}<br>${a.references.map(x=>ref(x)).join(' · ')}`]));
    document.querySelectorAll('.source-row').forEach(el=>el.ontoggle=async()=>{if(!el.open || el.dataset.loaded) return;el.dataset.loaded='true';try {const p=await api('/api/provenance/'+encodeURIComponent(el.dataset.source));el.querySelector('div').innerHTML=`<p class="checksum">${esc(p.source.id)} · line ${p.line}<br>SHA-256: ${esc(p.source.sha256)}</p><pre>${esc(p.raw_record)}</pre>`;} catch(e){el.querySelector('div').textContent=e.message;delete el.dataset.loaded;}});
    termNext=result.next_cursor;$('#term-next').disabled=!termNext;$('#term-prev').disabled=termCursors.length===1;$('#term-page').textContent='Page '+termCursors.length;termShown=[...termCursors];
  } catch(e) {
    if(termRequest!==token) return;
    $('#term-annotation-status').textContent=e.message;
    if(restore) {termCursors=[...restore];$('#term-next').disabled=!termNext;$('#term-prev').disabled=termCursors.length===1;}
  }
}
let memberPage=0;
function renderMembers(reset=false) {
  if(reset) memberPage=0;
  const query=$('#member-search').value.trim().toLowerCase();
  const subfamily=$('#member-subfamily').value;
  const rows=(data.documents.entries || []).filter(m=>(!subfamily || pantherLocal(m.subfamily)===subfamily) && Object.values(m).join(' ').toLowerCase().includes(query));
  const page=rows.slice(memberPage*50,(memberPage+1)*50);
  $('#member-status').textContent=`${number(rows.length)} cached members${query || subfamily?' matching filter':''}`;
  $('#family-members').innerHTML=table(['Protein','Gene','Organism','Subfamily'],page.map(m=>[ref(m.id.includes(':')?m.id:'UniProtKB:'+m.id,m.name || m.id),esc(m.gene || '—'),esc(m.source_tax_name || m.source_tax_id),esc(m.subfamily || '—')]));
  $('#member-prev').disabled=memberPage===0;$('#member-next').disabled=(memberPage+1)*50>=rows.length;$('#member-page').textContent='Page '+(memberPage+1);
}
function resourceDescription() {
  if(['terms','cell_types'].includes(collection))return record.definition;
  if(collection==='modules')return data.documents.module.description;
  if(collection==='gocams')return data.documents.review?.summary || data.documents.review?.description || record.description;
  if(collection==='families')return data.documents.review?.summary || record.description;
  return record.description;
}
// Hero chips for the biological processes a GO-CAM's activities are part of.
const PROCESS_CHIP_LIMIT=6;
function renderProcesses(el,processes) {
  if(!processes?.length) return;
  const chip=p=>`<a class="process-chip" href="${url('terms',p.id)}" title="${esc(p.id)} · ${number(p.activity_count)} ${p.activity_count===1?'activity':'activities'}">${esc(p.label)}</a>`;
  const extra=processes.length-PROCESS_CHIP_LIMIT;
  el.innerHTML=`<span class="process-chips-label">Biological process${processes.length===1?'':'es'}</span>${processes.slice(0,PROCESS_CHIP_LIMIT).map(chip).join('')}${extra>0?`<span class="process-chips-more" hidden>${processes.slice(PROCESS_CHIP_LIMIT).map(chip).join('')}</span><button type="button" class="text-button process-chips-toggle" aria-expanded="false">+${number(extra)} more</button>`:''}`;
  const toggle=el.querySelector('.process-chips-toggle');
  if(toggle) toggle.onclick=()=>{
    const more=el.querySelector('.process-chips-more');more.hidden=!more.hidden;
    toggle.setAttribute('aria-expanded',String(!more.hidden));toggle.textContent=more.hidden?`+${number(extra)} more`:'Show fewer';
  };
  el.hidden=false;
}
(async()=>{
  const from=new URLSearchParams(location.search).get('from');$('#back-results').href=from?.startsWith('?')?'/'+from:'/?collection='+collection;
  try {
    let id=decodeURIComponent(location.pathname.split('/').slice(2).join('/'));
    if(!id.includes(':')) id=({gocams:'gomodel:',modules:'MODULE:',families:'PANTHER:'}[collection] || '')+id;
    data=await api(['terms','chemicals','cell_types','reactions'].includes(collection)?'/api/'+collection+'/'+encodeURIComponent(id):'/api/resources/'+collection+'/'+encodeURIComponent(id));
    if(collection==='terms') loadedSpecies=AmigoSpecies.loaded(await api('/api/manifest'));
    record=data.record;labels=data.labels || {};geneLinks=data.gene_links || {};
    $('#resource-kind').textContent=titles[collection];$('#resource-title').textContent=record.label;$('#resource-id').textContent=record.id;
    if(collection==='terms' && data.has_landscape){$('#resource-landscape').hidden=false;$('#resource-landscape a').href='/landscape?'+new URLSearchParams({term:record.id});}
    document.title=record.label+' · AmiGO 3';
    AmigoExemplars.note($('#resource-exemplar'),collection,record.id);
    if(collection==='gocams') renderProcesses($('#resource-processes'),data.processes);
    AmigoDetail.description($('#resource-description'),resourceDescription());
    $('#resource-body').innerHTML=({cell_types:cellTypePage,chemicals:chemicalPage,reactions:reactionPage,terms:termPage,gocams:modelPage,modules:modulePage,families:familyPage,rules:rulePage,go_rules:goRulePage}[collection])();
    const specs=resourceTabs();
    structureDialog();
    if(collection==='reactions') renderNeighbors(data.neighbors);
    mountPatterns();
    $('#build').textContent='Snapshot '+data.build_id;$('#resource-loading').hidden=true;$('#resource-content').hidden=false;
    if(collection==='terms') {
      ontologyViewer=AmigoOntology.mount({data,record,api,
        onFiltersChange:state=>{
          if(state.species && ![...$('#term-species').options].some(o=>o.value===state.species))$('#term-species').add(new Option(state.species,state.species));
          $('#term-species').value=state.species;
          if(state.evidence && ![...$('#term-evidence').options].some(o=>o.value===state.evidence))$('#term-evidence').add(new Option(state.evidence,state.evidence));
          $('#term-evidence').value=state.evidence;$('#include-not').checked=state.includeNot;
          loadTermAnnotations(true);
        },
        onEvidence:(values,selected)=>{
          $('#term-evidence').innerHTML='<option value="">All evidence</option>'+values.map(v=>`<option>${esc(v)}</option>`).join('');
          $('#term-evidence').value=selected;
        }
      });
      $('#term-scope').onchange=()=>loadTermAnnotations(true);
      for(const id of ['term-species','term-evidence','include-not']) $('#'+id).onchange=()=>ontologyViewer.setFilters({species:$('#term-species').value,evidence:$('#term-evidence').value,includeNot:$('#include-not').checked});
      $('#term-next').onclick=()=>{if(termNext){termBack=termShown;termCursors.push(termNext);loadTermAnnotations();}};
      $('#term-prev').onclick=()=>{if(termCursors.length>1){termBack=termShown;termCursors.pop();loadTermAnnotations();}};
    }
    if(collection==='families' && $('#member-search')) {renderMembers();$('#member-search').oninput=()=>renderMembers(true);$('#member-subfamily').onchange=()=>renderMembers(true);$('#member-prev').onclick=()=>{memberPage--;renderMembers();};$('#member-next').onclick=()=>{memberPage++;renderMembers();};document.querySelectorAll('.subfamily-link').forEach(b=>b.onclick=()=>{$('#member-search').value='';$('#member-subfamily').value=b.dataset.subfamily;renderMembers(true);$('#tab-members').click();});}
    if(collection==='modules') $('#resource-body').addEventListener('click',e=>{const node=e.target.closest('[data-module-node]');if(node)showModuleNode(node.dataset.moduleNode);});
    if(collection==='gocams') {
      const open=$('#open-neighbors');open.onclick=async()=>{open.disabled=true;try {await AmigoNeighborhood.mount($('#model-neighborhood'),record.id);open.hidden=true;}catch(e){open.disabled=false;open.textContent='Retry: '+e.message;}};
    }
    let graphStarted=false,treeStarted=false;
    const focusNode=new URLSearchParams(location.search).get('node');
    $('#resource-nav').dataset.profilePage=collection;
    AmigoTabs.create({nav:$('#resource-nav'),specs,
      aliases:{related:relatedTabs[0]?.[0] || specs[0].id,...(collection==='terms'?{definition:'metadata',...legacyReactionAnchors()}:{}),...(collection==='cell_types' && data.patterns?{differentiation:'go-patterns'}:{})},
      initial:collection==='gocams' && new URLSearchParams(location.search).has('neighbor')?'panel-neighbors':collection==='families' && focusNode && record.has_tree?'panel-tree':undefined,
      onSelect:panel=>{
        if(panel==='panel-tree' && !treeStarted) {
          treeStarted=true;
          api('/api/evolution/families/'+encodeURIComponent(record.id)).then(tree=>{
            AmigoTree.mount($('#family-tree'),tree,{focusNode,label:record.label+' gene tree'});
          }).catch(e=>{$('#family-tree').innerHTML=`<p role="alert">${esc(e.message)}</p>`;treeStarted=false;});
        }
        if(panel==='panel-overview' && ontologyViewer)ontologyViewer.show();
        if(panel==='panel-graph') {
          if(!graphStarted) {graphStarted=true;AmigoGraph.mount({model:data.documents.model,graph:data.activity_graph,build:data.build_id,labels,ref,tree});}
          else requestAnimationFrame(()=>$('#pathway-canvas')?._cy?.resize());
        }
        if(panel==='panel-satisfiability') {
          AmigoSatisfiability.mount({el:$('#satisfiability'),record,build:data.build_id,api,ref}).catch(e=>{$('#sat-status').textContent=e.message;});
        }
        if(panel==='panel-dynamics') {
          mountDynamics();
        }
        if(panel==='panel-neighbors' && collection==='gocams') {
          const open=$('#open-neighbors');
          if(!open.disabled && !open.hidden) open.onclick();
          else requestAnimationFrame(()=>$('#mega-canvas')?._cy?.resize());
        }
      }
    });
  } catch(e) {$('#resource-loading').hidden=true;$('#resource-error').hidden=false;$('#resource-error').textContent=e.message;}
})();
