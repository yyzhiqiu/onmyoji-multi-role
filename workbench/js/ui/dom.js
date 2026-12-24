const htmlCache = Object.create(null);

export function $(id) {
  return document.getElementById(id);
}

export function $all(sel, root) {
  return Array.prototype.slice.call((root || document).querySelectorAll(sel));
}

export function setHtml(key, el, html) {
  if (!el || htmlCache[key] === html) return false;
  htmlCache[key] = html;
  el.innerHTML = html;
  return true;
}

export function clearHtmlCache(key) {
  if (key) delete htmlCache[key];
  else {
    Object.keys(htmlCache).forEach((k) => {
      delete htmlCache[k];
    });
  }
}

export function showErr(msg) {
  const el = $("error");
  if (!el) return;
  if (!msg) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.hidden = false;
}

export function showAuthExpiredBanner(targetLoginUrl, msg) {
  const banner = $("authBanner");
  const msgEl = $("authBannerMsg");
  const linkEl = $("authBannerLink");
  if (!banner) return;
  if (msgEl) {
    msgEl.textContent = msg || "登录会话已过期，实时轮询已暂停。";
  }
  if (linkEl && targetLoginUrl) {
    linkEl.href = targetLoginUrl;
  }
  banner.hidden = false;
}

export function hideAuthExpiredBanner() {
  const banner = $("authBanner");
  if (banner) banner.hidden = true;
}
