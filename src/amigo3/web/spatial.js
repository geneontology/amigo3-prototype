/* Generic scene operations. Biological vocabulary and layout policy come from
 * the explicit scene template; example bindings remain separate input data. */
window.AmigoSpatial = (() => {
  const hierarchyPredicates=new Set(['is_a','part_of','BFO:0000050']);
  function resolveLocation(term, ontology, definition) {
    const unresolved=definition.unresolved_region;
    if(!term)return {region:unresolved,code:'missing_location',reason:'Location not recorded.'};
    const locations=new Map(definition.location_roots.map(r=>[r.term,r.region]));
    const adjacency=new Map();
    for(const edge of ontology?.edges || []) {
      if(!hierarchyPredicates.has(edge.predicate))continue;
      if(!adjacency.has(edge.subject))adjacency.set(edge.subject,[]);
      adjacency.get(edge.subject).push(edge);
    }
    function ancestors(start) {
      const paths=new Map([[start,[]]]),queue=[start];
      for(let i=0;i<queue.length;i++)for(const edge of (adjacency.get(queue[i]) || []).slice().sort((a,b)=>a.predicate.localeCompare(b.predicate)||a.object.localeCompare(b.object))) {
        if(paths.has(edge.object))continue;
        paths.set(edge.object,[...paths.get(queue[i]),edge]);queue.push(edge.object);
      }
      return paths;
    }
    const paths=ancestors(term);
    let candidates=[...paths.keys()].filter(id=>locations.has(id));
    candidates=candidates.filter(id=>!candidates.some(other=>other!==id && ancestors(other).has(id)));
    const regions=new Set(candidates.map(id=>locations.get(id)));
    if(regions.size!==1)return {region:unresolved,code:regions.size?'ambiguous_region':'no_supported_compartment',
      candidates,reachable_terms:[...paths.keys()].sort(),ontologySource:ontology?.source || null,
      reason:regions.size?'Ontology supports multiple incomparable display regions; placement remains unresolved.':'No configured compartment ancestor; the source location is retained without a spatial assignment.'};
    const root=candidates.sort((a,b)=>paths.get(a).length-paths.get(b).length || a.localeCompare(b))[0];
    return {region:locations.get(root),root,path:paths.get(root),basis:root===term?'recorded_location':'ontology_ancestry',ontologySource:ontology?.source || null,
      reason:root===term?'Exact recorded location matches a configured region.':'Display region follows the recorded location’s directed is_a/part_of ancestry.'};
  }

  // Separate traversals: function classification must never use part_of.
  function ancestry(ontology, predicates) {
    const adjacency=new Map(),cache=new Map();
    for(const edge of ontology?.edges || [])if(predicates.has(edge.predicate)) {
      if(!adjacency.has(edge.subject))adjacency.set(edge.subject,[]);
      adjacency.get(edge.subject).push(edge);
    }
    return start=>{
      if(cache.has(start))return cache.get(start);
      const paths=new Map(start?[[start,[]]]:[]),queue=start?[start]:[];
      for(let i=0;i<queue.length;i++)for(const edge of (adjacency.get(queue[i]) || []).slice().sort((a,b)=>a.predicate.localeCompare(b.predicate)||a.object.localeCompare(b.object))) {
        if(paths.has(edge.object))continue;
        paths.set(edge.object,[...paths.get(queue[i]),edge]);queue.push(edge.object);
      }
      cache.set(start,paths);return paths;
    };
  }

  function associationChain(association, path) {
    const chain=[];
    for(let a=association;a;a=a.part_of,path+='.part_of')if(a.term)chain.push({term:a.term,path,type:a.type});
    return chain;
  }

  function ontologyTerms(model) {
    return [...new Set((model.activities || []).flatMap(a=>[
      a.molecular_function?.term,...associationChain(a.occurs_in,'occurs_in').map(c=>c.term),
      ...associationChain(a.part_of,'part_of').map(c=>c.term)
    ]).filter(Boolean))].sort();
  }

  function applyDisplayDefault(activity, model, resolution, ontology, definition, functions, locations) {
    if(resolution.code!=='no_supported_compartment')return resolution;
    // Explicit nested location context wins before any display assumption.
    const explicit=associationChain(activity.occurs_in?.part_of,'occurs_in.part_of')
      .filter(c=>c.type==='CellularAnatomicalEntityAssociation')
      .map(c=>({context:c,resolution:resolveLocation(c.term,ontology,definition)}));
    if(explicit.length) {
      const supported=explicit.filter(c=>!c.resolution.code);
      if(new Set(supported.map(c=>c.resolution.region)).size===1 && !explicit.some(c=>c.resolution.code==='ambiguous_region')) {
        const match=supported[0];
        return {...match.resolution,basis:'recorded_context',context:match.context,
          reason:'Placement follows explicit part_of context in the recorded location association.'};
      }
      // An unresolved or conflicting explicit location is a curation question;
      // a default must not hide it.
      return resolution;
    }
    if(!model.taxon || ontology?.taxon?.id!==model.taxon)return resolution;
    const processes=associationChain(activity.part_of,'part_of');
    for(const rule of definition.display_defaults || []) {
      if(!ontology.taxon.ancestors.includes(rule.taxon_root) || !locations(activity.occurs_in?.term).has(rule.location_root))continue;
      const context=rule.context_any.flatMap(selector=>{
        const terms=selector.aspect==='function'?[{term:activity.molecular_function?.term,path:'molecular_function'}]:processes;
        const ancestors=selector.aspect==='function'?functions:locations;
        return terms.filter(c=>ancestors(c.term).has(selector.root)).map(c=>({...c,root:selector.root,ontologyPath:ancestors(c.term).get(selector.root)}));
      });
      if(!context.length)continue;
      return {region:rule.region,basis:'display_default',rule:rule.id,label:rule.label,reason:rule.reason,
        root:rule.location_root,path:locations(activity.occurs_in.term).get(rule.location_root),context,
        taxon:{id:model.taxon,root:rule.taxon_root},ontologySource:ontology.source || null};
    }
    return resolution;
  }

  function compile(model, catalog={}, ontology=catalog?.ontology, definition=catalog?.sceneTemplate, options={}) {
    if(options.example)return compileExample(model,catalog,ontology,definition,options);
    if(!definition)return {available:false,reason:'Spatial scene configuration could not be loaded.'};
    const activities=model.activities || [],limits=definition.matching;
    if(!activities.length)return {available:false,reason:'No activity instances are recorded in this model.'};
    if(activities.length>limits.max_activities || (options.edges?.length ?? activities.reduce((n,a)=>n+(a.causal_associations || []).length,0))>limits.max_edges)
      return {available:false,reason:`This spatial prototype supports up to ${limits.max_activities} activities and ${limits.max_edges} connections; the causal graph remains available.`};
    const functions=ancestry(ontology,new Set(['is_a'])),locations=ancestry(ontology,hierarchyPredicates);
    const diagnostics=[];
    const glyphs=activities.map(a=>{
      const functionTerm=a.molecular_function?.term,location=a.occurs_in?.term;
      let candidates=definition.role_rules.filter(r=>functions(functionTerm).has(r.function_root) && locations(location).has(r.location_root));
      // Prefer a strictly more specific rule only when both requirements imply the broader one.
      candidates=candidates.filter(r=>!candidates.some(other=>other!==r &&
        functions(other.function_root).has(r.function_root) && locations(other.location_root).has(r.location_root) &&
        (!functions(r.function_root).has(other.function_root) || !locations(r.location_root).has(other.location_root))));
      candidates.sort((a,b)=>a.role.localeCompare(b.role)||a.function_root.localeCompare(b.function_root)||a.location_root.localeCompare(b.location_root));
      const ambiguous=new Set(candidates.map(r=>r.role)).size>1,rule=ambiguous?null:candidates[0];
      const resolution=applyDisplayDefault(a,model,resolveLocation(location,ontology,definition),ontology,definition,functions,locations);
      if(resolution.code)diagnostics.push({activity:a.id,location:location || null,...resolution});
      if(ambiguous)diagnostics.push({activity:a.id,location:location || null,code:'ambiguous_role',reason:'Multiple incomparable role rules match; the activity retains its generic role.',candidates});
      const roleResolution={role:rule?.role || definition.default_role,function:functionTerm || null,location:location || null,
        rule:rule || null,candidates,ambiguous,functionPath:rule?functions(functionTerm).get(rule.function_root):[],
        locationPath:rule?locations(location).get(rule.location_root):[],ontologySource:ontology?.source || null};
      return {id:a.id,kind:'activity',role:roleResolution.role,region:resolution.region,locationResolution:resolution,roleResolution,
        source:{activity:a.id,function:functionTerm || null,location:location || null,locationPath:'occurs_in',association:a.occurs_in || null},reason:resolution.reason};
    });
    const ids=new Set(glyphs.map(g=>g.id)),edges=options.edges || [];
    if(!options.edges)for(const a of activities)for(const [i,e] of (a.causal_associations || []).entries())if(ids.has(e.downstream_activity))
      edges.push({id:'edge:'+a.id+':'+i,kind:'causal',source:a.id,target:e.downstream_activity,assertion:e});
    const matches=[];
    let truncated=false;
    for(const pattern of definition.patterns || []) {
      const visit=(i,binding)=>{
        if(i===pattern.nodes.length) {
          const supporting=pattern.edges.map(required=>edges.filter(e=>e.source===binding[required.source] && e.target===binding[required.target] && required.predicates.includes(e.assertion.predicate)));
          if(supporting.some(es=>!es.length))return;
          if(matches.length>=limits.max_matches){truncated=true;return;}
          matches.push({pattern:pattern.id,label:pattern.label,scaffold:!!pattern.scaffold,bindings:{...binding},
            assertions:[...new Map(supporting.flat().map(e=>[e.id,e])).values()]});return;
        }
        const node=pattern.nodes[i];
        for(const g of glyphs.filter(g=>g.role===node.role).sort((a,b)=>a.id.localeCompare(b.id))) {
          if(Object.values(binding).includes(g.id))continue;
          binding[node.name]=g.id;visit(i+1,binding);delete binding[node.name];
        }
      };
      visit(0,{});
    }
    // The first matching display policy wins. Its trigger is occupied ontology-
    // resolved regions, never model identity, title, or inferred cell identity.
    const variant=(definition.scene_variants || []).find(v=>glyphs.some(g=>v.regions_any.includes(g.region)));
    const mode=variant?.mode || (matches.some(m=>m.scaffold)?'scaffold':'panels');
    const contexts=[...new Set(activities.flatMap(a=>{
      const terms=[];
      for(let association=a.occurs_in?.part_of;association;association=association.part_of)
        if(association.term)terms.push(association.term);
      return terms;
    }))].sort();
    const regionLabels=Object.fromEntries(definition.regions.map(r=>[r.id,ontology?.nodes?.find(n=>n.id===r.label_term)?.label || r.label]));
    return {available:true,template:definition.id,definition,mode,label:variant?.label || (mode==='panels'?definition.fallback.label:definition.label),
      convention:variant?.convention || (mode==='panels'?definition.fallback.convention:definition.convention),regionLabels,
      variant:variant?{id:variant.id,label:variant.label,regions:variant.regions_any.filter(id=>glyphs.some(g=>g.region===id))}:null,contexts,
      boundaryLabel:mode==='panels'?null:regionLabels[definition.boundary_region],glyphs,edges,modules:[],moduleIssues:[],diagnostics,
      matches,matchTruncated:truncated,automatic:true,matchingNotice:definition.matching.notice,
      ontologyAvailable:!!ontology,provenance:{model:model.id,ontology:ontology?.source || null},
      defaulted:glyphs.filter(g=>g.locationResolution.basis==='display_default').length,
      unplaced:glyphs.filter(g=>g.region===definition.unresolved_region).length};
  }

  function panelConstraints(scene) {
    const occupied=new Set(scene.glyphs.map(g=>g.region));
    const variant=(scene.definition.scene_variants || []).find(v=>v.regions_any.some(id=>occupied.has(id)));
    return (variant?.constraints || []).filter(r=>occupied.has(r.before) && occupied.has(r.after));
  }

  function arrangePanels(scene,order) {
    const {geometry,fallback}=scene.definition,positions={},regions=[];
    const columns=Math.min(geometry.max_columns,Math.max(geometry.min_columns,scene.glyphs.length));
    const width=columns*geometry.column_step+geometry.width_padding;
    let top=0;
    // Stable topological ordering implements configured relative relationships.
    // Unrelated regions retain configuration order; absent regions add no geometry.
    const pending=scene.definition.regions.filter(r=>scene.glyphs.some(g=>g.region===r.id)),ordered=[];
    const constraints=panelConstraints(scene);
    while(pending.length) {
      const i=pending.findIndex(r=>!constraints.some(c=>c.after===r.id && pending.some(p=>p.id===c.before)));
      if(i<0)throw new Error('Conflicting compartment ordering constraints.');
      ordered.push(pending.splice(i,1)[0]);
    }
    for(const spec of ordered) {
      const items=scene.glyphs.filter(g=>g.region===spec.id).sort((a,b)=>(order[a.id] || 0)-(order[b.id] || 0)||a.id.localeCompare(b.id));
      if(!items.length)continue;
      for(const rule of constraints.filter(c=>c.after===spec.id)) {
        const before=regions.find(r=>r.id===rule.before);
        top=Math.max(top,before.y+before.height/2+rule.gap);
      }
      const height=Math.ceil(items.length/columns)*geometry.row_step+fallback.height_padding;
      regions.push({id:spec.id,label:scene.regionLabels[spec.id],subtitle:spec.subtitle,bands:spec.bands,color:spec.color || '#f1f3f6',x:width/2,y:top+height/2,width,height});
      items.forEach((g,i)=>{
        const count=Math.min(columns,items.length-Math.floor(i/columns)*columns);
        positions[g.id]={x:(width-(count-1)*geometry.column_step)/2+(i%columns)*geometry.column_step,y:top+fallback.row_offset+Math.floor(i/columns)*geometry.row_step};
      });
      top+=height+fallback.gap;
    }
    const layout={positions,regions,width,groups:[],boundaryY:null};
    layout.routes=routeEdges(scene,layout);return layout;
  }

  function compileExample(model, catalog, ontology=catalog?.ontology, definition=catalog?.sceneTemplate, options={}) {
    if(!definition)return {available:false,reason:'Spatial scene configuration could not be loaded.'};
    const binding = catalog.models?.find(b=>b.model===model.id);
    if(!binding || binding.template!==definition.id)
      return {available:false,reason:'No spatial template is bound to this model yet.'};
    const activities = new Map(model.activities.map(a=>[a.id,a]));
    const roles = new Map(binding.bindings.map(b=>[b.activity,b]));
    const matches = b => {
      const a=activities.get(b.activity);
      return a && a.molecular_function?.term===b.function && (a.occurs_in?.term || null)===b.location;
    };
    const anchors=binding.bindings.filter(b=>definition.anchors.roles.includes(b.role));
    if(!definition.anchors.roles.every(role=>anchors.some(b=>b.role===role)) || !anchors.every(matches))
      return {available:false,reason:'Recorded anchor activities no longer match this spatial template.'};
    const connection=definition.anchors.connection;
    const targets=new Set(anchors.filter(b=>b.role===connection.target_role).map(b=>b.activity));
    if(!anchors.filter(b=>b.role===connection.source_role).some(b=>(activities.get(b.activity).causal_associations || []).some(e=>targets.has(e.downstream_activity))))
      return {available:false,reason:'The source no longer connects the configured anchor roles.'};
    const glyphs=model.activities.map(a=>{
      const b=roles.get(a.id), matched=b && matches(b);
      const resolution=matched?resolveLocation(b.location,ontology,definition):null;
      const region=resolution?.region || definition.unresolved_region;
      return {id:a.id,kind:'activity',role:matched?b.role:definition.default_role,region,locationResolution:resolution,
        source:{activity:a.id,location:a.occurs_in?.term || null,locationPath:'occurs_in',association:a.occurs_in || null},
        reason:resolution?.reason || (!a.occurs_in?'Location not recorded.':'Activity is new or its binding has changed.')};
    });
    const ids=new Set(activities.keys()),edges=options.edges || [];
    if(!options.edges)for(const a of model.activities) for(const [i,e] of (a.causal_associations || []).entries()) {
      if(ids.has(e.downstream_activity)) edges.push({id:'edge:'+a.id+':'+i,kind:'causal',source:a.id,target:e.downstream_activity,assertion:e});
    }
    const modules=[],moduleIssues=[];
    for(const module of binding.modules || []) {
      const participants=[...module.members,module.target,module.ligand].filter(Boolean);
      const references=new Set((module.evidence || []).map(e=>e.reference));
      const supported=!!definition.module_types[module.kind] &&
        references.size>0 && [...references].every(ref=>/^PMID:\d+$/.test(ref)) &&
        (module.placements || []).every(p=>module.members.includes(p.activity) && definition.regions.some(r=>r.id===p.region) &&
          (p.basis==='source_location_context' || (p.basis==='template_evidence' && p.references?.length && p.references.every(ref=>references.has(ref)))));
      const valid=supported && participants.every(id=>roles.has(id) && matches(roles.get(id))) &&
        (module.requires || []).every(required=>edges.some(e=>e.source===required.source && e.target===required.target && e.assertion.predicate===required.predicate)) &&
        (!module.parent || modules.some(m=>m.id===module.parent));
      if(!valid) {moduleIssues.push(module.label+': supporting evidence, source bindings or required connections are missing or have changed.');continue;}
      modules.push(module);
      for(const placement of module.placements || []) {
        const glyph=glyphs.find(g=>g.id===placement.activity);
        glyph.region=placement.region;glyph.placement={...placement,module:module.id};glyph.reason=placement.reason;
      }
      if(module.presentation?.edgeLabel) for(const edge of edges.filter(e=>module.members.includes(e.source) && e.target===module.target))
        edge.presentation={module:module.id,label:module.presentation.edgeLabel};
    }
    const diagnostics=glyphs.filter(g=>g.locationResolution?.code).map(g=>({activity:g.id,location:g.source.location,...g.locationResolution}));
    const regionLabels=Object.fromEntries(definition.regions.map(r=>[r.id,ontology?.nodes?.find(n=>n.id===r.label_term)?.label || r.label]));
    return {available:true,template:definition.id,definition,label:definition.label,convention:definition.convention,regionLabels,
      boundaryLabel:regionLabels[definition.boundary_region],
      provenance:binding.source,exampleNotice:catalog.notice || null,glyphs,edges,modules,moduleIssues,diagnostics,
      contextNote:modules.find(m=>m.presentation?.contextNote)?.presentation.contextNote || null,
      unplaced:glyphs.filter(g=>g.region===definition.unresolved_region).length};
  }

  // Interpret geometric primitives; region IDs and biological labels are opaque.
  function arrange(scene, order={}) {
    if(scene.mode==='panels')return arrangePanels(scene,order);
    const definition=scene.definition,geometry=definition.geometry;
    const groups=new Map(definition.regions.map(r=>[r.id,scene.glyphs.filter(g=>g.region===r.id).sort((a,b)=>(order[a.id] || 0)-(order[b.id] || 0) || a.id.localeCompare(b.id))]));
    for(const module of scene.modules) {
      const type=definition.module_types[module.kind];
      if(type.layout!=='adjacent_pair')continue;
      const items=groups.get(type.member_region),first=Math.min(...module.members.map(id=>items.findIndex(g=>g.id===id)));
      const pair=module.members.map(id=>items.find(g=>g.id===id)),rest=items.filter(g=>!module.members.includes(g.id));
      rest.splice(first,0,...pair);groups.set(type.member_region,rest);
    }
    const columns=Math.max(geometry.min_columns,...definition.regions.filter(r=>r.geometry.kind!=='detached').map(r=>Math.min(r.geometry.row_columns || Infinity,groups.get(r.id).length)));
    const width=columns*geometry.column_step+geometry.width_padding,positions={},regions=[],byId=new Map();
    const row=(items,y,cols=columns)=>items.forEach((g,i)=>{
      const count=Math.min(cols,items.length-Math.floor(i/cols)*cols);
      positions[g.id]={x:(width-(count-1)*geometry.column_step)/2+(i%cols)*geometry.column_step,y:y+Math.floor(i/cols)*geometry.row_step};
    });
    const bottom=r=>r.y+r.height/2;
    const add=(spec,rect)=>{const r={id:spec.id,label:scene.regionLabels[spec.id],subtitle:spec.subtitle,color:spec.color,...rect};regions.push(r);byId.set(r.id,r);return r;};
    for(const spec of definition.regions) {
      const g=spec.geometry,items=groups.get(spec.id);
      if(g.kind==='box') {add(spec,{x:width/2,y:g.top+g.height/2,width,height:g.height});row(items,g.row_y);}
      else if(g.kind==='boundary') {add(spec,{x:width/2,y:g.center_y,width,height:g.height,boundary:true});row(items,g.center_y);}
      else if(g.kind==='lane') {row(items,byId.get(g.boundary).y+g.offset);}
      else if(g.kind==='container') {
        const boundary=byId.get(g.boundary),y=boundary.y+(groups.get(g.occupied_lane)?.length?g.occupied_offset:g.row_offset);
        row(items,y,g.row_columns);
        const end=Math.max(boundary.y+g.min_bottom_offset,items.length?y+Math.floor((items.length-1)/g.row_columns)*geometry.row_step+g.bottom_padding:0);
        add(spec,{x:width/2,y:(g.top+end)/2,width,height:end-g.top,labelY:g.label_y});
      } else if(g.kind==='inset' && items.length) {
        const parent=byId.get(g.parent),parentTop=parent.y-parent.height/2;
        const occupied=groups.get(g.parent).length || definition.regions.some(r=>r.geometry.container===g.parent && groups.get(r.id).length) || regions.some(r=>r.parent===g.parent);
        const top=occupied?bottom(parent)+g.gap:parentTop+g.empty_parent_offset,height=Math.ceil(items.length/g.row_columns)*geometry.row_step+g.height_padding;
        add(spec,{parent:g.parent,x:width/2,y:top+height/2,width:width-g.width_inset,height});row(items,top+g.row_offset,g.row_columns);
        parent.height=top+height+g.parent_padding-parentTop;parent.y=parentTop+parent.height/2;
      } else if(g.kind==='stack' && items.length) {
        const previous=g.after.map(id=>byId.get(id)).find(Boolean),top=bottom(previous)+g.gap,height=Math.ceil(items.length/g.row_columns)*geometry.row_step+g.height_padding;
        add(spec,{x:width/2,y:top+height/2,width,height});row(items,top+g.row_offset,g.row_columns);
      } else if(g.kind==='detached' && items.length) {
        const offset=g.width+g.gap;
        for(const p of Object.values(positions))p.x+=offset;
        for(const r of regions)r.x+=offset;
        const height=Math.ceil(items.length/g.row_columns)*geometry.row_step+g.height_padding;
        const module=scene.modules.find(m=>m.placements?.some(p=>p.region===spec.id));
        const presentation=module?.presentation || {};
        add(spec,{label:presentation.regionLabel || scene.regionLabels[spec.id],subtitle:presentation.regionSubtitle || spec.subtitle,x:g.width/2,y:height/2,width:g.width,height});
        items.forEach((item,i)=>positions[item.id]={x:g.width/2,y:g.row_offset+i*geometry.row_step});
      } else if(!['inset','stack','detached'].includes(g.kind))throw new Error('Unknown region geometry: '+g.kind);
    }
    const layout={positions,regions,width:Math.max(...regions.map(r=>r.x+r.width/2)),boundaryY:byId.get(definition.boundary_region).y};
    layout.groups=moduleGroups(scene,layout);layout.routes=routeEdges(scene,layout);return layout;
  }

  function moduleGroups(scene,layout) {
    return scene.modules.filter(m=>scene.definition.module_types[m.kind].decorate).map(m=>{
      const ps=m.members.map(id=>layout.positions[id]),left=Math.min(...ps.map(p=>p.x))-114,right=Math.max(...ps.map(p=>p.x))+114;
      const top=Math.min(...ps.map(p=>p.y))-70,bottom=Math.max(...ps.map(p=>p.y))+70;
      return {id:m.id,label:m.label,x:(left+right)/2,y:(top+bottom)/2,width:right-left,height:bottom-top,labelY:bottom-top+18};
    });
  }

  function intersects(a,b,r) {
    if(a.x===b.x) return a.x>r.left && a.x<r.right && Math.max(a.y,b.y)>r.top && Math.min(a.y,b.y)<r.bottom;
    return a.y>r.top && a.y<r.bottom && Math.max(a.x,b.x)>r.left && Math.min(a.x,b.x)<r.right;
  }

  // Rectilinear visibility grid: card clearance and label avoidance are hard;
  // length, bends and reuse of a routing channel are preferences. Each edge
  // keeps its own assertion and hit target, including parallel causal edges.
  function routeEdges(scene,layout) {
    const {positions,regions}=layout,rects=scene.glyphs.map(g=>{
      const p=positions[g.id];return {left:p.x-118,right:p.x+118,top:p.y-70,bottom:p.y+70};
    });
    for(const r of regions.filter(r=>!r.boundary)) {
      const y=r.y-r.height/2+(r.labelY || 29);
      rects.push({left:r.x-r.width/2+16,right:r.x-r.width/2+32+r.label.length*8,top:y-18,bottom:y+6});
      if(r.subtitle)rects.push({left:r.x-r.width/2+16,right:r.x-r.width/2+32+r.subtitle.length*7,top:y+6,bottom:y+27});
    }
    for(const g of layout.groups || [])rects.push({left:g.x-g.width/2+8,right:g.x-g.width/2+16+g.label.length*7,top:g.y+g.height/2+3,bottom:g.y+g.height/2+23});
    const xs=[...new Set([16,layout.width-16,...Object.values(positions).map(p=>p.x),...rects.flatMap(r=>[r.left,r.right])])].sort((a,b)=>a-b);
    const ys=[...new Set([42,...Object.values(positions).map(p=>p.y),...rects.flatMap(r=>[r.top,r.bottom])])].sort((a,b)=>a-b);
    const points=ys.flatMap(y=>xs.map(x=>({x,y}))),adj=points.map(()=>[]);
    for(let i=0;i<points.length;i++) for(const j of [i%xs.length<xs.length-1?i+1:-1,i+xs.length<points.length?i+xs.length:-1]) {
      if(j<0 || rects.some(r=>intersects(points[i],points[j],r)))continue;
      const length=Math.abs(points[i].x-points[j].x)+Math.abs(points[i].y-points[j].y),axis=points[i].y===points[j].y?0:1;
      adj[i].push({to:j,length,axis});adj[j].push({to:i,length,axis});
    }
    const ports=id=>{
      const p=positions[id];
      return [{x:p.x,y:p.y-70,endpoint:'0% -50%',axis:1},{x:p.x+118,y:p.y,endpoint:'50% 0%',axis:0},
        {x:p.x,y:p.y+70,endpoint:'0% 50%',axis:1},{x:p.x-118,y:p.y,endpoint:'-50% 0%',axis:0}]
        .map(p=>({...p,index:ys.indexOf(p.y)*xs.length+xs.indexOf(p.x)}));
    };
    const routes={},usage=new Map(),portUsage=new Map();
    for(const edge of scene.edges) {
      if(edge.source===edge.target)continue; // Cytoscape retains its loop renderer.
      const starts=ports(edge.source),ends=ports(edge.target),target=positions[edge.target];
      const source=positions[edge.source],down=target.y-source.y,right=target.x-source.x;
      const preferredSource=down?(down>0?'0% 50%':'0% -50%'):(right>0?'50% 0%':'-50% 0%');
      const preferredTarget=down?(down>0?'0% -50%':'0% 50%'):(right>0?'-50% 0%':'50% 0%');
      const portCost=(id,p,preferred)=>(p.endpoint===preferred?0:80)+(portUsage.get(id+':'+p.endpoint) || 0)*240;
      const heuristic=i=>Math.max(0,Math.abs(points[i].x-target.x)+Math.abs(points[i].y-target.y)-192);
      const queue=[],best=new Map(),previous=new Map(),origin=new Map();
      for(const start of starts) {
        const key=start.index*2+start.axis,cost=portCost(edge.source,start,preferredSource);best.set(key,cost);origin.set(key,start);
        queue.push({key,cost,score:cost+heuristic(start.index)});
      }
      let found=null;
      while(queue.length) {
        queue.sort((a,b)=>b.score-a.score || b.key-a.key);
        const current=queue.pop(),index=Math.floor(current.key/2),axis=current.key%2;
        if(current.cost!==best.get(current.key))continue;
        const end=ends.find(p=>p.index===index && p.axis===axis);
        if(end) {found={key:current.key,end};break;}
        for(const step of adj[index]) {
          const key=step.to*2+step.axis,channel=[Math.min(index,step.to),Math.max(index,step.to)].join(':');
          const end=ends.find(p=>p.index===step.to && p.axis===step.axis);
          const cost=current.cost+step.length+(axis===step.axis?0:28)+(usage.get(channel) || 0)*70+(end?portCost(edge.target,end,preferredTarget):0);
          if(cost>=(best.get(key) ?? Infinity))continue;
          best.set(key,cost);previous.set(key,current.key);origin.set(key,origin.get(current.key));
          queue.push({key,cost,score:cost+heuristic(step.to)});
        }
      }
      if(!found)throw new Error('No unobstructed route for '+edge.id);
      for(const [id,p] of [[edge.source,origin.get(found.key)],[edge.target,found.end]]) {
        const key=id+':'+p.endpoint;portUsage.set(key,(portUsage.get(key) || 0)+1);
      }
      const chain=[];let key=found.key;
      while(key!==undefined) {chain.unshift(Math.floor(key/2));key=previous.get(key);}
      for(let i=1;i<chain.length;i++) {
        const channel=[Math.min(chain[i-1],chain[i]),Math.max(chain[i-1],chain[i])].join(':');
        usage.set(channel,(usage.get(channel) || 0)+1);
      }
      const path=chain.map(i=>points[i]).filter((p,i,all)=>i===0 || i===all.length-1 ||
        !(all[i-1].x===p.x && p.x===all[i+1].x || all[i-1].y===p.y && p.y===all[i+1].y));
      routes[edge.id]={points:path,sourceEndpoint:origin.get(found.key).endpoint,targetEndpoint:found.end.endpoint};
    }
    return routes;
  }

  function validate(scene, layout) {
    const errors=[],glyphs=scene.glyphs;
    if(scene.mode==='panels')for(const rule of panelConstraints(scene)) {
      const before=layout.regions.find(r=>r.id===rule.before),after=layout.regions.find(r=>r.id===rule.after);
      if(!before || !after || after.y-after.height/2<before.y+before.height/2+rule.gap)
        errors.push('Compartment ordering: '+rule.id);
    }
    for(const region of layout.regions)if(region.parent) {
      const parent=layout.regions.find(r=>r.id===region.parent);
      if(!parent || 2*Math.abs(region.x-parent.x)+region.width>parent.width || 2*Math.abs(region.y-parent.y)+region.height>parent.height)
        errors.push('Nested region containment: '+region.id);
    }
    for(const [i,g] of glyphs.entries()) {
      const p=layout.positions[g.id];
      if(!p || !Number.isFinite(p.x) || !Number.isFinite(p.y)) {errors.push('Missing position: '+g.id);continue;}
      const spec=scene.mode==='panels'?{kind:'box'}:scene.definition.regions.find(r=>r.id===g.region)?.geometry;
      const region=layout.regions.find(r=>r.id===(spec?.container || g.region));
      if(!region)errors.push('Missing region: '+g.id);
      if(spec?.kind==='boundary' && p.y!==region?.y)errors.push('Boundary anchor: '+g.id);
      if(spec?.kind==='lane') {
        const boundary=layout.regions.find(r=>r.id===spec.boundary),distance=p.y-boundary?.y;
        if(!boundary || distance<spec.min_distance || distance>spec.max_distance)errors.push('Boundary-side placement: '+g.id);
      }
      if(region && spec?.kind!=='boundary' && (p.x-102<region.x-region.width/2 || p.x+102>region.x+region.width/2 || p.y-58<region.y-region.height/2 || p.y+58>region.y+region.height/2)) errors.push('Containment: '+g.id);
      for(const h of glyphs.slice(i+1)) {
        const q=layout.positions[h.id];
        if(q && Math.abs(p.x-q.x)<228 && Math.abs(p.y-q.y)<140) errors.push('Overlapping activities: '+g.id+' / '+h.id);
      }
    }
    for(const module of scene.modules) {
      const type=scene.definition.module_types[module.kind];
      if(type.layout==='adjacent_pair') {
        const [a,b]=module.members.map(id=>layout.positions[id]);
        if(!a || !b || a.y!==b.y || b.x-a.x!==type.separation)errors.push('Module adjacency: '+module.id);
      }
      if(type.layout==='group_below' && module.parent) {
        const parent=scene.modules.find(m=>m.id===module.parent);
        if(!parent || module.members.some(child=>parent.members.some(id=>
          !layout.positions[child] || !layout.positions[id] || layout.positions[child].y<layout.positions[id].y+type.min_distance)))errors.push('Module below parent: '+module.id);
      }
    }
    for(const edge of scene.edges) {
      if(edge.source===edge.target)continue;
      const route=layout.routes[edge.id];
      if(!route) {errors.push('Missing route: '+edge.id);continue;}
      for(let i=1;i<route.points.length;i++) for(const g of glyphs) {
        const p=layout.positions[g.id],r={left:p.x-102,right:p.x+102,top:p.y-58,bottom:p.y+58};
        if(intersects(route.points[i-1],route.points[i],r))errors.push('Route crosses activity: '+edge.id+' / '+g.id);
      }
    }
    return errors;
  }

  const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function scenery(layout) {
    return layout.regions.map(r=>{
      const lines=r.boundary?`<path d="M0 10H${r.width} M0 38H${r.width}" stroke="#8bb2a3" stroke-width="3"/>`:'';
      const label=r.boundary?'':`<text x="24" y="${r.labelY || 29}" font-family="Arial,sans-serif" font-size="15" font-weight="600" fill="#61718a">${esc(r.label)}</text>`;
      const subtitle=r.subtitle?`<text x="24" y="50" font-family="Arial,sans-serif" font-size="12" fill="#61718a">${esc(r.subtitle)}</text>`:'';
      const bands=(r.bands || []).map(b=>`<rect x="0" y="${b.offset-b.height/2}" width="${r.width}" height="${b.height}" fill="${esc(b.fill)}"/><path d="M0 ${b.offset-b.height/2}H${r.width} M0 ${b.offset+b.height/2}H${r.width}" fill="none" stroke="${esc(b.stroke)}" stroke-width="3" stroke-dasharray="${esc(b.dash || 'none')}"/>`).join('');
      const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${r.width}" height="${r.height}">${bands}${lines}${label}${subtitle}</svg>`;
      return {data:{id:'spatial-region:'+r.id,width:r.width,height:r.height,color:r.color,image:'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg)},
        position:{x:r.x,y:r.y},classes:'spatial-region',selectable:false,grabbable:false,locked:true};
    }).concat((layout.groups || []).map(g=>{
      const height=g.height+28;
      const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${g.width}" height="${height}"><rect x="1" y="1" width="${g.width-2}" height="${g.height-2}" rx="10" fill="none" stroke="#7b8eab" stroke-width="1.5" stroke-dasharray="5 4"/><text x="12" y="${g.labelY}" font-family="Arial,sans-serif" font-size="12" fill="#53637b">${esc(g.label)}</text></svg>`;
      return {data:{id:'spatial-module:'+g.id,width:g.width,height,color:'#ffffff',image:'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg)},position:{x:g.x,y:g.y+14},classes:'spatial-region spatial-module',selectable:false,grabbable:false,locked:true};
    }));
  }
  function solverRequest(scene,layout) {
    return {template:scene.template,mode:scene.mode || 'scaffold',
      glyphs:scene.glyphs.map(({id,region,role})=>({id,region,role})),
      edges:scene.edges.map(({source,target})=>({source,target})),
      regions:layout.regions.map(({id,x,y,width,height,parent})=>({id,x,y,width,height,parent})),
      modules:(scene.modules || []).filter(m=>scene.definition.module_types[m.kind].layout!=='context').map(({id,kind,members,ligand,parent})=>({id,kind,members,ligand,parent})),
      baseline:layout.positions};
  }
  function place(scene,layout,positions) {
    if(Object.keys(positions).length!==scene.glyphs.length || scene.glyphs.some(g=>!positions[g.id]))
      throw new Error('Solver positions do not match the scene activities.');
    const placed={...layout,positions};
    placed.groups=moduleGroups(scene,placed);
    placed.routes=routeEdges(scene,placed);
    return placed;
  }
  return {resolveLocation,ontologyTerms,compile,compileExample,arrange,validate,scenery,solverRequest,place};
})();
