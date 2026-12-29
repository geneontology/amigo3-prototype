// The browser scripts are plain scripts that share globals by load order. For each script,
// the known globals are what the other scripts of the pages that load it declare at top
// level or put on `window`, so a renamed or removed global is an error here.
import {readFileSync, readdirSync} from 'node:fs';
import {dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';
import * as espree from 'espree';
import globals from 'globals';

const web = join(dirname(fileURLToPath(import.meta.url)), '../../src/amigo3/web');
const files = readdirSync(web);
const scripts = files.filter(f => f.endsWith('.js'));

function names(pattern) {
  if (!pattern) return [];
  if (pattern.type === 'Identifier') return [pattern.name];
  if (pattern.type === 'ObjectPattern') return pattern.properties.flatMap(p => names(p.value || p.argument));
  if (pattern.type === 'ArrayPattern') return pattern.elements.flatMap(names);
  return names(pattern.left || pattern.argument);
}

function declared(script) {
  const source = readFileSync(join(web, script), 'utf8');
  const body = espree.parse(source, {ecmaVersion: 'latest'}).body;
  return [
    ...body.flatMap(n => n.type === 'VariableDeclaration' ? n.declarations.flatMap(d => names(d.id)) : names(n.id)),
    ...Array.from(source.matchAll(/\b(?:window|globalThis|root)\.(\w+)\s*=[^=]/g), m => m[1]),
  ];
}

const provides = Object.fromEntries(scripts.map(s => [s, declared(s)]));
// Set outside the page scripts: profile.js is added to every page (web_assets.py), with the
// view's data in front of it (api.py); species.js gets its labels the same way; graph.js
// loads Cytoscape on demand; the engines also run under Node for the conformance tests.
const SERVED = [...provides['profile.js'], 'AMIGO_PROFILE', 'SPECIES_LABELS', 'cytoscape', 'module'];
const visible = Object.fromEntries(scripts.map(s => [s, new Set(SERVED)]));
for (const page of files.filter(f => f.endsWith('.html'))) {
  const loaded = Array.from(readFileSync(join(web, page), 'utf8').matchAll(/<script[^>]*\ssrc="\/([\w-]+\.js)/g), m => m[1]);
  for (const script of loaded.filter(s => s in visible)) {
    for (const other of loaded) if (other !== script) (provides[other] || []).forEach(name => visible[script].add(name));
  }
}

export default [
  {
    files: ['**/*.js'],
    languageOptions: {ecmaVersion: 2023, sourceType: 'script'},
    linterOptions: {reportUnusedDisableDirectives: 'error'},
    rules: {
      'no-undef': 'error', 'no-dupe-keys': 'error', 'no-unreachable': 'error', 'no-const-assign': 'error',
      'no-self-assign': 'error', 'no-cond-assign': 'error', 'no-fallthrough': 'error', 'no-unsafe-finally': 'error',
      'no-dupe-else-if': 'error', 'no-func-assign': 'error', 'no-redeclare': ['error', {builtinGlobals: false}],
      'no-shadow-restricted-names': 'error', 'no-loss-of-precision': 'error', 'use-isnan': 'error', 'valid-typeof': 'error',
      'no-unsafe-optional-chaining': 'error', 'no-async-promise-executor': 'error', 'no-compare-neg-zero': 'error',
      'no-unused-vars': ['error', {vars: 'local', args: 'none', caughtErrors: 'none'}],
    },
  },
  ...scripts.map(script => ({
    files: [`**/web/${script}`],
    languageOptions: {globals: {...globals.browser, ...Object.fromEntries([...visible[script]].map(name => [name, 'writable']))}},
  })),
];
