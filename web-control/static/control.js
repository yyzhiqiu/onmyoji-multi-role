'use strict';

if (location.pathname.endsWith('/preview')) {
  document.documentElement.classList.add('embedded-preview');
}

const MAX_TEXT_BYTES = 4096;
const VISIBILITY_PAUSE_GRACE_MS = 12000;
const DEVICES_POLL_MS = 20000;
const utf8Encoder = new TextEncoder();
const canvas = document.querySelector('#screen');
const ctx = canvas.getContext('2d', { alpha: false });

function readInitialDeviceId() {
  try {
    const loc = (typeof window !== 'undefined' && window.location) || location;
    if (loc && typeof loc.search === 'string' && loc.search) {
      const u = new URL('http://local/' + (loc.search.startsWith('?') ? loc.search : '?' + loc.search));
      const dev = (u.searchParams.get('device') || '').trim();
      return dev || 'local';
    }
    if (loc && typeof loc.href === 'string') {
      const dev = (new URL(loc.href).searchParams.get('device') || '').trim();
      return dev || 'local';
    }
  } catch (_) {
    // Fallback to default local device.
  }
  return 'local';
}

let socket = null;
let decoder = null;
let configBytes = null;
let codecString = null;
let configured = false;
let awaitingKeyFrame = false;
let frames = 0;
let connectGeneration = 0;
let touchActive = false;
let connected = false;
let toastTimer = null;
let paneActive = true;
let pausedByVisibility = false;
let manuallyDisconnected = false;
let disconnectedWhileHidden = false;
let visibilityPauseTimer = null;
let activeDeviceId = readInitialDeviceId();
let activeDisplayMode = 'game';
let activeDisplayId = 0;
let availableDevices = [];
let devicesPollTimer = null;

const $ = (selector) => document.querySelector(selector);

function syncDisplayModeBtn() {
  const btn = $('#displayModeBtn');
  if (!btn) return;
  if (!activeDeviceId || activeDeviceId === 'local') {
    btn.hidden = true;
    return;
  }
  btn.hidden = false;
  btn.textContent = activeDisplayMode === 'main' ? '手机主屏' : '游戏副屏';
}

function withDeviceQuery(path) {
  if (!activeDeviceId || activeDeviceId === 'local') {
    return path;
  }
  const sep = path.includes('?') ? '&' : '?';
  let out = path + sep + 'device=' + encodeURIComponent(activeDeviceId);
  if (activeDisplayMode === 'main') {
    out += '&display=main';
  }
  return out;
}

function getActiveDeviceName() {
  for (const dev of availableDevices) {
    if (dev && dev.id === activeDeviceId) {
      return String(dev.name || dev.id);
    }
  }
  return activeDeviceId === 'local' ? '安卓' : activeDeviceId;
}

function formatDeviceLabel(dev) {
  const baseName = dev && (dev.name || dev.id) ? String(dev.name || dev.id) : '未知设备';
  if (!dev || dev.kind === 'local') {
    return baseName;
  }
  const parts = [baseName];
  if (dev.online === false) {
    parts.push('离线');
  } else {
    if (typeof dev.battery_pct === 'number' && Number.isFinite(dev.battery_pct) && dev.battery_pct >= 0) {
      parts.push(String(Math.round(dev.battery_pct)) + '%' + (dev.battery_charging ? '⚡' : ''));
    }
    if (typeof dev.rtt_ms === 'number' && Number.isFinite(dev.rtt_ms) && dev.rtt_ms >= 0) {
      parts.push(String(Math.round(dev.rtt_ms)) + 'ms');
    }
    if (dev.adb_ready === false) {
      parts.push('ADB未就绪');
    }
  }
  return parts.join(' · ');
}

function renderDeviceSelector(devices) {
  const sel = $('#deviceSelect');
  if (!sel) return;
  if (!Array.isArray(devices) || devices.length <= 1) {
    sel.hidden = true;
    return;
  }
  if (typeof document.createElement !== 'function') return;
  const frag = typeof document.createDocumentFragment === 'function'
    ? document.createDocumentFragment()
    : null;
  const opts = [];
  let matchedActive = false;
  for (const dev of devices) {
    if (!dev || typeof dev.id !== 'string' || !dev.id) continue;
    const opt = document.createElement('option');
    opt.value = dev.id;
    opt.textContent = formatDeviceLabel(dev);
    if (dev.kind === 'remote' && dev.online === false && dev.id !== activeDeviceId) {
      opt.disabled = true;
    }
    if (dev.id === activeDeviceId) {
      matchedActive = true;
    }
    if (frag) frag.appendChild(opt);
    else opts.push(opt);
  }
  if (!matchedActive && activeDeviceId && activeDeviceId !== 'local') {
    const missingOpt = document.createElement('option');
    missingOpt.value = activeDeviceId;
    missingOpt.textContent = activeDeviceId + ' · 离线';
    if (frag) frag.appendChild(missingOpt);
    else opts.push(missingOpt);
  }
  if (typeof sel.replaceChildren === 'function') {
    if (frag) sel.replaceChildren(frag);
    else sel.replaceChildren(...opts);
  } else {
    sel.options = opts;
  }
  sel.value = activeDeviceId;
  sel.hidden = false;
}

async function refreshDevices() {
  try {
    const resp = await fetch('devices', { cache: 'no-store' });
    if (resp.status === 401) {
      redirectToLogin();
      return;
    }
    if (!resp.ok) return;
    const data = await resp.json();
    if (!data || !Array.isArray(data.devices)) return;
    availableDevices = data.devices;
    renderDeviceSelector(availableDevices);
  } catch (_) {
    // Non-fatal: keep existing selector state and retry on next poll.
  }
}

function clearDevicesPollTimer() {
  if (devicesPollTimer !== null) {
    clearTimeout(devicesPollTimer);
    devicesPollTimer = null;
  }
}

function scheduleDevicesPoll() {
  clearDevicesPollTimer();
  if (!isViewportVisible()) return;
  devicesPollTimer = setTimeout(() => {
    devicesPollTimer = null;
    if (!isViewportVisible()) return;
    void refreshDevices();
    scheduleDevicesPoll();
  }, DEVICES_POLL_MS);
}

function selectDevice(rawDeviceId) {
  const nextId = (typeof rawDeviceId === 'string' && rawDeviceId.trim()) ? rawDeviceId.trim() : 'local';
  const changed = nextId !== activeDeviceId;
  activeDeviceId = nextId;
  if (changed) {
    activeDisplayMode = 'game';
    activeDisplayId = 0;
  }
  syncDisplayModeBtn();
  if (availableDevices.length > 1) {
    renderDeviceSelector(availableDevices);
  } else {
    const sel = $('#deviceSelect');
    if (sel) sel.value = activeDeviceId;
  }
  if (!changed && hasActiveOrConnectingSocket()) {
    return;
  }
  if (isViewportVisible()) {
    connect();
  } else {
    connectGeneration += 1;
    if (socket) {
      const ws = socket;
      socket = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch (_) {
        // Ignore close errors.
      }
    }
    closeDecoder();
    frames = 0;
    touchActive = false;
    connected = false;
    manuallyDisconnected = false;
    pausedByVisibility = true;
    disconnectedWhileHidden = false;
    setConnUI();
  }
}

function setStatus(message, kind = '') {
  $('#status .txt').textContent = message;
  $('#status').className = 'statusBar status ' + kind;
}

function showToast(message) {
  const el = $('#toast');
  el.textContent = message;
  el.style.display = 'block';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.style.display = 'none';
  }, 4000);
}

function redirectToLogin() {
  const embedded = document.documentElement.classList.contains('embedded-preview');
  if (embedded && window.top && window.top !== window) {
    try {
      window.top.location.href = new URL('login?next=tasks', location.href).href;
      return;
    } catch (_) {
      // Fallback to current frame navigation if top is unreachable.
    }
  }
  location.href = embedded ? 'login?next=tasks' : 'login';
}

async function checkAuthAfterDisconnect(generation) {
  try {
    const resp = await fetch(withDeviceQuery('api/status'), { cache: 'no-store' });
    if (generation !== connectGeneration) return;
    if (resp.status === 401) {
      redirectToLogin();
    }
  } catch (_) {
    // Network unreachable; leave status message visible for manual reconnect.
  }
}

function send(message) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(message));
    return true;
  }
  showToast('尚未连接，请稍后重试');
  return false;
}

function sendTextPayload(kind, text) {
  if (typeof text !== 'string') return false;
  if (utf8Encoder.encode(text).length > MAX_TEXT_BYTES) {
    showToast('发送内容不能超过 4096 字节');
    return false;
  }
  return send({ type: kind, text });
}

function sendKey(code) {
  send({ type: 'key', code });
}

function closeDecoder() {
  if (decoder && decoder.state !== 'closed') {
    try {
      decoder.close();
    } catch (_) {
      // Ignore already-closed decoder errors.
    }
  }
  decoder = null;
  configured = false;
  configBytes = null;
  codecString = null;
  awaitingKeyFrame = false;
}

function setConnUI() {
  const active = hasActiveOrConnectingSocket();
  $('#connBtn').textContent = active ? '关闭连接' : '重新连接';
}

function isViewportVisible() {
  return paneActive && !document.hidden;
}

function hasActiveOrConnectingSocket() {
  return connected || (socket !== null && socket.readyState !== WebSocket.CLOSED);
}

function clearVisibilityPauseTimer() {
  if (visibilityPauseTimer !== null) {
    clearTimeout(visibilityPauseTimer);
    visibilityPauseTimer = null;
  }
}

function pauseForVisibility() {
  visibilityPauseTimer = null;
  if (isViewportVisible() || manuallyDisconnected) return;
  if (!hasActiveOrConnectingSocket() && !disconnectedWhileHidden) return;
  pausedByVisibility = true;
  disconnectedWhileHidden = false;
  connectGeneration += 1;
  if (socket) {
    const ws = socket;
    socket = null;
    ws.onmessage = null;
    ws.onerror = null;
    ws.onclose = null;
    try {
      ws.close();
    } catch (_) {
      // Ignore close errors.
    }
  }
  closeDecoder();
  frames = 0;
  touchActive = false;
  connected = false;
  setConnUI();
  $('#placeholder').style.display = 'grid';
  $('#placeholder').textContent = '后台已暂停投屏，切回当前页自动恢复';
  setStatus('后台已暂停投屏 · 安卓仍在运行');
}

function handleVisibilityChange() {
  if (isViewportVisible()) {
    clearVisibilityPauseTimer();
    if (devicesPollTimer === null) {
      void refreshDevices();
      scheduleDevicesPoll();
    }
    if (
      !manuallyDisconnected &&
      (pausedByVisibility || disconnectedWhileHidden) &&
      !hasActiveOrConnectingSocket()
    ) {
      connect();
    }
  } else {
    clearDevicesPollTimer();
    if (manuallyDisconnected || pausedByVisibility) return;
    if (visibilityPauseTimer !== null) return;
    if (!hasActiveOrConnectingSocket() && !disconnectedWhileHidden) return;
    visibilityPauseTimer = setTimeout(pauseForVisibility, VISIBILITY_PAUSE_GRACE_MS);
  }
}

function disconnect() {
  clearVisibilityPauseTimer();
  manuallyDisconnected = true;
  pausedByVisibility = false;
  disconnectedWhileHidden = false;
  connectGeneration += 1;
  if (socket) {
    const ws = socket;
    socket = null;
    ws.onmessage = null;
    ws.onerror = null;
    ws.onclose = null;
    try {
      ws.close();
    } catch (_) {
      // Ignore close errors.
    }
  }
  closeDecoder();
  frames = 0;
  touchActive = false;
  connected = false;
  setConnUI();
  $('#placeholder').style.display = 'grid';
  $('#placeholder').textContent = '已断开连接，点击重新连接恢复画面';
  setStatus('已断开连接 · 安卓仍在运行');
  showToast('已关闭连接，不再占用投屏');
}

function profileFromSPS(bytes) {
  for (let i = 0; i + 7 < bytes.length; i++) {
    let n = 0;
    if (bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 1) {
      n = i + 3;
    } else if (
      bytes[i] === 0 &&
      bytes[i + 1] === 0 &&
      bytes[i + 2] === 0 &&
      bytes[i + 3] === 1
    ) {
      n = i + 4;
    }
    if (n && (bytes[n] & 31) === 7) {
      return (
        'avc1.' +
        [...bytes.slice(n + 1, n + 4)]
          .map((v) => v.toString(16).padStart(2, '0'))
          .join('')
      );
    }
  }
  throw new Error('未识别到视频编码信息');
}

function decodePacket(buffer) {
  const view = new DataView(buffer);
  const flags = view.getBigUint64(0);
  const isConfig = Boolean(flags & (1n << 63n));
  const isKey = Boolean(flags & (1n << 62n));
  const data = new Uint8Array(buffer, 12);

  if (isConfig) {
    configBytes = new Uint8Array(data);
    codecString = profileFromSPS(data);
    if (decoder && decoder.state !== 'closed') {
      decoder.configure({ codec: codecString, optimizeForLatency: true });
      configured = true;
      awaitingKeyFrame = false;
    }
    return;
  }

  if (!configured || !decoder || decoder.state !== 'configured') return;

  // Recover gracefully from WebCodecs backpressure by dropping delta frames until the next keyframe.
  if (decoder.decodeQueueSize > 30) {
    if (decoder.decodeQueueSize > 90 && codecString) {
      try {
        decoder.reset();
        decoder.configure({ codec: codecString, optimizeForLatency: true });
      } catch (_) {
        // Fallback to keyframe gating if reset fails.
      }
    }
    awaitingKeyFrame = true;
  }
  if (awaitingKeyFrame) {
    if (!isKey) return;
    awaitingKeyFrame = false;
  }

  let frameData = data;
  if (isKey && configBytes) {
    frameData = new Uint8Array(configBytes.length + data.length);
    frameData.set(configBytes);
    frameData.set(data, configBytes.length);
  }
  decoder.decode(
    new EncodedVideoChunk({
      type: isKey ? 'key' : 'delta',
      timestamp: Number(flags & ((1n << 62n) - 1n)),
      data: frameData,
    })
  );
}

async function connect() {
  clearVisibilityPauseTimer();
  manuallyDisconnected = false;
  pausedByVisibility = false;
  disconnectedWhileHidden = false;
  const generation = ++connectGeneration;
  if (!('VideoDecoder' in window)) {
    setStatus('请使用较新的 Chrome 或 Edge，并通过 HTTPS 打开此页', 'error');
    return;
  }
  if (socket) {
    const prev = socket;
    socket = null;
    prev.onmessage = null;
    prev.onerror = null;
    prev.onclose = null;
    try {
      prev.close();
    } catch (_) {
      // Ignore close errors.
    }
  }
  closeDecoder();
  frames = 0;
  touchActive = false;
  connected = false;
  setConnUI();
  $('#placeholder').style.display = 'grid';
  $('#placeholder').textContent = '正在加载安卓画面…';
  setStatus(activeDeviceId === 'local' ? '正在连接安卓…' : '正在连接 ' + getActiveDeviceName() + '…');

  decoder = new VideoDecoder({
    output: (frame) => {
      try {
        if (generation !== connectGeneration) return;
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth;
          canvas.height = frame.displayHeight;
          $('#stage').style.aspectRatio = canvas.width + '/' + canvas.height;
        }
        ctx.drawImage(frame, 0, 0, canvas.width, canvas.height);
        frames += 1;
        $('#placeholder').style.display = 'none';
        if (frames === 1) {
          connected = true;
          setConnUI();
          const prefix = activeDeviceId === 'local' ? '已连接' : getActiveDeviceName();
          const dispTag = activeDeviceId !== 'local'
            ? (activeDisplayId > 0 ? ' · 游戏副屏' : ' · 手机主屏')
            : '';
          setStatus(prefix + dispTag + ' · ' + canvas.width + ' × ' + canvas.height + ' · 可点击操作', 'ok');
        }
      } finally {
        frame.close();
      }
    },
    error: (err) => {
      if (generation !== connectGeneration) return;
      setStatus('视频解码失败：' + err.message + '，请重新连接', 'error');
      connected = false;
      setConnUI();
      if (socket) socket.close();
    },
  });

  if (generation !== connectGeneration) return;
  const wsUrl = new URL('ws', location.href);
  if (activeDeviceId && activeDeviceId !== 'local') {
    wsUrl.searchParams.set('device', activeDeviceId);
    if (activeDisplayMode === 'main') {
      wsUrl.searchParams.set('display', 'main');
    }
  }
  activeDisplayId = 0;
  syncDisplayModeBtn();
  const ws = new WebSocket(wsUrl.href.replace(/^http/, 'ws'));
  ws.binaryType = 'arraybuffer';
  socket = ws;
  setConnUI();

  ws.onmessage = (e) => {
    if (generation !== connectGeneration || socket !== ws) return;
    try {
      if (typeof e.data === 'string') {
        const m = JSON.parse(e.data);
        if (m.type === 'status') {
          setStatus(m.message);
        } else if (m.type === 'error') {
          setStatus(m.message, 'error');
          showToast(m.message);
        } else if (m.type === 'video') {
          activeDisplayId = Number(m.display_id) || 0;
          setStatus('已连接，正在等待画面…');
        }
      } else {
        decodePacket(e.data);
      }
    } catch (err) {
      setStatus(err.message, 'error');
      connected = false;
      setConnUI();
      ws.close();
    }
  };

  ws.onerror = () => {
    if (generation !== connectGeneration || socket !== ws) return;
    setStatus('连接失败，请确认网络或刷新后重新登录', 'error');
    connected = false;
    setConnUI();
    if (!isViewportVisible() && !manuallyDisconnected) {
      disconnectedWhileHidden = true;
    }
    void checkAuthAfterDisconnect(generation);
  };

  ws.onclose = () => {
    if (socket === ws) {
      socket = null;
    }
    if (generation !== connectGeneration) return;
    touchActive = false;
    connected = false;
    setConnUI();
    if (!isViewportVisible() && !manuallyDisconnected) {
      disconnectedWhileHidden = true;
    }
    if (!$('#status').classList.contains('error')) {
      setStatus('画面连接已断开，安卓仍在运行；点击重新连接', 'error');
    }
    void checkAuthAfterDisconnect(generation);
  };
}

function position(e) {
  const r = canvas.getBoundingClientRect();
  const scale = Math.min(r.width / canvas.width, r.height / canvas.height);
  const w = canvas.width * scale;
  const h = canvas.height * scale;
  return {
    x: Math.max(0, Math.min(canvas.width - 1, Math.round((e.clientX - r.left - (r.width - w) / 2) / scale))),
    y: Math.max(0, Math.min(canvas.height - 1, Math.round((e.clientY - r.top - (r.height - h) / 2) / scale))),
    width: canvas.width,
    height: canvas.height,
  };
}

canvas.addEventListener('pointerdown', (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  canvas.focus({ preventScroll: true });
  canvas.setPointerCapture(e.pointerId);
  touchActive = true;
  send({ type: 'touch', action: 0, ...position(e) });
});

canvas.addEventListener('pointermove', (e) => {
  if (touchActive) {
    e.preventDefault();
    send({ type: 'touch', action: 2, ...position(e) });
  }
});

function endTouch(e) {
  if (touchActive) {
    send({ type: 'touch', action: 1, ...position(e) });
    touchActive = false;
  }
}
canvas.addEventListener('pointerup', endTouch);
canvas.addEventListener('pointercancel', endTouch);

canvas.addEventListener('contextmenu', (e) => {
  e.preventDefault();
  sendKey(4);
});

canvas.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const keys = {
    Backspace: 67,
    Delete: 112,
    Enter: 66,
    Tab: 61,
    Escape: 4,
    ArrowUp: 19,
    ArrowDown: 20,
    ArrowLeft: 21,
    ArrowRight: 22,
    Home: 122,
    End: 123,
  };
  if (e.key in keys) {
    e.preventDefault();
    sendKey(keys[e.key]);
  } else if (e.key.length === 1) {
    e.preventDefault();
    sendTextPayload('text', e.key);
  }
});

canvas.addEventListener('paste', (e) => {
  e.preventDefault();
  const pasted = e.clipboardData ? e.clipboardData.getData('text') : '';
  sendTextPayload('paste', pasted);
});

$('#back').addEventListener('click', () => sendKey(4));
$('#home').addEventListener('click', () => sendKey(3));
$('#connBtn').addEventListener('click', () => {
  if (connected || (socket && socket.readyState !== WebSocket.CLOSED)) {
    disconnect();
  } else {
    connect();
  }
});

$('#full').addEventListener('click', async () => {
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen();
    } else {
      await $('#stage').requestFullscreen();
    }
  } catch (_) {
    showToast('当前浏览器不支持全屏，可横屏操作');
  }
});

$('#launch').addEventListener('click', async () => {
  const b = $('#launch');
  b.disabled = true;
  try {
    const r = await fetch(withDeviceQuery('api/launch'), { method: 'POST' });
    if (r.status === 401) {
      redirectToLogin();
      return;
    }
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || '启动失败');
    showToast('已打开游戏，首次加载请稍候');
  } catch (err) {
    showToast(err.message);
  } finally {
    b.disabled = false;
  }
});

$('#text').addEventListener('click', () => {
  $('#inputText').value = '';
  $('#textWrap').classList.add('open');
  $('#inputText').focus();
});

function closeTextSheet() {
  $('#inputText').value = '';
  $('#textWrap').classList.remove('open');
}

$('#cancelText').addEventListener('click', closeTextSheet);
$('#textBackdrop').addEventListener('click', closeTextSheet);

window.__opsHandleBack = function () {
  const wrap = $('#textWrap');
  if (wrap && wrap.classList.contains('open')) {
    closeTextSheet();
    return true;
  }
  if (document.fullscreenElement) {
    document.exitFullscreen().catch(() => {});
    return true;
  }
  return false;
};
$('#showText').addEventListener('change', (e) => {
  $('#inputText').type = e.target.checked ? 'text' : 'password';
});
$('#sendText').addEventListener('click', () => {
  const mode = $('#pasteText').checked ? 'paste' : 'text';
  if (sendTextPayload(mode, $('#inputText').value)) {
    closeTextSheet();
    showToast('已发送');
  }
});
$('#inputText').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    const sendBtn = $('#sendText') || $('#btnSendText');
    if (sendBtn) sendBtn.click();
  }
});

const deviceSelectEl = $('#deviceSelect');
if (deviceSelectEl) {
  deviceSelectEl.addEventListener('change', (e) => {
    selectDevice(e && e.target ? e.target.value : deviceSelectEl.value);
  });
}

const displayModeBtnEl = $('#displayModeBtn');
if (displayModeBtnEl) {
  displayModeBtnEl.addEventListener('click', () => {
    if (!activeDeviceId || activeDeviceId === 'local') return;
    activeDisplayMode = activeDisplayMode === 'main' ? 'game' : 'main';
    syncDisplayModeBtn();
    connect();
  });
}
syncDisplayModeBtn();

window.addEventListener('message', (ev) => {
  if (ev.origin !== location.origin) return;
  if (!ev.data || typeof ev.data !== 'object') return;
  if (ev.data.type === 'ops-pane-visibility') {
    if (typeof ev.data.active !== 'boolean') return;
    paneActive = ev.data.active;
    handleVisibilityChange();
    return;
  }
  if (ev.data.type === 'ops-select-device') {
    if (typeof ev.data.deviceId !== 'string') return;
    selectDevice(ev.data.deviceId);
    void refreshDevices();
  }
});

document.addEventListener('visibilitychange', handleVisibilityChange);

window.addEventListener('online', () => {
  if (isViewportVisible() && !manuallyDisconnected && !hasActiveOrConnectingSocket()) {
    connect();
  }
});

if (document.documentElement.classList.contains('embedded-preview') && parent !== window) {
  const main = document.querySelector('main');
  const reportHeight = () => {
    parent.postMessage(
      { type: 'android-preview-height', height: main.getBoundingClientRect().height },
      location.origin
    );
  };
  new ResizeObserver(reportHeight).observe(main);
  reportHeight();
}

window.addEventListener('pagehide', () => {
  clearVisibilityPauseTimer();
  clearDevicesPollTimer();
  if (socket) {
    try {
      socket.close();
    } catch (_) {
      // Ignore close error during pagehide.
    }
    socket = null;
  }
  closeDecoder();
});

if (isViewportVisible()) {
  void refreshDevices();
  scheduleDevicesPoll();
  connect();
} else {
  pausedByVisibility = true;
  setConnUI();
  $('#placeholder').style.display = 'grid';
  $('#placeholder').textContent = '后台已暂停投屏，切回当前页自动恢复';
  setStatus('后台已暂停投屏 · 安卓仍在运行');
}
