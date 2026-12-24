import { fmtCountdown, fmtPlanTime, hm, parseShanghaiSec } from "./format.js";

export function sortRolesByOrder(list, orderIds) {
  const order = Array.isArray(orderIds) ? orderIds : [];
  const rank = Object.create(null);
  for (let i = 0; i < order.length; i++) rank[order[i]] = i;
  return (Array.isArray(list) ? list : []).slice().sort((a, b) => {
    const ra = Object.prototype.hasOwnProperty.call(rank, a.id) ? rank[a.id] : 1e9;
    const rb = Object.prototype.hasOwnProperty.call(rank, b.id) ? rank[b.id] : 1e9;
    return ra - rb;
  });
}

export function hasNotice(r) {
  return !!(
    r &&
    (r.problem ||
      r.auth_expired ||
      (r.notice_count || 0) > 0 ||
      (Array.isArray(r.notices) && r.notices.length))
  );
}

/**
 * Always resolves from roles catalog first; only falls back to activeRole
 * when activeRole.id === pid so stale roleview state never leaks into sheets.
 */
export function resolveRoleById(pid, roles, activeRole) {
  if (!pid) return null;
  if (Array.isArray(roles)) {
    for (let i = 0; i < roles.length; i++) {
      if (roles[i] && roles[i].id === pid) return roles[i];
    }
  }
  if (activeRole && activeRole.id === pid) return activeRole;
  return null;
}

export function boardRoleInfo(board, pid, roles, activeRole) {
  if (board && board.roles && board.roles[pid]) return board.roles[pid];
  const r = resolveRoleById(pid, roles, activeRole);
  if (r) return { name: r.name, zone: r.zone };
  return null;
}

export function boardRoleName(board, pid, withZone, roles, activeRole) {
  const info = boardRoleInfo(board, pid, roles, activeRole);
  if (!info) return "已移除的角色";
  return withZone ? `${info.zone} · ${info.name}` : info.name;
}

export function isRoleRestricted(role, board) {
  if (!role) return false;
  if (hasNotice(role)) return true;
  return !!(
    board &&
    Array.isArray(board.blocked) &&
    board.blocked.some((b) => b.pid === role.id)
  );
}

export function restrictedCount(roles, board) {
  const seen = Object.create(null);
  (roles || []).forEach((r) => {
    if (hasNotice(r)) seen[r.id] = true;
  });
  if (board && Array.isArray(board.blocked)) {
    board.blocked.forEach((b) => {
      if (b && b.pid) seen[b.pid] = true;
    });
  }
  return Object.keys(seen).length;
}

export function alertRoles(roles) {
  const hard = [];
  const soft = [];
  (roles || []).forEach((r) => {
    if (r.auth_expired || r.problem) hard.push(r);
    else if ((r.notice_count || 0) > 0 || (r.notices && r.notices.length)) soft.push(r);
  });
  return hard.concat(soft);
}

export function nextItem(board) {
  if (!board) return null;
  let head = null;
  if (Array.isArray(board.ready)) {
    for (let i = 0; i < board.ready.length; i++) {
      if (!board.ready[i].behind) {
        head = board.ready[i];
        break;
      }
    }
  }
  return head || board.next || null;
}

export function nextUrgency(board, nx, nowSec) {
  if (!board || !nx) return "";
  if (Array.isArray(board.ready) && board.ready.some((t) => !t.behind)) return "due";
  if (nx.due - nowSec <= 300) return "soon";
  return "";
}

export function roleNextHint(pid, board) {
  if (!board) return null;
  if (Array.isArray(board.quiet)) {
    for (let q = 0; q < board.quiet.length; q++) {
      if (board.quiet[q].pid === pid) {
        return { due: false, text: "免打扰至 " + hm(board.quiet[q].until) };
      }
    }
  }
  if (Array.isArray(board.ready)) {
    for (let i = 0; i < board.ready.length; i++) {
      if (board.ready[i].pid === pid) {
        return { due: true, text: "已到点 · " + board.ready[i].task_name };
      }
    }
  }
  if (Array.isArray(board.waiting)) {
    for (let j = 0; j < board.waiting.length; j++) {
      if (board.waiting[j].pid === pid) {
        return { due: false, text: hm(board.waiting[j].due) + " " + board.waiting[j].task_name };
      }
    }
  }
  return null;
}

export function isBoardFresh(board, nowSec, errText) {
  if (!board || !board.at || errText) return false;
  return nowSec - board.at <= 25;
}

export function roleDotCls(r) {
  if (r.problem || r.auth_expired) return "role-dot err";
  if ((r.notice_count || 0) > 0 || (r.notices && r.notices.length) || r.cooldown) {
    return "role-dot warn";
  }
  if (r.running) return "role-dot run";
  if (r.enabled) return "role-dot on";
  return "role-dot";
}

export function filterRoles(roles, { managing = false, filterRestricted = false, roleFilter = "all", board = null } = {}) {
  const rf = managing ? "all" : filterRestricted ? "restricted" : roleFilter;
  return (roles || []).filter((r) => {
    if (rf === "restricted") return isRoleRestricted(r, board);
    if (rf === "on") return !!r.enabled;
    if (rf === "paused") return !r.enabled && !r.running;
    return true;
  });
}

export function rvFmtDue(nextRunStr, enabled, nowSec) {
  if (enabled === false) return { text: "未启用", cls: "", sec: null };
  const sec = parseShanghaiSec(nextRunStr);
  if (sec === null) return { text: nextRunStr || "待配置", cls: "on", sec: null };
  const now = nowSec != null ? nowSec : Math.floor(Date.now() / 1000);
  if (sec <= now) return { text: "已到点 · 待调度", cls: "due", sec };
  const rel = fmtCountdown(sec, now);
  return { text: fmtPlanTime(sec, now) + (rel ? " · " + rel : ""), cls: "on", sec };
}

export function rvEffectiveDue(info, nowSec) {
  if (!info || !info.has_scheduler) {
    return {
      due: { text: "通用参数配置", cls: "", sec: null },
      isQuietDeferred: false,
      subText: "通用参数配置",
      stateCls: "base",
    };
  }
  const effNext = info.effective_next_run || info.next_run;
  const due = rvFmtDue(effNext, info.enable, nowSec);
  const isQuietDeferred = !!(info.enable && info.effective_next_run);
  if (isQuietDeferred && due.cls === "due") due.cls = "on";
  const subText =
    due.text +
    (isQuietDeferred ? " · 禁跑顺延" + (info.quiet_label ? `(${info.quiet_label})` : "") : "");
  const stateCls = info.enable ? (due.cls === "due" ? "is-due" : "is-on") : "off";
  return { due, isQuietDeferred, subText, stateCls };
}

export function rvSummaryStats(summary) {
  const menu = (summary && summary.menu) || {};
  const tasks = (summary && summary.tasks) || {};
  let schedTotal = 0;
  let schedOn = 0;
  let baseTotal = 0;
  let nextTask = null;
  let nextSec = Infinity;

  Object.keys(menu).forEach((cat) => {
    (menu[cat] || []).forEach((t) => {
      const info = tasks[t];
      if (info && info.has_scheduler) {
        schedTotal++;
        if (info.enable) {
          schedOn++;
          const effRun = info.effective_next_run || info.next_run;
          const sec = parseShanghaiSec(effRun);
          const rankSec = sec === null ? Infinity : sec;
          if (rankSec < nextSec || nextTask === null) {
            nextSec = rankSec;
            nextTask = t;
          }
        }
      } else {
        baseTotal++;
      }
    });
  });

  return {
    schedTotal,
    schedOn,
    baseTotal,
    nextTask,
    nextSec: Number.isFinite(nextSec) ? nextSec : null,
  };
}
