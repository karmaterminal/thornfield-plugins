'use strict';

// What the CLI and the MCP tools do, one function each. Every function takes plain options and returns a plain,
// JSON-ready object; errors are Code27Error. Paths and fields come from CODE27's OpenAPI file (firmware 1.6.1).
const crypto = require('node:crypto');
const dev = require('./device.js');

const { Code27Error } = dev;
const API = '/v1/api';
const QUEUE_MAX = 200; // POST /data/user/agent/results: 1-200 characters after trimming
const UTTERANCE_MAX = 16000; // POST /data/user/tts/utterances: 1-16000 characters after trimming
const TERMINAL_UTTERANCE = new Set(['completed', 'failed', 'cancelled']);
const TERMINAL_TURN = new Set(['completed', 'failed', 'cancelled']);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function open(name) {
  const cfg = dev.readConfig();
  const device = dev.pickDevice(cfg, name);
  return { cfg, device };
}

function client(name) {
  const { cfg, device } = open(name);
  return { cfg, device, call: dev.signed(cfg, device) };
}

function count(text) { return [...text].length; }

// Credential-shaped text is hidden before anything is spoken or sent to the device's model: the words would be
// heard in the room, kept in its chat history, and sent on to its model provider.
const SECRET_PATTERNS = [
  /\bgh[pousr]_[A-Za-z0-9]{20,}/g,
  /\bgithub_pat_[A-Za-z0-9_]{20,}/g,
  /\bglpat-[A-Za-z0-9_-]{20,}/g,
  /\bsk-[A-Za-z0-9_-]{20,}/g,
  /\bxox[abposr]-[A-Za-z0-9-]{10,}/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bAIza[0-9A-Za-z_-]{30,}/g,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g,
];
const BEARER = /\b(bearer\s+)[A-Za-z0-9._~+/-]{8,}=*/gi;
const ASSIGNED = /\b([A-Za-z0-9_]*(?:api[_-]?key|token|secret|password|passwd)[A-Za-z0-9_]*)(\s*[=:]\s*)(["']?)[^\s"']{6,}\3/gi;
const URL_PASSWORD = /\b([a-z][a-z0-9+.-]*:\/\/[^\s:/@]+:)[^\s/@]+@/gi;
const HIDDEN = '[hidden]';

function redact(text) {
  let out = String(text);
  for (const pattern of SECRET_PATTERNS) out = out.replace(pattern, HIDDEN);
  return out.replace(URL_PASSWORD, `$1${HIDDEN}@`).replace(BEARER, `$1${HIDDEN}`).replace(ASSIGNED, `$1$2$3${HIDDEN}$3`);
}

function cleanText(text, max, what) {
  if (typeof text !== 'string') throw new Code27Error(`${what} must be text`);
  const clean = redact(text).trim();
  if (!clean) throw new Code27Error(`${what} is empty`);
  if (count(clean) > max) throw new Code27Error(`${what} is ${count(clean)} characters; the device takes at most ${max} here`);
  return { clean, redacted: clean !== text.trim() };
}

function waitLimit(seconds, fallback) {
  if (seconds === undefined || seconds === null) return fallback;
  if (!Number.isInteger(seconds) || seconds < 0 || seconds > 180) throw new Code27Error('wait seconds must be a whole number from 0 to 180');
  return seconds;
}

async function currentSlot(call) {
  const slot = (await call('GET', `${API}/data/user/slot`)).data?.slot_number;
  if (!Number.isInteger(slot) || slot < 1 || slot > 5) throw new Code27Error('the device did not report its character slot');
  return slot;
}

// ---- devices and status ----

function devices() {
  const cfg = dev.readConfig({ allowMissing: true });
  return {
    file: cfg.file,
    default: cfg.default ?? null,
    devices: cfg.devices.map((d) => ({ name: d.name, host: d.host, port: d.port, pairing: dev.hasCredential(cfg, d) })),
  };
}

function pick(value, keys) {
  if (!value || typeof value !== 'object') return value ?? null;
  return Object.fromEntries(keys.filter((k) => value[k] !== undefined).map((k) => [k, value[k]]));
}

async function status({ device: name } = {}) {
  const { cfg, device } = open(name);
  const out = { device: device.name, address: `${device.host}:${device.port}` };
  try { await dev.api(device, 'GET', `${API}/auth/ping`); out.reachable = true; }
  catch (error) { out.reachable = false; out.error = error.message; return out; }
  out.pairing = dev.hasCredential(cfg, device);
  if (out.pairing !== 'paired') return out;
  const call = dev.signed(cfg, device);
  const read = async (p, keys) => {
    try { return pick((await call('GET', `${API}${p}`)).data, keys); }
    catch (error) { if (error.credentialRejected || error.network) throw error; return { error: error.message }; }
  };
  out.identity = await dev.proveIdentity(cfg, device);
  out.conversation = await read('/data/user/conversation/state', ['state', 'updated_at_ms']);
  out.device_state = await read('/data/user/device/state', ['locked', 'screen_on', 'conversation_blocked', 'block_reason', 'game_mode', 'sub_mode']);
  out.character = await read('/data/user/slot', ['slot_number', 'selected_cloth']);
  out.model_service = await read('/data/user/ai/backend', ['active_state', 'backend', 'architecture']);
  out.system = await read('/data/user/system', ['build_type', 'feature_tag', 'language', 'ai_language', 'timezone', 'capabilities']);
  return out;
}

// ---- speech ----

async function say({ device: name, text, mode = 'queue', wait = false, waitSeconds, cancel } = {}) {
  const { device, call } = client(name);
  if (cancel !== undefined) {
    if (typeof cancel !== 'string' || !/^[A-Za-z0-9._:-]{1,128}$/.test(cancel)) throw new Code27Error('cancel takes an utterance_id');
    const data = (await call('POST', `${API}/data/user/tts/utterances/${encodeURIComponent(cancel)}/cancel`)).data;
    return { device: device.name, utterance_id: cancel, state: data?.state ?? 'cancelling' };
  }
  if (mode === 'queue') {
    const { clean, redacted } = cleanText(text, QUEUE_MAX, 'queued speech');
    await call('POST', `${API}/data/user/agent/results`, { text: clean });
    return { device: device.name, mode, accepted: true, redacted, note: 'queued: spoken when the device is idle, and saved to its chat history; the device reports no completion for queued speech' };
  }
  if (mode !== 'now') throw new Code27Error('mode is queue or now');
  const { clean, redacted } = cleanText(text, UTTERANCE_MAX, 'speech');
  const slot = await currentSlot(call);
  const accepted = (await call('POST', `${API}/data/user/tts/utterances`, { request_id: crypto.randomUUID(), slot, text: clean })).data;
  const id = accepted?.utterance_id;
  if (typeof id !== 'string' || !id) throw new Code27Error(`${device.name}: the utterance was not given an id`);
  let task = accepted;
  const limit = waitLimit(waitSeconds, 60);
  if (wait && limit > 0) {
    const deadline = Date.now() + limit * 1000;
    while (!TERMINAL_UTTERANCE.has(task?.state) && Date.now() < deadline) {
      await sleep(500);
      task = (await call('GET', `${API}/data/user/tts/utterances/${encodeURIComponent(id)}`)).data;
    }
  }
  const out = { device: device.name, mode, utterance_id: id, state: task?.state ?? 'unknown', redacted };
  if (task?.error) out.error = task.error;
  if (wait && !TERMINAL_UTTERANCE.has(out.state)) out.note = `still ${out.state} after ${limit} s`;
  return out;
}

// ---- a text turn for the device's own model ----

async function chat({ device: name, text, speech = 'device', retention = 'chat', tools = 'none', interrupt = false, waitSeconds } = {}) {
  const { device, call } = client(name);
  if (!['device', 'none'].includes(speech)) throw new Code27Error('speech is device or none');
  if (!['full', 'chat', 'none'].includes(retention)) throw new Code27Error('retention is full, chat or none');
  if (!['all', 'none'].includes(tools)) throw new Code27Error('tools is all or none');
  if (typeof interrupt !== 'boolean') throw new Code27Error('interrupt is true or false');
  const { clean, redacted } = cleanText(text, UTTERANCE_MAX, 'the message');
  const slot = await currentSlot(call);
  const body = { request_id: crypto.randomUUID(), slot, input: { type: 'text', text: clean }, output: { speech }, retention, tools, interrupt };
  let turn = (await call('POST', `${API}/data/user/chat/turns`, body)).data;
  const id = turn?.turn_id;
  if (typeof id !== 'string' || !id) throw new Code27Error(`${device.name}: the turn was not given an id`);
  const limit = waitLimit(waitSeconds, 60);
  const deadline = Date.now() + limit * 1000;
  while (!TERMINAL_TURN.has(turn?.state) && Date.now() < deadline) {
    await sleep(700);
    turn = (await call('GET', `${API}/data/user/chat/turns/${encodeURIComponent(id)}`)).data;
  }
  const out = { device: device.name, turn_id: id, state: turn?.state ?? 'unknown', assistant_text: turn?.assistant_text ?? '', redacted };
  if (turn?.error) out.error = turn.error;
  if (!TERMINAL_TURN.has(out.state)) out.note = limit ? `still ${out.state} after ${limit} s` : 'not waited for';
  return out;
}

// ---- animations ----

function bindingIdentity(query) {
  const snapshot = query?.snapshot || {};
  if (snapshot.ready === false) throw new Code27Error('the character model is not ready (still loading?); try again shortly');
  if (snapshot.compatible === false) throw new Code27Error('the current model does not take animation bindings');
  const profile = query?.profile || snapshot.profile || {};
  const identity = {
    slot_id: snapshot.slot_id,
    cloth_id: snapshot.cloth_id,
    load_generation: snapshot.load_generation,
    fingerprint: snapshot.fingerprint,
    revision: profile.revision,
    expected_user_generation: query?.user_generation,
  };
  const missing = Object.entries(identity).filter(([, v]) => v === undefined || v === null || v === '').map(([k]) => k);
  if (missing.length) throw new Code27Error(`the animation query did not return ${missing.join(', ')}; this firmware may answer differently from the OpenAPI file`);
  if (typeof query.catalog_revision === 'string' && query.catalog_revision) identity.catalog_revision = query.catalog_revision;
  return identity;
}

function entryView(e) {
  return pick(e, ['name', 'animation_id', 'kind', 'source_id', 'duration_seconds', 'contexts']);
}

async function animate({ device: name, animation, filter } = {}) {
  const { device, call } = client(name);
  const query = (await call('POST', `${API}/data/user/character/model/animation-bindings`, { action: 'query' })).data || {};
  const entries = Array.isArray(query.entries) ? query.entries.filter((e) => e && typeof e === 'object') : [];
  if (animation === undefined || animation === null || animation === '') {
    const words = String(filter || '').toLowerCase();
    const shown = entries.filter((e) => !words || `${e.name} ${e.kind} ${e.source_id}`.toLowerCase().includes(words));
    return { device: device.name, total: entries.length, matching: shown.length, animations: shown.slice(0, 100).map(entryView) };
  }
  const wanted = String(animation).trim().toLowerCase();
  let found = entries.filter((e) => String(e.animation_id) === wanted || String(e.name || '').toLowerCase() === wanted);
  if (found.length === 0) found = entries.filter((e) => String(e.name || '').toLowerCase().includes(wanted));
  if (found.length === 0) throw new Code27Error(`no animation matches ${JSON.stringify(animation)}; list them without an animation name`);
  if (found.length > 1) throw new Code27Error(`${found.length} animations match ${JSON.stringify(animation)}: ${found.slice(0, 8).map((e) => `${e.name} (${e.animation_id})`).join(', ')}; give its animation_id`);
  const entry = found[0];
  const item = pick(entry, ['animation_id', 'kind', 'name', 'source_id']);
  const result = (await call('POST', `${API}/data/user/character/model/animation-bindings`, { action: 'preview', ...bindingIdentity(query), item })).data;
  return { device: device.name, previewed: entryView(entry), answer: pick(result, ['applied', 'apply_error', 'saved']) };
}

// ---- lights ----

async function lights({ device: name, action = 'status', project, which = 'normal' } = {}) {
  const { device, call } = client(name);
  if (!['normal', 'music', 'both'].includes(which)) throw new Code27Error('which is normal, music or both');
  const switches = async () => pick((await call('GET', `${API}/data/user/light-master-switch`)).data, ['normalEnabled', 'musicEnabled']);
  const applied = async () => pick((await call('GET', `${API}/data/user/light-projects/applied`)).data, ['projectId', 'sourceType', 'sourceId', 'updatedAt']);
  const projects = async () => {
    const list = (await call('GET', `${API}/data/user/light-projects`)).data;
    return Array.isArray(list) ? list.map((p) => pick(p, ['id', 'name', 'mode', 'durationMs'])) : [];
  };
  if (action === 'status') return { device: device.name, side_lights: await switches(), applied: await applied() };
  if (action === 'list') return { device: device.name, projects: await projects(), applied: await applied() };
  if (action === 'on' || action === 'off') {
    const enabled = action === 'on';
    const body = which === 'normal' ? { normalEnabled: enabled } : which === 'music' ? { musicEnabled: enabled } : { normalEnabled: enabled, musicEnabled: enabled };
    const data = (await call('POST', `${API}/data/user/light-master-switch`, body)).data;
    return { device: device.name, side_lights: pick(data, ['normalEnabled', 'musicEnabled', 'changed']) };
  }
  if (action === 'apply') {
    if (typeof project !== 'string' || !project.trim()) throw new Code27Error('apply needs a project id or name');
    const list = await projects();
    const wanted = project.trim();
    const matches = list.filter((p) => p.id === wanted || String(p.name || '').toLowerCase() === wanted.toLowerCase());
    if (matches.length !== 1) throw new Code27Error(matches.length ? `${matches.length} projects are named ${JSON.stringify(wanted)}; give its id` : `no light project ${JSON.stringify(wanted)}; list them first`);
    const data = (await call('POST', `${API}/data/user/light-projects/${encodeURIComponent(matches[0].id)}/apply`)).data || {};
    const report = data.compileReport;
    return { device: device.name, applied: matches[0], duration_ms: data.durationMs, degraded_entries: report?.degradedEntryCount ?? 0, total_entries: report?.totalEntries };
  }
  throw new Code27Error('action is status, list, apply, on or off');
}

// ---- screen, brightness and page ----

async function display({ device: name, screen, brightness, page } = {}) {
  const { device, call } = client(name);
  if (screen === undefined && brightness === undefined && page === undefined) {
    const get = async (p, keys) => pick((await call('GET', `${API}${p}`)).data, keys);
    return {
      device: device.name,
      screen: await get('/data/user/device/screen', ['on']),
      brightness: await get('/data/user/device/brightness', ['level', 'writable']),
      state: await get('/data/user/device/state', ['locked', 'screen_on', 'game_mode', 'sub_mode']),
    };
  }
  if (screen !== undefined && typeof screen !== 'boolean') throw new Code27Error('screen is true (on) or false (off)');
  if (brightness !== undefined && (!Number.isInteger(brightness) || brightness < 0 || brightness > 100)) throw new Code27Error('brightness is a whole number from 0 to 100');
  if (page !== undefined && !['LIVE', 'MUSIC'].includes(page)) throw new Code27Error('page is LIVE (character chat) or MUSIC');
  const out = { device: device.name };
  if (screen !== undefined) out.screen = pick((await call('PUT', `${API}/data/user/device/screen`, { on: screen })).data, ['on', 'applied', 'command_sent']);
  if (brightness !== undefined) out.brightness = pick((await call('PUT', `${API}/data/user/device/brightness`, { level: brightness })).data, ['level', 'saved', 'applied']);
  if (page !== undefined) out.page = pick((await call('PUT', `${API}/data/user/device/mode`, { game_mode: page })).data, ['game_mode', 'render_confirmed']);
  return out;
}

// ---- raw calls ----

// A path under /v1/api/data/ or /v1/api/resources/. Pairing and credentials have their own commands, and a
// raw call never reaches them.
function apiPath(p) {
  if (typeof p !== 'string' || !p.trim()) throw new Code27Error('give an API path, such as /data/user/system');
  let full = p.trim();
  if (!full.startsWith('/v1/')) full = `${API}${full.startsWith('/') ? '' : '/'}${full}`;
  if (/[\s#\\]/.test(full)) throw new Code27Error('the path has a space, # or backslash');
  const bare = full.split('?')[0];
  let decoded;
  try { decoded = decodeURIComponent(bare); } catch { throw new Code27Error('the path has a malformed % escape'); }
  if ([bare, decoded].some((x) => x.split('/').some((seg) => seg === '..' || seg === '.'))) throw new Code27Error('the path has a . or .. segment');
  if (!decoded.startsWith(`${API}/data/`) && !decoded.startsWith(`${API}/resources/`)) throw new Code27Error('raw calls reach only /v1/api/data/ and /v1/api/resources/; pairing has its own commands');
  let whole = full;
  try { whole = decodeURIComponent(full); } catch { /* the query's escapes are the device's business */ }
  if ([full, whole].some(looksSecret)) throw new Code27Error('the path holds text shaped like a credential, and a raw call never sends one');
  return { full, decoded };
}

// Whether text holds something redact() would hide: the same rule the named commands use.
function looksSecret(text) { return redact(text) !== text; }

// Field names whose text is a credential: the names in redact()'s name=value rule.
const CREDENTIAL_FIELD = /api[_-]?key|token|secret|password|passwd/i;

// Whether a JSON value holds a credential: credential-shaped text in any string, keys included, or text in
// a field named like one (the OpenAPI file has three: a provider profile's api_key, and the password and
// reauth_token of a character reset). A raw body is sent as written, so it is refused rather than quietly
// changed: the device could speak it aloud or keep it in chat history.
function secretIn(value) {
  if (typeof value === 'string') return looksSecret(value);
  if (Array.isArray(value)) return value.some(secretIn);
  if (value && typeof value === 'object') {
    return Object.entries(value).some(([k, v]) => looksSecret(k) || (typeof v === 'string' && v !== '' && CREDENTIAL_FIELD.test(k)) || secretIn(v));
  }
  return false;
}

async function read({ device: name, path: p } = {}) {
  const { full } = apiPath(p);
  const { device, call } = client(name);
  const reply = await call('GET', full);
  return { device: device.name, path: full, status: reply.status, data: reply.data, ...(reply.body && !('data' in reply.body) ? { body: reply.body } : {}) };
}

async function rawCall({ device: name, method, path: p, body } = {}) {
  const verb = String(method || '').toUpperCase();
  if (!['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(verb)) throw new Code27Error('method is GET, POST, PUT, PATCH or DELETE');
  const { full, decoded } = apiPath(p);
  if (verb !== 'GET' && decoded.startsWith(`${API}/data/user/tool-integrations`)) throw new Code27Error('tool integrations belong to the program that runs their executor; change them there, not with a raw call');
  if (body !== undefined && (body === null || typeof body !== 'object')) throw new Code27Error('body must be a JSON object or array');
  if (body !== undefined && verb === 'GET') throw new Code27Error('a GET takes no body');
  if (body !== undefined && secretIn(body)) throw new Code27Error('the body holds a credential (text shaped like one, or text in a field such as api_key, password or token), and a raw call never sends one. Provider keys and character resets stay with the owner, outside this plugin');
  const { device, call } = client(name);
  const reply = await call(verb, full, body);
  return { device: device.name, method: verb, path: full, status: reply.status, data: reply.data, ...(reply.body && !('data' in reply.body) ? { body: reply.body } : {}) };
}

module.exports = { devices, status, say, chat, animate, lights, display, read, rawCall, redact, cleanText, apiPath, QUEUE_MAX, UTTERANCE_MAX };
