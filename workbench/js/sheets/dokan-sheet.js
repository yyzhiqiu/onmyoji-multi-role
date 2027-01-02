import {
  buildDokanReportView,
  compareDokanDays,
  formatCompactGold,
  formatSignedDelta,
} from "../core/dokan-report-model.js";
import { esc } from "../core/format.js";
import { api, data } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { openShotGallery } from "./check-sheet.js";

const ctx = {
  loading: false,
  error: "",
  report: null,
  filterDate: "",
  filterPid: "",
  compareMode: false,
  compareDateA: "",
  compareDateB: "",
};

let dokanOpenSeq = 0;

function showDokanErr(msg) {
  const el = $("dokanError");
  if (!el) return;
  el.textContent = msg || "";
  el.hidden = !msg;
}

function buildShotGalleryList(round, pid) {
  const list = [];
  for (const shot of round.timeline || []) {
    let url = "";
    if (shot.mode === "archive" && shot.archiveFile) {
      url = api.dokanShotUrl(shot.archiveFile);
    } else if (shot.mode === "diag" && shot.diagTask && pid) {
      url = api.diagShotUrl(pid, shot.diagTask);
    }
    if (!url) continue;
    list.push({
      url,
      label: `R${round.round} ${round.guildName} · ${shot.label}`,
      stamp: round.at ? round.at.slice(5, 16) : "",
    });
  }
  return list;
}

function renderComparePanel(view) {
  if (!ctx.compareMode) return "";
  const dates = view.dates || [];
  if (dates.length < 2) {
    return (
      '<div class="dk-compare-card">' +
      '<div class="dk-compare-hd">两天 / 两场收益对比</div>' +
      '<p class="dk-compare-hint">当前记录不足 2 天，已为你突出展示每日各角色两场道馆的横向差值。</p>' +
      "</div>"
    );
  }
  const dA = ctx.compareDateA && dates.includes(ctx.compareDateA) ? ctx.compareDateA : dates[0];
  const dB =
    ctx.compareDateB && dates.includes(ctx.compareDateB) && ctx.compareDateB !== dA
      ? ctx.compareDateB
      : dates.find((d) => d !== dA) || dates[1];
  ctx.compareDateA = dA;
  ctx.compareDateB = dB;
  const diff = compareDokanDays(ctx.report, dA, dB, ctx.filterPid);
  if (!diff) return "";

  const opts = (selected) =>
    dates
      .map((d) => `<option value="${esc(d)}"${d === selected ? " selected" : ""}>${esc(d)}</option>`)
      .join("");

  return (
    `<div class="dk-compare-card">` +
    `<div class="dk-compare-hd">` +
    `<span>两天收益对比</span>` +
    `<div class="dk-compare-pick">` +
    `<select id="dkCmpDateA" aria-label="对比日期 A">${opts(dA)}</select>` +
    `<span>对比</span>` +
    `<select id="dkCmpDateB" aria-label="对比日期 B">${opts(dB)}</select>` +
    `</div>` +
    `</div>` +
    `<div class="dk-compare-grid">` +
    `<div class="dk-cmp-item"><span>场次差</span><strong class="num">${esc(formatSignedDelta(diff.roundsDelta, " 场"))}</strong></div>` +
    `<div class="dk-cmp-item"><span>均赏金差</span><strong class="num">${esc(formatSignedDelta(diff.avgBountyDeltaWan, " 万"))}</strong></div>` +
    `<div class="dk-cmp-item"><span>勋章差</span><strong class="num">${esc(formatSignedDelta(diff.medalsDelta))}</strong></div>` +
    `<div class="dk-cmp-item"><span>金币差</span><strong class="num">${esc(diff.goldDelta >= 0 ? "+" : "-")}${esc(formatCompactGold(Math.abs(diff.goldDelta)))}</strong></div>` +
    `</div>` +
    `</div>`
  );
}

function renderDokanSheet() {
  const body = $("dokanBody");
  if (!body) return;
  showDokanErr(ctx.error);

  if (ctx.loading && !ctx.report) {
    body.innerHTML = '<div class="dk-loading">正在读取道馆战报与截图时间轴…</div>';
    return;
  }

  const view = buildDokanReportView(ctx.report, {
    date: ctx.filterDate,
    pid: ctx.filterPid,
  });

  const dateOpts = [
    '<option value="">全部日期 (近14天)</option>',
    ...view.dates.map(
      (d) => `<option value="${esc(d)}"${d === ctx.filterDate ? " selected" : ""}>${esc(d)}</option>`,
    ),
  ].join("");

  const roleCatalog = view.roles.length ? view.roles : data.lastRoles || [];
  const roleOpts = [
    '<option value="">全部角色</option>',
    ...roleCatalog.map(
      (r) =>
        `<option value="${esc(r.id)}"${r.id === ctx.filterPid ? " selected" : ""}>${esc(r.name || r.id.slice(0, 6))}${r.zone ? ` · ${esc(r.zone)}` : ""}</option>`,
    ),
  ].join("");

  const sm = view.summary;
  const kpiHtml =
    `<div class="dk-kpis">` +
    `<div class="dk-kpi"><span>战报场次</span><strong class="num">${sm.totalRounds} 场 / ${sm.totalDays} 天</strong></div>` +
    `<div class="dk-kpi"><span>10分大退命中率</span><strong class="num dk-tone-${sm.hitRateText === "—" ? "muted" : "ok"}">${esc(sm.hitRateText)}</strong><small class="num">${sm.hitCount}命中 · ${sm.missCount}续打</small></div>` +
    `<div class="dk-kpi"><span>场均赏金</span><strong class="num">${esc(String(sm.avgBountyWan))} 万</strong></div>` +
    `<div class="dk-kpi"><span>累计勋章 / 金币</span><strong class="num">+${sm.totalMedals} / +${esc(formatCompactGold(sm.totalGold))}</strong></div>` +
    `</div>`;

  const toolbarHtml =
    `<div class="dk-toolbar">` +
    `<select class="dk-select" id="dkDateSelect" aria-label="按日期筛选">${dateOpts}</select>` +
    `<select class="dk-select" id="dkRoleSelect" aria-label="按角色筛选">${roleOpts}</select>` +
    `<button type="button" class="dk-cmp-btn${ctx.compareMode ? " on" : ""}" id="dkCompareBtn" aria-pressed="${ctx.compareMode ? "true" : "false"}">对比两场/两天收益</button>` +
    `</div>`;

  const compareHtml = renderComparePanel(view);

  let daysHtml = "";
  if (!view.days.length) {
    daysHtml = '<div class="dk-empty">暂无符合条件的道馆战报记录。</div>';
  } else {
    daysHtml = view.days
      .map((day) => {
        const rolesHtml = day.roles
          .map((role) => {
            const roundsHtml = role.rounds
              .map((rd, rIdx) => {
                const shots = buildShotGalleryList(rd, role.pid);
                const shotBtnsHtml = rd.timeline.length
                  ? '<div class="dk-timeline">' +
                    rd.timeline
                      .map((shot, sIdx) => {
                        const clickable = shot.mode === "archive" || shot.mode === "diag";
                        if (!clickable) {
                          return `<span class="dk-shot-chip disabled">${esc(shot.label)}</span>`;
                        }
                        const galleryIdx = shots.findIndex((x) =>
                          shot.mode === "archive"
                            ? x.url.includes(encodeURIComponent(shot.archiveFile))
                            : x.url.includes(encodeURIComponent(shot.diagTask)),
                        );
                        return `<button type="button" class="dk-shot-chip" data-dk-shot-pid="${esc(role.pid)}" data-dk-day="${esc(day.date)}" data-dk-ridx="${rIdx}" data-dk-sidx="${Math.max(0, galleryIdx >= 0 ? galleryIdx : sIdx)}">${esc(shot.label)}</button>`;
                      })
                      .join("") +
                    "</div>"
                  : '<div class="dk-timeline-empty">暂无阶段截图</div>';

                const hlHtml = rd.highlights.length
                  ? `<div class="dk-hl-row">${rd.highlights
                      .slice(0, 4)
                      .map((h) => `<span class="dk-hl-tag">${esc(h)}</span>`)
                      .join("")}</div>`
                  : "";

                return (
                  `<article class="dk-round-card">` +
                  `<div class="dk-round-hd">` +
                  `<span class="dk-round-num num">R${rd.round}</span>` +
                  `<strong class="dk-guild-name">${esc(rd.guildName)}</strong>` +
                  `<span class="dk-fc-badge dk-tone-${esc(rd.fcBadge.tone)}" title="${esc(rd.fcBadge.detail)}">${esc(rd.fcBadge.text)}</span>` +
                  `</div>` +
                  `<div class="dk-round-meta num">` +
                  `<span>赏金 ${rd.bountyWan !== null && rd.bountyWan !== undefined ? esc(String(rd.bountyWan)) + "万" : "—"}</span>` +
                  `<span>防守 ${rd.defensePeople !== null && rd.defensePeople !== undefined ? esc(String(rd.defensePeople)) + "人" : "—"}</span>` +
                  `<span>消耗 ${rd.challengeCostWan !== null && rd.challengeCostWan !== undefined ? esc(String(rd.challengeCostWan)) + "万" : "—"}</span>` +
                  `<span>勋章 +${rd.medals}</span>` +
                  `<span>金币 +${esc(formatCompactGold(rd.gold))}</span>` +
                  `</div>` +
                  (rd.fcBadge.detail ? `<div class="dk-fc-note">${esc(rd.fcBadge.detail)}</div>` : "") +
                  hlHtml +
                  shotBtnsHtml +
                  `</article>`
                );
              })
              .join("");

            const diffHtml =
              role.roundDiff && (ctx.compareMode || role.rounds.length >= 2)
                ? `<div class="dk-round-diff${ctx.compareMode ? " highlight" : ""}">` +
                  `<span>两场对比 (${esc(role.roundDiff.guild_a || "R1")} → ${esc(role.roundDiff.guild_b || "R2")})：</span>` +
                  `<span class="num">赏金 ${esc(formatSignedDelta(role.roundDiff.bounty_delta_wan, "万"))}</span>` +
                  `<span class="num">防守 ${esc(formatSignedDelta(role.roundDiff.defense_people_delta, "人"))}</span>` +
                  `<span class="num">勋章 ${esc(formatSignedDelta(role.roundDiff.medals_delta))}</span>` +
                  `<span class="num">金币 ${esc(role.roundDiff.gold_delta >= 0 ? "+" : "-")}${esc(formatCompactGold(Math.abs(role.roundDiff.gold_delta || 0)))}</span>` +
                  `</div>`
                : "";

            return (
              `<div class="dk-role-block">` +
              `<div class="dk-role-hd">` +
              `<div class="dk-role-id"><strong>${esc(role.roleName)}</strong>` +
              (role.zone ? `<span class="dk-role-zone">${esc(role.zone)}</span>` : "") +
              `</div>` +
              `<div class="dk-role-day-sum num">当日 ${role.dayTotals.roundCount}场 · 赏金 ${role.dayTotals.bountyWan}万 · 勋章 +${role.dayTotals.medals} · 命中 ${esc(role.dayTotals.hitRateText)}</div>` +
              `</div>` +
              `<div class="dk-rounds-grid">${roundsHtml}</div>` +
              diffHtml +
              `</div>`
            );
          })
          .join("");

        return (
          `<section class="dk-day-sec">` +
          `<div class="dk-day-hd"><span class="dk-day-date num">${esc(day.date)}</span><span class="dk-day-cnt">${day.roles.length} 个角色</span></div>` +
          rolesHtml +
          `</section>`
        );
      })
      .join("");
  }

  body.innerHTML = toolbarHtml + kpiHtml + compareHtml + daysHtml;
}

async function fetchDokanReport() {
  const seq = ++dokanOpenSeq;
  ctx.loading = true;
  ctx.error = "";
  renderDokanSheet();
  try {
    const res = await api.fetchJSON("/role-catalog/dokan-report?days=14", "GET");
    if (seq !== dokanOpenSeq) return;
    ctx.report = res;
  } catch (e) {
    if (seq !== dokanOpenSeq) return;
    ctx.error = (e && e.message) || "读取道馆战报失败，请稍后重试";
  } finally {
    if (seq !== dokanOpenSeq) return;
    ctx.loading = false;
    renderDokanSheet();
  }
}

export async function openDokanSheet(opts = {}) {
  ctx.filterDate = typeof opts.date === "string" ? opts.date : "";
  ctx.filterPid = typeof opts.pid === "string" ? opts.pid : "";
  ctx.compareMode = Boolean(opts.compare);
  openOverlay("dokanSheet", { initialFocusEl: $("dokanClose") });
  await fetchDokanReport();
}

export function closeDokanSheet() {
  dokanOpenSeq += 1;
  closeOverlay("dokanSheet");
}

export function initDokanSheet() {
  registerOverlay("dokanSheet", {
    onClose() {
      ctx.error = "";
    },
  });

  const closeBtn = $("dokanClose");
  if (closeBtn) closeBtn.addEventListener("click", closeDokanSheet);

  const refreshBtn = $("dokanRefresh");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      fetchDokanReport();
    });
  }

  const body = $("dokanBody");
  if (body) {
    body.addEventListener("change", (e) => {
      const t = e.target;
      if (t.id === "dkDateSelect") {
        ctx.filterDate = t.value || "";
        renderDokanSheet();
      } else if (t.id === "dkRoleSelect") {
        ctx.filterPid = t.value || "";
        renderDokanSheet();
      } else if (t.id === "dkCmpDateA") {
        ctx.compareDateA = t.value || "";
        renderDokanSheet();
      } else if (t.id === "dkCmpDateB") {
        ctx.compareDateB = t.value || "";
        renderDokanSheet();
      }
    });

    body.addEventListener("click", (e) => {
      if (e.target.closest("#dkCompareBtn")) {
        ctx.compareMode = !ctx.compareMode;
        renderDokanSheet();
        return;
      }

      const shotBtn = e.target.closest("[data-dk-shot-pid]");
      if (shotBtn) {
        const pid = shotBtn.getAttribute("data-dk-shot-pid") || "";
        const dayStr = shotBtn.getAttribute("data-dk-day") || "";
        const rIdx = Number(shotBtn.getAttribute("data-dk-ridx")) || 0;
        const sIdx = Number(shotBtn.getAttribute("data-dk-sidx")) || 0;
        const view = buildDokanReportView(ctx.report, { date: ctx.filterDate, pid: ctx.filterPid });
        const dayObj = view.days.find((d) => d.date === dayStr);
        const roleObj = dayObj && dayObj.roles.find((r) => r.pid === pid);
        const roundObj = roleObj && roleObj.rounds[rIdx];
        if (!roundObj) return;
        const shots = buildShotGalleryList(roundObj, pid);
        if (shots.length) {
          openShotGallery(shots, sIdx);
        }
      }
    });
  }
}
