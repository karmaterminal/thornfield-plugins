'use strict';

// CODE27's OpenAPI file, kept as a local copy (the plugin ships none): search its operations, describe one,
// fetch it from CODE27's developer page, or import a copy downloaded by hand.
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const https = require('node:https');
const crypto = require('node:crypto');
const dev = require('./device.js');

const { Code27Error } = dev;
const DEVELOPER_PAGE = 'https://code27.tech/pages/developers';
// The page links the file as a theme asset whose folder and version query change between site releases.
const LINK_RE = /(?:https?:)?\/\/[^"'\s<>]+\/c27-developers-site-openapi\.json(?:\?[^"'\s<>]*)?/;
const METHODS = ['get', 'post', 'put', 'patch', 'delete'];
const SIGNING_HEADERS = /^X-Local-/i;

function specFile() {
  const cfg = dev.readConfig({ allowMissing: true });
  return process.env.CODE27_OPENAPI || cfg.openapi || path.join(dev.configDir(), 'openapi.json');
}

function checkSpec(spec, where) {
  if (!spec || typeof spec !== 'object' || typeof spec.openapi !== 'string' || !spec.paths || typeof spec.paths !== 'object') throw new Code27Error(`${where} is not an OpenAPI document`);
  return spec;
}

function loadSpec() {
  const file = specFile();
  let text;
  try { text = fs.readFileSync(file, 'utf8'); }
  catch (error) {
    if (error.code === 'ENOENT') throw new Code27Error(`no OpenAPI file at ${file}; get it with: code27 spec fetch (or download it from ${DEVELOPER_PAGE} and run: code27 spec import FILE)`);
    throw new Code27Error(`cannot read ${file}: ${error.code || error.message}`);
  }
  let spec;
  try { spec = JSON.parse(text); } catch { throw new Code27Error(`${file} is not valid JSON`); }
  return { file, spec: checkSpec(spec, file) };
}

function operations(spec) {
  const out = [];
  for (const [p, item] of Object.entries(spec.paths)) {
    for (const m of METHODS) {
      const op = item && item[m];
      if (op) out.push({ method: m.toUpperCase(), path: p, operation: op.operationId || '', tag: (op.tags || [])[0] || '', summary: op.summary || '', op });
    }
  }
  return out;
}

function base(spec) { return typeof spec.servers?.[0]?.url === 'string' ? spec.servers[0].url.replace(/\/$/, '') : '/v1/api'; }

function search({ query = '', tag, limit = 40 } = {}) {
  const { file, spec } = loadSpec();
  const all = operations(spec);
  const words = String(query).toLowerCase().split(/\s+/).filter(Boolean);
  const hits = all.filter((o) => (!tag || o.tag === tag) && words.every((w) => `${o.method} ${o.path} ${o.operation} ${o.tag} ${o.summary}`.toLowerCase().includes(w)));
  const tags = {};
  for (const o of all) tags[o.tag] = (tags[o.tag] || 0) + 1;
  const prefix = base(spec);
  return {
    spec: { file, title: spec.info?.title, version: spec.info?.version, operations: all.length },
    tags,
    total: hits.length,
    results: hits.slice(0, Math.max(1, Math.min(limit, 200))).map((o) => ({ method: o.method, path: prefix + o.path, tag: o.tag, summary: o.summary, operation: o.operation })),
    sockets: spec['x-websockets'] && typeof spec['x-websockets'] === 'object' ? Object.fromEntries(Object.entries(spec['x-websockets']).map(([k, v]) => [k, v?.path || ''])) : undefined,
  };
}

function deref(spec, value, depth = 0, seen = new Set()) {
  if (depth > 12) return value;
  if (Array.isArray(value)) return value.map((v) => deref(spec, v, depth + 1, seen));
  if (!value || typeof value !== 'object') return value;
  if (typeof value.$ref === 'string' && value.$ref.startsWith('#/components/')) {
    if (seen.has(value.$ref)) return { $ref: value.$ref };
    const target = value.$ref.slice(2).split('/').reduce((node, key) => node?.[key], spec);
    return deref(spec, target, depth + 1, new Set([...seen, value.$ref]));
  }
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, deref(spec, v, depth + 1, seen)]));
}

function clip(value, max) {
  const text = JSON.stringify(value);
  return text && text.length > max ? `${text.slice(0, max)}… (${text.length} characters in all)` : value;
}

// One operation, by operationId, "METHOD /path" or a socket name from x-websockets.
function describe(name) {
  const { spec } = loadSpec();
  const wanted = String(name || '').trim();
  if (!wanted) throw new Code27Error('name an operation: its operationId, or METHOD and path');
  const sockets = spec['x-websockets'] || {};
  if (Object.prototype.hasOwnProperty.call(sockets, wanted)) {
    const doc = clip(deref(spec, sockets[wanted]), 20000);
    return doc && typeof doc === 'object' && !Array.isArray(doc) ? { socket: wanted, ...doc } : { socket: wanted, doc };
  }
  const prefix = base(spec);
  const match = /^([A-Za-z]+)\s+(\S+)$/.exec(wanted);
  const found = operations(spec).find((o) => o.operation === wanted || (match && o.method === match[1].toUpperCase() && (o.path === match[2] || prefix + o.path === match[2])));
  if (!found) throw new Code27Error(`no operation ${JSON.stringify(wanted)} in the OpenAPI file; search with code27 ops WORDS`);
  const op = deref(spec, found.op);
  const params = (op.parameters || []).filter((p) => p && !SIGNING_HEADERS.test(p.name || '')).map((p) => ({ name: p.name, in: p.in, required: !!p.required, schema: p.schema }));
  const body = op.requestBody?.content ? Object.fromEntries(Object.entries(op.requestBody.content).map(([type, c]) => [type, clip(c.schema, 6000)])) : undefined;
  const responses = {};
  for (const [code, r] of Object.entries(op.responses || {})) {
    if (!/^2/.test(code)) continue;
    const schema = r?.content?.['application/json']?.schema;
    responses[code] = clip(schema?.properties?.data ?? schema ?? r?.description ?? null, 5000);
  }
  return {
    method: found.method,
    path: prefix + found.path,
    operation: found.operation,
    tag: found.tag,
    summary: found.summary,
    description: typeof op.description === 'string' ? op.description.slice(0, 5000) : undefined,
    signed: !(Array.isArray(op.security) && op.security.length === 0),
    capabilities: op['x-capabilities'] || op['x-required-capabilities'] || [],
    parameters: params,
    body,
    responses,
    error_codes: op['x-error-codes'],
  };
}

function get(url, maxBytes) {
  const lib = url.protocol === 'https:' ? https : url.protocol === 'http:' ? http : null;
  if (!lib) return Promise.reject(new Code27Error(`refused to fetch ${url.href}`));
  return new Promise((resolve, reject) => {
    const request = lib.get(url, { headers: { Accept: '*/*', 'User-Agent': 'code27-companion' }, agent: false }, (response) => {
      if (response.statusCode !== 200) { response.destroy(); return reject(new Code27Error(`${url.href} answered HTTP ${response.statusCode}`)); }
      const chunks = [];
      let size = 0;
      response.on('data', (c) => { size += c.length; if (size > maxBytes) { response.destroy(); reject(new Code27Error(`${url.href} is larger than expected`)); } else chunks.push(c); });
      response.on('end', () => resolve(Buffer.concat(chunks)));
      response.on('error', reject);
    });
    request.setTimeout(30000, () => request.destroy(new Code27Error(`${url.href} did not answer within 30 seconds`)));
    request.on('error', (error) => reject(error instanceof Code27Error ? error : new Code27Error(`cannot fetch ${url.href} (${error.code || error.message})`)));
  });
}

function store(bytes, source) {
  let spec;
  try { spec = JSON.parse(bytes.toString('utf8')); } catch { throw new Code27Error(`${source} is not JSON`); }
  checkSpec(spec, source);
  const file = specFile();
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, bytes, { mode: 0o644 });
  fs.renameSync(tmp, file);
  return { file, source, title: spec.info?.title, version: spec.info?.version, operations: operations(spec).length, sha256: crypto.createHash('sha256').update(bytes).digest('hex') };
}

async function fetchSpec(pageUrl = DEVELOPER_PAGE) {
  const page = new URL(pageUrl);
  const html = (await get(page, 8 * 1024 * 1024)).toString('utf8');
  const link = LINK_RE.exec(html);
  if (!link) throw new Code27Error(`found no OpenAPI link on ${page.href}; download the file by hand and run: code27 spec import FILE`);
  const url = new URL(link[0], page);
  // Only https, or the page's own origin (a local test page).
  if (url.protocol !== 'https:' && url.origin !== page.origin) throw new Code27Error(`refused OpenAPI link ${url.href}`);
  return store(await get(url, 32 * 1024 * 1024), url.href);
}

function importSpec(file) {
  let bytes;
  try { bytes = fs.readFileSync(file); } catch (error) { throw new Code27Error(`cannot read ${file}: ${error.code || error.message}`); }
  return store(bytes, path.resolve(file));
}

module.exports = { search, describe, fetchSpec, importSpec, specFile, DEVELOPER_PAGE };
