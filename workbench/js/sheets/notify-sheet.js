import { esc } from "../core/format.js";
import {
  DEFAULT_BODY_PREFIX,
  MAX_RECIPIENTS_PER_LIST,
  NOTIFY_MODES,
  SMTP_PRESETS,
  createDraftFromServer,
  mergeUniqueEmails,
  normalizeOverride,
  parseEmailInput,
  resolveRoleRouting,
  validateAndBuildNotifyPayload,
} from "../core/notify-model.js";
import { loadCatalog } from "../services/poller.js";
import { api, data } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { closeSvg } from "../ui/icons.js";
import { closeOverlay, openOverlay, registerOverlay, requestCloseOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const ctx = {
  loading: false,
  saving: false,
  testingKey: "",
  sendingDigest: false,
  dirty: false,
  smtpOpen: false,
  focusPid: null,
  draft: null,
  pendingGlobalText: "",
  pendingRoleText: Object.create(null),
};

export function hasUnsavedNotifyChanges(stateObj = ctx) {
  if (!stateObj) return false;
  if (stateObj.dirty) return true;
  if (String(stateObj.pendingGlobalText || "").trim()) return true;
  const roleText = stateObj.pendingRoleText || {};
  return Object.values(roleText).some((v) => String(v || "").trim());
}

function syncNotifyDirtyUi() {
  const badge = $("notifyDirtyBadge");
  if (badge) badge.hidden = !hasUnsavedNotifyChanges();
}

function showErrMsg(msg) {
  const el = $("notifyError");
  if (!el) return;
  el.textContent = msg || "";
  el.hidden = !msg;
}

function getRolesList() {
  return Array.isArray(data.lastRoles) ? data.lastRoles : [];
}

function ensureRoleOverride(pid) {
  if (!ctx.draft.role_overrides[pid]) {
    ctx.draft.role_overrides[pid] = { mode: "inherit", recipients: [] };
  }
  return ctx.draft.role_overrides[pid];
}

function commitEmailDraft(scope, pid = "") {
  const raw = scope === "global" ? ctx.pendingGlobalText : ctx.pendingRoleText[pid] || "";
  if (!raw || !raw.trim()) return { ok: true, added: 0 };

  const parsed = parseEmailInput(raw);
  if (parsed.invalid.length) {
    return { ok: false, error: `邮箱格式无效：${parsed.invalid.join("、")}` };
  }
  if (!parsed.valid.length) return { ok: true, added: 0 };

  if (scope === "global") {
    const merged = mergeUniqueEmails(ctx.draft.recipients, parsed.valid);
    if (merged.length > MAX_RECIPIENTS_PER_LIST) {
      return { ok: false, error: `全局收件邮箱最多配置 ${MAX_RECIPIENTS_PER_LIST} 个` };
    }
    const added = merged.length - ctx.draft.recipients.length;
    ctx.draft.recipients = merged;
    ctx.pendingGlobalText = "";
    ctx.dirty = true;
    return { ok: true, added };
  }

  const ov = ensureRoleOverride(pid);
  const merged = mergeUniqueEmails(ov.recipients, parsed.valid);
  if (merged.length > MAX_RECIPIENTS_PER_LIST) {
    return { ok: false, error: `单个角色最多配置 ${MAX_RECIPIENTS_PER_LIST} 个收件邮箱` };
  }
  const added = merged.length - ov.recipients.length;
  ov.recipients = merged;
  ctx.pendingRoleText[pid] = "";
  ctx.dirty = true;
  return { ok: true, added };
}

function commitAllPendingInputs() {
  const gRes = commitEmailDraft("global");
  if (!gRes.ok) return gRes;
  for (const pid of Object.keys(ctx.pendingRoleText)) {
    const ov = ctx.draft && ctx.draft.role_overrides && ctx.draft.role_overrides[pid];
    if (!ov || (ov.mode !== "append" && ov.mode !== "override")) continue;
    const rRes = commitEmailDraft("role", pid);
    if (!rRes.ok) return rRes;
  }
  return { ok: true };
}

function renderEmailChips(emails, scope, pid = "") {
  if (!emails.length) {
    return '<div class="nt-chip-empty">暂未添加邮箱</div>';
  }
  return (
    '<div class="nt-chips">' +
    emails
      .map(
        (addr) =>
          `<span class="nt-chip"><span class="nt-chip-tx">${esc(addr)}</span>` +
          `<button type="button" class="nt-chip-del" data-nt-del-scope="${esc(scope)}" data-nt-del-pid="${esc(pid)}" data-nt-del-email="${esc(addr)}" aria-label="移除 ${esc(addr)}">${closeSvg(12)}</button></span>`,
      )
      .join("") +
    "</div>"
  );
}

function renderNotifySheet() {
  const body = $("notifyBody");
  const acts = $("notifyActions");
  if (!body || !acts) return;
  syncNotifyDirtyUi();

  if (ctx.loading || !ctx.draft) {
    body.innerHTML = '<div class="nt-loading">正在读取邮件通知配置…</div>';
    acts.innerHTML = "";
    return;
  }

  const d = ctx.draft;
  const roles = getRolesList();
  const customCount = Object.values(d.role_overrides || {}).filter((ov) => ov && ov.mode !== "inherit").length;
  const summaryMeta = d.enabled
    ? `已启用 · 全局 ${d.recipients.length} 个邮箱${customCount ? ` · ${customCount} 个角色单独配置` : ""}`
    : "已关闭 · 打开开关后异常自动邮件告警";

  const sub = $("notifySub");
  if (sub) sub.textContent = summaryMeta;

  const roleCardsHtml = roles.length
    ? roles
        .map((r) => {
          const ov = normalizeOverride(d.role_overrides[r.id]);
          const routing = resolveRoleRouting(d.recipients, ov);
          const showRecips = ov.mode === "append" || ov.mode === "override";
          const isFocused = ctx.focusPid && ctx.focusPid === r.id;
          const testingThis = ctx.testingKey === `role:${r.id}`;
          const modeBtns = NOTIFY_MODES.map(
            (m) =>
              `<button type="button" class="nt-mode-btn${ov.mode === m.key ? " on" : ""}" data-nt-mode-pid="${esc(r.id)}" data-nt-mode="${esc(m.key)}" aria-pressed="${ov.mode === m.key ? "true" : "false"}">${esc(m.label)}</button>`,
          ).join("");
          const pendingVal = ctx.pendingRoleText[r.id] || "";
          const roleRecipBlock = showRecips
            ? `<div class="nt-role-recips">` +
              renderEmailChips(ov.recipients, "role", r.id) +
              `<div class="nt-add-row">` +
              `<input type="text" class="nt-input" data-nt-role-input="${esc(r.id)}" value="${esc(pendingVal)}" placeholder="输入一个或多个邮箱（逗号/空格/分号分隔）" autocomplete="off" />` +
              `<button type="button" class="nt-add-btn" data-nt-role-add="${esc(r.id)}">添加</button>` +
              `</div></div>`
            : "";
          return (
            `<div class="nt-role-card${isFocused ? " is-focus" : ""}" data-nt-role-card="${esc(r.id)}">` +
            `<div class="nt-role-hd">` +
            `<div class="nt-role-id"><span class="nt-role-name">${esc(r.name || r.id.slice(0, 6))}</span>` +
            (r.zone ? `<span class="nt-role-zone">${esc(r.zone)}</span>` : "") +
            `</div>` +
            `<button type="button" class="nt-role-test" data-nt-test-pid="${esc(r.id)}"${ctx.saving || ctx.testingKey ? " disabled" : ""}>${testingThis ? "发送中…" : "发测试"}</button>` +
            `</div>` +
            `<div class="nt-mode-bar" role="group" aria-label="${esc(r.name || r.id)} 通知模式">${modeBtns}</div>` +
            roleRecipBlock +
            `<div class="nt-role-eff nt-tone-${esc(routing.tone)}">${esc(routing.summaryText)}</div>` +
            `</div>`
          );
        })
        .join("")
    : '<div class="nt-empty">暂未发现角色，扫描角色后即可按账号单独设置邮箱。</div>';

  const eventChipsHtml = (d.event_catalog || [])
    .map((ev) => {
      const checked = d.events[ev.key] !== false;
      return (
        `<label class="nt-ev-chip${checked ? " on" : ""}">` +
        `<input type="checkbox" data-nt-event="${esc(ev.key)}"${checked ? " checked" : ""} />` +
        `<span>${esc(ev.label)}</span></label>`
      );
    })
    .join("");

  const presetBtnsHtml = SMTP_PRESETS.map(
    (p) =>
      `<button type="button" class="nt-preset-btn" data-nt-preset="${esc(p.id)}">${esc(p.label)}</button>`,
  ).join("");

  const smtpSummary = d.smtp_host && d.username
    ? `${d.smtp_host}:${d.smtp_port} · ${d.username}${d.password_set ? "（授权码已保存）" : "（待填授权码）"}`
    : "尚未配置发件服务器，点击展开填写";

  body.innerHTML =
    `<div class="nt-master">` +
    `<div class="nt-master-tx"><div class="nt-master-t">启用异常邮件告警</div><div class="nt-master-s">开启后，授权过期、熔断、顶号、跳过、结界卡耗尽或内存异常中断时自动发信并附现场图</div></div>` +
    `<button type="button" class="switch" id="ntEnabledSw" role="switch" aria-checked="${d.enabled ? "true" : "false"}" aria-label="启用异常邮件告警"><span class="pill"></span></button>` +
    `</div>` +

    `<section class="nt-sec">` +
    `<div class="nt-sec-hd"><span>全局默认收件邮箱（支持多个）</span><span class="nt-sec-cnt num">${d.recipients.length}/${MAX_RECIPIENTS_PER_LIST}</span></div>` +
    renderEmailChips(d.recipients, "global", "") +
    `<div class="nt-add-row">` +
    `<input type="text" class="nt-input" id="ntGlobalInput" value="${esc(ctx.pendingGlobalText)}" placeholder="输入收件邮箱，支持逗号 / 分号 / 空格一次添加多个" autocomplete="off" />` +
    `<button type="button" class="nt-add-btn" id="ntGlobalAdd">添加</button>` +
    `</div>` +
    `</section>` +

    `<section class="nt-sec">` +
    `<div class="nt-sec-hd"><span>按账号（角色）单独路由</span><span class="nt-sec-hint">可跟随全局、追加邮箱、独立覆盖或单独静默</span></div>` +
    `<div class="nt-role-list">${roleCardsHtml}</div>` +
    `</section>` +

    `<section class="nt-sec">` +
    `<div class="nt-sec-hd"><span>每日收益汇总日报</span><span class="nt-sec-hint">按北京时间每天定时汇总多号太鼓/斗鱼、库存预警与道馆战报</span></div>` +
    `<div class="nt-digest-row">` +
    `<div class="nt-digest-main">` +
    `<div class="nt-master-t">启用每日定时汇总邮件</div>` +
    `<div class="nt-master-s">每天到达设定时刻自动发往全局收件邮箱（每日最多自动发 1 封）</div>` +
    `</div>` +
    `<button type="button" class="switch" id="ntDailyDigestSw" role="switch" aria-checked="${d.daily_digest_enabled ? "true" : "false"}" aria-label="启用每日定时汇总邮件"><span class="pill"></span></button>` +
    `</div>` +
    `<div class="nt-grid-2 nt-digest-controls">` +
    `<label class="nt-field"><span class="nt-fl">每日发送时间（北京时间）</span><input type="time" class="nt-input" id="ntDailyDigestTime" value="${esc(d.daily_digest_time || "21:30")}" /></label>` +
    `<div class="nt-digest-act-wrap"><button type="button" class="nt-add-btn" id="ntSendDigestBtn"${ctx.saving || Boolean(ctx.testingKey) || ctx.sendingDigest ? " disabled" : ""}>${ctx.sendingDigest ? "发送中…" : ctx.dirty ? "保存并立即发送今日日报" : "立即发送今日日报"}</button></div>` +
    `</div>` +
    `</section>` +

    `<section class="nt-sec">` +
    `<div class="nt-sec-hd"><span>告警类型与防刷屏设置</span></div>` +
    `<div class="nt-ev-list">${eventChipsHtml}</div>` +
    `<div class="nt-grid-2">` +
    `<label class="nt-field"><span class="nt-fl">同类告警冷却（分钟）</span><input type="number" class="nt-input" id="ntCooldownMin" min="0" max="1440" step="1" value="${esc(String(d.cooldown_minutes))}" /></label>` +
    `<label class="nt-field"><span class="nt-fl">正文首行唤醒指令（可选）</span><input type="text" class="nt-input" id="ntBodyPrefix" maxlength="200" value="${esc(d.body_prefix)}" placeholder="${esc(DEFAULT_BODY_PREFIX)}" /></label>` +
    `</div>` +
    `</section>` +

    `<details class="nt-smtp-box" id="ntSmtpDetails"${ctx.smtpOpen ? " open" : ""}>` +
    `<summary class="nt-smtp-sum"><span class="nt-smtp-t">发件 SMTP 服务器</span><span class="nt-smtp-meta">${esc(smtpSummary)}</span></summary>` +
    `<div class="nt-smtp-in">` +
    `<div class="nt-presets"><span class="nt-presets-l">快捷填充：</span>${presetBtnsHtml}</div>` +
    `<div class="nt-grid-2">` +
    `<label class="nt-field"><span class="nt-fl">SMTP 服务器</span><input type="text" class="nt-input" id="ntSmtpHost" value="${esc(d.smtp_host)}" placeholder="例如 smtp.qq.com" autocomplete="off" /></label>` +
    `<label class="nt-field"><span class="nt-fl">端口</span><input type="number" class="nt-input" id="ntSmtpPort" min="1" max="65535" value="${esc(String(d.smtp_port))}" /></label>` +
    `<label class="nt-field"><span class="nt-fl">发件邮箱账号</span><input type="email" class="nt-input" id="ntSmtpUser" value="${esc(d.username)}" placeholder="例如 123456@qq.com" autocomplete="off" /></label>` +
    `<label class="nt-field"><span class="nt-fl">SMTP 授权码 / 密码</span><input type="password" class="nt-input" id="ntSmtpPass" value="${esc(d.password)}" placeholder="${d.password_set ? "已安全保存 · 留空保持不变" : "请输入邮箱 SMTP 授权码"}" autocomplete="new-password" /></label>` +
    `<label class="nt-field"><span class="nt-fl">发件显示名（推荐留空用纯地址）</span><input type="text" class="nt-input" id="ntSenderName" maxlength="64" value="${esc(d.sender_name)}" placeholder="留空则直接使用发件邮箱地址" autocomplete="off" /></label>` +
    `<label class="nt-ssl-check"><input type="checkbox" id="ntUseSsl"${d.use_ssl ? " checked" : ""} /><span>使用 SSL/TLS 加密连接（465 端口推荐开启）</span></label>` +
    `</div>` +
    `</div>` +
    `</details>`;

  const busy = ctx.saving || Boolean(ctx.testingKey) || ctx.sendingDigest;
  const globalTesting = ctx.testingKey === "global";
  acts.innerHTML =
    `<button type="button" class="btn-sub" id="ntTestGlobal"${busy ? " disabled" : ""}>${globalTesting ? "发送中…" : ctx.dirty ? "保存并测全局" : "测试全局发件"}</button>` +
    `<button type="button" class="btn-main" id="ntSaveBtn"${busy ? " disabled" : ""}>${ctx.saving ? "保存中…" : "保存配置"}</button>`;
}

async function persistSettings({ silentToast = false } = {}) {
  showErrMsg("");
  const commitRes = commitAllPendingInputs();
  if (!commitRes.ok) {
    showErrMsg(commitRes.error);
    return false;
  }
  const checked = validateAndBuildNotifyPayload(ctx.draft, getRolesList());
  if (!checked.ok) {
    showErrMsg(checked.error);
    if (checked.error && checked.error.includes("SMTP")) {
      ctx.smtpOpen = true;
      renderNotifySheet();
    }
    return false;
  }
  ctx.saving = true;
  renderNotifySheet();
  try {
    const saved = await api.fetchJSON("/role-catalog/notify", "PUT", checked.payload);
    ctx.draft = createDraftFromServer(saved);
    ctx.dirty = false;
    ctx.pendingGlobalText = "";
    ctx.pendingRoleText = Object.create(null);
    if (!silentToast) {
      toast("邮件通知配置已保存");
    }
    return true;
  } catch (e) {
    showErrMsg((e && e.message) || "保存通知配置失败");
    return false;
  } finally {
    ctx.saving = false;
    renderNotifySheet();
  }
}

async function triggerTestEmail(pid = "") {
  showErrMsg("");
  const hasPending = Boolean(
    ctx.pendingGlobalText.trim() ||
      Object.values(ctx.pendingRoleText).some((v) => String(v || "").trim()),
  );
  if (ctx.dirty || hasPending) {
    const ok = await persistSettings({ silentToast: true });
    if (!ok) return;
  }
  ctx.testingKey = pid ? `role:${pid}` : "global";
  renderNotifySheet();
  try {
    const res = await api.fetchJSON("/role-catalog/notify/test", "POST", { pid: pid || "" });
    const list = Array.isArray(res && res.recipients) ? res.recipients : [];
    toast(`测试邮件已发往 ${list.length} 个邮箱：${list.join("、")}`);
  } catch (e) {
    showErrMsg((e && e.message) || "发送测试邮件失败");
  } finally {
    ctx.testingKey = "";
    renderNotifySheet();
  }
}

async function triggerDailyDigestSend() {
  if (!ctx.draft || ctx.saving || ctx.sendingDigest || ctx.testingKey) return;
  showErrMsg("");
  const hasPending = Boolean(
    ctx.pendingGlobalText.trim() ||
      Object.entries(ctx.pendingRoleText).some(([pid, v]) => {
        const ov = ctx.draft && ctx.draft.role_overrides && ctx.draft.role_overrides[pid];
        return ov && (ov.mode === "append" || ov.mode === "override") && String(v || "").trim();
      }),
  );
  const willSave = Boolean(ctx.dirty || hasPending);
  const pendingGlobal = parseEmailInput(ctx.pendingGlobalText).valid;
  const previewRecips = mergeUniqueEmails(ctx.draft.recipients, pendingGlobal);
  const recipSummary = previewRecips.length
    ? `收件邮箱（${previewRecips.length}）：${previewRecips.join("、")}`
    : "尚未配置全局收件邮箱（发送前请先添加至少 1 个全局邮箱）";

  const confirmed = await confirmDialog({
    title: "立即发送今日收益日报？",
    message: willSave
      ? "当前有未保存的配置修改，确认后将先保存设置，再向全局邮箱发送今日收益汇总日报。"
      : "将立即生成并向全局邮箱发送今日多号收益与道馆汇总日报。",
    detail: recipSummary,
    confirmText: willSave ? "保存并发送" : "立即发送",
    cancelText: "取消",
    tone: "primary",
  });
  if (!confirmed) return;

  if (willSave) {
    const ok = await persistSettings({ silentToast: true });
    if (!ok) return;
  }
  ctx.sendingDigest = true;
  renderNotifySheet();
  try {
    const res = await api.fetchJSON("/role-catalog/notify/daily-digest", "POST", {});
    const list = Array.isArray(res && res.recipients) ? res.recipients : [];
    toast(`今日收益日报已发往 ${list.length} 个邮箱：${list.join("、")}`);
  } catch (e) {
    showErrMsg((e && e.message) || "发送今日日报失败");
  } finally {
    ctx.sendingDigest = false;
    renderNotifySheet();
  }
}

let notifyOpenSeq = 0;

export async function openNotifySheet(focusPid = null) {
  const seq = ++notifyOpenSeq;
  showErrMsg("");
  ctx.focusPid = focusPid || null;
  ctx.loading = true;
  ctx.saving = false;
  ctx.testingKey = "";
  ctx.sendingDigest = false;
  ctx.dirty = false;
  ctx.pendingGlobalText = "";
  ctx.pendingRoleText = Object.create(null);
  renderNotifySheet();
  openOverlay("notifySheet", { initialFocusEl: $("notifyClose") });

  try {
    if (!getRolesList().length) {
      await loadCatalog(false);
    }
    const cfg = await api.fetchJSON("/role-catalog/notify", "GET");
    if (seq !== notifyOpenSeq) return;
    ctx.draft = createDraftFromServer(cfg);
    ctx.smtpOpen = !(ctx.draft.smtp_host && ctx.draft.username && ctx.draft.password_set);
  } catch (e) {
    if (seq !== notifyOpenSeq) return;
    showErrMsg((e && e.message) || "读取通知配置失败，请稍后重试");
    ctx.draft = createDraftFromServer({});
    ctx.smtpOpen = true;
  } finally {
    if (seq !== notifyOpenSeq) return;
    ctx.loading = false;
    renderNotifySheet();
    if (ctx.focusPid) {
      const safePid = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(ctx.focusPid) : ctx.focusPid;
      const card = $("notifyBody") && $("notifyBody").querySelector(`[data-nt-role-card="${safePid}"]`);
      if (card && typeof card.scrollIntoView === "function") {
        card.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
  }
}

export function closeNotifySheet() {
  notifyOpenSeq += 1;
  closeOverlay("notifySheet");
}

function requestCloseNotifySheet() {
  requestCloseOverlay("notifySheet");
}

export function initNotifySheet() {
  registerOverlay("notifySheet", {
    beforeClose() {
      if (ctx.loading || ctx.saving || !hasUnsavedNotifyChanges()) return true;
      return confirmDialog({
        title: "放弃未保存的邮件通知配置？",
        message: "当前对邮件告警与收件人路由的修改尚未保存，关闭后将丢失这些更改。",
        confirmText: "放弃修改",
        cancelText: "继续编辑",
        tone: "danger",
      });
    },
    onClose() {
      notifyOpenSeq += 1;
      ctx.focusPid = null;
      ctx.dirty = false;
      ctx.pendingGlobalText = "";
      ctx.pendingRoleText = Object.create(null);
      syncNotifyDirtyUi();
    },
  });

  const closeBtn = $("notifyClose");
  if (closeBtn) closeBtn.addEventListener("click", requestCloseNotifySheet);

  const body = $("notifyBody");
  if (body) {
    body.addEventListener("click", (e) => {
      if (!ctx.draft || ctx.loading) return;

      if (e.target.closest("#ntEnabledSw")) {
        ctx.draft.enabled = !ctx.draft.enabled;
        ctx.dirty = true;
        renderNotifySheet();
        return;
      }

      if (e.target.closest("#ntDailyDigestSw")) {
        ctx.draft.daily_digest_enabled = !ctx.draft.daily_digest_enabled;
        ctx.dirty = true;
        renderNotifySheet();
        return;
      }

      if (e.target.closest("#ntSendDigestBtn")) {
        triggerDailyDigestSend();
        return;
      }

      if (e.target.closest("#ntGlobalAdd")) {
        const res = commitEmailDraft("global");
        if (!res.ok) showErrMsg(res.error);
        else showErrMsg("");
        renderNotifySheet();
        return;
      }

      const roleAddBtn = e.target.closest("[data-nt-role-add]");
      if (roleAddBtn) {
        const pid = roleAddBtn.getAttribute("data-nt-role-add");
        const res = commitEmailDraft("role", pid);
        if (!res.ok) showErrMsg(res.error);
        else showErrMsg("");
        renderNotifySheet();
        return;
      }

      const delBtn = e.target.closest("[data-nt-del-email]");
      if (delBtn) {
        const scope = delBtn.getAttribute("data-nt-del-scope");
        const pid = delBtn.getAttribute("data-nt-del-pid");
        const email = (delBtn.getAttribute("data-nt-del-email") || "").toLowerCase();
        if (scope === "global") {
          ctx.draft.recipients = ctx.draft.recipients.filter((x) => x.toLowerCase() !== email);
        } else if (pid && ctx.draft.role_overrides[pid]) {
          ctx.draft.role_overrides[pid].recipients = (ctx.draft.role_overrides[pid].recipients || []).filter(
            (x) => x.toLowerCase() !== email,
          );
        }
        ctx.dirty = true;
        showErrMsg("");
        renderNotifySheet();
        return;
      }

      const modeBtn = e.target.closest("[data-nt-mode-pid]");
      if (modeBtn) {
        const pid = modeBtn.getAttribute("data-nt-mode-pid");
        const mode = modeBtn.getAttribute("data-nt-mode");
        const ov = ensureRoleOverride(pid);
        ov.mode = mode;
        // Preserve ov.recipients and pendingRoleText in memory so switching back restores losslessly
        ctx.dirty = true;
        showErrMsg("");
        renderNotifySheet();
        return;
      }

      const testRoleBtn = e.target.closest("[data-nt-test-pid]");
      if (testRoleBtn) {
        const pid = testRoleBtn.getAttribute("data-nt-test-pid");
        triggerTestEmail(pid);
        return;
      }

      const presetBtn = e.target.closest("[data-nt-preset]");
      if (presetBtn) {
        const id = presetBtn.getAttribute("data-nt-preset");
        const p = SMTP_PRESETS.find((x) => x.id === id);
        if (p) {
          ctx.draft.smtp_host = p.host;
          ctx.draft.smtp_port = p.port;
          ctx.draft.use_ssl = p.use_ssl;
          ctx.smtpOpen = true;
          ctx.dirty = true;
          renderNotifySheet();
        }
      }
    });

    body.addEventListener("input", (e) => {
      if (!ctx.draft) return;
      const t = e.target;
      let changed = false;
      if (t.id === "ntGlobalInput") {
        ctx.pendingGlobalText = t.value;
        changed = true;
      } else if (t.hasAttribute("data-nt-role-input")) {
        const pid = t.getAttribute("data-nt-role-input");
        ctx.pendingRoleText[pid] = t.value;
        changed = true;
      } else if (t.id === "ntCooldownMin") {
        ctx.draft.cooldown_minutes = t.value === "" ? 0 : Number(t.value);
        changed = true;
      } else if (t.id === "ntBodyPrefix") {
        ctx.draft.body_prefix = t.value;
        changed = true;
      } else if (t.id === "ntDailyDigestTime") {
        ctx.draft.daily_digest_time = t.value;
        changed = true;
      } else if (t.id === "ntSmtpHost") {
        ctx.draft.smtp_host = t.value;
        changed = true;
      } else if (t.id === "ntSmtpPort") {
        ctx.draft.smtp_port = Number(t.value) || 0;
        changed = true;
      } else if (t.id === "ntSmtpUser") {
        ctx.draft.username = t.value;
        changed = true;
      } else if (t.id === "ntSmtpPass") {
        ctx.draft.password = t.value;
        changed = true;
      } else if (t.id === "ntSenderName") {
        ctx.draft.sender_name = t.value;
        changed = true;
      }
      if (changed) {
        ctx.dirty = true;
        syncNotifyDirtyUi();
      }
    });

    body.addEventListener("change", (e) => {
      if (!ctx.draft) return;
      const t = e.target;
      if (t.hasAttribute("data-nt-event")) {
        const key = t.getAttribute("data-nt-event");
        ctx.draft.events[key] = Boolean(t.checked);
        ctx.dirty = true;
        renderNotifySheet();
        return;
      }
      if (t.id === "ntUseSsl") {
        ctx.draft.use_ssl = Boolean(t.checked);
        ctx.dirty = true;
        syncNotifyDirtyUi();
      }
    });

    body.addEventListener(
      "toggle",
      (e) => {
        if (e.target && e.target.id === "ntSmtpDetails") {
          ctx.smtpOpen = Boolean(e.target.open);
        }
      },
      true,
    );

    body.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const t = e.target;
      if (t.id === "ntGlobalInput") {
        e.preventDefault();
        const res = commitEmailDraft("global");
        if (!res.ok) showErrMsg(res.error);
        else showErrMsg("");
        renderNotifySheet();
      } else if (t.hasAttribute("data-nt-role-input")) {
        e.preventDefault();
        const pid = t.getAttribute("data-nt-role-input");
        const res = commitEmailDraft("role", pid);
        if (!res.ok) showErrMsg(res.error);
        else showErrMsg("");
        renderNotifySheet();
      }
    });
  }

  const acts = $("notifyActions");
  if (acts) {
    acts.addEventListener("click", (e) => {
      if (e.target.closest("#ntSaveBtn")) {
        persistSettings();
      } else if (e.target.closest("#ntTestGlobal")) {
        triggerTestEmail("");
      }
    });
  }
}
