/**
 * Candidate inventory invoked by prepare_corpus_bundle before any archive/upload.
 * Every lexical and canonical input must remain in the public runtime roots.
 * Literal module loads only: reflective loaders, code construction and JSX fail closed.
 * Node-bundled Acorn parses esbuild-stripped syntax; no application code is run.
 * Ancestor links, loader alternatives and inherited config affect exact parity.
 * Package entries stay in their closure; peers and the selected tsx CLI are bound.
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
function checkRecursiveVendor(file, resolved, recursive) {
  if (recursive && (!file.startsWith('/node_modules/') || !resolved.startsWith('/node_modules/')))
    throw Error('recursive_vendor_outside_node_modules');
}
function add(file, recursive = false) {
  const resolved = checkedPath(file);
  checkRecursiveVendor(file, resolved, recursive);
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
function bundledSyntaxParser() {
  const native = process.binding('natives')['internal/deps/acorn/acorn/dist/acorn'];
  if (typeof native !== 'string') throw Error('candidate_bundled_syntax_parser_missing');
  // The parser is embedded in the same Node executable that the inventory hashes.
  const parser = new mod.Module('aisis-corpus-acorn');
  parser._compile(native, 'aisis-corpus-acorn.cjs');
  return parser.exports;
}
function propertyName(node) {
  return node.computed ? node.property.value : node.property.name;
}
function named(node, name) { return node?.type === 'Identifier' && node.name === name; }
function directCall(parent, callee) { return parent.type === 'CallExpression' && parent.callee === callee; }
function propertyOf(parent, object, name) {
  return parent.type === 'MemberExpression' && parent.object === object && propertyName(parent) === name;
}
function requireCall(node) {
  return node.type === 'CallExpression' && (named(node.callee, 'require') || requireResolve(node.callee));
}
function requireResolve(node) {
  return node?.type === 'MemberExpression' && named(node.object, 'require') &&
    propertyName(node) === 'resolve' && !node.optional;
}
function literalRequest(node) {
  if (node?.type !== 'Literal' || typeof node.value !== 'string')
    throw Error('unsupported_source_module_loading: requests must be string literals');
  if (node.value.startsWith('.') && /[?#%]/.test(node.value))
    throw Error('unsupported_source_url_request');
  return node.value;
}
function propertyLabel(node, parent) {
  if (parent.type === 'MemberExpression' && !parent.computed && parent.property === node) return true;
  return parent.type === 'Property' && !parent.computed && !parent.shorthand && parent.key === node;
}
function directGlobalProperty(node, parent) {
  return parent.type === 'MemberExpression' && parent.object === node && typeof propertyName(parent) === 'string';
}
function checkRequireIdentifier(node, parent) {
  if (node.name !== 'require') return;
  if (parent.type === 'UnaryExpression' && parent.operator === 'typeof') return;
  if (directCall(parent, node)) return;
  if (requireResolve(parent) && parent.object === node) return;
  throw Error('unsupported_source_module_loading: require aliases or shadowing');
}
function checkLoaderIdentifier(node, parent) {
  if (propertyLabel(node, parent)) return;
  if (['eval', 'Function'].includes(node.name))
    throw Error('unsupported_source_module_loading: code construction');
  if (['global', 'globalThis', 'process'].includes(node.name) && !directGlobalProperty(node, parent))
    throw Error('unsupported_source_module_loading: reflective global access');
  if (node.name === 'module' && !propertyOf(parent, node, 'exports'))
    throw Error('unsupported_source_module_loading: module loader access');
  checkRequireIdentifier(node, parent);
}
function checkLoaderMember(node) {
  const property = propertyName(node);
  if (['createRequire', 'getBuiltinModule', 'mainModule', 'eval', 'Function'].includes(property))
    throw Error('unsupported_source_module_loading: runtime loader API');
  if (['global', 'globalThis'].some(name => named(node.object, name)) &&
      ['require', 'global', 'globalThis', 'process'].includes(property))
    throw Error('unsupported_source_module_loading: global loader access');
}
function collectModuleNode(node, parent, requests) {
  if (node.type === 'Identifier') checkLoaderIdentifier(node, parent);
  if (['ImportDeclaration', 'ExportAllDeclaration', 'ExportNamedDeclaration', 'ImportExpression'].includes(node.type) && node.source)
    requests.add(literalRequest(node.source));
  if (node.type === 'MemberExpression') checkLoaderMember(node);
  if (requireResolve(node) && !directCall(parent, node))
    throw Error('unsupported_source_module_loading: require.resolve aliases');
  if (!requireCall(node)) return;
  if (node.optional || node.arguments.length !== 1)
    throw Error('unsupported_source_module_loading: unsupported require arguments');
  requests.add(literalRequest(node.arguments[0]));
}
function walkModuleSyntax(node, parent, requests) {
  if (!node || typeof node !== 'object') return;
  if (typeof node.type === 'string') collectModuleNode(node, parent, requests);
  for (const value of Object.values(node)) {
    if (Array.isArray(value)) for (const child of value) walkModuleSyntax(child, node, requests);
    else if (value && typeof value === 'object') walkModuleSyntax(value, node, requests);
  }
}
function sourceImports(file) {
  const extension = path.extname(file);
  if (extension === '.json') return [];
  if (['.tsx', '.jsx'].includes(extension)) throw Error('unsupported_source_jsx_configuration');
  const loader = ['.ts', '.mts', '.cts'].includes(extension) ? 'ts' : 'js';
  // Preserve value imports conservatively even when TypeScript considers them unused.
  const {code} = sourceParser.transformSync(fs.readFileSync(file, 'utf8'), {
    loader, sourcefile: file, target: 'esnext',
    tsconfigRaw: {compilerOptions: {verbatimModuleSyntax: true}}
  });
  const syntax = syntaxParser.parse(code, {ecmaVersion: 'latest', sourceType: 'module', allowReturnOutsideFunction: true});
  const requests = new Set();
  walkModuleSyntax(syntax, syntax, requests);
  return [...requests];
}
function checkDirectoryResolution(base) {
  if (!fs.existsSync(base) || !fs.statSync(base).isDirectory()) return;
  checkedPath(base);
  if (fs.existsSync(path.join(base, 'package.json')))
    throw Error('unsupported_source_directory_resolution');
}
function sourceAlternatives(base) {
  checkDirectoryResolution(base);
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
  if (['node:module', 'module'].includes(name))
    throw Error('unsupported_source_module_loading: createRequire and runtime module APIs');
  if (name.startsWith('node:')) return;
  if (!['tslog', 'protobufjs/minimal.js'].includes(name))
    throw Error('unexpected_external_source_dependency');
  const packageName = name === 'tslog' ? name : 'protobufjs';
  const manifest = resolvePackage(packageName, file);
  visitPackage(manifest);
  alias(packageName, file, path.dirname(manifest));
  checkPackageEntry(mod.createRequire(file).resolve(name), path.dirname(manifest));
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
  let manifest;
  try { manifest = request.resolve(name + '/package.json'); }
  catch (error) {
    if (!['MODULE_NOT_FOUND', 'ERR_PACKAGE_PATH_NOT_EXPORTED'].includes(error.code)) throw error;
  }
  if (manifest) return checkedPath(manifest);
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
function packageAbsent(name, parentFile, error) {
  if (error.code !== 'MODULE_NOT_FOUND') return false;
  return (mod.createRequire(parentFile).resolve.paths(name) || []).every(root => {
    try { fs.lstatSync(path.join(root, name)); return false; }
    catch (error) { if (error.code === 'ENOENT') return true; throw error; }
  });
}
function checkPackageEntry(file, root) {
  if (!file.startsWith(root + '/') || !checkedPath(file).startsWith(root + '/'))
    throw Error('package_entry_outside_closure');
}
function checkPackageMain(info, root) {
  if (typeof info.main === 'string') {
    const entry = path.resolve(root, info.main);
    if (!entry.startsWith(root + '/')) throw Error('package_entry_outside_closure');
    if (fs.existsSync(entry)) checkPackageEntry(entry, root);
  }
}
function visitPackage(manifestFile) {
  manifestFile = checkedPath(manifestFile);
  const root = path.dirname(manifestFile);
  if (packages.has(root)) return;
  if (!root.startsWith('/node_modules/')) throw Error('vendor_outside_node_modules');
  const info = JSON.parse(fs.readFileSync(manifestFile, 'utf8'));
  checkPackageMain(info, root);
  const record = { name: info.name, version: info.version, path: root, dependencies: {}, missing_optional: [] };
  packages.set(root, record);
  add(root, true);
  const optionalPeers = Object.fromEntries(Object.entries(info.peerDependencies || {})
    .filter(([name]) => info.peerDependenciesMeta?.[name]?.optional && !info.dependencies?.[name]));
  const optional = {...optionalPeers, ...(info.optionalDependencies || {})};
  const required = {...(info.peerDependencies || {}), ...(info.dependencies || {})};
  for (const name of Object.keys(optional)) delete required[name];
  for (const [name, isOptional] of [
    ...Object.keys(required).map(name => [name, false]),
    ...Object.keys(optional).map(name => [name, true])
  ]) {
    let resolved;
    try { resolved = resolvePackage(name, manifestFile); }
    catch (error) {
      if (!isOptional || !packageAbsent(name, manifestFile, error)) throw error;
      record.missing_optional.push(name);
      continue;
    }
    const depRoot = path.dirname(resolved);
    record.dependencies[name] = depRoot;
    visitPackage(resolved);
    alias(name, manifestFile, depRoot);
  }
}
function checkTsxShim(root, declared) {
  if (!/^[a-zA-Z0-9_./@+-]+$/.test(root) ||
      checkedPath('/node_modules/tsx/dist/cli.mjs') !== declared ||
      fs.existsSync('/node_modules/.bin/node')) throw Error('tsx_executable_mismatch');
  const search = [path.join(root, 'dist/node_modules'), path.join(root, 'node_modules'),
    path.dirname(root), path.resolve(root, '../../../node_modules')].join(':');
  // Accept only the fixed pnpm POSIX launcher, with its package-local search paths.
  // The byte fingerprint prevents arbitrary shell from being treated as a bin alias.
  const shim = fs.readFileSync('/node_modules/.bin/tsx', 'utf8').replaceAll(search, '@CORPUS_TSX_NODE_PATH@');
  if (crypto.createHash('sha256').update(shim).digest('hex') !==
      '9d561e6dc7fd4b10355272473fb58a6903b79863652bc93feb0872c11b7e0a86')
    throw Error('tsx_executable_mismatch');
}
function checkTsxExecutable(manifest) {
  const root = path.dirname(manifest);
  const info = JSON.parse(fs.readFileSync(manifest, 'utf8'));
  const bin = typeof info.bin === 'string' ? info.bin : info.bin?.tsx;
  if (typeof bin !== 'string') throw Error('tsx_executable_mismatch');
  const file = path.resolve(root, bin);
  checkPackageEntry(file, root);
  const declared = checkedPath(file);
  if (checkedPath('/node_modules/.bin/tsx') !== declared) checkTsxShim(root, declared);
}
const tsxManifest = resolvePackage('tsx', '/package.json');
checkTsxExecutable(tsxManifest);
const tsxRequire = mod.createRequire(tsxManifest);
const parserManifest = resolvePackage('esbuild', tsxManifest);
visitPackage(parserManifest);
alias('esbuild', tsxManifest, path.dirname(parserManifest));
const sourceParser = tsxRequire('esbuild');
const syntaxParser = bundledSyntaxParser();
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
function checkResolutionConfig(config) {
  const options = config.compilerOptions || {};
  if (options.baseUrl !== undefined || Object.keys(options.paths || {}).length)
    throw Error('unsupported_source_resolution_config');
}
const configResolver = tsxRequire('get-tsconfig');
const configCache = new ConfigCache();
checkResolutionConfig(configResolver.parseTsconfig('/tsconfig.json', configCache));
const executionConfig = configResolver.getTsconfig('/src/backend/corpus', 'tsconfig.json', configCache);
if (!executionConfig) throw Error('runtime_config_missing');
checkResolutionConfig(executionConfig.config);
for (const file of sourceSeen) {
  const config = configResolver.getTsconfig(path.dirname(file), 'tsconfig.json', configCache);
  if (config) checkResolutionConfig(config.config);
}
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