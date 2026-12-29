/* Interactive, source-grounded GO-CAM activity view. Libraries load only here. */
window.AmigoGraph = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const byId = id => document.getElementById(id);
  const colors = {positive:'#21816b',negative:'#b44c68',neutral:'#6c7fa4'};
  const scripts = {};
  // Memoise per URL and forget failures, so a transient error can be retried
  // without reloading whichever library did arrive.
  function script(src) {
    return scripts[src] ||= new Promise((resolve,reject)=>{const s=document.createElement('script');s.src=src;s.onload=resolve;s.onerror=()=>{s.remove();delete scripts[src];reject(new Error('Could not load the pathway viewer.'));};document.head.append(s);});
  }
  const loadCytoscape = () => script('/vendor/cytoscape.min.js');
  function load() {
    return loadCytoscape().then(()=>script('/vendor/cytoscape-dagre.min.js'));
  }
  // A request can finish after its tab was hidden. Fit that first render when shown.
  // With refit, every size change fits again instead of keeping the reader's zoom.
  function observeSize(container,cy,padding=36,refit=false) {
    let needsFit=container.clientWidth===0;
    const observer=new ResizeObserver(()=>{
      if(!container.clientWidth)return;
      cy.resize();
      if(needsFit||refit){cy.fit(undefined,padding);needsFit=false;}
    });
    observer.observe(container);
    cy.on('destroy',()=>observer.disconnect());
    return observer;
  }
  async function savePng(cy,filename,options={}) {
    const blob=await cy.png({output:'blob-promise',bg:'#f8faff',full:true,maxWidth:6000,maxHeight:6000,...options});
    const href=URL.createObjectURL(blob),link=document.createElement('a');link.href=href;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(href),1000);
  }
  function shell(model) {
    if(!model.activities?.length) return '<p>No activities recorded.</p>';
    return `<div class="pathway-viewer" id="pathway-viewer">
      <div class="pathway-toolbar"><div class="pathway-heading"><strong>Pathway explorer</strong><span id="graph-summary">${model.activities.length} activities</span></div>
        <div class="pathway-controls"><label>View <select id="graph-view"><option value="causal">Causal graph</option><option value="spatial" disabled>Spatial scene</option></select></label><label id="graph-placement-control" hidden>Placement <select id="graph-placement"><option value="lanes">Template lanes</option><option value="z3">Constraints (Z3)</option></select></label><label>Flow <select id="graph-direction"><option value="LR">Left to right</option><option value="TB">Top to bottom</option></select></label><button id="graph-fit" disabled>Fit</button><button id="graph-zoom-in" aria-label="Zoom in" disabled>+</button><button id="graph-zoom-out" aria-label="Zoom out" disabled>−</button><button id="graph-reset" disabled>Reset layout</button><button id="graph-expand" disabled>Expand</button><button id="graph-export" disabled>Save PNG</button></div></div>
      <div class="pathway-legend"><span><i class="edge-key positive"></i>Positive effect</span><span><i class="edge-key negative"></i>Negative effect</span><span><i class="edge-key neutral"></i>Other causal relation</span><span><i class="edge-key inferred"></i>Inferred via shared intermediate</span><label><input type="checkbox" id="graph-inferred" checked> Show inferred edges</label><span class="graph-hint">Drag to pan · scroll to zoom · select an activity or connection</span></div>
      <div id="graph-spatial-note" class="graph-spatial-note" hidden></div>
      <div id="graph-solver-note" class="graph-spatial-note" aria-live="polite" hidden></div>
      <div id="pathway-canvas" class="pathway-canvas" role="img" aria-label="Interactive GO-CAM activity network. Use the activity selector below for keyboard access."></div>
      <p id="graph-status" class="graph-status" role="status">Arranging activities…</p>
      <div class="pathway-selection"><label for="graph-activity">Explore activity</label><select id="graph-activity"><option value="">Select an activity…</option></select><button id="graph-clear" disabled>Clear selection</button><a href="#activities">All activities & evidence ↓</a></div>
      <div id="graph-inspector" class="graph-inspector" aria-live="polite"><div><strong>Follow the causal connections</strong><p>Select a card to highlight its immediate neighborhood. Select a connection to inspect the exact relation and its evidence.</p></div><p class="section-note">Each card is a distinct activity in this model. The small caption gives its recorded location; solid arrows and inhibition bars follow source assertions; dashed arrows show molecule-mediated connections.</p></div>
    </div>`;
  }
  function wrap(text,limit,max) {
    const words=String(text).split(/\s+/),lines=[];let line='';
    for(const word of words) {if(line && (line+' '+word).length>limit){lines.push(line);line=word;}else line+=(line?' ':'')+word;}
    if(line)lines.push(line);
    if(lines.length>max){lines.length=max;lines[max-1]=lines[max-1].slice(0,limit-1)+'…';}
    return lines;
  }
  function card(name,mf,location) {
    // SVG background gives the canvas cards typographic hierarchy without DOM overlays.
    const lines=wrap(mf,29,3),caption=wrap(location,31,1)[0];
    const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="204" height="116" viewBox="0 0 204 116"><rect x="0" y="0" width="4" height="116" fill="#5367b4"/><text x="14" y="27" font-family="Arial,sans-serif" font-size="17" font-weight="700" fill="#152a50">${esc(name.length>23?name.slice(0,22)+'…':name)}</text>${lines.map((line,i)=>`<text x="14" y="${48+i*15}" font-family="Arial,sans-serif" font-size="12.5" fill="#40536c">${esc(line)}</text>`).join('')}<line x1="14" x2="190" y1="91" y2="91" stroke="#e4eaf3"/><text x="14" y="106" font-family="Arial,sans-serif" font-size="10.5" fill="#687b91">${esc(caption)}</text></svg>`;
    return 'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);
  }
  async function mount({model,graph,build,labels,ref,tree}) {
    if(!model.activities?.length)return;
    const container=byId('pathway-canvas'),status=byId('graph-status'),inspector=byId('graph-inspector');
    const initial=inspector.innerHTML,selector=byId('graph-activity');
    const name=id=>labels[id] || id || 'Not recorded';
    const activities=new Map(graph.nodes.map(n=>[n.id,{...n.activity,id:n.id,source_id:n.source_id}]));
    const displayModel={...model,activities:[...activities.values()]};
    const molecules=new Map((model.molecules || []).map(m=>[m.id,m]));
    const moleculeTerm=id=>molecules.get(id)?.term || id;
    const inferredToggle=byId('graph-inferred');
    let scene=null,sceneEdges=[],spatial=false,layoutGeneration=0,solverRequest=null;
    const placementSelect=byId('graph-placement'),solverNote=byId('graph-solver-note');
    placementSelect.value=new URLSearchParams(location.search).get('solver')==='z3'?'z3':'lanes';
    const view=byId('graph-view'),spatialNote=byId('graph-spatial-note');
    // A failed optional template request must not prevent the causal graph loading.
    const definitionRequest=fetch('/assets/spatial-scene-template.json').then(r=>{if(!r.ok)throw new Error();return r.json();}).catch(()=>null);
    const exampleMode=new URLSearchParams(location.search).get('scene')==='example';
    const catalogRequest=exampleMode?fetch('/assets/spatial-templates.json').then(r=>{if(!r.ok)throw new Error();return r.json();}).catch(()=>null):Promise.resolve({models:[]});
    let cy;
    try {
      const [,relationsResponse]=await Promise.all([load(),fetch('/assets/causal-relations.json')]);
      if(!relationsResponse.ok)throw new Error('Could not load relationship labels.');
      const relations=(await relationsResponse.json()).relations;
      const nodes=[...activities.values()].map(a=>{
        const title=name(a.enabled_by?.term || a.id),mf=name(a.molecular_function?.term),location=a.occurs_in?name(a.occurs_in.term):'Location not recorded';
        const option=document.createElement('option');option.value=a.id;option.textContent=title+' · '+mf;selector.append(option);
        return {data:{id:a.id,name:title,function:mf,image:card(title,mf,location)},classes:'activity'};
      });
      const omitted=graph.omitted.filter(e=>e.reason==='external_target').length;
      const ambiguous=graph.omitted.length-omitted;
      const edges=graph.edges.map(e=>{
        const relation=e.explicit?(relations[e.predicate] || {label:e.predicate || 'Unspecified relation',sign:'neutral'}):{label:'Inferred via shared intermediate',sign:'neutral'};
        const chemicalLabel=[...new Set(e.supports.map(s=>name(moleculeTerm(s.molecule))))].join(', ');
        return {data:{...e,relation:relation.label,sign:relation.sign,color:e.explicit?colors[relation.sign]:'#737b88',chemicalLabel},classes:relation.sign+(e.explicit?'':' inferred')+(e.source===e.target?' loop':'')};
      });
      cy=cytoscape({container,elements:[...nodes,...edges],layout:{name:'preset',fit:false},minZoom:0.08,maxZoom:3,boxSelectionEnabled:false,selectionType:'single',
        style:[
          {selector:'node.activity',style:{shape:'round-rectangle',width:204,height:116,'background-color':'#fff','background-image':'data(image)','background-fit':'contain','background-clip':'node','border-width':1.3,'border-color':'#bdcbe0','overlay-opacity':0}},
          {selector:'node.activity',style:{'z-index-compare':'manual','z-index':10}},
          {selector:'node.spatial-region',style:{shape:'round-rectangle',width:'data(width)',height:'data(height)','background-color':'data(color)','background-image':'data(image)','background-fit':'contain','border-width':0,'z-index-compare':'manual','z-index':0,events:'no','overlay-opacity':0}},
          {selector:'node.spatial-module',style:{'background-opacity':0,'z-index':1}},
          {selector:'edge.spatial-context',style:{'line-style':'dashed','source-label':'data(sceneLabel)','source-text-offset':180,'source-text-margin-y':-18,'font-size':12,'text-wrap':'wrap','text-max-width':170,color:'#53637b','text-background-color':'#fff','text-background-opacity':0.95,'text-background-padding':3}},
          {selector:'edge',style:{'z-index-compare':'manual','z-index':5,width:2.2,'curve-style':'bezier','line-color':'data(color)','target-arrow-color':'data(color)','target-arrow-shape':'triangle','arrow-scale':1.15,'overlay-opacity':0,'underlay-padding':5}},
          {selector:'edge.loop',style:{'curve-style':'bezier','loop-direction':'-45deg','loop-sweep':'70deg','control-point-step-size':180}},
          {selector:'edge.routed',style:{'curve-style':'unbundled-bezier','control-point-weights':e=>e.scratch('controlPointWeights') || [0.5],'control-point-distances':e=>e.scratch('controlPointDistances') || [0]}},
          {selector:'edge.spatial-route',style:{'curve-style':'segments','edge-distances':'node-position','segment-weights':e=>e.scratch('spatialWeights'),'segment-distances':e=>e.scratch('spatialDistances'),'source-endpoint':e=>e.scratch('sourceEndpoint'),'target-endpoint':e=>e.scratch('targetEndpoint')}},
          {selector:'edge.negative',style:{'target-arrow-shape':'tee'}},
          {selector:'edge.inferred',style:{'line-style':'dashed',label:'data(chemicalLabel)','font-size':10,'text-wrap':'ellipsis','text-max-width':135,'text-margin-y':-12,'text-background-color':'#f8faff','text-background-opacity':0.95,'text-background-padding':3,color:'#596373'}},
          {selector:'node.isolated',style:{'border-style':'dashed'}},
          {selector:'node.display-default',style:{'border-style':'dashed','border-color':'#b77d25','border-width':2.5}},
          {selector:'.faded',style:{opacity:0.14}},
          {selector:'node:selected',style:{'border-width':3,'border-color':'#4252af','underlay-color':'#dfe6fc','underlay-opacity':0.7,'underlay-padding':5}},
          {selector:'edge:selected',style:{width:4,'underlay-color':'#b6c5e6','underlay-opacity':0.35,'underlay-padding':5}},
          {selector:'.neighbor',style:{'border-color':'#8496bf','border-width':2}},
        ]});
      const inferredEdges=cy.edges('.inferred');
      const viewer=byId('pathway-viewer');
      // Expose the live instance on its own container for diagnostics and browser verification.
      container._cy=cy;
      const fit=()=>{cy.resize();cy.fit(cy.elements(),36);};
      function layout(solvedLayout=null) {
        status.textContent='Arranging activities…';
        cy.nodes('.activity').removeClass('isolated').filter(n=>n.degree()===0).addClass('isolated');
        const inferredCount=cy.edges('.inferred').length,assertedCount=cy.edges().length-inferredCount;
        byId('graph-summary').textContent=`${nodes.length} activities · ${assertedCount} asserted connections · ${inferredCount} inferred connections`;
        cy.remove(cy.nodes('.spatial-region'));
        cy.nodes('.activity').removeClass('display-default').unlock().grabify();
        const disconnected=cy.nodes('.activity').filter(n=>n.degree()===0);
        const connected=cy.elements().not(disconnected);
        // Dagre's control-point routing does not support self-loops. Cytoscape
        // renders those separately; they do not change the rank assignment.
        const routed=connected.not(cy.edges().filter(e=>e.source().id()===e.target().id()));
        cy.edges().removeClass('routed spatial-route spatial-context');
        routed.layout({name:'dagre',rankDir:spatial?'LR':byId('graph-direction').value,nodeSep:38,rankSep:inferredCount?170:52,edgeSep:20,ranker:'network-simplex',fit:false,animate:false,nodeDimensionsIncludeLabels:false,useDagreEdgeControlPoints:true,automaticDagreEdgeStyle:false}).run();
        routed.edges().addClass('routed');
        if(disconnected.length) {
          const box=connected.nodes().length?connected.boundingBox():{x1:0,y2:-100,w:0};
          const columns=Math.max(1,Math.ceil(Math.sqrt(disconnected.length*(cy.width()/cy.height())*0.55)));
          disconnected.forEach((node,i)=>node.position({x:box.x1+102+(i%columns)*240,y:box.y2+160+Math.floor(i/columns)*150}));
        }
        if(spatial && scene?.available) {
          const order=Object.fromEntries(cy.nodes('.activity').map(n=>[n.id(),n.position('x')]));
          const arrangement=solvedLayout || AmigoSpatial.arrange(scene,order);
          const violations=AmigoSpatial.validate(scene,arrangement);
          if(violations.length) throw new Error('Spatial constraints failed: '+violations.join('; '));
          container._scene={...scene,layout:arrangement};
          cy.edges().removeClass('routed spatial-route spatial-context');
          cy.add(AmigoSpatial.scenery(arrangement));
          for(const glyph of scene.glyphs)if(glyph.locationResolution?.basis==='display_default')cy.getElementById(glyph.id).addClass('display-default');
          for(const edge of scene.edges)if(edge.presentation)cy.getElementById(edge.id).data('sceneLabel',edge.presentation.label).addClass('spatial-context');
          cy.nodes('.activity').positions(n=>arrangement.positions[n.id()]).lock().ungrabify();
          for(const edge of cy.edges()) {
            const route=arrangement.routes[edge.id()];if(!route)continue;
            const a=edge.source().position(),b=edge.target().position(),dx=b.x-a.x,dy=b.y-a.y,length=Math.hypot(dx,dy);
            edge.scratch('spatialWeights',route.points.map(p=>((p.x-a.x)*dx+(p.y-a.y)*dy)/(length*length)));
            edge.scratch('spatialDistances',route.points.map(p=>((p.y-a.y)*dx-(p.x-a.x)*dy)/length));
            edge.scratch('sourceEndpoint',route.sourceEndpoint);edge.scratch('targetEndpoint',route.targetEndpoint);
            edge.addClass('spatial-route');
          }
        } else container._scene=null;
        fit();
        const isolated=disconnected.length;
        const warning=`${omitted?omitted+' connections refer to activities outside this model; see the causal relationship table. ':''}${graph.duplicate_activity_ids.length?'Repeated activity IDs are displayed as separate source records. ':''}${ambiguous?ambiguous+' assertions have ambiguous target IDs and are not drawn; see the causal relationship table. ':''}`;
        const inferenceNote=inferredToggle.checked?'Dashed arrows are inferred from shared molecule instances; select one to inspect its supporting associations.':'Inferred edges are hidden.';
        status.textContent=`${isolated?isolated+' activities have no visible connections. ':''}${warning}Repeated assertions share one arrow with all source evidence retained. ${inferenceNote}`;
        if(spatial) status.textContent=`${scene.unplaced?scene.unplaced+' activities have unresolved placement. ':''}${warning}Positions use recorded locations and ${scene.automatic?'ontology-supported assignments'+(scene.defaulted?' with marked display defaults':''):'cited template interpretations'}. ${inferenceNote} Select a card to inspect its placement.`;
        container.dataset.view=spatial?'spatial':'causal';
        container.dataset.ready='true';
      }
      function clear() {cy.elements().unselect().removeClass('faded neighbor');selector.value='';inspector.innerHTML=initial;byId('graph-clear').disabled=true;}
      function inspect(element) {
        cy.elements().removeClass('faded neighbor');
        const nearby=element.isNode()?element.closedNeighborhood():element.union(element.connectedNodes());
        cy.elements().not('.spatial-region').not(nearby).addClass('faded');nearby.nodes().not(element).addClass('neighbor');
        byId('graph-clear').disabled=false;
        if(element.isNode()) {
          const a=activities.get(element.id());selector.value=a.id;
          const incident=element.connectedEdges();
          inspector.innerHTML=`<div><p class="eyebrow">Selected activity</p><h3>${ref(a.enabled_by?.term,name(a.enabled_by?.term || a.id))}</h3><p>${ref(a.molecular_function?.term)}</p><p class="section-note">${a.occurs_in?'Occurs in '+ref(a.occurs_in.term):'Location not recorded'}</p>${a.part_of?'<p>Part of '+ref(a.part_of.term)+'</p>':''}<a class="graph-evidence-link" href="#activity-${encodeURIComponent(a.source_id)}">Activity evidence & full record ↓</a></div><div><h4>Connections <span class="muted">(${incident.length})</span></h4>${incident.length?'<ul class="graph-connections">'+incident.map(e=>`<li><button class="graph-edge-link" data-edge="${esc(e.id())}"><span class="connection-dot ${e.data('sign')}"></span>${esc(e.source().data('name'))} <span class="muted">${esc(e.data('relation'))}</span> ${esc(e.target().data('name'))}</button></li>`).join('')+'</ul>':'<p>No visible connections for this activity.</p>'}</div>`;
          inspector.querySelectorAll('[data-edge]').forEach(b=>b.onclick=()=>select(cy.getElementById(b.dataset.edge)));
        } else {
          selector.value='';const e=element.data(),a=activities.get(e.source),b=activities.get(e.target);
          const supports=e.supports.map(s=>`<section class="graph-intermediate"><h4>Via ${ref(moleculeTerm(s.molecule))}</h4><p class="mono">Molecule instance: ${esc(s.molecule)}</p><details open><summary>Producer association</summary>${tree(s.upstream)}</details><details open><summary>Consumer association</summary>${tree(s.downstream)}</details></section>`).join('');
          inspector.innerHTML=`<div><p class="eyebrow">Selected connection</p><h3>${esc(name(a.enabled_by?.term || a.id))} → ${esc(name(b.enabled_by?.term || b.id))}</h3><p><strong>${esc(e.relation)}</strong> ${e.explicit?ref(e.predicate,e.predicate):''}</p><p class="section-note">${e.explicit?'Source assertions are grouped by source, predicate and target; all evidence is retained.':'This connection is inferred from two recorded associations to the same molecule instance. It is not an asserted causal relationship.'}</p></div><div>${e.explicit?`<details open><summary>Connection evidence & provenance (${e.associations.length} source records)</summary>${tree(e.associations)}</details>`:''}${supports}</div>`;
        }
      }
      function placement(id) {
        if(!spatial || !scene?.available)return;
        const g=scene.glyphs.find(g=>g.id===id);
        if(!g)return;
        const detail=document.createElement('div');detail.className='spatial-placement';
        detail.innerHTML=`<h4>Spatial placement</h4><p>${esc(scene.regionLabels[g.region] || g.region)}${g.role!==scene.definition.default_role?' · '+esc(g.role):''}</p><p>${esc(g.reason)}</p>${g.locationResolution?.path?.length?'<details class="spatial-ontology-path" open><summary>Ontology placement path</summary>'+g.locationResolution.path.map(e=>'<p>'+ref(e.subject)+' → '+esc(e.predicate)+' → '+ref(e.object)+'</p>').join('')+'<p>Ontology snapshot: '+esc(g.locationResolution.ontologySource?.build_id || 'unspecified')+'</p></details>':''}${g.source.association?'<details><summary>Recorded location & evidence</summary>'+tree(g.source.association)+'</details>':''}<p class="section-note">${esc(scene.convention)}</p>`;
        if(g.locationResolution?.basis==='display_default') {
          const resolution=g.locationResolution,section=document.createElement('div');section.className='spatial-default-evidence';
          section.innerHTML='<h4>Display default</h4><p>'+esc(resolution.label)+' · '+esc(resolution.rule)+'</p><p>Recorded location: '+ref(g.source.location)+'. Display region: '+esc(scene.regionLabels[g.region])+'.</p>'+resolution.context.map(c=>'<p>'+esc(c.path)+': '+ref(c.term)+' matches '+ref(c.root)+'.</p>').join('')+'<p>Taxon: '+ref(resolution.taxon.id)+' within '+ref(resolution.taxon.root)+'. Snapshot: '+esc(resolution.ontologySource?.build_id || 'unspecified')+'.</p>';
          detail.append(section);
        }
        if(g.roleResolution) {
          const role=g.roleResolution,section=document.createElement('div');section.className='spatial-role-evidence';
          section.innerHTML='<h4>Automatic role matching</h4><p>'+esc(role.ambiguous?'Ambiguous role; generic activity retained.':role.rule?'Matched '+role.role+' from function and location ancestry.':'No configured specialized role matched; generic activity retained.')+'</p>'+[role.functionPath,role.locationPath].flat().map(e=>'<p>'+ref(e.subject)+' → '+esc(e.predicate)+' → '+ref(e.object)+'</p>').join('')+(role.rule?'<p>Rule roots: '+ref(role.rule.function_root)+'; '+ref(role.rule.location_root)+'</p>':'');
          detail.append(section);
        }
        inspector.append(detail);
      }
      function automaticEvidence() {
        const matches=scene.matches || [];
        return '<div class="spatial-automatic"><p><strong>Automatic matching</strong> · '+esc(scene.matchingNotice)+'</p>'+
          (!scene.ontologyAvailable?'<p>Ontology ancestry is unavailable. Only exact configured roots can match; remaining placements stay unresolved.</p>':'')+
          (scene.variant?'<p>Display policy: <strong>'+esc(scene.variant.label)+'</strong>, selected by ontology-supported locations: '+scene.variant.regions.map(id=>esc(scene.regionLabels[id])).join('; ')+'.</p>':!matches.some(m=>m.scaffold)?'<p>No signaling scaffold matched. Showing recorded compartment panels.</p>':'')+
          (scene.contexts?.length?'<p>Recorded location context: '+scene.contexts.map(id=>ref(id)).join('; ')+'. Shared context terms do not establish a single physical cell.</p>':'')+
          (scene.defaulted?'<p class="spatial-default-notice"><strong>Display defaults: '+scene.defaulted+'</strong> · Dashed amber cards use an assumed compartment. Their source locations are unchanged; select a card to inspect the rule.</p>':'')+
          '<details><summary>Matched causal motifs ('+matches.length+')</summary>'+matches.map(m=>'<p><strong>'+esc(m.label)+'</strong>: '+Object.entries(m.bindings).map(([role,id])=>esc(role)+' = '+ref(id)).join('; ')+'</p>'+m.assertions.map(e=>'<p>'+ref(e.source)+' → '+ref(e.assertion.predicate)+' → '+ref(e.target)+'</p>').join('')).join('')+'</details>'+
          (scene.matchTruncated?'<p>Additional matches were omitted at the configured display limit.</p>':'')+'</div>';
      }
      function moduleEvidence(module) {
        return `<section class="spatial-module-evidence"><h4>${esc(module.label)} · template interpretation</h4><p>${esc(module.description)}</p><ul>${module.evidence.map(e=>`<li>${ref(e.reference)} — ${esc(e.supports)}</li>`).join('')}</ul></section>`;
      }
      function contextEvidence(element) {
        if(!spatial || !scene?.available)return;
        const edge=element.isEdge()?scene.edges.find(e=>e.id===element.id()):null;
        const modules=scene.modules.filter(m=>element.isNode()?(m.members.includes(element.id()) || m.target===element.id() || m.ligand===element.id()):m.id===edge?.presentation?.module);
        if(!modules.length)return;
        const detail=document.createElement('div');detail.className='spatial-placement spatial-context-evidence';
        const g=element.isNode()?scene.glyphs.find(g=>g.id===element.id()):null;
        detail.innerHTML=(g?.placement?.basis==='template_evidence'?'<p><strong>Template-supplied sidedness</strong> · The source location assertion is unchanged.</p>':'')+modules.map(moduleEvidence).join('');
        inspector.append(detail);
      }
      function select(element) {cy.elements().unselect();element.select();inspect(element);if(element.isNode())placement(element.id());contextEvidence(element);}
      cy.on('tap','node.activity, edge',evt=>select(evt.target));
      cy.on('tap',evt=>{if(evt.target===cy)clear();});
      cy.on('mouseover','node.activity, edge',()=>{container.style.cursor='pointer';});
      cy.on('mouseout','node.activity, edge',()=>{container.style.cursor='grab';});
      selector.onchange=()=>{if(!selector.value){clear();return;}const node=cy.getElementById(selector.value);select(node);cy.animate({center:{eles:node},zoom:Math.max(cy.zoom(),0.9)},{duration:200});};
      byId('graph-clear').onclick=clear;byId('graph-fit').onclick=fit;
      function saveLayoutURL() {
        const params=new URLSearchParams(location.search);
        if(spatial)params.set('layout','spatial');else params.delete('layout');
        if(spatial && placementSelect.value==='z3')params.set('solver','z3');else params.delete('solver');
        history.replaceState(null,'',location.pathname+(params.size?'?'+params:'')+location.hash);
      }
      async function refreshLayout() {
        const generation=++layoutGeneration;
        solverRequest?.abort();solverRequest=null;
        cy.stop();clear();solverNote.hidden=true;solverNote.textContent='';
        spatial=view.value==='spatial' && scene?.available;
        byId('graph-direction').disabled=spatial;
        byId('graph-placement-control').hidden=!spatial;
        spatialNote.hidden=!spatial;
        container.dataset.solver=spatial?'lanes':'none';
        container.dataset.solverStatus='ready';
        try {layout();} catch(error) {
          // Keep the source graph usable when a new model version cannot fit.
          spatial=false;view.value='causal';byId('graph-direction').disabled=false;
          byId('graph-placement-control').hidden=true;
          layout();spatialNote.hidden=false;
          spatialNote.textContent='Spatial layout unavailable. '+error.message+' The causal graph is shown.';
          container.dataset.solver='none';
        }
        saveLayoutURL();
        if(!spatial || placementSelect.value!=='z3')return;
        const baseline=container._scene.layout;
        const controller=new AbortController();solverRequest=controller;
        const timeout=setTimeout(()=>controller.abort(),12000);
        container.dataset.solverStatus='pending';
        solverNote.hidden=false;solverNote.textContent='Solving placement constraints… Template lanes remain visible.';
        try {
          const response=await fetch('/api/spatial/layout',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify(AmigoSpatial.solverRequest(scene,baseline)),signal:controller.signal});
          if(!response.ok)throw new Error(response.status===422?'This scene exceeds the supported solver input or size limits.':'The layout service is unavailable.');
          const result=await response.json();
          if(generation!==layoutGeneration || cy.destroyed())return;
          const proven=result.status==='optimal';
          if(!proven && result.status!=='feasible')throw new Error(result.status==='unsat'?'Conflicting requirements: '+(result.conflicts || []).join(', '):'The solver did not prove an optimum within its budget.');
          const arrangement=AmigoSpatial.place(scene,baseline,result.positions);
          const violations=AmigoSpatial.validate(scene,arrangement);
          if(violations.length)throw new Error('The solved layout failed validation.');
          layout(arrangement);container._scene.solver=result;
          container.dataset.solver='z3';container.dataset.solverStatus='ready';
          const scores=result.objectives.map((score,i)=>`<li>${esc(score.id.replaceAll('_',' '))}: ${esc(result.baseline_objectives[i].value)} → ${esc(score.value)}</li>`).join('');
          solverNote.innerHTML=`<strong>Constraint placement</strong> · ${result.constraints.length} hard rules satisfied.${proven?'':' Best arrangement found in the time limit, not proven to be the best possible.'} <details><summary>Why this layout?</summary><ul>${result.constraints.map(c=>`<li>${esc(c.description)}</li>`).join('')}</ul><p>Preferences are ranked in order; lower scores are better. Template lanes → constraint placement:</p><ul>${scores}</ul><p>${proven?'Stable activity-ID tie-breaking.':'Another run may arrange it differently.'} Z3 ${esc(result.solver_version)} · ${esc(result.elapsed_ms)} ms. Compartment geometry and edge routing use the configured layout.</p></details>`;
        } catch(error) {
          if(generation!==layoutGeneration || cy.destroyed())return;
          container.dataset.solver='lanes';container.dataset.solverStatus='fallback';
          solverNote.textContent='Template lanes shown. '+(error.name==='AbortError'?'The solver request timed out.':error.message);
        } finally {clearTimeout(timeout);if(solverRequest===controller)solverRequest=null;}
      }
      inferredToggle.onchange=()=>{
        if(inferredToggle.checked)inferredEdges.restore();else inferredEdges.remove();
        if(scene?.available)scene.edges=sceneEdges.filter(e=>cy.getElementById(e.id).length);
        refreshLayout();
      };
      view.onchange=refreshLayout;
      placementSelect.onchange=refreshLayout;
      byId('graph-direction').onchange=refreshLayout;
      byId('graph-reset').onclick=refreshLayout;
      const zoom=factor=>cy.zoom({level:Math.max(cy.minZoom(),Math.min(cy.maxZoom(),cy.zoom()*factor)),renderedPosition:{x:cy.width()/2,y:cy.height()/2}});
      byId('graph-zoom-in').onclick=()=>zoom(1.25);byId('graph-zoom-out').onclick=()=>zoom(0.8);
      byId('graph-expand').onclick=()=>{viewer.classList.toggle('expanded');byId('graph-expand').textContent=viewer.classList.contains('expanded')?'Collapse':'Expand';fit();};
      byId('graph-export').onclick=async()=>{
        const button=byId('graph-export');button.disabled=true;
        try {await savePng(cy,model.id.replace(/[^a-zA-Z0-9_-]/g,'_')+(spatial?'-spatial.png':'-activities.png'));}catch(e){status.textContent='Image export failed: '+e.message;}finally{button.disabled=false;}
      };
      const observer=observeSize(container,cy);
      window.addEventListener('pagehide',event=>{if(!event.persisted){layoutGeneration++;solverRequest?.abort();observer.disconnect();cy.destroy();}},{once:true});
      byId('graph-direction').value=window.innerWidth<700?'TB':'LR';
      layout();viewer.querySelectorAll('.pathway-controls button').forEach(b=>b.disabled=false);
      const [catalog,definition]=await Promise.all([catalogRequest,definitionRequest]);
      // Null deliberately prevents compile() defaulting back to unpinned catalog data.
      let ontology=build && catalog?.ontology?.source?.build_id===build?catalog.ontology:null;
      if(!ontology && window.AmigoSpatial && build && definition && model.activities.length<=definition.matching.max_activities) {
        try {
          const terms=AmigoSpatial.ontologyTerms(model).filter(id=>/^GO:\d{7}$/.test(id));
          const taxon=/^NCBITaxon:\d+$/.test(model.taxon)?model.taxon:undefined;
          const parts=await Promise.all(Array.from({length:Math.ceil(terms.length/24)},async(_,i)=>{
            const response=await fetch('/api/spatial/ontology',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({locations:terms.slice(i*24,(i+1)*24),taxon,view:build}),signal:AbortSignal.timeout(12000)});
            if(!response.ok)throw new Error('Ontology unavailable');return response.json();
          }));
          if(parts.some(p=>p.source?.build_id!==build))throw new Error('Ontology snapshot does not match the model');
          if(parts.length)ontology={source:parts[0].source,taxon:parts[0].taxon,nodes:[...new Map(parts.flatMap(p=>p.nodes).map(n=>[n.id,n])).values()],edges:[...new Map(parts.flatMap(p=>p.edges).map(e=>[[e.subject,e.predicate,e.object].join('|'),e])).values()]};
        } catch { /* Exact roots and compartment panels remain available. */ }
      }
      try {scene=!window.AmigoSpatial?{available:false,reason:'Spatial scene library could not be loaded.'}:catalog?AmigoSpatial.compile(displayModel,catalog,ontology,definition,{example:exampleMode,edges:graph.edges.map(e=>({id:e.id,source:e.source,target:e.target,kind:e.explicit?'causal':'inferred',assertion:e.associations[0] || {}}))}):{available:false,reason:'Spatial templates could not be loaded.'};}
      catch {scene={available:false,reason:'Spatial template data could not be read.'};}
      sceneEdges=scene.edges || [];
      if(scene.available)scene.edges=sceneEdges.filter(e=>cy.getElementById(e.id).length);
      view.querySelector('[value=spatial]').disabled=!scene.available;
      view.title=scene.available?'Switch between causal connections and recorded spatial context':scene.reason;
      const examples=(Array.isArray(catalog?.models)?catalog.models:[]).map(b=>`<a href="/gocams/${encodeURIComponent(b.model)}?layout=spatial&scene=example#graph">${esc(b.label)}</a>`).join(' · ');
      if(scene.available) {
        spatialNote.innerHTML=`${scene.exampleNotice?'<p class="spatial-example-notice"><strong>Example scene</strong> · '+esc(scene.exampleNotice)+'</p>':''}<strong>${esc(scene.label)}</strong>${scene.boundaryLabel?'<span class="spatial-band-key"></span><span>'+esc(scene.boundaryLabel)+'</span>':''}<span>${esc(scene.contextNote || scene.convention)}</span>${scene.automatic?automaticEvidence():''}${scene.modules.length?'<details><summary>Scene modules & evidence</summary>'+scene.modules.map(moduleEvidence).join('')+'</details>':''}${scene.diagnostics.length?'<details class="spatial-diagnostics"><summary>Placement diagnostics ('+scene.diagnostics.length+')</summary><ul>'+scene.diagnostics.map(d=>'<li>'+ref(d.activity)+' · '+(d.location?ref(d.location):'Location not recorded')+' · '+esc(d.code)+': '+esc(d.reason)+'</li>').join('')+'</ul></details>':''}${scene.moduleIssues.length?'<p>'+scene.moduleIssues.map(esc).join(' ')+'</p>':''}<details><summary>${scene.automatic?'Template & provenance':'Template & examples'}</summary><p>Source locations remain on every card. Inspect an activity for its role and placement provenance. Activities remain distinct and no transport is inferred. Drag the background to pan; positions are constrained to their regions.</p><p>${examples}</p></details>`;
        if(new URLSearchParams(location.search).get('layout')==='spatial') {view.value='spatial';view.onchange();}
      } else {
        spatialNote.hidden=false;
        spatialNote.innerHTML=`<details><summary>${esc(scene.reason)}</summary><p>${examples || 'The causal graph and source evidence remain available.'}</p></details>`;
      }
      container.dataset.spatialReady='true';
    } catch(e) {status.textContent=e.message+' The activity and causal relationship tables remain available in the Activities tab.';container.dataset.error='true';if(cy)cy.destroy();}
  }
  return {shell,mount,load,loadCytoscape,card,observeSize,savePng};
})();
