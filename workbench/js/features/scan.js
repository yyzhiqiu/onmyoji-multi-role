import { fmtElapsed } from "../core/format.js";
import { loadCatalog } from "../services/poller.js";
import { api, state } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { toast } from "../ui/toast.js";

let scanTimer = null;
let scanStartAt = 0;
let scanPolling = false;
let scanDismissed = false;

function updateScanBar() {
  const el = $("scanText");
  if (!el) return;
  const sec = scanStartAt ? Math.max(0, Math.floor((Date.now() - scanStartAt) / 1000)) : 0;
  el.textContent = `正在识别游戏角色 ${fmtElapsed(sec)}（最长约 6 分钟）· 可正常浏览`;
}

export function stopScanUi() {
  clearInterval(scanTimer);
  scanTimer = null;
  scanPolling = false;
  scanStartAt = 0;
  const acc = $("scanAcc");
  const btn = $("btnScanManage");
  if (acc) acc.classList.remove("open");
  if (btn) btn.disabled = false;
}

export function syncScanFromText(scanTxt) {
  const active = typeof scanTxt === "string" && scanTxt.indexOf("正在") === 0;
  if (active) {
    if (!scanStartAt) scanStartAt = Date.now();
    if (!scanTimer) scanTimer = setInterval(updateScanBar, 1000);
    updateScanBar();
    const acc = $("scanAcc");
    const btn = $("btnScanManage");
    if (acc) acc.classList.toggle("open", !scanDismissed);
    if (btn) btn.disabled = true;
    if (!scanPolling) pollScanLoop();
  } else if (scanTimer || scanPolling) {
    stopScanUi();
    scanDismissed = false;
  }
}

async function pollScanLoop() {
  if (scanPolling) return;
  scanPolling = true;
  let completedMsg = "";
  let timedOut = true;
  try {
    for (let i = 0; i < 180; i++) {
      await new Promise((res) => setTimeout(res, 2000));
      if (state.authExpired) {
        timedOut = false;
        return;
      }
      const catalog = await loadCatalog(false);
      if (!catalog || !catalog.scan || catalog.scan.indexOf("正在") !== 0) {
        completedMsg = (catalog && catalog.scan) || "识别完成";
        timedOut = false;
        return;
      }
    }
  } catch (err) {
    timedOut = false;
    if (!err || !err.isAuthExpired) {
      toast((err && err.message) || "角色识别状态查询中断，请稍后刷新查看");
    }
  } finally {
    // Always stop timer & restore UI on completion, error, or timeout (P1 leak fix)
    stopScanUi();
    scanDismissed = false;
    if (completedMsg) {
      toast(completedMsg);
    } else if (timedOut) {
      toast("识别等待超时，请稍后下拉刷新查看最新结果");
    }
  }
}

async function startScan() {
  if (scanPolling) return;
  const confirmed = await confirmDialog({
    title: "开始扫描识别游戏角色？",
    message: "系统将依次切换并识别游戏内角色，最长可能需要约 6 分钟。",
    detail: "扫描期间可正常浏览工作台，或点击「后台运行」收起进度条。",
    confirmText: "开始扫描",
    cancelText: "取消",
    tone: "primary",
  });
  if (!confirmed) return;

  scanDismissed = false;
  const btn = $("btnScanManage");
  if (btn) btn.disabled = true;
  scanStartAt = Date.now();
  if (!scanTimer) scanTimer = setInterval(updateScanBar, 1000);
  updateScanBar();
  const acc = $("scanAcc");
  if (acc) {
    acc.classList.add("open");
    acc.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  try {
    await api.fetchJSON("/role-catalog/scan", true);
    pollScanLoop();
  } catch (e) {
    stopScanUi();
    toast((e && e.message) || "启动角色识别失败");
  }
}

export function initScan() {
  const btn = $("btnScanManage");
  if (btn) btn.addEventListener("click", startScan);
  const hideBtn = $("scanHide");
  if (hideBtn) {
    hideBtn.addEventListener("click", () => {
      scanDismissed = true;
      const acc = $("scanAcc");
      if (acc) acc.classList.remove("open");
      toast("识别仍在后台进行，稍后下拉刷新查看结果");
    });
  }
}
