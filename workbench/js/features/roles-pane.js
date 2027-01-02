import { buildDigestView } from "../core/digest-model.js";
import { buildHealthView } from "../core/ops-model.js";
import { cssEscape, esc, roleMetaText } from "../core/format.js";
import { roleQuietHomeHint } from "../core/quiet-model.js";
import { filterRoles, hasNotice, isRoleRestricted } from "../core/selectors.js";
import { saveOrder } from "../services/cache.js";
import { loadCatalog, refreshAll } from "../services/poller.js";
import {
  api,
  data,
  pendingSwitches,
  roleById,
  runtime,
  rvState,
  rvTr,
  state,
} from "../state/store.js";
import { $, $all, setHtml } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import {
  archiveSvg,
  arrowDownSvg,
  arrowUpSvg,
  chevRightSvg,
  gripSvg,
  moonSvg,
  pencilSvg,
  roleCrestSvg,
} from "../ui/icons.js";
import { toast } from "../ui/toast.js";
import { renderCtrlCard, renderStats } from "./ctrl-card.js";
import {
  buildRolePlanHtml,
  buildSystemHealthStripHtml,
  renderProgressPanel,
  renderSideFeed,
} from "./overview-widgets.js";

const switchSeq = Object.create(null);
const archivingPids = new Set();

const callbacks = {
  setTab: () => {},
  syncPaneHeight: () => {},
  openCheckSheet: () => {},
  onRoleViewSync: () => {},
};

export function configureRolesPane(opts) {
  Object.assign(callbacks, opts);
}

export function highlightExceptions() {
  let first = null;
  $all("#rolesCard .role").forEach((el) => {
    const r = roleById(el.getAttribute("data-id"));
    if (hasNotice(r)) {
      if (!first) first = el;
      el.classList.remove("hl");
      void el.offsetWidth;
      el.classList.add("hl");
    }
  });
  if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
}

export function renderDigest() {
  const digestBox = $("digestCard");
  const digestAcc = $("digestAcc");
  if (!digestBox) return;

  const view =
    !state.managing
      ? buildDigestView(
          data.lastBoard && data.lastBoard.digest,
          data.lastRoles,
          data.lastBoard && data.lastBoard.live,
        )
      : null;

  const isOpen = !!(state.digestOpen && view && view.rows.length);
  if (digestAcc) digestAcc.classList.toggle("open", isOpen);

  if (!view || !view.rows.length) {
    setHtml("digest", digestBox, "");
    digestBox.hidden = true;
    return;
  }

  if (!isOpen) {
    // Keep last rendered DOM inside closed accordion for smooth collapse animation
    digestBox.hidden = !digestBox.innerHTML;
    return;
  }

  const renderCell = (pid, c) => {
    const cls = c.running ? "dg-pill st-run" : `dg-pill st-${esc(c.state)}`;
    const sym = c.running
      ? '<span class="dg-run-dot" aria-hidden="true"></span>'
      : `<span class="dg-sym" aria-hidden="true">${esc(c.symbol)}</span>`;
    return `<button type="button" class="${cls}" data-q-open-pid="${esc(pid)}" data-q-open-task="${esc(c.task)}" title="${esc(c.title)}">${sym}<span>${esc(c.label)}</span></button>`;
  };

  const topWarn = view.warns && view.warns.length ? view.warns[0] : null;
  const warnStripHtml = topWarn
    ? `<button type="button" class="dg-warn-strip" data-q-open-pid="${esc(topWarn.pid)}" data-q-open-task="${esc(topWarn.task)}">` +
      `<span class="dg-w-tag">提醒</span>` +
      `<span class="dg-w-txt">${esc(topWarn.roleName)} · ${esc(topWarn.label)}：${esc(topWarn.detail)}</span>` +
      (view.warns.length > 1 ? `<span class="dg-w-more num">+${view.warns.length - 1}</span>` : "") +
      `${chevRightSvg(12)}</button>`
    : "";

  const healthView = buildHealthView(data.lastBoard && data.lastBoard.health_7d);
  const activeTab = state.digestTab === "health" && healthView ? "health" : "digest";

  const segHtml = healthView
    ? `<div class="dg-seg" role="tablist" aria-label="总览视图">` +
      `<button type="button" role="tab" class="dg-seg-btn${activeTab === "digest" ? " on" : ""}" data-digest-tab="digest" aria-selected="${activeTab === "digest" ? "true" : "false"}">任务进度</button>` +
      `<button type="button" role="tab" class="dg-seg-btn${activeTab === "health" ? " on" : ""}" data-digest-tab="health" aria-selected="${activeTab === "health" ? "true" : "false"}">近 7 天统计</button>` +
      `</div>`
    : "";

  const renderHealthBody = () => {
    if (!healthView) return '<div class="hl-empty">暂无近 7 天运行统计</div>';
    const kpis =
      `<div class="hl-kpis">` +
      `<div class="hl-kpi tone-${esc(healthView.rateTone)}"><span class="hl-k">7 天成功率</span><strong class="hl-v num">${healthView.totalRuns ? esc(String(healthView.successRate)) + "%" : "—"}</strong><span class="hl-s num">${healthView.okRuns}/${healthView.totalRuns} 次</span></div>` +
      `<div class="hl-kpi"><span class="hl-k">平均切号</span><strong class="hl-v num">${esc(healthView.avgSwitchLabel)}</strong><span class="hl-s">含登录核验</span></div>` +
      `<div class="hl-kpi"><span class="hl-k">现场截图</span><strong class="hl-v num">${esc(healthView.diagLabel)}</strong><span class="hl-s">可在日志中查看</span></div>` +
      `</div>`;
    const bars = healthView.tasks.length
      ? `<div class="hl-sec-t">耗时分布（近 7 天）</div><div class="hl-bars">` +
        healthView.tasks
          .map(
            (t) =>
              `<div class="hl-bar-row">` +
              `<span class="hl-bar-name">${esc(t.label)}</span>` +
              `<progress class="hl-prog" value="${t.pct}" max="100"></progress>` +
              `<span class="hl-bar-val num">均 ${esc(t.avgLabel)} · ${t.runs}次</span>` +
              `</div>`,
          )
          .join("") +
        `</div>`
      : "";
    const spots = healthView.hotspots.length
      ? `<div class="hl-sec-t">异常热点</div><div class="hl-spots">` +
        healthView.hotspots
          .map(
            (h) =>
              `<div class="hl-spot"><span class="hl-sp-cnt num">${h.count}×</span><span class="hl-sp-t">${esc(h.label)}</span><span class="hl-sp-d">${esc(h.detail)}</span></div>`,
          )
          .join("") +
        `</div>`
      : '<div class="hl-clean">近 7 天无重复异常热点 ✓</div>';
    return `<div class="hl-wrap">${kpis}${bars}${spots}</div>`;
  };

  const dgHtml =
    '<div class="dg-body">' +
    segHtml +
    (activeTab === "health"
      ? renderHealthBody()
      : '<div class="dg-legend"><span class="dg-leg-role">角色</span><span class="dg-leg-grp"><span>今日</span><span class="dg-leg-dot" aria-hidden="true">·</span><span>本周</span></span></div>' +
        view.rows
          .map(
            (row) =>
              `<div class="dg-row${row.enabled ? "" : " paused"}">` +
              `<button type="button" class="dg-role" data-open="${esc(row.pid)}" title="打开 ${esc(row.name)} 配置">${esc(row.name)}</button>` +
              '<div class="dg-pills">' +
              row.dayCells.map((c) => renderCell(row.pid, c)).join("") +
              (row.weekCells.length ? '<span class="dg-sep" aria-hidden="true"></span>' : "") +
              row.weekCells.map((c) => renderCell(row.pid, c)).join("") +
              "</div></div>",
          )
          .join("") +
        warnStripHtml) +
    buildSystemHealthStripHtml() +
    "</div>";

  setHtml("digest", digestBox, dgHtml);
  digestBox.hidden = false;
}

export function renderRoles() {
  $("manageAcc").classList.toggle("open", state.managing);
  $("filterAcc").classList.toggle("open", state.filterRestricted && !state.managing);
  $("binCount").textContent = String(data.lastBin.length);
  const binBtn = $("btnBinToggle");
  binBtn.classList.toggle("open", state.binOpen);
  binBtn.setAttribute("aria-expanded", state.binOpen ? "true" : "false");
  $("binAcc").classList.toggle("open", state.binOpen);
  const binRow = binBtn.closest(".bin-row");
  if (binRow) binRow.hidden = data.lastBin.length === 0 && !state.binOpen && !state.managing;

  if (state.binOpen) {
    const bHtml = data.lastBin.length
      ? data.lastBin
          .map(
            (a) =>
              `<div class="bin-item"><span class="bn">${esc(a.name)}</span><span class="bs">${esc(roleMetaText(a))}</span><span class="sp"></span><button type="button" class="restore" data-restore="${esc(a.id)}">恢复</button></div>`,
          )
          .join("")
      : '<div class="bin-none">回收站是空的</div>';
    setHtml("bin", $("binList"), bHtml);
  }

  renderDigest();

  const filterBar = $("rolesFilterBar");
  if (filterBar) {
    if (data.catalogLoaded && data.lastRoles.length && !state.managing) {
      const cntAll = data.lastRoles.length;
      const cntOn = data.lastRoles.filter((r) => !!r.enabled).length;
      const cntPaused = data.lastRoles.filter((r) => !r.enabled && !r.running).length;
      const cntRes = data.lastRoles.filter((r) => isRoleRestricted(r, data.lastBoard)).length;

      if (state.filterRestricted && state.roleFilter !== "restricted") {
        state.roleFilter = "restricted";
      } else if (!state.filterRestricted && state.roleFilter === "restricted") {
        state.roleFilter = "all";
      }
      if (state.roleFilter === "restricted" && cntRes === 0) {
        state.roleFilter = "all";
        state.filterRestricted = false;
      }

      const showFilter = cntPaused > 0 || cntRes > 0 || state.roleFilter !== "all";
      if (!showFilter) {
        setHtml("rolesFilter", filterBar, "");
        filterBar.hidden = true;
      } else {
        const rfChips = [
          { k: "all", lbl: "全部", cnt: cntAll },
          { k: "on", lbl: "已开启", cnt: cntOn },
        ];
        if (cntPaused > 0 || state.roleFilter === "paused") {
          rfChips.push({ k: "paused", lbl: "已暂停", cnt: cntPaused });
        }
        if (cntRes > 0) rfChips.push({ k: "restricted", lbl: "待核对", cnt: cntRes, warn: true });

        const rfHtml = rfChips
          .map((c) => {
            const cls = "rf-chip" + (c.warn ? " warn" : "") + (state.roleFilter === c.k ? " on" : "");
            return `<button type="button" class="${cls}" data-role-filter="${c.k}">${c.lbl} <span class="rf-cnt num">${c.cnt}</span></button>`;
          })
          .join("");
        setHtml("rolesFilter", filterBar, rfHtml);
        filterBar.hidden = false;
      }
    } else {
      setHtml("rolesFilter", filterBar, "");
      filterBar.hidden = true;
    }
  }

  if (runtime.drag) return;

  const cardBox = $("rolesCard");
  let rHtml = "";
  if (!data.catalogLoaded && !data.lastRoles.length) {
    for (let i = 0; i < 3; i++) {
      rHtml +=
        '<div class="role-skel"><div class="rsk-m"><div class="rsk-t sk-shimmer"></div><div class="rsk-s sk-shimmer"></div></div><div class="rsk-sw sk-shimmer"></div></div>';
    }
    setHtml("roles", cardBox, rHtml);
    return;
  }

  if (!data.lastRoles.length) {
    rHtml =
      `<div class="roles-guide"><p>还没有角色</p><div class="gs">${
        state.managing
          ? "点击上方「扫描识别角色」，识别当前游戏内已有角色"
          : "点右上角「··· → 管理角色排序」，在管理模式里扫描识别并添加当前角色"
      }</div></div>`;
  } else {
    const visible = filterRoles(data.lastRoles, {
      managing: state.managing,
      filterRestricted: state.filterRestricted,
      roleFilter: state.roleFilter,
      board: data.lastBoard,
    });
    if (!visible.length) {
      rHtml = '<div class="roles-none">没有符合筛选的角色</div>';
    } else {
      const totalVisible = visible.length;
      rHtml =
        '<div class="role-labels" aria-hidden="true"><span>角色</span><span>任务计划</span><span>调度</span></div>' +
        visible
          .map((r, idx) => {
            const paused = !r.enabled && !r.running;
            const ncount = r.notice_count || (r.notices ? r.notices.length : 0);

            // WCAG 2.1 AA: interactive pills are sibling <button> elements (never nested inside <button class="role-main">)
            const pills = [];
            let passiveQuiet = null;
            if (!r.running && !r.cooldown) {
              if (r.enabled && r.quiet_until_hm) {
                pills.push(
                  `<button type="button" class="role-pill-btn quiet num" data-quiet-open="${esc(r.id)}" title="当前处于免打扰时段，点击管理">${moonSvg(11)}<span>免打扰<span class="status-line">至 ${esc(r.quiet_until_hm)}</span></span></button>`,
                );
              } else {
                passiveQuiet = roleQuietHomeHint(r, rvTr);
              }
            }
            if (r.auth_expired) {
              pills.push(
                `<button type="button" class="role-pill-btn err" data-reauth="${esc(r.id)}"><span>授权过期<span class="status-line">重新授权</span></span>${chevRightSvg(12)}</button>`,
              );
            } else if (r.problem || ncount > 0) {
              const firstNotice = (r.notices && r.notices[0]) || null;
              const taskLabel =
                (firstNotice && (firstNotice.task_name || firstNotice.task)) || "";
              const isHard = !!r.problem;
              const headText = taskLabel || (isHard ? "已暂停" : "已跳过");
              const subText =
                (isHard ? "待核对" : "已跳过 · 核对") + (ncount > 1 ? ` (+${ncount - 1})` : "");
              pills.push(
                `<button type="button" class="role-pill-btn ${isHard ? "err" : "warn"}" data-check="${esc(r.id)}"><span>${esc(headText)}<span class="status-line">${esc(subText)}</span></span>${chevRightSvg(12)}</button>`,
              );
            }

            const metaStr = roleMetaText(r);
            const quietSep = r.zone ? '<span class="role-sub-sep" aria-hidden="true">·</span>' : "";
            const quietInlineHtml = passiveQuiet
              ? `${quietSep}<span class="role-quiet-inline num" title="${esc(passiveQuiet.title)}">${moonSvg(10)}<span>${esc(passiveQuiet.text)}</span></span>`
              : "";
            const crestIdx = data.lastRoles.indexOf(r);
            const identityHtml =
              `<span class="identity">${roleCrestSvg(crestIdx >= 0 ? crestIdx : idx)}` +
              `<span class="identity-copy"><strong class="nm-txt">${esc(r.name)}</strong>` +
              `<span class="role-subline">` +
              `<span class="meta" title="${esc(metaStr)}">${esc(metaStr)}</span>` +
              `<span class="role-zone">${esc(r.zone || "")}</span>` +
              quietInlineHtml +
              `</span></span></span>`;

            const swPending = !!pendingSwitches[r.id];
            // Place a single primary status action (auth expired, hard stop, L1 skip notice, or active quiet window)
            // directly in the right plan column so every role row stays uniform and aligned.
            const inlineAction =
              !state.managing &&
              pills.length === 1 &&
              (r.auth_expired || r.problem || ncount > 0 || (r.enabled && r.quiet_until_hm))
                ? pills.pop()
                : "";
            const pillsHtml = pills.length
              ? `<div class="role-meta-pills">${pills.join("")}</div>`
              : "";

            return (
              `<article class="role${paused ? " paused" : ""}" data-id="${esc(r.id)}"><div class="row">` +
              `<button type="button" class="handle" data-drag="${esc(r.id)}" aria-label="拖动排序 ${esc(r.name)}">${gripSvg()}</button>` +
              `<div class="role-body${inlineAction ? " with-action" : ""}">` +
              `<button type="button" class="role-main" data-open="${esc(r.id)}"${state.managing ? " disabled" : ""}>${identityHtml}${inlineAction ? "" : buildRolePlanHtml(r)}</button>` +
              inlineAction +
              pillsHtml +
              "</div>" +
              `<span class="role-chev" aria-hidden="true">${chevRightSvg(15)}</span>` +
              '<span class="manage-actions">' +
              `<button type="button" class="move-btn" data-move-up="${esc(r.id)}" aria-label="上移 ${esc(r.name)}" title="上移"${idx === 0 ? " disabled" : ""}>${arrowUpSvg(14)}</button>` +
              `<button type="button" class="move-btn" data-move-down="${esc(r.id)}" aria-label="下移 ${esc(r.name)}" title="下移"${idx === totalVisible - 1 ? " disabled" : ""}>${arrowDownSvg(14)}</button>` +
              `<button type="button" data-rename="${esc(r.id)}" title="改名" aria-label="改名 ${esc(r.name)}">${pencilSvg()}<span>改名</span></button>` +
              `<button type="button" class="arc" data-archive="${esc(r.id)}" aria-label="归档 ${esc(r.name)}"${r.running ? ' disabled title="请等本轮任务结束后再移入回收站"' : archivingPids.has(r.id) ? ' disabled title="正在归档…"' : ' title="归档"'}>${archiveSvg()}<span>归档</span></button>` +
              "</span>" +
              `<span class="switch-zone"><button type="button" class="switch${swPending ? " pending" : ""}" role="switch" aria-checked="${r.enabled ? "true" : "false"}" aria-label="${esc(r.name)}调度开关" data-switch="${esc(r.id)}"${swPending ? " disabled" : ""}><span class="pill"></span></button></span>` +
              "</div></article>"
            );
          })
          .join("");
    }
  }
  setHtml("roles", cardBox, rHtml);
}

export async function toggleSchedule(pid) {
  const r = roleById(pid);
  if (!r || pendingSwitches[pid]) return;
  const prevEnabled = !!r.enabled;
  const want = !prevEnabled;
  if (want && r.problem) {
    toast(`${r.name} 已熔断，请先点核对后再开启调度`);
    callbacks.openCheckSheet(r, false);
    return;
  }

  pendingSwitches[pid] = true;
  const seq = (switchSeq[pid] = (switchSeq[pid] || 0) + 1);
  r.enabled = want;
  if (rvState.role && rvState.role.id === pid) rvState.role.enabled = want ? 1 : 0;

  const escapedPid = cssEscape(pid);
  const cardEl = document.querySelector(`#rolesCard .role[data-id="${escapedPid}"]`);
  const swBtn = cardEl ? cardEl.querySelector(".switch") : null;
  const rvEl = $("roleview");
  const rvSw = rvEl && !rvEl.hidden && rvState.pid === pid ? $("rvRoleSwitch") : null;
  if (cardEl) cardEl.classList.toggle("paused", !want && !r.running);
  [swBtn, rvSw].forEach((b) => {
    if (!b) return;
    b.setAttribute("aria-checked", want ? "true" : "false");
    b.classList.add("pending");
    b.disabled = true;
  });
  renderStats();
  if (rvEl && !rvEl.hidden && rvState.pid === pid) callbacks.onRoleViewSync();

  const settled = new Promise((res) => setTimeout(res, 220));
  try {
    await Promise.all([
      api.fetchJSON(`/rp/${encodeURIComponent(pid)}/schedule`, true, { enabled: want }),
      settled,
    ]);
    if (switchSeq[pid] !== seq) return;

    const picker = $("picker");
    if (picker && !picker.hidden) {
      await refreshAll(false);
    } else {
      const fresh = await api.fetchJSON(`/rp/${encodeURIComponent(pid)}/info`);
      if (rvState.pid === pid) {
        rvState.role = fresh;
        callbacks.onRoleViewSync();
      }
    }
    const updated = roleById(pid);
    if (updated && !!updated.enabled === want) {
      toast(`${want ? "已开启「" : "已暂停「"}${updated.name}」的调度`);
    } else if (updated && updated.problem && want) {
      toast(`${updated.name} 仍有问题未核对，请先核对`);
    } else {
      toast("切换未生效，请刷新后重试");
    }
  } catch (e) {
    if (switchSeq[pid] !== seq) return;
    // Always re-lookup fresh role & DOM elements by pid on rollback (P1 stale-ref fix)
    const freshRole = roleById(pid);
    if (freshRole) freshRole.enabled = prevEnabled;
    if (rvState.role && rvState.role.id === pid) rvState.role.enabled = prevEnabled ? 1 : 0;
    const freshCard = document.querySelector(`#rolesCard .role[data-id="${escapedPid}"]`);
    const freshSw = freshCard ? freshCard.querySelector(".switch") : null;
    const freshRvSw = rvEl && !rvEl.hidden && rvState.pid === pid ? $("rvRoleSwitch") : null;
    if (freshCard) freshCard.classList.toggle("paused", !prevEnabled && !(freshRole && freshRole.running));
    [freshSw, freshRvSw].forEach((b) => {
      if (b) b.setAttribute("aria-checked", prevEnabled ? "true" : "false");
    });
    renderStats();
    toast("切换失败：" + ((e && e.message) || "请稍后重试"));
  } finally {
    if (switchSeq[pid] === seq) {
      delete pendingSwitches[pid];
    }
    const btnNow = document.querySelector(`#rolesCard .role[data-id="${escapedPid}"] .switch`);
    const rvNow = rvEl && !rvEl.hidden && rvState.pid === pid ? $("rvRoleSwitch") : null;
    [btnNow, rvNow].forEach((b) => {
      if (b) {
        b.classList.remove("pending");
        b.disabled = false;
      }
    });
    const picker = $("picker");
    if (picker && !picker.hidden) renderRoles();
    else if (rvState.pid === pid) callbacks.onRoleViewSync();
  }
}

export async function archiveRole(pid) {
  const r = roleById(pid);
  if (!r || archivingPids.has(pid)) return;
  if (r.running) {
    toast("该角色正在执行任务，请等待本轮结束后再归档");
    return;
  }
  const confirmed = await confirmDialog({
    title: `将「${r.name}」移入回收站？`,
    message: "移入回收站后该角色将停止参与调度，并从角色列表隐藏。",
    detail: "可随时在页面底部的「回收站」一键恢复。",
    confirmText: "移入回收站",
    cancelText: "取消",
    tone: "danger",
  });
  if (!confirmed) return;

  archivingPids.add(pid);
  const btnSel = `[data-archive="${cssEscape(pid)}"]`;
  const btn = document.querySelector(btnSel);
  if (btn) btn.disabled = true;
  try {
    await api.fetchJSON(`/role-catalog/${encodeURIComponent(pid)}/manage`, true, {
      action: "archive",
    });
    state.binOpen = true;
    await refreshAll(true);
    toast(`「${r.name}」已移入回收站`, "撤销", () => restoreRole(pid));
  } catch (e) {
    toast((e && e.message) || "移入回收站失败");
  } finally {
    archivingPids.delete(pid);
    const curBtn = document.querySelector(btnSel);
    if (curBtn) {
      const latest = roleById(pid);
      curBtn.disabled = !!(latest && latest.running);
    }
  }
}

export async function restoreRole(pid) {
  try {
    await api.fetchJSON(`/role-catalog/${encodeURIComponent(pid)}/manage`, true, {
      action: "restore",
    });
    await refreshAll(true);
    const restored = roleById(pid);
    toast(
      restored
        ? `已恢复「${restored.name}」，调度保持暂停`
        : "已恢复角色；重新识别到该角色后会显示",
    );
  } catch (e) {
    toast((e && e.message) || "恢复失败");
  }
}

export function moveRoleByDelta(pid, delta) {
  const idx = data.lastRoles.findIndex((r) => r.id === pid);
  if (idx < 0) return;
  const target = idx + delta;
  if (target < 0 || target >= data.lastRoles.length) return;
  const [moved] = data.lastRoles.splice(idx, 1);
  data.lastRoles.splice(target, 0, moved);
  saveOrder(data.lastRoles.map((x) => x.id));
  renderRoles();
  const attr = delta < 0 ? "data-move-up" : "data-move-down";
  const btn = document.querySelector(`[${attr}="${cssEscape(pid)}"]`);
  if (btn && !btn.disabled) btn.focus();
  else {
    const fallbackAttr = delta < 0 ? "data-move-down" : "data-move-up";
    const fb = document.querySelector(`[${fallbackAttr}="${cssEscape(pid)}"]`);
    if (fb) fb.focus();
  }
  toast("排序已保存");
}

export function setManaging(on) {
  state.managing = !!on;
  document.body.classList.toggle("managing", state.managing);
  const ml = $("manageLabel");
  if (ml) ml.textContent = state.managing ? "退出管理排序" : "管理角色排序";
  const bm = $("btnManage");
  if (bm) bm.classList.toggle("done", state.managing);
  const exitBtn = $("btnManageExit");
  if (exitBtn) exitBtn.hidden = !state.managing;
  const toolsWrap = $("toolsMenuWrap");
  if (toolsWrap) toolsWrap.hidden = state.managing;
  if (state.managing) {
    state.binOpen = true;
    callbacks.setTab("roles");
    renderProgressPanel();
    renderSideFeed();
    renderRoles();
    loadCatalog(true).catch(() => {});
  } else {
    renderProgressPanel();
    renderSideFeed();
    renderRoles();
  }
}

function initDragSort() {
  document.addEventListener("pointerdown", (e) => {
    const h = e.target.closest("[data-drag]");
    if (!h || !state.managing) return;
    const card = h.closest(".role");
    if (!card) return;
    const wrap = card.parentElement;
    const cards = $all(".role", wrap);
    if (cards.length < 2) return;
    e.preventDefault();
    try {
      h.setPointerCapture(e.pointerId);
    } catch (_) {}
    runtime.drag = {
      id: h.getAttribute("data-drag"),
      card,
      wrap,
      startY: e.clientY,
      dy: 0,
      tops: cards.map((c) => c.offsetTop),
      heights: cards.map((c) => c.offsetHeight),
      cards,
      from: cards.indexOf(card),
      target: cards.indexOf(card),
    };
    card.classList.add("dragging");
    card.style.position = "relative";
    card.style.transform = "scale(1.015)";
    if (navigator.vibrate) {
      try {
        navigator.vibrate(8);
      } catch (_) {}
    }
  });

  document.addEventListener("pointermove", (e) => {
    const drag = runtime.drag;
    if (!drag) return;
    drag.dy = e.clientY - drag.startY;
    drag.card.style.transform = `translateY(${drag.dy}px) scale(1.015)`;
    const center = drag.tops[drag.from] + drag.heights[drag.from] / 2 + drag.dy;
    let target = drag.from;
    for (let i = 0; i < drag.cards.length; i++) {
      if (i === drag.from) continue;
      const mid = drag.tops[i] + drag.heights[i] / 2;
      if (i < drag.from && center < mid) target = Math.min(target, i);
      if (i > drag.from && center > mid) target = Math.max(target, i);
    }
    drag.target = target;

    const line = $("dropLine");
    const appEl = $("app");
    if (!line || !appEl) return;
    let y = target <= drag.from ? drag.tops[target] : drag.tops[target] + drag.heights[target];
    if (target === drag.from) y = drag.tops[drag.from];

    // Compute relative to .app (the offset parent) — fixes desktop >480px offset bug!
    const wrapRect = drag.wrap.getBoundingClientRect();
    const appRect = appEl.getBoundingClientRect();
    line.style.top = `${wrapRect.top - appRect.top + y - 1}px`;
    line.style.left = `${wrapRect.left - appRect.left + 6}px`;
    line.style.right = "auto";
    line.style.width = `${wrapRect.width - 12}px`;
    line.classList.add("show");
  });

  function finishDrag() {
    const d = runtime.drag;
    if (!d) return;
    runtime.drag = null;
    const line = $("dropLine");
    if (line) line.classList.remove("show");
    d.card.classList.remove("dragging");
    d.card.style.transform = "";
    d.card.style.position = "";

    if (d.target !== d.from) {
      let moved = null;
      for (let i = 0; i < data.lastRoles.length; i++) {
        if (data.lastRoles[i].id === d.id) {
          moved = data.lastRoles.splice(i, 1)[0];
          break;
        }
      }
      if (moved) {
        const ids = d.cards.map((c) => c.getAttribute("data-id"));
        const targetId = ids[d.target];
        let insertAt = data.lastRoles.length;
        for (let j = 0; j < data.lastRoles.length; j++) {
          if (data.lastRoles[j].id === targetId) {
            insertAt = d.target > d.from ? j + 1 : j;
            break;
          }
        }
        data.lastRoles.splice(insertAt, 0, moved);
        saveOrder(data.lastRoles.map((x) => x.id));
        if (navigator.vibrate) {
          try {
            navigator.vibrate(10);
          } catch (_) {}
        }
        toast("排序已保存");
      }
    }
    renderRoles();
  }

  document.addEventListener("pointerup", finishDrag);
  document.addEventListener("pointercancel", finishDrag);
}

export function initRolesPane() {
  const btnManage = $("btnManage");
  if (btnManage) btnManage.addEventListener("click", () => setManaging(!state.managing));
  const btnManageExit = $("btnManageExit");
  if (btnManageExit) btnManageExit.addEventListener("click", () => setManaging(false));
  $("btnManageDone").addEventListener("click", () => setManaging(false));
  $("btnClearFilter").addEventListener("click", () => {
    state.filterRestricted = false;
    state.roleFilter = "all";
    state.statActive = null;
    renderCtrlCard();
    renderRoles();
    callbacks.syncPaneHeight(false);
  });
  $("btnBinToggle").addEventListener("click", () => {
    state.binOpen = !state.binOpen;
    if (state.binOpen && !state.recycleLoaded) loadCatalog(true).catch(() => {});
    else renderRoles();
  });
  initDragSort();
}
