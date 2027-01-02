#!/usr/bin/env node
/**
 * Repeatable Real-Browser E2E & UI Audit Runner for Workbench (Node 22 + Headless Chrome CDP).
 * Zero external npm dependencies: spawns tests/e2e/mock_server.py and drives Chrome via CDP WebSocket.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const MOCK_SERVER_SCRIPT = path.join(__dirname, "mock_server.py");

function findChromeBinary() {
  const candidates = [
    process.env.CHROME_BIN,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error(`No Chrome/Chromium binary found. Checked: ${candidates.join(", ")}`);
}

async function startMockServer() {
  const proc = spawn("python3", [MOCK_SERVER_SCRIPT, "--port", "0"], {
    cwd: REPO_ROOT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let out = "";
  let err = "";
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`mock_server.py startup timeout.\nstdout=${out}\nstderr=${err}`));
    }, 10000);
    proc.stdout.on("data", (d) => {
      out += d.toString();
      const m = out.match(/MOCK_SERVER_READY\s+(http:\/\/[^\s]+)/);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    });
    proc.stderr.on("data", (d) => {
      err += d.toString();
    });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`mock_server.py exited early (${code}). stderr=${err}`));
    });
  });
  const baseOrigin = new URL(url).origin;
  return { proc, url, baseOrigin };
}

async function startChrome(userDataDir) {
  const bin = findChromeBinary();
  const proc = spawn(
    bin,
    [
      "--headless=new",
      "--no-sandbox",
      "--disable-gpu",
      "--disable-dev-shm-usage",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] },
  );
  let err = "";
  const wsUrl = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`Chrome CDP startup timeout. stderr=${err}`));
    }, 12000);
    proc.stderr.on("data", (d) => {
      err += d.toString();
      const m = err.match(/DevTools listening on (ws:\/\/[^\s]+)/);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Chrome exited early (${code}). stderr=${err}`));
    });
  });
  return { proc, wsUrl };
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
  }

  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) {
          reject(new Error(`CDP ${msg.error.code}: ${msg.error.message}`));
        } else {
          resolve(msg.result);
        }
        return;
      }
      if (msg.method) {
        const list = this.listeners.get(msg.method) || [];
        for (const fn of list) {
          try {
            fn(msg.params, msg.sessionId);
          } catch (_) {}
        }
      }
    });
  }

  on(method, fn) {
    const list = this.listeners.get(method) || [];
    list.push(fn);
    this.listeners.set(method, list);
  }

  send(method, params = {}, sessionId = undefined) {
    const id = this.nextId++;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP timeout on ${method}`));
        }
      }, 15000);
      this.pending.set(id, {
        resolve: (v) => {
          clearTimeout(timer);
          resolve(v);
        },
        reject: (e) => {
          clearTimeout(timer);
          reject(e);
        },
      });
      this.ws.send(JSON.stringify(payload));
    });
  }

  close() {
    try {
      this.ws.close();
    } catch (_) {}
  }
}

async function run() {
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "oas-e2e-"));
  let mockServer = null;
  let chrome = null;
  let cdp = null;

  try {
    mockServer = await startMockServer();
    chrome = await startChrome(userDataDir);
    cdp = new CDPClient(chrome.wsUrl);
    await cdp.connect();

    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });

    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);
    await cdp.send("Network.enable", {}, sessionId);

    const consoleErrors = [];
    const pageErrors = [];
    const unexpected5xx = [];
    let allow500 = false;

    cdp.on("Runtime.consoleAPICalled", (params, sid) => {
      if (sid !== sessionId) return;
      if (params.type === "error") {
        const text = (params.args || []).map((a) => a.value ?? a.description ?? "").join(" ");
        // Ignore network-induced console errors when deliberately injecting 401/500/404 faults
        if (allow500 && /Failed to load resource/i.test(text)) return;
        consoleErrors.push(text);
      }
    });
    cdp.on("Runtime.exceptionThrown", (params, sid) => {
      if (sid !== sessionId) return;
      const desc =
        params.exceptionDetails?.exception?.description ||
        params.exceptionDetails?.text ||
        "Unknown pageerror";
      pageErrors.push(desc);
    });
    cdp.on("Network.responseReceived", (params, sid) => {
      if (sid !== sessionId) return;
      const st = params.response?.status || 0;
      const url = params.response?.url || "";
      if (st >= 500 && !allow500) {
        unexpected5xx.push(`${st} ${url}`);
      }
    });

    async function evalJs(expression) {
      const res = await cdp.send(
        "Runtime.evaluate",
        { expression, awaitPromise: true, returnByValue: true },
        sessionId,
      );
      if (res.exceptionDetails) {
        throw new Error(
          `Eval error: ${res.exceptionDetails.exception?.description || res.exceptionDetails.text}`,
        );
      }
      return res.result ? res.result.value : undefined;
    }

    async function waitFor(fnStr, timeoutMs = 8000, desc = fnStr) {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        const ok = await evalJs(`Boolean((${fnStr})())`);
        if (ok) return;
        await new Promise((r) => setTimeout(r, 60));
      }
      throw new Error(`Timeout waiting for: ${desc}`);
    }

    async function setViewport(width, height, mobile) {
      await cdp.send(
        "Emulation.setDeviceMetricsOverride",
        { width, height, deviceScaleFactor: mobile ? 2 : 1, mobile },
        sessionId,
      );
      await new Promise((r) => setTimeout(r, 80));
    }

    async function setFault(fault) {
      const resp = await fetch(`${mockServer.baseOrigin}/mock/fault?set=${encodeURIComponent(fault)}`);
      assert.equal(resp.status, 200);
    }

    async function pressKey(key, code, vk) {
      await cdp.send(
        "Input.dispatchKeyEvent",
        { type: "keyDown", key, code, windowsVirtualKeyCode: vk },
        sessionId,
      );
      await cdp.send(
        "Input.dispatchKeyEvent",
        { type: "keyUp", key, code, windowsVirtualKeyCode: vk },
        sessionId,
      );
    }

    async function pressEscape() {
      await pressKey("Escape", "Escape", 27);
    }

    async function clickSelector(sel) {
      const found = await evalJs(`(() => {
        const el = document.querySelector(${JSON.stringify(sel)});
        if (!el) return false;
        el.scrollIntoView({ block: "center", inline: "center" });
        el.click();
        return true;
      })()`);
      assert.ok(found, `Selector not found for click: ${sel}`);
    }

    async function assertNoHorizontalOverflow(ctxLabel) {
      const m = await evalJs(`(() => {
        const doc = document.documentElement;
        const body = document.body;
        const openSheet = Array.from(document.querySelectorAll('.sheet.show')).map((s) => ({
          id: s.id,
          sw: s.scrollWidth,
          cw: s.clientWidth,
        }));
        return {
          docSw: doc.scrollWidth,
          docCw: doc.clientWidth,
          bodySw: body ? body.scrollWidth : 0,
          openSheet,
        };
      })()`);
      assert.ok(
        m.docSw <= m.docCw + 1,
        `[${ctxLabel}] Horizontal overflow on document: scrollWidth=${m.docSw} > clientWidth=${m.docCw}`,
      );
      for (const s of m.openSheet) {
        assert.ok(
          s.sw <= s.cw + 1,
          `[${ctxLabel}] Horizontal overflow inside #${s.id}: scrollWidth=${s.sw} > clientWidth=${s.cw}`,
        );
      }
    }

    async function auditTouchTargets(ctxLabel) {
      const undersized = await evalJs(`(() => {
        const bad = [];
        const els = document.querySelectorAll('button, [role="button"], a[href], select, input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"])');
        for (const el of els) {
          if (el.hidden || el.closest('[hidden]') || el.offsetParent === null) continue;
          const st = getComputedStyle(el);
          if (st.visibility === 'hidden' || st.display === 'none') continue;
          const r = el.getBoundingClientRect();
          if (r.width === 0 && r.height === 0) continue;
          if (r.height < 35.5) {
            bad.push({
              tag: el.tagName,
              id: el.id || '',
              cls: typeof el.className === 'string' ? el.className : '',
              text: (el.textContent || '').trim().slice(0, 24),
              w: Math.round(r.width),
              h: Math.round(r.height),
            });
          }
        }
        return bad;
      })()`);
      assert.deepEqual(
        undersized,
        [],
        `[${ctxLabel}] Interactive touch targets < 36px height:\n${JSON.stringify(undersized)}`,
      );
    }

    // 1. Desktop (1440x900) Light Theme Load & Picker Journey
    console.log("[E2E] 1. Desktop 1440x900 Light Theme + Picker");
    await setViewport(1440, 900, false);
    await cdp.send("Page.navigate", { url: mockServer.url }, sessionId);
    await waitFor(
      `() => document.getElementById('picker')?.hidden === false && document.querySelectorAll('#rolesCard .role').length === 4`,
      8000,
      "Picker roles loaded",
    );
    await waitFor(
      `() => document.getElementById('yieldTabDot')?.hidden === false`,
      8000,
      "Yield tab alert dot shown",
    );
    const yieldInsidePane = await evalJs(
      `Boolean(document.getElementById('paneYield')?.contains(document.getElementById('yieldSummaryCard')))`,
    );
    assert.ok(yieldInsidePane, "#yieldSummaryCard must be nested inside #paneYield tab");
    await assertNoHorizontalOverflow("desktop-light-picker");
    await auditTouchTargets("desktop-light-picker");

    // Verify preview panel toggle (stubbed /android/preview)
    await clickSelector('#btnScreen');
    await waitFor(`() => document.getElementById('previewAcc').classList.contains('open')`, 3000, "Preview panel opened");
    await clickSelector('#btnShotClose');
    await waitFor(`() => !document.getElementById('previewAcc').classList.contains('open')`, 3000, "Preview panel closed");

    // Verify daily progress expand/collapse
    await clickSelector('[data-digest-toggle]');
    await waitFor(`() => !document.getElementById('digestCard').hidden`, 3000, "Digest card expanded");

    // Verify Picker Tabs: Roles -> Queue -> Activity -> Yield
    await clickSelector('#tabQueue');
    await waitFor(`() => document.getElementById('tabQueue').classList.contains('on')`, 3000, "Queue tab active");
    await assertNoHorizontalOverflow("desktop-light-queue");

    await clickSelector('#tabAct');
    await waitFor(`() => document.getElementById('tabAct').classList.contains('on')`, 3000, "Activity tab active");
    await clickSelector('#abnToggle');
    await waitFor(`() => document.getElementById('abnToggle').getAttribute('aria-pressed') === 'true'`, 3000, "Abnormal filter toggled");
    await clickSelector('#abnToggle');

    await clickSelector('#tabYield');
    await waitFor(`() => document.getElementById('tabYield').classList.contains('on') && !!document.querySelector('#yieldSummaryCard .ys-alert-strip') && !!document.querySelector('#resourceTrendCard .rt-svg')`, 5000, "Yield tab & resource trend SVG rendered");
    const alertStripText = await evalJs(
      `document.querySelector('#yieldSummaryCard .ys-alert-strip')?.textContent || ''`,
    );
    assert.ok(
      alertStripText.includes("role_D"),
      `Expected #yieldSummaryCard .ys-alert-strip to include mock role name 'role_D', got: ${JSON.stringify(alertStripText)}`,
    );
    assert.ok(
      !alertStripText.includes("undefined"),
      `#yieldSummaryCard .ys-alert-strip must not render 'undefined', got: ${JSON.stringify(alertStripText)}`,
    );
    // Verify per-role current resource inventory strip sits inside top role cards and links to trend chart
    const yieldText = await evalJs(`document.getElementById('yieldSummaryCard')?.textContent || ''`);
    assert.ok(yieldText.includes("10,251") && yieldText.includes("20,367") && yieldText.includes("5213万"), "Top role card should display current resource inventory (勾玉/体力/金币)");
    assert.ok(yieldText.includes("生效中 · 余 17h"), "Null activation counts must render activation remaining time instead of fake 0/0");
    await clickSelector('[data-ys-focus-pid="r000000000000000000000001"][data-ys-focus-metric="ap"]');
    await waitFor(`() => document.getElementById('rtRoleSelect')?.value === 'r000000000000000000000001' && (document.querySelector('#resourceTrendCard .rt-readout-val')?.textContent || '').includes('体力')`, 3000, "Clicking top role resource tile focused matching role & metric in trend chart");
    // Switch back to aggregate for remaining checks
    await evalJs(`(() => { const s = document.getElementById('rtRoleSelect'); if (s) { s.value = 'all'; s.dispatchEvent(new Event('change', { bubbles: true })); } })()`);
    // Test Resource Trends interactions: switch metric (蓝票 & 金币), period (30天), role filter, point click
    await clickSelector('[data-rt-metric="blue_tickets"]');
    await waitFor(`() => (document.querySelector('#resourceTrendCard .rt-readout-val')?.textContent || '').includes('蓝票')`, 3000, "Resource chart switched to 蓝票");
    await clickSelector('[data-rt-metric="gold"]');
    await waitFor(`() => (document.querySelector('#resourceTrendCard .rt-readout-val')?.textContent || '').includes('亿')`, 3000, "Resource chart formatted gold in 亿");
    await clickSelector('[data-rt-days="30"]');
    await waitFor(`() => document.querySelector('[data-rt-days="30"]').classList.contains('on')`, 3000, "Resource chart switched to 30d");
    await evalJs(`document.querySelector('#resourceTrendCard .rt-pt[data-rt-idx="0"]').dispatchEvent(new MouseEvent('click', { bubbles: true }))`);
    await waitFor(`() => document.querySelector('#resourceTrendCard .rt-pt[data-rt-idx="0"]').classList.contains('on')`, 3000, "Resource chart point click selected");
    await assertNoHorizontalOverflow("desktop-light-yield");
    await auditTouchTargets("desktop-light-yield");

    await clickSelector('#tabRoles');
    await waitFor(`() => document.getElementById('tabRoles').classList.contains('on')`, 3000, "Back to Roles tab");

    // 2. Dark Theme Toggle & Reload Persistence
    console.log("[E2E] 2. Dark Theme Toggle + Reload Persistence");
    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnTheme');
    await waitFor(`() => document.documentElement.getAttribute('data-theme') === 'dark'`, 3000, "Dark theme enabled");
    await assertNoHorizontalOverflow("desktop-dark-picker");
    await cdp.send("Page.reload", {}, sessionId);
    await waitFor(
      `() => document.documentElement.getAttribute('data-theme') === 'dark' && document.querySelectorAll('#rolesCard .role').length === 4`,
      8000,
      "Dark theme persisted after reload",
    );

    // 3. Modals & Sheets Journey (Desktop Dark)
    console.log("[E2E] 3. Sheets & Modals (Dokan, Check, Reauth, Log, Matrix, Notify, Quiet, Rename, ShotFull)");

    // 3a. Dokan Battle Report Sheet (open from Yield tab)
    await clickSelector('#tabYield');
    await waitFor(`() => document.getElementById('tabYield').classList.contains('on') && !!document.querySelector('#paneYield [data-open-dokan-report]')`, 4000, "Yield tab active for Dokan report");
    await clickSelector('#paneYield [data-open-dokan-report]');
    await waitFor(`() => document.getElementById('dokanSheet').classList.contains('show') && document.querySelectorAll('.dk-round-card').length >= 2`, 5000, "Dokan sheet rendered");
    const dokanTextBeforeExpand = await evalJs(`document.getElementById('dokanBody')?.textContent || ''`);
    for (const leaked of ["EntryMap", "ForceCloseTrigger", "AbandonModal", "VoteSettled", "鸿运当头", "R1"]) {
      assert.ok(
        !dokanTextBeforeExpand.includes(leaked),
        `Dokan sheet must not leak raw English/OCR token ${JSON.stringify(leaked)}, got: ${dokanTextBeforeExpand.slice(0, 300)}`,
      );
    }
    assert.ok(dokanTextBeforeExpand.includes("第 1 场"), "Dokan sheet should use Chinese round label '第 1 场'");
    assert.ok(dokanTextBeforeExpand.includes("触发大退"), "Dokan sheet should translate ForceCloseTrigger -> 触发大退");
    await assertNoHorizontalOverflow("desktop-dark-dokanSheet");
    await auditTouchTargets("dokanSheet");
    // Expand all process screenshots and verify Chinese labels
    await clickSelector('.dk-more-shots-btn');
    await waitFor(`() => (document.getElementById('dokanBody')?.textContent || '').includes('进图巡检')`, 3000, "Expanded Dokan process shots show Chinese labels");
    const dokanTextExpanded = await evalJs(`document.getElementById('dokanBody')?.textContent || ''`);
    for (const leaked of ["EntryMap", "AbandonModal", "VoteSettled"]) {
      assert.ok(!dokanTextExpanded.includes(leaked), `Expanded Dokan timeline leaked raw English code ${leaked}`);
    }
    await auditTouchTargets("dokanSheet-expanded");
    await clickSelector('#dkCompareBtn');
    await waitFor(`() => !!document.querySelector('.dk-compare-card')`, 3000, "Dokan compare card visible");
    // Filter by date and then reset
    await evalJs(`(() => {
      const sel = document.getElementById('dkDateSelect');
      if (sel && sel.options.length > 1) {
        sel.value = sel.options[1].value;
        sel.dispatchEvent(new Event('change', { bubbles: true }));
      }
    })()`);
    await waitFor(`() => document.querySelectorAll('.dk-day-sec').length === 1`, 3000, "Dokan date filter narrowed to 1 day");
    await evalJs(`(() => {
      const sel = document.getElementById('dkDateSelect');
      if (sel) {
        sel.value = '';
        sel.dispatchEvent(new Event('change', { bubbles: true }));
      }
    })()`);
    await waitFor(`() => document.querySelectorAll('.dk-day-sec').length === 2`, 3000, "Dokan date filter reset to 2 days");
    // Open shot gallery from dokan timeline
    await clickSelector('.dk-shot-chip:not(.disabled)');
    await waitFor(`() => document.getElementById('shotFull').classList.contains('show')`, 3000, "ShotFull gallery opened from Dokan");
    await pressEscape();
    await waitFor(`() => !document.getElementById('shotFull').classList.contains('show')`, 3000, "ShotFull closed via Escape");
    await pressEscape();
    await waitFor(`() => document.getElementById('dokanSheet').hidden`, 3000, "DokanSheet closed and hidden via Escape");
    await clickSelector('#tabRoles');
    await waitFor(`() => document.getElementById('tabRoles').classList.contains('on')`, 3000, "Return to Roles tab after Dokan");

    // 3b. Check Sheet (role_B has hard_stop + diagnostic screenshot)
    await clickSelector('[data-check="r000000000000000000000002"]');
    await waitFor(`() => document.getElementById('checkSheet').classList.contains('show')`, 4000, "CheckSheet opened");
    await assertNoHorizontalOverflow("desktop-dark-checkSheet");
    await pressEscape();
    await waitFor(`() => !document.getElementById('checkSheet').classList.contains('show')`, 3000, "CheckSheet closed via Escape");

    // 3c. Reauth Sheet (role_C auth_expired)
    await clickSelector('[data-reauth="r000000000000000000000003"]');
    await waitFor(`() => document.getElementById('reauthSheet').classList.contains('show') && !!document.getElementById('reauthQrImg')`, 5000, "ReauthSheet QR ready");
    await assertNoHorizontalOverflow("desktop-dark-reauthSheet");
    await clickSelector('#reauthActions .btn-sub'); // 取消授权 -> transitions to cancelled
    await waitFor(`() => document.querySelector('#reauthActions .btn-sub')?.textContent === '关闭'`, 3000, "ReauthSheet transitioned to cancelled");
    await clickSelector('#reauthActions .btn-sub'); // 关闭
    await waitFor(`() => !document.getElementById('reauthSheet').classList.contains('show')`, 3000, "ReauthSheet closed");

    // 3d. Matrix Sheet
    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnMatrix');
    await waitFor(`() => document.getElementById('matrixSheet').classList.contains('show') && !!document.querySelector('.mx-table')`, 4000, "MatrixSheet rendered");
    await assertNoHorizontalOverflow("desktop-dark-matrixSheet");
    await auditTouchTargets("matrixSheet");
    // Backdrop click dismiss
    await clickSelector('#overlay');
    await waitFor(`() => document.getElementById('matrixSheet').hidden`, 3000, "MatrixSheet closed and hidden via backdrop click");

    // 3e. Notify Sheet
    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnNotify');
    await waitFor(`() => document.getElementById('notifySheet').classList.contains('show') && !!document.getElementById('ntDailyDigestSw')`, 5000, "NotifySheet rendered");
    await assertNoHorizontalOverflow("desktop-dark-notifySheet");
    await auditTouchTargets("notifySheet");
    await clickSelector('#notifyClose');
    await waitFor(`() => document.getElementById('notifySheet').hidden`, 3000, "NotifySheet closed and hidden");

    // 3f. Rename Modal (enter managing mode first) + focus trap verification
    await clickSelector('#manageShortcut');
    await waitFor(`() => document.body.classList.contains('managing')`, 3000, "Managing mode entered");
    await clickSelector('[data-rename="r000000000000000000000001"]');
    await waitFor(`() => document.getElementById('renameModal').classList.contains('show')`, 3000, "RenameModal opened");
    await waitFor(`() => document.activeElement?.id === 'renameInput'`, 2000, "Focus moved into RenameModal input");
    for (let t = 0; t < 4; t++) {
      await pressKey("Tab", "Tab", 9);
      const inside = await evalJs(`document.getElementById('renameModal').contains(document.activeElement)`);
      assert.ok(inside, `Tab #${t + 1} escaped #renameModal focus trap`);
    }
    await clickSelector('#renameCancel');
    await waitFor(`() => document.getElementById('renameModal').hidden`, 3000, "RenameModal closed");
    await clickSelector('#btnManageDone');
    await waitFor(`() => !document.body.classList.contains('managing')`, 3000, "Managing mode exited");

    // 4. Role View -> Log Sheet -> Quiet Sheet -> Task Editor -> Copy Sheet
    console.log("[E2E] 4. Role View + Task Editor + Log/Quiet/Copy Sheets");
    await clickSelector('[data-open="r000000000000000000000001"]');
    await waitFor(`() => !document.getElementById('roleview').hidden && document.querySelectorAll('.rv-task-row').length >= 4`, 6000, "RoleView catalog loaded");
    await assertNoHorizontalOverflow("desktop-dark-roleview");

    // Log Sheet
    await clickSelector('#rvLogBtn');
    await waitFor(`() => document.getElementById('logSheet').classList.contains('show') && !document.getElementById('logSheetHist').hidden`, 5000, "LogSheet loaded");
    await clickSelector('#logSheetRawHd');
    await waitFor(`() => !document.getElementById('logToolbar').hidden`, 3000, "LogSheet raw toolbar opened");
    await clickSelector('#logLevelBtn');
    await waitFor(`() => document.getElementById('logLevelBtn').getAttribute('aria-pressed') === 'true'`, 3000, "LogSheet problem filter active");
    await clickSelector('#logSheetClose');
    await waitFor(`() => !document.getElementById('logSheet').classList.contains('show')`, 3000, "LogSheet closed");

    // Quiet Sheet
    await clickSelector('#rvQuietBtn');
    await waitFor(`() => document.getElementById('quietSheet').classList.contains('show') && !!document.getElementById('qtPresetFoster')`, 4000, "QuietSheet opened");
    await assertNoHorizontalOverflow("desktop-dark-quietSheet");
    await clickSelector('#quietActions .btn-sub');
    await waitFor(`() => !document.getElementById('quietSheet').classList.contains('show')`, 3000, "QuietSheet closed");

    // Task Detail + Copy Sheet
    await clickSelector('[data-rv-task="KekkaiUtilize"]');
    await waitFor(`() => !document.getElementById('rvTask').hidden && !!document.querySelector('.rv-sched-card')`, 5000, "TaskEditor loaded");
    await assertNoHorizontalOverflow("desktop-dark-taskEditor");
    await clickSelector('#rvCopyToRoles');
    await waitFor(`() => document.getElementById('copySheet').classList.contains('show')`, 4000, "CopySheet opened");
    await clickSelector('#copyActions .btn-sub');
    await waitFor(`() => !document.getElementById('copySheet').classList.contains('show')`, 3000, "CopySheet closed");

    // Return back to picker
    await clickSelector('#rvBack');
    await waitFor(`() => document.getElementById('rvTask').hidden && !document.getElementById('rvCatalog').hidden`, 3000, "Back to role catalog");
    await clickSelector('#rvBack');
    await waitFor(`() => !document.getElementById('picker').hidden && document.getElementById('roleview').hidden`, 3000, "Back to picker");

    // 5. Mobile Viewport (390x844) Dark & Light Audit
    console.log("[E2E] 5. Mobile 390x844 Viewport Audit");
    await setViewport(390, 844, true);
    await assertNoHorizontalOverflow("mobile-dark-picker");
    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnTheme'); // switch back to light
    await waitFor(`() => !document.documentElement.hasAttribute('data-theme')`, 3000, "Switched back to light theme");
    await assertNoHorizontalOverflow("mobile-light-picker");
    await auditTouchTargets("mobile-light-picker");

    await clickSelector('#tabYield');
    await waitFor(`() => document.getElementById('tabYield').classList.contains('on')`, 3000, "Mobile Yield tab active");
    await assertNoHorizontalOverflow("mobile-light-yield");
    await auditTouchTargets("mobile-light-yield");

    await clickSelector('#paneYield [data-open-dokan-report]');
    await waitFor(`() => document.getElementById('dokanSheet').classList.contains('show')`, 4000, "Mobile DokanSheet opened");
    await assertNoHorizontalOverflow("mobile-light-dokanSheet");
    await pressEscape();
    await waitFor(`() => document.getElementById('dokanSheet').hidden`, 3000, "Mobile DokanSheet closed");
    await clickSelector('#tabRoles');
    await waitFor(`() => document.getElementById('tabRoles').classList.contains('on')`, 3000, "Mobile back to Roles tab");

    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnNotify');
    await waitFor(`() => document.getElementById('notifySheet').classList.contains('show')`, 4000, "Mobile NotifySheet opened");
    await assertNoHorizontalOverflow("mobile-light-notifySheet");
    await clickSelector('#notifyClose');
    await waitFor(`() => document.getElementById('notifySheet').hidden`, 3000, "Mobile NotifySheet closed");

    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnMatrix');
    await waitFor(`() => document.getElementById('matrixSheet').classList.contains('show')`, 4000, "Mobile MatrixSheet opened");
    await assertNoHorizontalOverflow("mobile-light-matrixSheet");
    await clickSelector('#matrixClose');
    await waitFor(`() => document.getElementById('matrixSheet').hidden`, 3000, "Mobile MatrixSheet closed");

    await clickSelector('[data-open="r000000000000000000000001"]');
    await waitFor(`() => !document.getElementById('roleview').hidden`, 5000, "Mobile RoleView opened");
    await assertNoHorizontalOverflow("mobile-light-roleview");
    await auditTouchTargets("mobile-light-roleview");
    await clickSelector('[data-rv-task="KekkaiUtilize"]');
    await waitFor(`() => !document.getElementById('rvTask').hidden`, 4000, "Mobile TaskEditor opened");
    await assertNoHorizontalOverflow("mobile-light-taskEditor");
    await clickSelector('#rvBack');
    await waitFor(`() => document.getElementById('rvTask').hidden`, 3000, "Mobile back to role catalog");
    await clickSelector('#rvBack');
    await waitFor(`() => !document.getElementById('picker').hidden`, 3000, "Mobile back to picker");

    // 6. Error & Empty States (empty_dokan, missing_shot, api_500, 401 auth_expired)
    console.log("[E2E] 6. Error & Empty States");
    await setViewport(1440, 900, false);

    // 6a. Empty Dokan state
    await setFault("empty_dokan");
    await clickSelector('#btnToolsMenu');
    await clickSelector('#btnDokanReport');
    await waitFor(`() => document.getElementById('dokanSheet').classList.contains('show') && !!document.querySelector('.dk-empty')`, 5000, "Empty Dokan state displayed");
    await clickSelector('#dokanClose');
    await waitFor(`() => !document.getElementById('dokanSheet').classList.contains('show')`, 3000, "Empty DokanSheet closed");

    // 6b. Missing screenshot fallback in CheckSheet (use role_D whose shot wasn't previously cached)
    allow500 = true;
    await setFault("missing_shot");
    await clickSelector('[data-check="r000000000000000000000004"]');
    await waitFor(`() => document.getElementById('checkSheet').classList.contains('show')`, 4000, "CheckSheet opened under missing_shot");
    await waitFor(
      `() => {
        const em = document.querySelector('#checkSheet .sh-empty');
        const cap = document.querySelector('#checkSheet .sh-cap');
        return em && !em.hidden && (!cap || cap.hidden);
      }`,
      5000,
      "Missing screenshot fallback shown and caption hidden",
    );
    await pressEscape();
    await waitFor(`() => !document.getElementById('checkSheet').classList.contains('show')`, 3000, "CheckSheet closed");

    // 6c. 500 error recovery
    await setFault("api_500");
    await clickSelector('#btnRefresh');
    await waitFor(`() => !document.getElementById('error').hidden`, 5000, "Error banner shown on 500");
    await setFault("none");
    allow500 = false;
    await clickSelector('#btnRefresh');
    await waitFor(`() => document.getElementById('error').hidden`, 5000, "Recovered from 500 error");

    // 6d. 401 auth-expired banner + polling halt
    allow500 = true;
    await setFault("auth_expired");
    let authReqCount = 0;
    cdp.on("Network.requestWillBeSent", (params, sid) => {
      if (sid !== sessionId) return;
      if (/\/role-catalog|\/rp\//.test(params.request?.url || "")) {
        authReqCount += 1;
      }
    });
    await clickSelector('#btnRefresh');
    await waitFor(`() => !document.getElementById('authBanner').hidden`, 5000, "Auth-expired banner displayed on 401");
    const countAtBanner = authReqCount;
    await new Promise((r) => setTimeout(r, 800));
    assert.equal(authReqCount, countAtBanner, "Polling must halt after 401 auth_expired");

    assert.deepEqual(consoleErrors, [], `Unexpected console.error messages:\n${consoleErrors.join("\n")}`);
    assert.deepEqual(pageErrors, [], `Unexpected uncaught pageerrors:\n${pageErrors.join("\n")}`);
    assert.deepEqual(unexpected5xx, [], `Unexpected HTTP >=500 responses:\n${unexpected5xx.join("\n")}`);

    console.log("[E2E] ALL SCENARIOS PASSED (0 console errors, 0 page errors, 0 unexpected 5xx)");
  } finally {
    if (cdp) cdp.close();
    if (chrome && chrome.proc) {
      try {
        chrome.proc.kill("SIGKILL");
      } catch (_) {}
    }
    if (mockServer && mockServer.proc) {
      try {
        mockServer.proc.kill("SIGTERM");
      } catch (_) {}
    }
    try {
      fs.rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    } catch (_) {}
  }
}

run().catch((err) => {
  console.error("[E2E] FAILED:", err);
  process.exit(1);
});
