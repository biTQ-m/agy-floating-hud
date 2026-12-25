/**
 * AGY Floating HUD sidecar server for Antigravity 2.0 Desktop.
 *
 * 1. Supervises the native macOS AgyFloatingHud.app Dynamic Capsule overlay.
 * 2. Provides a <5ms long-polling navigation bridge (`/api/wait-nav` + `/api/ack-nav`)
 *    so clicking any session card in the macOS floating HUD jumps Antigravity Desktop
 *    straight to that exact conversation via official `window.sidecar.ui.toggleConversation`.
 * 3. Serves the redesigned Floating HUD Control Center UI (`/` and `/bridge`).
 */

import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, statSync, watch, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { homedir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SidecarApp, Response } from 'sidecar_sdk';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, '..', '..');
const HTML_PATH = join(__dirname, 'web', 'index.html');
const HUD_APP = join(PLUGIN_ROOT, 'macos', 'AgyFloatingHud.app');
const HUD_BIN = join(HUD_APP, 'Contents', 'MacOS', 'AgyFloatingHud');

const DEFAULT_SETTINGS = {
  visible: true,
  pinnedExpanded: false,
  soundEnabled: true,
  autoDimIdle: true,
  opacity: 0.94,
  positionPreset: 'top_right',
  maxSessionsShown: 5,
  styleMode: 'classic',
  theme: 'cosmos',
  collapsedStyle: 'e05',
  hoverMorph: 'm1',
  hoverDelay: 0.18,
  codexEnabled: true,
  contextWarnPercent: 75,
};

function resolveAppDataDir() {
  const raw = process.env.ANTIGRAVITY_EXECUTABLE_DATA_DIR;
  if (raw) {
    for (let d = raw; d !== dirname(d); d = dirname(d)) {
      if (basename(d) === 'sidecar_data') {
        return dirname(d);
      }
    }
  }
  return join(homedir(), '.gemini', 'antigravity');
}

const APP_DATA_DIR = resolveAppDataDir();
const DATA_DIR = join(APP_DATA_DIR, 'plugin_data', 'agy-floating-hud');
const SETTINGS_FILE = join(DATA_DIR, 'settings.json');
const HELPER_STATUS_FILE = join(DATA_DIR, 'helper_status.json');
const NAV_REQ_FILE = join(DATA_DIR, 'nav_request.json');
const BRIDGE_STATUS_FILE = join(DATA_DIR, 'bridge_status.json');
const FAST_BRIDGE_FILE = join(DATA_DIR, 'fast_bridge.json');

mkdirSync(DATA_DIR, { recursive: true });

function readJsonSafe(filePath, fallback) {
  try {
    if (!existsSync(filePath)) return fallback;
    return JSON.parse(readFileSync(filePath, 'utf8'));
  } catch {
    return fallback;
  }
}

function writeJsonAtomic(filePath, data) {
  mkdirSync(dirname(filePath), { recursive: true });
  const tmp = `${filePath}.${process.pid}.${Date.now()}.${Math.random().toString(36).slice(2, 7)}.tmp`;
  writeFileSync(tmp, JSON.stringify(data, null, 2), 'utf8');
  renameSync(tmp, filePath);
}

function getUiBuildTag() {
  try {
    return existsSync(HTML_PATH) ? Math.floor(statSync(HTML_PATH).mtimeMs) : 0;
  } catch {
    return 0;
  }
}

const VALID_STYLE_MODES = ['classic', 'aurora', 'frameless'];
const VALID_THEMES = ['smoked', 'cosmos', 'bamboo', 'sapphire', 'pewter'];
const VALID_COLLAPSED_STYLES = ['e05', 'island', 'e01', 'e02', 'e03', 'e04', 'e06', 'e07', 'e08', 'e09', 'e10', 'capsule'];
const VALID_HOVER_MORPHS = ['m1', 'm2', 'm3', 'm4'];

function getSettings() {
  const saved = readJsonSafe(SETTINGS_FILE, {});
  const merged = { ...DEFAULT_SETTINGS, ...(saved && typeof saved === 'object' ? saved : {}) };
  if (merged.theme === 'pine') {
    merged.theme = 'bamboo';
  }
  if (!VALID_THEMES.includes(merged.theme)) {
    merged.theme = 'cosmos';
  }
  if (!VALID_STYLE_MODES.includes(merged.styleMode)) {
    merged.styleMode = 'classic';
  }
  if (!VALID_COLLAPSED_STYLES.includes(merged.collapsedStyle)) {
    merged.collapsedStyle = 'e05';
  }
  if (!VALID_HOVER_MORPHS.includes(merged.hoverMorph)) {
    merged.hoverMorph = 'm1';
  }
  if (typeof merged.hoverDelay !== 'number' || !Number.isFinite(merged.hoverDelay)) {
    merged.hoverDelay = 0.18;
  } else {
    merged.hoverDelay = Math.min(1.2, Math.max(0.05, Number(merged.hoverDelay.toFixed(2))));
  }
  if (typeof merged.contextWarnPercent !== 'number' || !Number.isFinite(merged.contextWarnPercent)) {
    merged.contextWarnPercent = 75;
  } else {
    merged.contextWarnPercent =
      merged.contextWarnPercent <= 0 ? 0 : Math.min(95, Math.max(40, Math.round(merged.contextWarnPercent)));
  }
  return merged;
}

function updateSettings(patch) {
  const curr = getSettings();
  const next = { ...curr };

  if (typeof patch.visible === 'boolean') next.visible = patch.visible;
  if (typeof patch.pinnedExpanded === 'boolean') next.pinnedExpanded = patch.pinnedExpanded;
  if (typeof patch.soundEnabled === 'boolean') next.soundEnabled = patch.soundEnabled;
  if (typeof patch.autoDimIdle === 'boolean') next.autoDimIdle = patch.autoDimIdle;
  if (typeof patch.codexEnabled === 'boolean') next.codexEnabled = patch.codexEnabled;
  if (typeof patch.opacity === 'number' && Number.isFinite(patch.opacity)) {
    next.opacity = Math.min(1, Math.max(0.2, Number(patch.opacity.toFixed(2))));
  }
  if (
    typeof patch.positionPreset === 'string' &&
    ['top_right', 'top_center', 'bottom_right', 'bottom_left', 'custom'].includes(patch.positionPreset)
  ) {
    next.positionPreset = patch.positionPreset;
    if (patch.positionPreset !== 'custom') {
      delete next.customTopCenterX;
      delete next.customTopY;
      delete next.customBottomY;
      delete next.customVerticalMode;
      delete next.customAnchorMode;
      delete next.customAnchorX;
    }
  }
  if (typeof patch.maxSessionsShown === 'number') {
    next.maxSessionsShown = Math.min(8, Math.max(1, Math.round(patch.maxSessionsShown)));
  }
  if (typeof patch.styleMode === 'string' && VALID_STYLE_MODES.includes(patch.styleMode)) {
    next.styleMode = patch.styleMode;
  }
  if (typeof patch.theme === 'string' && VALID_THEMES.includes(patch.theme)) {
    next.theme = patch.theme;
  }
  if (typeof patch.collapsedStyle === 'string' && VALID_COLLAPSED_STYLES.includes(patch.collapsedStyle)) {
    next.collapsedStyle = patch.collapsedStyle;
  }
  if (typeof patch.hoverMorph === 'string' && VALID_HOVER_MORPHS.includes(patch.hoverMorph)) {
    next.hoverMorph = patch.hoverMorph;
  }
  if (typeof patch.hoverDelay === 'number' && Number.isFinite(patch.hoverDelay)) {
    next.hoverDelay = Math.min(1.2, Math.max(0.05, Number(patch.hoverDelay.toFixed(2))));
  }
  if (typeof patch.contextWarnPercent === 'number' && Number.isFinite(patch.contextWarnPercent)) {
    next.contextWarnPercent =
      patch.contextWarnPercent <= 0 ? 0 : Math.min(95, Math.max(40, Math.round(patch.contextWarnPercent)));
  }
  if (typeof patch.clearedCompletedBefore === 'number') {
    next.clearedCompletedBefore = patch.clearedCompletedBefore;
    delete next.dismissedSessions;
  }
  if (patch.dismissedSessions && typeof patch.dismissedSessions === 'object') {
    next.dismissedSessions = patch.dismissedSessions;
  }

  writeJsonAtomic(SETTINGS_FILE, next);
  return next;
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 1) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function getHelperStatus() {
  const installed = process.platform === 'darwin' && existsSync(HUD_BIN);
  const raw = readJsonSafe(HELPER_STATUS_FILE, null);
  const pid = Number(raw?.pid || 0);
  const running = Boolean(pid && isPidAlive(pid));
  return {
    installed,
    running,
    pid: running ? pid : null,
    activeCount: running ? Number(raw?.activeCount || 0) : 0,
    totalTracked: running ? Number(raw?.totalTracked || 0) : 0,
    sessions: running && Array.isArray(raw?.sessions) ? raw.sessions : [],
    updatedAt: raw?.updatedAt || null,
  };
}

function launchHelper() {
  if (process.platform !== 'darwin' || !existsSync(HUD_BIN)) return false;
  if (getHelperStatus().running) return true;
  try {
    const child = spawn('/usr/bin/open', ['-g', '-a', HUD_APP], {
      detached: true,
      stdio: 'ignore',
    });
    child.unref();
    return true;
  } catch {
    return false;
  }
}

function stopHelper() {
  const st = getHelperStatus();
  if (st.running && st.pid) {
    try {
      process.kill(st.pid, 'SIGTERM');
    } catch {
      // ignore
    }
  }
  return true;
}

// --- Ultra-Low-Latency (<1ms) Direct WebSocket + Loopback Push Navigation Bridge ---

let latestNav = readJsonSafe(NAV_REQ_FILE, null);
let lastAckedSeq = Number(latestNav?.seq || 0);
let lastJumpLatencyMs = null;
let fastBridgePort = 0;
const navWaiters = new Set();
const wsClients = new Set();
let lastClientSeenAt = 0;

function encodeWsTextFrame(str) {
  const payload = Buffer.from(str, 'utf8');
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x81; // FIN + text frame
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

function decodeWsClientFrames(buf) {
  const messages = [];
  let offset = 0;
  while (offset + 2 <= buf.length) {
    const b0 = buf[offset];
    const b1 = buf[offset + 1];
    const opcode = b0 & 0x0f;
    const masked = (b1 & 0x80) !== 0;
    let len = b1 & 0x7f;
    let hdrLen = 2;
    if (len === 126) {
      if (offset + 4 > buf.length) break;
      len = buf.readUInt16BE(offset + 2);
      hdrLen = 4;
    } else if (len === 127) {
      if (offset + 10 > buf.length) break;
      len = Number(buf.readBigUInt64BE(offset + 2));
      hdrLen = 10;
    }
    const maskLen = masked ? 4 : 0;
    if (offset + hdrLen + maskLen + len > buf.length) break;
    const dataStart = offset + hdrLen + maskLen;
    const payload = Buffer.from(buf.subarray(dataStart, dataStart + len));
    if (masked) {
      const mask = buf.subarray(offset + hdrLen, offset + hdrLen + 4);
      for (let i = 0; i < payload.length; i++) {
        payload[i] ^= mask[i & 3];
      }
    }
    offset = dataStart + len;
    if (opcode === 0x8) {
      messages.push({ close: true });
    } else if (opcode === 0x1) {
      messages.push({ text: payload.toString('utf8') });
    }
  }
  return { messages, remaining: buf.subarray(offset) };
}

function isOrphanedFromParent() {
  return process.platform !== 'win32' && process.ppid === 1;
}

function retirePreviousFastBridgeOwner() {
  const prev = readJsonSafe(FAST_BRIDGE_FILE, null);
  const prevPid = Number(prev?.pid || 0);
  if (prevPid > 1 && prevPid !== process.pid && isPidAlive(prevPid)) {
    try {
      process.kill(prevPid, 'SIGTERM');
    } catch {
      // ignore
    }
  }
}

function isActiveFastBridgeOwner() {
  if (isOrphanedFromParent()) return false;
  const cur = readJsonSafe(FAST_BRIDGE_FILE, null);
  const ownerPid = Number(cur?.pid || 0);
  return !ownerPid || ownerPid === process.pid || !isPidAlive(ownerPid);
}

function writeBridgeStatus() {
  if (!isActiveFastBridgeOwner()) return;
  const connected = wsClients.size > 0 || navWaiters.size > 0 || Date.now() - lastClientSeenAt < 10_000;
  try {
    writeJsonAtomic(BRIDGE_STATUS_FILE, {
      connected,
      pid: process.pid,
      wsClients: wsClients.size,
      waiters: navWaiters.size,
      fastPort: fastBridgePort,
      lastAckedSeq,
      lastJumpLatencyMs,
      updatedAt: new Date().toISOString(),
    });
  } catch {
    // ignore
  }
}

function dispatchNavImmediately(navObj) {
  const seq = Number(navObj?.seq || 0);
  const convId = String(navObj?.conversationId || '').trim();
  const isPing = Boolean(navObj?.ping);
  if (!seq || (!convId && !isPing)) return false;

  if (!isPing && latestNav && seq <= Number(latestNav.seq || 0)) {
    return false;
  }

  const packet = {
    seq,
    conversationId: convId,
    projectId: String(navObj.projectId || ''),
    workspaceName: String(navObj.workspaceName || ''),
    requestedAt: Number(navObj.requestedAt || seq),
    ping: isPing,
  };

  if (!isPing) {
    latestNav = packet;
  }

  // 1. Push directly over open WebSockets in <0.2ms (zero language_server proxy hop, zero disk I/O!)
  if (wsClients.size > 0) {
    const frame = encodeWsTextFrame(JSON.stringify({ type: isPing ? 'ping' : 'nav', nav: packet }));
    for (const sock of Array.from(wsClients)) {
      try {
        sock.write(frame);
      } catch {
        wsClients.delete(sock);
      }
    }
  }

  // 2. Also wake any long-polling fallback waiters immediately (deferring disk status write to setImmediate!)
  if (!isPing && navWaiters.size > 0) {
    const waiters = Array.from(navWaiters);
    navWaiters.clear();
    for (const w of waiters) {
      w(packet);
    }
  }

  setImmediate(writeBridgeStatus);
  return true;
}

function checkNavFileAndWake() {
  const raw = readJsonSafe(NAV_REQ_FILE, null);
  if (!raw || typeof raw !== 'object') return;
  dispatchNavImmediately(raw);
}

// Start dedicated 127.0.0.1 fast push + WebSocket server
const fastServer = createServer((req, res) => {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type');
  if (req.method === 'OPTIONS') {
    res.writeHead(204);
    res.end();
    return;
  }
  if (req.method === 'POST' && req.url === '/jump') {
    let body = '';
    req.setEncoding('utf8');
    req.on('data', (chunk) => {
      if (body.length < 8192) body += chunk;
    });
    req.on('end', () => {
      try {
        const parsed = JSON.parse(body || '{}');
        const sent = dispatchNavImmediately(parsed);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            ok: true,
            sent,
            wsClients: wsClients.size,
            waiters: navWaiters.size,
            pid: process.pid,
            orphaned: isOrphanedFromParent(),
          }),
        );
      } catch {
        res.writeHead(400, { 'Content-Type': 'application/json' });
        res.end('{"ok":false}');
      }
    });
    return;
  }
  if (req.method === 'GET' && req.url === '/status') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(
      JSON.stringify({
        ok: true,
        wsClients: wsClients.size,
        waiters: navWaiters.size,
        fastPort: fastBridgePort,
        lastAckedSeq,
        lastJumpLatencyMs,
      }),
    );
    return;
  }
  res.writeHead(404);
  res.end();
});

fastServer.on('upgrade', (req, socket) => {
  const key = req.headers['sec-websocket-key'];
  if (!key) {
    socket.destroy();
    return;
  }
  const accept = createHash('sha1')
    .update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11')
    .digest('base64');
  socket.setNoDelay(true);
  socket.write(
    [
      'HTTP/1.1 101 Switching Protocols',
      'Upgrade: websocket',
      'Connection: Upgrade',
      `Sec-WebSocket-Accept: ${accept}`,
      '\r\n',
    ].join('\r\n'),
  );

  wsClients.add(socket);
  lastClientSeenAt = Date.now();
  setImmediate(writeBridgeStatus);

  let recvBuf = Buffer.alloc(0);
  socket.on('data', (chunk) => {
    lastClientSeenAt = Date.now();
    recvBuf = Buffer.concat([recvBuf, chunk]);
    const { messages, remaining } = decodeWsClientFrames(recvBuf);
    recvBuf = remaining;
    for (const msg of messages) {
      if (msg.close) {
        wsClients.delete(socket);
        socket.end();
        return;
      }
      if (msg.text) {
        try {
          const data = JSON.parse(msg.text);
          if (data?.type === 'ack' && data.seq) {
            const seq = Number(data.seq);
            if (seq >= lastAckedSeq) {
              lastAckedSeq = seq;
            }
            if (typeof data.requestedAt === 'number' && data.requestedAt > 0) {
              lastJumpLatencyMs = Math.max(0, Date.now() - data.requestedAt);
            }
            setImmediate(writeBridgeStatus);
          }
        } catch {
          // ignore malformed client frame
        }
      }
    }
  });

  const cleanup = () => {
    if (wsClients.delete(socket)) {
      setImmediate(writeBridgeStatus);
    }
  };
  socket.on('close', cleanup);
  socket.on('error', cleanup);
});

fastServer.listen(0, '127.0.0.1', () => {
  const addr = fastServer.address();
  if (addr && typeof addr === 'object') {
    fastBridgePort = addr.port;
    retirePreviousFastBridgeOwner();
    try {
      writeJsonAtomic(FAST_BRIDGE_FILE, {
        port: fastBridgePort,
        pid: process.pid,
        updatedAt: new Date().toISOString(),
      });
    } catch {
      // ignore
    }
    writeBridgeStatus();
  }
});

// Self-terminate if Antigravity restarts its language_server and orphans this sidecar (ppid === 1)
setInterval(() => {
  if (isOrphanedFromParent()) {
    process.exit(0);
  }
}, 4000);

// Keep open WebSockets warm & prevent Chromium background iframe freeze
setInterval(() => {
  if (wsClients.size === 0) return;
  const hb = encodeWsTextFrame('{"type":"hb"}');
  for (const sock of Array.from(wsClients)) {
    try {
      sock.write(hb);
    } catch {
      wsClients.delete(sock);
    }
  }
}, 12_000);

try {
  watch(DATA_DIR, (_eventType, filename) => {
    if (!filename || filename === 'nav_request.json') {
      checkNavFileAndWake();
    }
  });
} catch {
  // Fallback poll
}
setInterval(checkNavFileAndWake, 250);
setInterval(writeBridgeStatus, 5000);

function getPendingNavFor(sinceSeq) {
  checkNavFileAndWake();
  if (!latestNav) return null;
  const seq = Number(latestNav.seq || 0);
  const ageMs = Date.now() - Number(latestNav.requestedAt || seq);
  if (seq > sinceSeq && seq > lastAckedSeq && ageMs < 15_000) {
    return latestNav;
  }
  return null;
}

function loadHtml() {
  let html = existsSync(HTML_PATH)
    ? readFileSync(HTML_PATH, 'utf8')
    : '<!doctype html><html><body><h3>Floating HUD</h3></body></html>';
  if (!html.includes('/preload.js')) {
    html = html.replace('</head>', '  <script src="/preload.js"></script>\n</head>');
  }
  html = html.replace('__FAST_BRIDGE_PORT__', String(fastBridgePort || 0));
  return html;
}

const app = new SidecarApp();

const serveUiPage = () =>
  new Response(loadHtml(), {
    contentType: 'text/html; charset=utf-8',
    headers: { 'Cache-Control': 'no-store, no-cache, must-revalidate' },
  });

// Both AUX_PANE (`/`) and SIDEBAR (`/?view=sidebar` and legacy `/bridge`) serve the full
// Control Center UI, which also maintains the <1ms WebSocket navigation bridge in the background.
app.page('/', serveUiPage);
app.page('/bridge', serveUiPage);

app.api(
  '/api/state',
  () => {
    lastClientSeenAt = Date.now();
    const helper = getHelperStatus();
    return {
      ok: true,
      uiBuildTag: getUiBuildTag(),
      fastPort: fastBridgePort,
      helper,
      bridgeConnected: true,
      settings: getSettings(),
      sessions: helper.sessions || [],
    };
  },
  'GET',
);

app.api(
  '/api/wait-nav',
  (data) => {
    lastClientSeenAt = Date.now();
    const since = Number(data?.since || 0);
    const immediate = getPendingNavFor(since);
    if (immediate) {
      lastAckedSeq = Number(immediate.seq);
      setImmediate(writeBridgeStatus);
      return Promise.resolve({ ok: true, fastPort: fastBridgePort, nav: immediate });
    }

    return new Promise((resolvePromise) => {
      const timer = setTimeout(() => {
        navWaiters.delete(onWake);
        setImmediate(writeBridgeStatus);
        resolvePromise({ ok: true, fastPort: fastBridgePort, nav: null });
      }, 18_000);

      function onWake(nav) {
        clearTimeout(timer);
        resolvePromise({ ok: true, fastPort: fastBridgePort, nav: nav || null });
      }

      navWaiters.add(onWake);
      setImmediate(writeBridgeStatus);
    });
  },
  'GET',
);

app.api(
  '/api/ack-nav',
  (data) => {
    const seq = Number(data?.seq || 0);
    if (seq > lastAckedSeq) {
      lastAckedSeq = seq;
    }
    if (typeof data?.requestedAt === 'number' && data.requestedAt > 0) {
      lastJumpLatencyMs = Math.max(0, Date.now() - data.requestedAt);
    }
    setImmediate(writeBridgeStatus);
    return { ok: true, lastAckedSeq, lastJumpLatencyMs };
  },
  'POST',
);

app.api(
  '/api/settings',
  (data) => {
    const settings = updateSettings(data || {});
    if (settings.visible) {
      launchHelper();
    }
    return {
      ok: true,
      settings,
      helper: getHelperStatus(),
    };
  },
  'POST',
);

app.api(
  '/api/open-session',
  (data) => {
    const provider = String(data?.provider || '').trim();
    const rawId = typeof data?.rawId === 'string' ? data.rawId.trim() : '';
    if (provider !== 'codex' || !/^[A-Za-z0-9_-]{8,128}$/.test(rawId)) {
      return { ok: false };
    }
    if (process.platform === 'darwin') {
      try {
        const child = spawn('/usr/bin/open', [`codex://threads/${rawId}`], {
          detached: true,
          stdio: 'ignore',
        });
        child.unref();
      } catch {
        return { ok: false };
      }
    }
    return { ok: true };
  },
  'POST',
);

app.api(
  '/api/helper',
  async (data) => {
    const action = data?.action || 'start';
    if (action === 'stop') {
      stopHelper();
    } else if (action === 'restart') {
      stopHelper();
      await new Promise((r) => setTimeout(r, 350));
      launchHelper();
    } else {
      updateSettings({ visible: true });
      launchHelper();
    }
    return {
      ok: true,
      helper: getHelperStatus(),
      settings: getSettings(),
    };
  },
  'POST',
);

app.api(
  '/api/clear-completed',
  () => {
    const helper = getHelperStatus();
    const nowSec = Date.now() / 1000;
    let maxTs = nowSec;
    for (const s of helper.sessions || []) {
      const parsed = Date.parse(s.updatedAt || '');
      if (Number.isFinite(parsed)) {
        maxTs = Math.max(maxTs, parsed / 1000);
      }
    }
    const settings = updateSettings({
      clearedCompletedBefore: maxTs,
    });
    return {
      ok: true,
      settings,
      helper: getHelperStatus(),
    };
  },
  'POST',
);

app.api(
  '/api/dismiss-session',
  (data) => {
    const convId = typeof data?.conversationId === 'string' ? data.conversationId.trim() : '';
    if (!convId) return { ok: false };
    const curr = getSettings();
    const map = { ...(curr.dismissedSessions && typeof curr.dismissedSessions === 'object' ? curr.dismissedSessions : {}) };
    map[convId] = Date.now() / 1000 + 2;
    const settings = updateSettings({ dismissedSessions: map });
    return {
      ok: true,
      settings,
      helper: getHelperStatus(),
    };
  },
  'POST',
);

app.api(
  '/api/open-session',
  (data) => {
    const provider = String(data?.provider || '').trim();
    const rawId = typeof data?.rawId === 'string' ? data.rawId.trim() : '';
    if (provider !== 'codex' || !/^[A-Za-z0-9_-]{8,128}$/.test(rawId)) {
      return { ok: false };
    }
    if (process.platform === 'darwin') {
      try {
        const child = spawn('/usr/bin/open', [`codex://threads/${rawId}`], {
          detached: true,
          stdio: 'ignore',
        });
        child.unref();
      } catch {
        return { ok: false };
      }
    }
    return { ok: true };
  },
  'POST',
);

launchHelper();
writeBridgeStatus();

await app.run();
