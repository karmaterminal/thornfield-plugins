'use strict';

// One CODE27 device on the local network: its entry in the devices file, its private credential file, and signed
// HTTP requests to its local API (http://HOST:8081/v1/api, CODE27 firmware 1.6.0 and later). Node's standard
// library only. How a request is signed follows CODE27's developer page (pages/developers, "Sign your own
// requests") and the LocalHMAC scheme in its OpenAPI file; how a client credential is issued follows CODE27's own
// agent plugin (codie-plugin-for-agents, MIT), which is the only published client of /v1/api/auth/credentials.
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const http = require('node:http');
const crypto = require('node:crypto');

const DEFAULT_PORT = 8081;
const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const HOSTNAME_RE = /^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$/;
const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
const CREDENTIAL_FORMAT = 'code27-companion/credential-1';
const PENDING_FORMAT = 'code27-companion/pairing-1';
const EMPTY_SHA256 = crypto.createHash('sha256').update('').digest('hex');
const PROOF_PATH = '/v1/api/data/user/device-proof';

function envInt(name, fallback, min, max) {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return fallback;
  if (!/^[0-9]+$/.test(raw)) throw new Error(`${name} must be a whole number`);
  return Math.min(Math.max(Number(raw), min), max);
}

// Every request has one fixed deadline, from connect to the last byte of the answer.
function timeoutMs() { return envInt('CODE27_TIMEOUT_MS', 10000, 500, 120000); }

class Code27Error extends Error {
  constructor(message, fields = {}) {
    super(message);
    Object.assign(this, fields);
  }
}

// What to do about the device's machine error codes (the OpenAPI file's x-error-codes) that a caller can act on.
const HINTS = {
  LOCAL_SESSION_EXPIRED: 'the device no longer accepts this pairing; pair again',
  LOCAL_SECRET_MISMATCH: 'the device no longer accepts this pairing; pair again',
  LOCAL_USER_MISMATCH: 'another account is signed in on the device now; pair again',
  LOCAL_SECRET_NOT_INITIALIZED: 'the device has no pairing secret yet; pair again',
  INVALID_SIGNATURE: 'the device refused the signature; pair again, and report it if that does not help',
  REQUEST_EXPIRED: "this computer's clock and the device's differ by more than 300 seconds",
  NONCE_REUSED: 'the device saw this request before; send a new one only if you know the first did not take effect',
  MASTER_CREDENTIAL_REQUIRED: "this endpoint needs the pairing's master secret, which a client credential is not (pair with --master to keep it)",
  CAPABILITY_REQUIRED: "this device's build or account does not offer the capability (see capabilities in status)",
  DEVICE_BLOCKED: 'the device is locked or its screen is off',
  AMBIENT_MODE_BLOCKED: 'the device is in ambient mode',
  SERVICE_NOT_READY: 'the service is not ready; try again in a few seconds',
  MODE_INACTIVE: 'open the music page on the device first (display page MUSIC)',
  MUSIC_MODE_INACTIVE: 'open the music page on the device first (display page MUSIC)',
  MEMO_ONCE_AT_MUST_BE_FUTURE: "a one-time reminder must be in the future, in the reminder's time zone",
  MEMO_TRIGGER_DATE_INVALID: 'the date is not a real calendar date',
  MEMO_TRIGGER_TIME_INVALID: 'the time must be 00:00 to 23:59',
  MEMO_NOT_FOUND: 'no note or reminder has that id; list the board first',
  ALARM_NOT_FOUND: 'no alarm has that id; list the board first',
  ALARM_DUPLICATE_TIME: 'another alarm already rings at that time and on those days; change that one instead',
  ALARM_ALREADY_EXISTS: 'an alarm with that id exists already',
  REMINDER_HOST_UNAVAILABLE: "the device's scheduler did not answer; list the board before trying again, in case the change landed",
  REMINDER_COMMAND_NOT_SENT: "the device's scheduler did not get the change; it is safe to try again",
  REMINDER_COMMAND_UNCONFIRMED: "the device's scheduler did not confirm the change; list the board before trying again, in case it landed",
  REMINDER_COMMAND_FAILED: "the device's scheduler refused the change",
  DEVICE_BUSY: 'the device is busy with a conversation',
  SLOT_MISMATCH: 'the character slot changed; try again',
  DEVICE_NOT_LOGGED_IN: 'nobody is signed in on the device; sign in there first',
  PAIRING_REQUEST_RATE_LIMITED: 'too many pairing requests; wait a minute',
  PAIRING_CODE_EXPIRED: 'the code expired; begin pairing again',
  PAIRING_CODE_USED: 'that code was used already; begin pairing again',
  INVALID_CODE: 'the code does not match the one on the device',
  PAIRING_SOURCE_NOT_ALLOWED: 'the device does not accept pairing from this address',
  PAIRING_SOURCE_MISMATCH: 'confirm from the same computer that began pairing',
};
const CREDENTIAL_REJECTED = new Set(['LOCAL_SESSION_EXPIRED', 'LOCAL_SECRET_MISMATCH', 'LOCAL_USER_MISMATCH', 'LOCAL_SECRET_NOT_INITIALIZED']);

function deviceError(device, status, body) {
  const code = typeof body?.code === 'string' ? body.code : '';
  const said = typeof body?.message === 'string' ? body.message : typeof body?.error === 'string' ? body.error : '';
  const hint = HINTS[code];
  const parts = [`${device.name}: HTTP ${status}`];
  if (code) parts.push(code);
  let message = parts.join(' ');
  if (said) message += `: ${said.slice(0, 300)}`;
  if (hint) message += ` (${hint})`;
  return new Code27Error(message, { status, code, credentialRejected: status === 401 && CREDENTIAL_REJECTED.has(code) });
}

// ---- the devices file ----

function configDir() { return process.env.CODE27_HOME || path.join(os.homedir(), '.config', 'code27'); }
function configFile() { return process.env.CODE27_CONFIG || path.join(configDir(), 'devices.json'); }

function validHost(host) {
  return typeof host === 'string' && (net.isIP(host) !== 0 || HOSTNAME_RE.test(host));
}

function checkEntry(entry, names) {
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) throw new Code27Error('each device must be an object');
  const { name, host } = entry;
  if (typeof name !== 'string' || !NAME_RE.test(name)) throw new Code27Error(`invalid device name ${JSON.stringify(name)}: use 1-32 lowercase letters, digits, - or _`);
  if (names.has(name)) throw new Code27Error(`duplicate device name ${name}`);
  names.add(name);
  if (!validHost(host)) throw new Code27Error(`invalid host for device ${name}: give an IP address or a hostname, without http:// or a port`);
  const port = entry.port === undefined ? DEFAULT_PORT : entry.port;
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Code27Error(`invalid port for device ${name}`);
  return { name, host, port };
}

function readConfig({ allowMissing = false } = {}) {
  const file = configFile();
  let raw;
  try { raw = fs.readFileSync(file, 'utf8'); }
  catch (error) {
    if (error.code === 'ENOENT' && allowMissing) return { file, devices: [], default: undefined, raw: {} };
    if (error.code === 'ENOENT') throw new Code27Error(`no devices file at ${file}; add a device with: code27 add NAME HOST`);
    throw new Code27Error(`cannot read ${file}: ${error.code || error.message}`);
  }
  let doc;
  try { doc = JSON.parse(raw); } catch { throw new Code27Error(`${file} is not valid JSON`); }
  if (!doc || typeof doc !== 'object' || Array.isArray(doc) || !Array.isArray(doc.devices)) throw new Code27Error(`${file} must hold an object with a devices array`);
  const names = new Set();
  const devices = doc.devices.map((entry) => checkEntry(entry, names));
  if (doc.default !== undefined && !names.has(doc.default)) throw new Code27Error(`default names no configured device: ${JSON.stringify(doc.default)}`);
  if (doc.credentials_dir !== undefined && (typeof doc.credentials_dir !== 'string' || !path.isAbsolute(doc.credentials_dir))) throw new Code27Error('credentials_dir must be an absolute path');
  if (doc.openapi !== undefined && (typeof doc.openapi !== 'string' || !path.isAbsolute(doc.openapi))) throw new Code27Error('openapi must be an absolute path');
  return { file, devices, default: doc.default, credentialsDir: doc.credentials_dir, openapi: doc.openapi, raw: doc };
}

function writeJsonPrivate(file, value, mode = 0o600) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const tmp = `${file}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
  const fd = fs.openSync(tmp, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW, mode);
  try {
    fs.writeSync(fd, JSON.stringify(value, null, 2) + '\n');
    fs.fsyncSync(fd);
  } finally { fs.closeSync(fd); }
  fs.renameSync(tmp, file);
}

function saveConfig(cfg, doc) { writeJsonPrivate(cfg.file, doc, 0o600); }

function addDevice(name, host, port) {
  const cfg = readConfig({ allowMissing: true });
  const doc = { ...cfg.raw, devices: Array.isArray(cfg.raw.devices) ? cfg.raw.devices.filter((d) => d?.name !== name) : [] };
  const entry = { name, host };
  if (port !== undefined && port !== DEFAULT_PORT) entry.port = port;
  checkEntry(entry, new Set(doc.devices.map((d) => d.name)));
  doc.devices.push(entry);
  if (doc.default === undefined) doc.default = name;
  saveConfig(cfg, doc);
  return { name, host, port: port ?? DEFAULT_PORT, file: cfg.file, default: doc.default };
}

function setDefault(name) {
  const cfg = readConfig();
  if (!cfg.devices.some((d) => d.name === name)) throw new Code27Error(`no device named ${name}`);
  saveConfig(cfg, { ...cfg.raw, default: name });
  return { default: name, file: cfg.file };
}

function removeDevice(name) {
  const cfg = readConfig();
  if (!cfg.devices.some((d) => d.name === name)) throw new Code27Error(`no device named ${name}`);
  const doc = { ...cfg.raw, devices: cfg.raw.devices.filter((d) => d.name !== name) };
  if (doc.default === name) delete doc.default;
  saveConfig(cfg, doc);
  return { removed: name, credential_left: fs.existsSync(credentialFile(cfg, name)) };
}

function pickDevice(cfg, name) {
  if (name !== undefined && name !== null && name !== '') {
    const device = cfg.devices.find((d) => d.name === name);
    if (!device) throw new Code27Error(`no device named ${JSON.stringify(name)}; configured: ${cfg.devices.map((d) => d.name).join(', ') || 'none'}`);
    return device;
  }
  if (cfg.default) return cfg.devices.find((d) => d.name === cfg.default);
  if (cfg.devices.length === 1) return cfg.devices[0];
  if (cfg.devices.length === 0) throw new Code27Error('no devices configured; add one with: code27 add NAME HOST');
  throw new Code27Error(`name a device: ${cfg.devices.map((d) => d.name).join(', ')}`);
}

// ---- the credential files ----

function credentialsDir(cfg) { return process.env.CODE27_CREDENTIALS_DIR || cfg.credentialsDir || path.join(configDir(), 'credentials'); }
function credentialFile(cfg, name) { return path.join(credentialsDir(cfg), `${name}.json`); }
function pendingFile(cfg, name) { return path.join(credentialsDir(cfg), `${name}.pairing.json`); }

// O_NOFOLLOW and fstat bind the checks and the read to one file descriptor; O_NONBLOCK keeps a FIFO from blocking
// the open, and fstat then refuses it.
function readPrivateJson(file, what) {
  let fd;
  try { fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK); }
  catch (error) {
    if (error.code === 'ENOENT') return null;
    throw new Code27Error(`unsafe or unreadable ${what} file ${file} (${error.code || error.message})`);
  }
  let text;
  try {
    const stat = fs.fstatSync(fd);
    const uid = typeof process.getuid === 'function' ? process.getuid() : stat.uid;
    if (!stat.isFile() || stat.uid !== uid || (stat.mode & 0o077) !== 0) throw new Code27Error(`unsafe ${what} file ${file}: it must be a regular file you own, with mode 600`);
    if (stat.size > 64 * 1024) throw new Code27Error(`${what} file ${file} is too large`);
    text = fs.readFileSync(fd, 'utf8');
  } finally { fs.closeSync(fd); }
  try { return JSON.parse(text); } catch { throw new Code27Error(`${what} file ${file} is not valid JSON`); }
}

function loadCredential(cfg, device) {
  const file = credentialFile(cfg, device.name);
  const cred = readPrivateJson(file, 'credential');
  if (!cred) throw new Code27Error(`${device.name} is not paired on this computer; pair with: code27 pair ${device.name}`, { code: 'NOT_PAIRED' });
  const ok = cred.format === CREDENTIAL_FORMAT && (cred.kind === 'client' || cred.kind === 'master')
    && typeof cred.secret === 'string' && cred.secret.length > 0 && cred.secret.length <= 1024
    && typeof cred.user_id === 'string' && cred.user_id.length > 0 && cred.user_id.length <= 256 && !/[|\r\n]/.test(cred.user_id)
    && typeof cred.session_id === 'string' && cred.session_id.length <= 256 && !/[\r\n]/.test(cred.session_id)
    && (cred.kind !== 'client' || (typeof cred.credential_id === 'string' && /^[A-Za-z0-9._:-]{1,128}$/.test(cred.credential_id)));
  if (!ok) throw new Code27Error(`credential file ${file} is malformed; pair again`);
  return cred;
}

function hasCredential(cfg, device) {
  try { return loadCredential(cfg, device) ? 'paired' : 'not paired'; }
  catch (error) { return error.code === 'NOT_PAIRED' ? 'not paired' : `unusable: ${error.message}`; }
}

// ---- signing (LocalHMAC) ----

function canonicalPath(urlPath) {
  const bare = urlPath.split('?')[0];
  try { return decodeURIComponent(bare); } catch { throw new Code27Error(`malformed path ${JSON.stringify(bare)}`); }
}

function sign(cred, method, urlPath, payloadMode, bodyHash, now = Date.now()) {
  const timestamp = String(Math.floor(now / 1000));
  const nonce = crypto.randomBytes(16).toString('hex');
  const canonical = [method, canonicalPath(urlPath), timestamp, nonce, payloadMode, bodyHash, cred.user_id].join('|');
  const sig = crypto.createHmac('sha256', Buffer.from(cred.secret, 'utf8')).update(canonical, 'utf8').digest('hex');
  return { sig, timestamp, nonce };
}

function signedHeaders(cred, method, urlPath, bodyBytes) {
  const payloadMode = bodyBytes.length ? 'json' : 'empty';
  const bodyHash = bodyBytes.length ? crypto.createHash('sha256').update(bodyBytes).digest('hex') : EMPTY_SHA256;
  const { sig, timestamp, nonce } = sign(cred, method, urlPath, payloadMode, bodyHash);
  const headers = {
    'X-Local-Sig': sig,
    'X-Local-Nonce': nonce,
    'X-Local-Timestamp': timestamp,
    'X-Local-Payload-Mode': payloadMode,
    'X-Local-Body-Hash': bodyHash,
    'X-Local-User-Id': cred.user_id,
  };
  if (cred.session_id) headers['X-Local-Session-Id'] = cred.session_id;
  return headers;
}

// The query string that signs a WebSocket upgrade: a GET with an empty body, on the socket's own path.
function signedSocketQuery(cred, socketPath) {
  const { sig, timestamp, nonce } = sign(cred, 'GET', socketPath, 'empty', EMPTY_SHA256);
  const query = new URLSearchParams({ sig, timestamp, nonce, payload_mode: 'empty', body_hash: EMPTY_SHA256, user_id: cred.user_id });
  if (cred.session_id) query.set('session_id', cred.session_id);
  return query;
}

// ---- HTTP ----

function hostForUrl(host) { return net.isIPv6(host) ? `[${host}]` : host; }

// One request, no redirects (a followed redirect would resend the signature to another path), one deadline, and at
// most 8 MiB of answer. Node's http module uses no proxy.
function exchange(device, method, urlPath, { body, cred } = {}) {
  const bodyBytes = body === undefined ? Buffer.alloc(0) : Buffer.from(JSON.stringify(body), 'utf8');
  const headers = { Accept: 'application/json' };
  if (bodyBytes.length) Object.assign(headers, { 'Content-Type': 'application/json', 'Content-Length': bodyBytes.length });
  else if (method !== 'GET' && method !== 'HEAD') headers['Content-Length'] = 0;
  if (cred) Object.assign(headers, signedHeaders(cred, method, urlPath, bodyBytes));
  const limit = timeoutMs();
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (fn, value) => { if (!settled) { settled = true; clearTimeout(timer); fn(value); } };
    const request = http.request({ host: device.host, port: device.port, method, path: urlPath, headers, agent: false }, (response) => {
      const status = response.statusCode;
      if (status >= 300 && status < 400) {
        response.destroy();
        return finish(reject, new Code27Error(`${device.name}: redirect refused (HTTP ${status})`, { status }));
      }
      const chunks = [];
      let size = 0;
      response.on('data', (chunk) => {
        size += chunk.length;
        if (size > MAX_RESPONSE_BYTES) { response.destroy(); finish(reject, new Code27Error(`${device.name}: answer over 8 MiB`)); }
        else chunks.push(chunk);
      });
      response.on('error', (error) => finish(reject, netError(device, error)));
      response.on('end', () => finish(resolve, { status, type: String(response.headers['content-type'] || ''), bytes: Buffer.concat(chunks) }));
    });
    const timer = setTimeout(() => {
      request.destroy();
      finish(reject, new Code27Error(`${device.name}: no answer within ${limit} ms from ${device.host}:${device.port}`, { code: 'TIMEOUT', network: true }));
    }, limit);
    request.on('error', (error) => finish(reject, netError(device, error)));
    request.end(bodyBytes.length ? bodyBytes : undefined);
  });
}

function netError(device, error) {
  const code = error.code || error.name || 'ERROR';
  return new Code27Error(`${device.name}: cannot reach ${device.host}:${device.port} (${code})`, { code, network: true });
}

function parseJson(reply) {
  if (!reply.bytes.length) return null;
  try { return JSON.parse(reply.bytes.toString('utf8')); } catch { return undefined; }
}

// A call to the local API. Returns { status, data, body }: data is the envelope's data member. An answer that is
// not 2xx, or whose envelope says success: false, is an error carrying the device's machine code.
async function api(device, method, urlPath, { body, cred } = {}) {
  if (!urlPath.startsWith('/v1/')) throw new Code27Error(`path must start with /v1/: ${urlPath}`);
  const reply = await exchange(device, method, urlPath, { body, cred });
  if (reply.status === 204) return { status: 204, data: null, body: null };
  const json = parseJson(reply);
  if (reply.status < 200 || reply.status >= 300 || (json && json.success === false)) throw deviceError(device, reply.status, json || {});
  if (json === undefined) throw new Code27Error(`${device.name}: HTTP ${reply.status} answer is not JSON (${reply.type || 'no content type'}, ${reply.bytes.length} bytes)`, { status: reply.status });
  return { status: reply.status, data: json && typeof json === 'object' && 'data' in json ? json.data : null, body: json };
}

function signed(cfg, device) {
  const cred = loadCredential(cfg, device);
  return (method, urlPath, body) => api(device, method, urlPath, { body, cred });
}

// ---- pairing ----

const randomHex = (n) => crypto.randomBytes(n).toString('hex');

async function pairBegin(cfg, device) {
  const { data } = await api(device, 'POST', '/v1/api/auth/pair/request', { body: {} });
  if (!data || typeof data.challenge_id !== 'string' || !data.challenge_id || typeof data.expires_at_ms !== 'number') throw new Code27Error(`${device.name}: pair/request answered without a challenge`);
  writeJsonPrivate(pendingFile(cfg, device.name), { format: PENDING_FORMAT, device: device.name, host: device.host, port: device.port, challenge_id: data.challenge_id, expires_at_ms: data.expires_at_ms, created_at: new Date().toISOString() });
  return { device: device.name, code_shown_on_device: true, expires_at: new Date(data.expires_at_ms).toISOString() };
}

function readPending(cfg, device) {
  const pending = readPrivateJson(pendingFile(cfg, device.name), 'pairing');
  if (!pending) throw new Code27Error(`no pairing under way for ${device.name}; begin with: code27 pair ${device.name}`, { code: 'NO_PAIRING' });
  if (pending.format !== PENDING_FORMAT || typeof pending.challenge_id !== 'string' || typeof pending.expires_at_ms !== 'number') throw new Code27Error(`pairing file for ${device.name} is malformed; begin again`);
  if (pending.host !== device.host || pending.port !== device.port) throw new Code27Error(`${device.name}'s address changed since pairing began; begin again`);
  return pending;
}

function removeQuietly(file) { try { fs.unlinkSync(file); } catch { /* already gone */ } }

async function pairConfirm(cfg, device, code, { master = false, scope } = {}) {
  if (typeof code !== 'string' || !/^[0-9]{6}$/.test(code.trim())) throw new Code27Error('the pairing code is the six digits shown on the device');
  if (scope !== undefined && scope !== 'session' && scope !== 'permanent') throw new Code27Error('scope is session or permanent');
  if (scope !== undefined && !master) throw new Code27Error('scope applies only with --master');
  const pending = readPending(cfg, device);
  if (pending.expires_at_ms <= Date.now()) {
    removeQuietly(pendingFile(cfg, device.name));
    throw new Code27Error(`the pairing request for ${device.name} expired; begin again`, { code: 'PAIRING_CODE_EXPIRED' });
  }
  const request = { challenge_id: pending.challenge_id, pairing_code: code.trim() };
  if (scope) request.auth_scope = scope;
  let confirmed;
  try { confirmed = (await api(device, 'POST', '/v1/api/auth/pair/confirm', { body: request })).data; }
  catch (error) {
    if (['PAIRING_CODE_EXPIRED', 'PAIRING_CODE_USED'].includes(error.code)) removeQuietly(pendingFile(cfg, device.name));
    throw error;
  }
  removeQuietly(pendingFile(cfg, device.name));
  if (!confirmed || typeof confirmed.local_secret !== 'string' || !confirmed.local_secret) throw new Code27Error(`${device.name}: pair/confirm answered without a secret`);
  const boot = (await api(device, 'GET', '/v1/api/auth/bootstrap')).data;
  const userId = boot?.user_id;
  if (typeof userId !== 'string' || !userId) throw new Code27Error(`${device.name}: nobody is signed in on the device (bootstrap has no user_id)`, { code: 'DEVICE_NOT_LOGGED_IN' });
  const masterCred = { user_id: userId, session_id: typeof confirmed.local_session_id === 'string' ? confirmed.local_session_id : '', secret: confirmed.local_secret };
  const base = {
    format: CREDENTIAL_FORMAT,
    device: device.name,
    device_id: typeof confirmed.device_id === 'string' ? confirmed.device_id : '',
    device_name: typeof confirmed.name === 'string' ? confirmed.name : '',
    paired_at: new Date().toISOString(),
  };
  let cred;
  if (master) {
    cred = { ...base, kind: 'master', scope: typeof confirmed.auth_scope === 'string' ? confirmed.auth_scope : scope || 'permanent', expires_at_ms: Number.isInteger(confirmed.local_session_expires_at_ms) ? confirmed.local_session_expires_at_ms : 0, ...masterCred };
  } else {
    // The master secret signs one request, which issues this computer its own credential, and is then dropped.
    const label = `code27-companion ${os.hostname()}`.slice(0, 64);
    const issued = (await api(device, 'POST', '/v1/api/auth/credentials', { body: { label }, cred: masterCred })).data;
    if (!issued || typeof issued.id !== 'string' || typeof issued.secret !== 'string' || !issued.secret) throw new Code27Error(`${device.name}: the device answered the credential request without a credential`);
    cred = { ...base, kind: 'client', label, credential_id: issued.id, user_id: userId, session_id: issued.id, secret: issued.secret };
  }
  writeJsonPrivate(credentialFile(cfg, device.name), cred);
  return { device: device.name, paired: true, kind: cred.kind, device_id: cred.device_id, device_name: cred.device_name, credential_file: credentialFile(cfg, device.name) };
}

async function pairCancel(cfg, device) {
  const pending = readPrivateJson(pendingFile(cfg, device.name), 'pairing');
  removeQuietly(pendingFile(cfg, device.name));
  if (!pending?.challenge_id) return { device: device.name, cancelled: false, reason: 'no pairing under way' };
  try { await api(device, 'POST', '/v1/api/auth/pair/cancel', { body: { challenge_id: pending.challenge_id } }); }
  catch (error) { return { device: device.name, cancelled: true, device_answer: error.message }; }
  return { device: device.name, cancelled: true };
}

async function unpair(cfg, device, { force = false } = {}) {
  const file = credentialFile(cfg, device.name);
  const cred = loadCredential(cfg, device);
  let revoked = false;
  let note;
  if (cred.kind === 'client') {
    try {
      await api(device, 'DELETE', `/v1/api/auth/credentials/${encodeURIComponent(cred.credential_id)}`, { cred });
      revoked = true;
    } catch (error) {
      if (error.status === 404 || error.credentialRejected) { revoked = true; note = 'the device no longer knew this credential'; }
      else if (!force) throw new Code27Error(`${error.message}; the credential file was kept (unpair --force deletes it anyway)`, { code: error.code, status: error.status });
      else note = `revoking failed (${error.message}); deleted the file anyway`;
    }
  } else note = 'a master pairing cannot be revoked through the API; remove it on the device if it offers that';
  fs.unlinkSync(file);
  return { device: device.name, revoked, file_deleted: true, ...(note ? { note } : {}) };
}

// Whether whoever answers at the device's address holds this computer's credential: it must return the
// HMAC of a fresh challenge under the credential's secret (the check CODE27's own plugin makes).
async function proveIdentity(cfg, device) {
  const cred = loadCredential(cfg, device);
  const challenge = randomHex(16);
  let data;
  try { data = (await api(device, 'GET', `${PROOF_PATH}?challenge=${challenge}`, { cred })).data; }
  catch (error) {
    if (error.network || error.credentialRejected) throw error;
    return 'not checked';
  }
  const want = crypto.createHmac('sha256', Buffer.from(cred.secret, 'utf8')).update(['codie-device-proof', 'v1', 'http', challenge].join('|')).digest('hex');
  const got = typeof data?.proof === 'string' ? data.proof : '';
  return got.length === want.length && crypto.timingSafeEqual(Buffer.from(got), Buffer.from(want)) ? 'proven' : 'MISMATCH';
}

module.exports = {
  DEFAULT_PORT, NAME_RE, Code27Error, configDir, configFile, readConfig, addDevice, removeDevice, setDefault, pickDevice,
  credentialFile, hasCredential, loadCredential, api, signed, signedSocketQuery, hostForUrl, timeoutMs,
  pairBegin, pairConfirm, pairCancel, unpair, proveIdentity, readPrivateJson, writeJsonPrivate, envInt,
};
