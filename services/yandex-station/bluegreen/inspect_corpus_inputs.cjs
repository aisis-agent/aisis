/**
 * Candidate inventory invoked by prepare_corpus_bundle before any archive/upload.
 * Every lexical and canonical input must remain in the public runtime roots.
 * Ancestor links, loader alternatives and inherited config affect exact parity.
 */
const fs = require('fs'), path = require('path'), crypto = require('crypto'), mod = require('module');
const files = {}, sizes = {}, modes = {}, links = {}, packages = new Map(), sourceSeen = new Set();
const allowedRoots = ['/src/', '/node_modules/'];
const added = new Set();
function publicPath(file) {
  return (allowedRoots.some(root => file.startsWith(root)) ||
    ['/package.json', '/tsconfig.json', '/usr/local/bin/node'].includes(file)) &&
    !(file.startsWith('/src/') &&
      /(?:^|\/)(?:ha\.config|ha\.ambiguity|secrets?|runtime|history)(?:\.|\/|$)/.test(file));
}
function checkedPath(file) {
  const resolved = fs.realpathSync(file);
  if (!publicPath(file) || !publicPath(resolved)) throw Error('source_not_allowlisted');
  return resolved;
}
function sha(file) { return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex'); }
function linkedAncestor(file, resolved) {
  if (!allowedRoots.some(root => file.startsWith(root)) || file === resolved) return undefined;
  const ancestors = [];
  for (let parent = path.dirname(file); allowedRoots.some(root => parent.startsWith(root)); parent = path.dirname(parent))
    ancestors.unshift(parent);
  return ancestors.find(parent => fs.lstatSync(parent).isSymbolicLink());
}
function addLink(file, recursive) {
  const target = fs.readlinkSync(file);
  if (path.isAbsolute(target)) throw Error('absolute_symbolic_link');
  // Parent traversal after a named component depends on intermediate links.
  let namedComponent = false;
  for (const component of target.split('/')) {
    if (component === '..' && namedComponent) throw Error('unsupported_symbolic_link_target');
    if (component && component !== '.' && component !== '..') namedComponent = true;
  }
  const immediate = path.resolve(path.dirname(file), target);
  if (!allowedRoots.some(root => immediate.startsWith(root))) throw Error('external_symbolic_link');
  links[file] = target;
  // Preserve each hop, but source directory links never authorize sibling reads.
  add(immediate, recursive);
}
function add(file, recursive = false) {
  const resolved = checkedPath(file);
  const key = file + ':' + recursive;
  if (added.has(key)) return;
  added.add(key);
  const linkedParent = linkedAncestor(file, resolved);
  if (linkedParent) {
    add(linkedParent);
    const immediate = path.resolve(path.dirname(linkedParent), fs.readlinkSync(linkedParent));
    add(path.join(immediate, path.relative(linkedParent, file)), recursive);
    return;
  }
  const stat = fs.lstatSync(file);
  if (stat.isSymbolicLink()) {
    addLink(file, recursive);
    return;
  }
  if (stat.isFile()) {
    files[file] = sha(file); sizes[file] = stat.size; modes[file] = stat.mode & 0o777;
    return;
  }
  if (!stat.isDirectory()) throw Error('non_regular_export_entry');
  if (recursive) for (const name of fs.readdirSync(file).sort()) add(path.join(file, name), true);
}
function sourceScopes(file) {
  for (let directory = path.dirname(file);
    directory.startsWith(allowedRoots[0]) || directory === allowedRoots[0].slice(0, -1);
    directory = path.dirname(directory)) {
    const manifest = path.join(directory, 'package.json');
    if (fs.existsSync(manifest)) add(manifest);
  }
}
function sourceImports(file) {
  if (path.extname(file) === '.json') return [];
  const extension = path.extname(file);
  const loader = extension.endsWith('tsx') ? 'tsx' : extension.endsWith('jsx') ? 'jsx'
    : ['.ts', '.mts', '.cts'].includes(extension) ? 'ts' : 'js';
  const result = sourceParser.buildSync({
    stdin: {contents: fs.readFileSync(file, 'utf8'), sourcefile: file, loader},
    bundle: true, external: ['*'], write: false, metafile: true, format: 'esm',
    platform: 'node', treeShaking: false, logLevel: 'silent', tsconfigRaw: {}
  });
  return Object.values(result.metafile.inputs).flatMap(input => input.imports.map(item => item.path));
}
function sourceAlternatives(base) {
  // Ship every existing loader alternative so tsx sees the candidate's exact tree.
  const substitutions = {'.js': ['.ts', '.tsx', '.js', '.jsx'],
    '.jsx': ['.tsx', '.ts', '.jsx', '.js'], '.mjs': ['.mts', '.mjs'], '.cjs': ['.cts', '.cjs']};
  const extension = path.extname(base);
  const candidates = substitutions[extension]
    ? substitutions[extension].map(ext => base.slice(0, -extension.length) + ext)
    : [base, ...['.ts', '.tsx', '.js', '.jsx', '.json', '.mts', '.mjs', '.cts', '.cjs']
      .map(ext => base + ext), ...['index.ts', 'index.tsx', 'index.js', 'index.jsx']
      .map(name => path.join(base, name))];
  const next = [...new Set(candidates)]
    .filter(candidate => fs.existsSync(candidate) && fs.statSync(candidate).isFile());
  if (!next.length) throw Error('relative_source_dependency_missing');
  return next;
}
function visitSourcePackage(name, file) {
  if (name.startsWith('node:')) return;
  if (!['tslog', 'protobufjs/minimal.js'].includes(name))
    throw Error('unexpected_external_source_dependency');
  const packageName = name === 'tslog' ? name : 'protobufjs';
  const manifest = resolvePackage(packageName, file);
  visitPackage(manifest);
  alias(packageName, file, path.dirname(manifest));
  checkedPath(mod.createRequire(file).resolve(name));
}
function visitSource(file) {
  if (sourceSeen.has(file)) return;
  if (!file.startsWith('/src/') || !/\.(?:[cm]?[tj]s|[tj]sx|json)$/.test(file) ||
      /(?:^|\/)(?:ha\.config|ha\.ambiguity|secrets|runtime|history)(?:\.|\/)/.test(file))
    throw Error('source_not_allowlisted');
  const resolved = checkedPath(file);
  sourceSeen.add(file); add(file);
  if (resolved !== file) { visitSource(resolved); return; }
  sourceScopes(file);
  for (const name of sourceImports(file)) {
    if (!name.startsWith('.')) {
      visitSourcePackage(name, file);
      continue;
    }
    const base = path.resolve(path.dirname(file), name);
    const next = sourceAlternatives(base);
    for (const candidate of next) visitSource(candidate);
  }
}
function resolvePackage(name, parentFile) {
  checkedPath(parentFile);
  const request = mod.createRequire(parentFile);
  try { return checkedPath(request.resolve(name + '/package.json')); } catch {}
  let entry = checkedPath(request.resolve(name));
  while (path.dirname(entry) !== entry) {
    entry = path.dirname(entry);
    const candidate = path.join(entry, 'package.json');
    if (fs.existsSync(candidate) && JSON.parse(fs.readFileSync(checkedPath(candidate), 'utf8')).name === name)
      return candidate;
  }
  throw Error('package_manifest_not_found');
}
function alias(name, parentFile, realPackage) {
  const request = mod.createRequire(parentFile);
  const file = (request.resolve.paths(name) || []).map(root => path.join(root, name))
    .find(candidate => fs.existsSync(candidate) && fs.realpathSync(candidate) === realPackage);
  if (!file) throw Error('package_resolution_alias_mismatch');
  add(file);
}
function visitPackage(manifestFile) {
  manifestFile = checkedPath(manifestFile);
  const root = path.dirname(manifestFile);
  if (packages.has(root)) return;
  if (!root.startsWith('/node_modules/')) throw Error('vendor_outside_node_modules');
  const info = JSON.parse(fs.readFileSync(manifestFile, 'utf8'));
  const record = { name: info.name, version: info.version, path: root, dependencies: {}, missing_optional: [] };
  packages.set(root, record);
  add(root, true);
  const optional = info.optionalDependencies || {};
  const required = { ...(info.dependencies || {}) };
  for (const name of Object.keys(optional)) delete required[name];
  for (const [name, isOptional] of [
    ...Object.keys(required).map(name => [name, false]),
    ...Object.keys(optional).map(name => [name, true])
  ]) {
    let resolved;
    try { resolved = resolvePackage(name, manifestFile); }
    catch (error) { if (isOptional) { record.missing_optional.push(name); continue; } throw error; }
    const depRoot = path.dirname(resolved);
    record.dependencies[name] = depRoot;
    visitPackage(resolved);
    alias(name, manifestFile, depRoot);
  }
}
const tsxManifest = resolvePackage('tsx', '/package.json');
const tsxRequire = mod.createRequire(tsxManifest);
const parserManifest = resolvePackage('esbuild', tsxManifest);
visitPackage(parserManifest);
alias('esbuild', tsxManifest, path.dirname(parserManifest));
const sourceParser = tsxRequire('esbuild');
for (const file of ['/src/backend/ha-intents.ts', '/src/backend/corpus/run_corpus.mts',
  '/src/backend/corpus/run_dialogs.mts']) visitSource(file);
for (const name of ['tsx', 'tslog', 'protobufjs']) {
  const manifest = resolvePackage(name, '/package.json');
  visitPackage(manifest);
  alias(name, '/package.json', path.dirname(manifest));
}
for (const file of ['/usr/local/bin/node', '/node_modules/.bin/tsx', '/package.json', '/tsconfig.json',
  '/src/backend/corpus/run_corpus.mts', '/src/backend/corpus/run_dialogs.mts',
  '/src/backend/corpus/intents-ru.jsonl']) {
  if (!fs.existsSync(file)) throw Error('required_runtime_or_fixture_missing');
  add(file);
}
// Use the same resolver as the candidate loader; its cache exposes filesystem inputs.
const configManifest = resolvePackage('get-tsconfig', tsxManifest);
visitPackage(configManifest);
alias('get-tsconfig', tsxManifest, path.dirname(configManifest));
const configReads = new Set();
class ConfigCache extends Map {
  get(key) {
    if (key.startsWith('readFileSync:')) {
      if (!key.endsWith(':utf8')) throw Error('unsupported_config_cache_key');
      const file = key.slice('readFileSync:'.length, -':utf8'.length);
      checkedPath(file);
      configReads.add(file);
    }
    return super.get(key);
  }
}
const configResolver = tsxRequire('get-tsconfig');
const configCache = new ConfigCache();
configResolver.parseTsconfig('/tsconfig.json', configCache);
if (!configResolver.getTsconfig('/src/backend/corpus', 'tsconfig.json', configCache))
  throw Error('runtime_config_missing');
if (!configReads.has('/tsconfig.json')) throw Error('unsupported_config_inventory');
for (const file of [...configReads].sort()) {
  add(file);
  if (file.startsWith('/node_modules/')) {
    let directory = path.dirname(file);
    while (directory.startsWith('/node_modules/')) {
      const manifest = path.join(directory, 'package.json');
      if (fs.existsSync(manifest)) { visitPackage(manifest); break; }
      directory = path.dirname(directory);
    }
  }
}
const rows = fs.readFileSync('/src/backend/corpus/intents-ru.jsonl', 'utf8').trim().split('\n');
for (const row of rows) JSON.parse(row);
const flags = {};
for (const name of ['NODE_OPTIONS', 'NODE_PATH', 'ESBUILD_BINARY_PATH', 'TSX_TSCONFIG_PATH']) {
  if (process.env[name]) throw Error('unsupported_runtime_override');
}
for (const name of ['AISIS_FAST_EARCON', 'ASR_CORRECT', 'SEMANTIC_INTENTS', 'NODE_ENV']) {
  const value = process.env[name] ?? null;
  if (value !== null && !/^[a-zA-Z0-9_.-]{0,64}$/.test(value)) throw Error('unsupported_nonsensitive_flag');
  flags[name] = value;
}
console.log(JSON.stringify({
  file_sha256: files, file_size: sizes, file_mode: modes, symlinks: links,
  source_files: [...sourceSeen].sort(), packages: [...packages.values()].sort((a,b) => a.path.localeCompare(b.path)),
  corpus_rows: rows.length, runtime: {node: process.version, arch: process.arch, platform: process.platform, flags}
}));