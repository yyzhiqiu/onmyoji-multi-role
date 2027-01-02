import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import { computeBackoffMs } from "../../workbench/js/core/api-client.js";
import { captureMatrixScroll, restoreMatrixScroll } from "../../workbench/js/sheets/matrix-sheet.js";
import { hasUnsavedNotifyChanges } from "../../workbench/js/sheets/notify-sheet.js";
import {
  isPageActive,
  onPageActivityChange,
  setPaneActive,
  state,
} from "../../workbench/js/state/store.js";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const WB_ROOT = path.join(REPO_ROOT, "workbench");

describe("workbench visibility gating, lazy loading, UX fixes & PWA assets", () => {
  it("gates isPageActive() on both paneActive and document.hidden and notifies transitions once", () => {
    const events = [];
    const unsubscribe = onPageActivityChange((active) => events.push(active));
    try {
      state.paneActive = true;
      assert.equal(isPageActive({ hidden: false }), true);
      assert.equal(isPageActive({ hidden: true }), false);

      // Hide ops portal pane while browser tab is visible
      const r1 = setPaneActive(false, { hidden: false });
      assert.deepEqual(r1, { changed: true, active: false });
      assert.equal(state.paneActive, false);
      assert.equal(isPageActive({ hidden: false }), false);
      assert.deepEqual(events, [false]);

      // Duplicate hide is idempotent
      const r2 = setPaneActive(false, { hidden: false });
      assert.deepEqual(r2, { changed: false, active: false });
      assert.deepEqual(events, [false]);

      // Activating pane while browser tab itself is still hidden stays inactive
      const r3 = setPaneActive(true, { hidden: true });
      assert.deepEqual(r3, { changed: false, active: false });
      assert.equal(isPageActive({ hidden: true }), false);
      assert.deepEqual(events, [false]);

      // Reset to false, then resume while browser tab is visible -> notifies true
      state.paneActive = false;
      const r4 = setPaneActive(true, { hidden: false });
      assert.deepEqual(r4, { changed: true, active: true });
      assert.equal(isPageActive({ hidden: false }), true);
      assert.deepEqual(events, [false, true]);
    } finally {
      unsubscribe();
      state.paneActive = true;
    }
  });

  it("captures and restores matrix sheet horizontal and vertical scroll positions across re-renders", () => {
    const scroller = { scrollTop: 145 };
    let currentWrap = { scrollLeft: 280 };
    const bodyEl = {
      querySelector(sel) {
        return sel === "#mxWrap" ? currentWrap : null;
      },
      closest(sel) {
        return sel === ".sheet-scroll" ? scroller : null;
      },
    };

    const saved = captureMatrixScroll(bodyEl);
    assert.equal(saved.scrollLeft, 280);
    assert.equal(saved.scrollTop, 145);

    // Simulate replacing body.innerHTML with fresh #mxWrap at scrollLeft=0 & scrolled reset
    currentWrap = { scrollLeft: 0 };
    scroller.scrollTop = 0;

    restoreMatrixScroll(bodyEl, saved);
    assert.equal(currentWrap.scrollLeft, 280);
    assert.equal(scroller.scrollTop, 145);

    // Safe no-op on null inputs
    assert.deepEqual(captureMatrixScroll(null), { scrollLeft: 0, scrollTop: 0, scroller: null });
    assert.doesNotThrow(() => restoreMatrixScroll(null, saved));
  });

  it("detects unsaved notifySheet changes across dirty flag and pending recipient inputs", () => {
    assert.equal(
      hasUnsavedNotifyChanges({ dirty: false, pendingGlobalText: "", pendingRoleText: {} }),
      false,
    );
    assert.equal(
      hasUnsavedNotifyChanges({ dirty: false, pendingGlobalText: "   ", pendingRoleText: { r1: "  " } }),
      false,
    );
    assert.equal(
      hasUnsavedNotifyChanges({ dirty: true, pendingGlobalText: "", pendingRoleText: {} }),
      true,
    );
    assert.equal(
      hasUnsavedNotifyChanges({ dirty: false, pendingGlobalText: "a@example.com", pendingRoleText: {} }),
      true,
    );
    assert.equal(
      hasUnsavedNotifyChanges({ dirty: false, pendingGlobalText: "", pendingRoleText: { r1: "b@example.com" } }),
      true,
    );
  });

  it("computes roleview exponential backoff 8s -> 16s -> 32s and resets on 0 failures", () => {
    assert.equal(computeBackoffMs(0, 8000, 32000), 8000);
    assert.equal(computeBackoffMs(1, 8000, 32000), 8000);
    assert.equal(computeBackoffMs(2, 8000, 32000), 16000);
    assert.equal(computeBackoffMs(3, 8000, 32000), 32000);
    assert.equal(computeBackoffMs(5, 8000, 32000), 32000);
  });

  it("lazily imports all 9 sheets plus role-catalog and task-editor from main.js", () => {
    const mainSrc = fs.readFileSync(path.join(WB_ROOT, "js/main.js"), "utf8");
    const lazyTargets = [
      "./features/role-catalog.js",
      "./features/task-editor.js",
      "./sheets/check-sheet.js",
      "./sheets/copy-sheet.js",
      "./sheets/dokan-sheet.js",
      "./sheets/log-sheet.js",
      "./sheets/matrix-sheet.js",
      "./sheets/notify-sheet.js",
      "./sheets/quiet-sheet.js",
      "./sheets/reauth-sheet.js",
      "./sheets/rename-modal.js",
    ];
    for (const spec of lazyTargets) {
      assert.ok(
        !new RegExp(`^\\s*import\\b[\\s\\S]*?from\\s+["']${spec.replace(/\./g, "\\.")}["']`, "m").test(mainSrc),
        `main.js must not statically import ${spec}`,
      );
      assert.ok(
        mainSrc.includes(`import("${spec}")`),
        `main.js must dynamically import ${spec}`,
      );
    }

    const checkSrc = fs.readFileSync(path.join(WB_ROOT, "js/sheets/check-sheet.js"), "utf8");
    assert.ok(!checkSrc.includes('logA.target = "_blank"'), "check-sheet must not open raw log in new tab");
    assert.ok(checkSrc.includes("callbacks.openLogSheet"), "check-sheet must invoke openLogSheet callback");

    const overviewSrc = fs.readFileSync(path.join(WB_ROOT, "js/features/overview-widgets.js"), "utf8");
    assert.ok(overviewSrc.includes("ys-res-strip"), "Yield card 4 resource boxes must stay intact");
    assert.ok(overviewSrc.includes("ys-kekkai-strip"), "Yield card 蹭卡 | 挂卡 strip must stay intact");
    assert.ok(overviewSrc.includes('state.tab !== "yield"'), "maybeRefreshDailyYield must skip when hidden");
  });

  it("ships valid PWA manifest and crisp raster PNG icons matching brand palette", () => {
    const html = fs.readFileSync(path.join(WB_ROOT, "index.html"), "utf8");
    assert.ok(html.includes('rel="manifest" href="./manifest.json"'));
    assert.ok(html.includes('href="./icons/favicon.svg"'));
    assert.ok(html.includes('rel="apple-touch-icon"'));
    assert.ok(html.includes('href="./icons/icon-180.png"'));
    assert.ok(html.includes('name="apple-mobile-web-app-capable"'));
    assert.ok(html.includes('id="notifyDirtyBadge"'));
    assert.ok(html.includes('id="rvOfflineHint"'));

    const manifest = JSON.parse(fs.readFileSync(path.join(WB_ROOT, "manifest.json"), "utf8"));
    assert.equal(manifest.display, "standalone");
    assert.equal(manifest.theme_color, "#0f766e");
    assert.ok(Array.isArray(manifest.icons) && manifest.icons.length >= 3);

    const pngSig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    const checkPng = (relPath, expectedSize) => {
      const buf = fs.readFileSync(path.join(WB_ROOT, relPath));
      assert.equal(buf.subarray(0, 8).equals(pngSig), true, `${relPath} must have valid PNG signature`);
      const w = buf.readUInt32BE(16);
      const h = buf.readUInt32BE(20);
      assert.equal(`${w}x${h}`, expectedSize, `${relPath} dimensions mismatch`);
    };

    for (const icon of manifest.icons) {
      checkPng(icon.src.replace(/^\.\//, ""), icon.sizes);
    }
    checkPng("icons/icon-180.png", "180x180");

    const svg = fs.readFileSync(path.join(WB_ROOT, "icons/favicon.svg"), "utf8");
    assert.ok(svg.includes("#0f766e"), "favicon.svg must use celadon #0f766e brand color");
  });
});
