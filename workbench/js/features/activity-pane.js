import { esc, hm } from "../core/format.js";
import { findDiagnosticShots } from "../core/ops-model.js";
import { loadBoard } from "../services/poller.js";
import { api, boardRoleName, data, state } from "../state/store.js";
import { $, $all, setHtml } from "../ui/dom.js";

export function closeFilterMenu(restoreFocus = false) {
  const menu = $("filterMenu");
  const btn = $("roleFilterBtn");
  if (menu) menu.classList.remove("show");
  if (btn) {
    btn.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    if (restoreFocus) btn.focus();
  }
}

export function renderActivity() {
  const d = data.lastBoard;
  const opts = [{ pid: "all", label: "全部角色" }];
  const seen = Object.create(null);
  if (d && d.roles) {
    Object.keys(d.roles).forEach((pid) => {
      seen[pid] = true;
      opts.push({ pid, label: `${d.roles[pid].zone} · ${d.roles[pid].name}` });
    });
  }
  data.lastRoles.forEach((r) => {
    if (!seen[r.id]) {
      seen[r.id] = true;
      opts.push({ pid: r.id, label: `${r.zone} · ${r.name}` });
    }
  });
  if (state.actRole !== "all" && !seen[state.actRole]) state.actRole = "all";

  let curLabel = "全部角色";
  for (let i = 0; i < opts.length; i++) {
    if (opts[i].pid === state.actRole) {
      curLabel = opts[i].label;
      break;
    }
  }
  $("roleFilterLabel").textContent = curLabel;
  $("abnToggle").classList.toggle("on", state.actAbn);
  $("abnToggle").setAttribute("aria-pressed", state.actAbn ? "true" : "false");

  const menu = $("filterMenu");
  const menuKey = JSON.stringify(opts);
  if (menu.dataset.keys !== menuKey) {
    menu.dataset.keys = menuKey;
    menu.innerHTML = opts
      .map(
        (o) =>
          `<button type="button" role="menuitemradio" aria-checked="${state.actRole === o.pid ? "true" : "false"}" data-frole="${esc(o.pid)}" class="${state.actRole === o.pid ? "on" : ""}">${esc(o.label)}</button>`,
      )
      .join("");
  } else {
    $all("button", menu).forEach((b) => {
      const on = b.getAttribute("data-frole") === state.actRole;
      b.classList.toggle("on", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    });
  }

  const card = $("actCard");
  card.classList.toggle("loading", data.actFiltering);
  if (!d) {
    setHtml("act", card, '<div class="skel"><i class="sk-shimmer"></i><i class="sk-shimmer"></i></div>');
    return;
  }

  const logs = Array.isArray(d.logs) ? d.logs : [];
  const show = logs.slice(0, state.actShown);
  let aHtml = "";
  if (!show.length) {
    aHtml = '<div class="act-none">没有符合条件的动态</div>';
  } else {
    const rows = show
      .map((e, idx) => {
        const isErr = e.level === "异常";
        const isWarn = e.level === "提醒";
        const isRun = e.phase === "执行任务";
        const a2Cls = "a2" + (isErr ? " err" : isWarn ? " abn" : "");
        const dotCls = "act-dot" + (isErr ? " err" : isWarn ? " warn" : isRun ? " run" : "");
        const chipCls = "chip" + (isErr ? " err" : isWarn ? " warn" : isRun ? " run" : "");
        const isDokan = e.task === "Dokan";
        const shots = (isErr || isWarn || isDokan) ? findDiagnosticShots(d.diagnostics, e.pid, e.task) : [];
        const isRewardShot = isDokan && !isErr && !isWarn;
        let shotBtn = "";
        if (shots.length > 1) {
          shotBtn = `<button type="button" class="act-shot-pill" data-open-shot-gallery="${esc(e.pid)}:${esc(e.task)}" title="查看全部 ${shots.length} 张道馆过程与收益截图">${isRewardShot ? `道馆图集(${shots.length})` : `现场图集(${shots.length})`}</button>`;
        } else if (shots.length === 1) {
          const s0 = shots[0];
          shotBtn = `<button type="button" class="act-shot-pill" data-open-shot-url="${esc(api.diagShotUrl(e.pid, s0.task, s0.at))}" title="${isRewardShot ? "查看道馆收益/结算截图" : "查看保存的异常现场截图"}">${isRewardShot ? "收益图" : "现场图"}</button>`;
        }
        const rowTone = isErr ? " is-err" : isWarn ? " is-warn" : "";
        return (
          `<div class="act-row${rowTone}">` +
          `<button type="button" class="act" data-act="${idx}">` +
          `<span class="act-rail"><span class="tm num">${hm(e.at)}</span><span class="${dotCls}"></span></span>` +
          `<span class="mid"><span class="task">${esc(e.task_name || e.task)}</span><span class="${a2Cls}">${esc(`${boardRoleName(d, e.pid, false)} · ${e.detail}`)}</span></span>` +
          `<span class="${chipCls}">${esc(e.phase)}</span></button>` +
          shotBtn +
          `</div>`
        );
      })
      .join("");
    let more = "";
    if (logs.length > state.actShown) {
      more = `<button type="button" class="more-btn actMore">加载更多（其余 ${logs.length - state.actShown} 条）</button>`;
    } else if (logs.length > 8) {
      more = `<div class="more-btn">已显示全部 ${logs.length} 条</div>`;
    }
    aHtml = rows + more;
  }
  setHtml("act", card, aHtml);
}

export function initActivityPane() {
  const btn = $("roleFilterBtn");
  const menu = $("filterMenu");

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const willShow = !menu.classList.contains("show");
    menu.classList.toggle("show", willShow);
    btn.classList.toggle("open", willShow);
    btn.setAttribute("aria-expanded", willShow ? "true" : "false");
    if (willShow) {
      const active = menu.querySelector("button.on") || menu.querySelector("button");
      if (active) active.focus();
    }
  });

  // WAI-ARIA dropdown menu keyboard navigation
  menu.addEventListener("keydown", (e) => {
    const items = $all("button", menu);
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(idx + 1 + items.length) % items.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(idx - 1 + items.length) % items.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeFilterMenu(true);
    }
  });

  $("abnToggle").addEventListener("click", () => {
    state.actAbn = !state.actAbn;
    state.actShown = 8;
    data.actFiltering = true;
    renderActivity();
    loadBoard();
  });
}
