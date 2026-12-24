import { roleMetaText } from "../core/format.js";
import { validateRoleName } from "../core/validators.js";
import { refreshAll } from "../services/poller.js";
import { api, roleById } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

let renamePid = null;

export function openRenameModal(pid) {
  const r = roleById(pid);
  if (!r) return;
  renamePid = pid;
  $("renameWhich").textContent = roleMetaText(r);
  const inp = $("renameInput");
  inp.value = r.manual_name != null ? r.manual_name : r.name;
  $("renameOcr").textContent = "游戏识别名：" + (r.recognized_name || r.name);
  $("renameError").textContent = "";
  openOverlay("renameModal", {
    initialFocusEl: inp,
    onAfterShow() {
      inp.select();
    },
  });
}

export function closeRenameModal() {
  renamePid = null;
  closeOverlay("renameModal");
}

export function initRenameModal() {
  registerOverlay("renameModal", {
    onClose() {
      renamePid = null;
    },
  });

  $("btnUseOcr").addEventListener("click", () => {
    const inp = $("renameInput");
    inp.value = "";
    inp.focus();
  });

  $("renameCancel").addEventListener("click", closeRenameModal);

  $("renameSave").addEventListener("click", async () => {
    if (!renamePid) return;
    const pid = renamePid;
    const check = validateRoleName($("renameInput").value);
    if (!check.ok) {
      $("renameError").textContent = check.err;
      return;
    }
    $("renameSave").disabled = true;
    $("renameError").textContent = "";
    try {
      await api.fetchJSON(
        `/role-catalog/${encodeURIComponent(pid)}/manage`,
        true,
        { action: "rename", name: check.value },
      );
      closeRenameModal();
      await refreshAll(false);
      toast(
        check.value
          ? `已改名为「${check.value}」· 已同步云端`
          : "已恢复使用游戏识别名",
      );
    } catch (e) {
      $("renameError").textContent = e.message || "保存失败";
    } finally {
      $("renameSave").disabled = false;
    }
  });

  $("renameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("renameSave").click();
  });
}
