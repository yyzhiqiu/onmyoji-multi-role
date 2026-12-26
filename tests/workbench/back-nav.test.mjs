import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  EDGE_BACK_GUARD_PX,
  isEdgeBackGestureStart,
  planHistoryStep,
  resolveWorkbenchBackAction,
} from "../../workbench/js/core/back-nav.js";

describe("core/back-nav", () => {
  it("protects left and right screen edges for system back gesture while keeping center swipeable", () => {
    assert.equal(EDGE_BACK_GUARD_PX, 28);
    assert.equal(isEdgeBackGestureStart(0, 390), true);
    assert.equal(isEdgeBackGestureStart(28, 390), true);
    assert.equal(isEdgeBackGestureStart(29, 390), false);
    assert.equal(isEdgeBackGestureStart(195, 390), false);
    assert.equal(isEdgeBackGestureStart(361, 390), false);
    assert.equal(isEdgeBackGestureStart(362, 390), true);
    assert.equal(isEdgeBackGestureStart(390, 390), true);
    assert.equal(isEdgeBackGestureStart(10, 40), false);
  });

  it("resolves back layers strictly from innermost overlay to root view", () => {
    // 1. Overlay always wins
    assert.equal(
      resolveWorkbenchBackAction({
        hasOverlay: true,
        hasOpenMenu: true,
        inRoleView: true,
        hasTask: true,
        isManaging: true,
      }),
      "close_overlay",
    );

    // 2. Open dropdown menu beats role/task navigation
    assert.equal(
      resolveWorkbenchBackAction({
        hasOpenMenu: true,
        inRoleView: true,
        hasTask: true,
      }),
      "close_menu",
    );

    // 3. Task detail -> role catalog -> picker
    assert.equal(
      resolveWorkbenchBackAction({ inRoleView: true, hasTask: true }),
      "close_task",
    );
    assert.equal(
      resolveWorkbenchBackAction({ inRoleView: true, hasTask: false, hasCatalogSearch: true, trigger: "back" }),
      "close_role",
    );
    assert.equal(
      resolveWorkbenchBackAction({ inRoleView: true, hasTask: false, hasCatalogSearch: true, trigger: "escape" }),
      "clear_search",
    );
    assert.equal(
      resolveWorkbenchBackAction({ inRoleView: true, hasTask: false }),
      "close_role",
    );

    // 4. Picker modal states (managing / preview)
    assert.equal(
      resolveWorkbenchBackAction({ isManaging: true, isPreviewOpen: true }),
      "exit_managing",
    );
    assert.equal(
      resolveWorkbenchBackAction({ isPreviewOpen: true, trigger: "back" }),
      "close_preview",
    );
    assert.equal(
      resolveWorkbenchBackAction({ isPreviewOpen: true, trigger: "escape" }),
      null,
    );

    // 5. Root picker view (any sibling tab) hands control back to parent portal
    assert.equal(resolveWorkbenchBackAction({}), null);
  });

  it("never pushes browser history inside portal iframe and properly unwinds standalone history", () => {
    assert.deepEqual(planHistoryStep({ inPortal: true, historyDepth: 0, action: "push" }), {
      op: "none",
      nextDepth: 0,
    });
    assert.deepEqual(planHistoryStep({ inPortal: true, historyDepth: 3, action: "back" }), {
      op: "none",
      nextDepth: 0,
    });

    // Standalone: push -> push -> back -> back -> deep-link replace
    assert.deepEqual(planHistoryStep({ inPortal: false, historyDepth: 0, action: "push" }), {
      op: "push",
      nextDepth: 1,
    });
    assert.deepEqual(planHistoryStep({ inPortal: false, historyDepth: 1, action: "push" }), {
      op: "push",
      nextDepth: 2,
    });
    assert.deepEqual(planHistoryStep({ inPortal: false, historyDepth: 2, action: "back" }), {
      op: "back",
      nextDepth: 1,
    });
    assert.deepEqual(planHistoryStep({ inPortal: false, historyDepth: 1, action: "back" }), {
      op: "back",
      nextDepth: 0,
    });
    // Deep link (depth=0) uses replaceState instead of forward pushState pollution
    assert.deepEqual(planHistoryStep({ inPortal: false, historyDepth: 0, action: "back" }), {
      op: "replace",
      nextDepth: 0,
    });
  });
});
