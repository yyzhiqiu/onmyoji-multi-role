(function () {
  var r = document.documentElement;
  var m = document.querySelector('meta[name="color-scheme"]');
  var t = document.querySelector('meta[name="theme-color"]');
  if (window.self !== window.top) {
    r.classList.add("in-portal");
    if (m) m.setAttribute("content", "light");
    if (t) t.setAttribute("content", "#f5f8f8");
    return;
  }
  try {
    if (localStorage.getItem("oas-theme-v1") === "dark") {
      r.setAttribute("data-theme", "dark");
      if (m) m.setAttribute("content", "dark");
      if (t) t.setAttribute("content", "#101a1d");
    }
  } catch (_) {}
})();
