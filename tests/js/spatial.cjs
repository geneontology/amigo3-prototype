const fs=require('node:fs');
global.window={};
require(process.argv[2]);
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const definition=input.definition || JSON.parse(fs.readFileSync(require('node:path').join(require('node:path').dirname(process.argv[2]),'assets/spatial-scene-template.json'),'utf8'));
if(input.resolveLocation!==undefined) {
  console.log(JSON.stringify(window.AmigoSpatial.resolveLocation(input.resolveLocation,input.ontology,definition)));
  process.exit(0);
}
const before=JSON.stringify(input.model);
// Legacy fixture suites explicitly exercise example behavior; new matching tests select automatic mode.
const scene=window.AmigoSpatial.compile(input.model,input.catalog,input.catalog?.ontology,definition,{example:input.mode!=="automatic"});
if(scene.available) {
  let order={};
  if(input.orderFromDagre) {
    const path=require('node:path'),directory=path.dirname(process.argv[2]);
    const cytoscape=require(path.join(directory,'vendor/cytoscape.min.js'));
    cytoscape.use(require(path.join(directory,'vendor/cytoscape-dagre.min.js')));
    const cy=cytoscape({headless:true,styleEnabled:true,style:[{selector:'node',style:{width:204,height:116}}],
      elements:[...scene.glyphs.map(g=>({data:{id:g.id}})),...scene.edges.filter(e=>e.source!==e.target).map(e=>({data:{id:e.id,source:e.source,target:e.target}}))]});
    cy.layout({name:'dagre',rankDir:'LR',nodeSep:38,rankSep:52,edgeSep:20,ranker:'network-simplex',fit:false,animate:false,nodeDimensionsIncludeLabels:false}).run();
    order=Object.fromEntries(cy.nodes().map(n=>[n.id(),n.position('x')]));cy.destroy();
  }
  scene.layout=window.AmigoSpatial.arrange(scene,order);
  if(input.positions)scene.layout=window.AmigoSpatial.place(scene,scene.layout,input.positions);
  scene.violations=window.AmigoSpatial.validate(scene,scene.layout);
  scene.request=window.AmigoSpatial.solverRequest(scene,scene.layout);
}
console.log(JSON.stringify({scene,unchanged:before===JSON.stringify(input.model)}));
