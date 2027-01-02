export function gripSvg() {
  return '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="9" cy="5" r="1.7"/><circle cx="15" cy="5" r="1.7"/><circle cx="9" cy="12" r="1.7"/><circle cx="15" cy="12" r="1.7"/><circle cx="9" cy="19" r="1.7"/><circle cx="15" cy="19" r="1.7"/></svg>';
}

export function pencilSvg() {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
}

export function archiveSvg() {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>';
}

export function refreshSvg() {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>';
}

export function chevRightSvg(sz = 14) {
  return `<span class="ico-inline" aria-hidden="true"><svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg></span>`;
}

export function chevDownSvg(sz = 14) {
  return `<span class="ico-inline" aria-hidden="true"><svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg></span>`;
}

export function chevUpSvg(sz = 14) {
  return `<span class="ico-inline" aria-hidden="true"><svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m18 15-6-6-6 6"/></svg></span>`;
}

export function extLinkSvg(sz = 12) {
  return `<span class="ico-inline" aria-hidden="true"><svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg></span>`;
}

export function logIconSvg(sz = 14) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6"/><path d="M8 13h8"/><path d="M8 17h5"/></svg>`;
}

export function moonSvg(sz = 11) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>`;
}

export function sunSvg(sz = 15) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>`;
}

export function arrowUpSvg(sz = 14) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m18 15-6-6-6 6"/></svg>`;
}

export function arrowDownSvg(sz = 14) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>`;
}

export function closeSvg(sz = 15) {
  return `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>`;
}

export function imagePlaceholderSvg() {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>';
}

const UI_ICON_PATHS = {
  roles:
    '<circle cx="9" cy="8" r="3.6"/><path d="M2 20v-1a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v1M16 5a3.5 3.5 0 0 1 0 6.6M18.5 14A5.5 5.5 0 0 1 22 19v1"/>',
  queue:
    '<rect x="3" y="4.5" width="18" height="16" rx="3"/><path d="M7 2.5v4m10-4v4M3 10h18M7 14h3m4 0h3M7 17h3"/>',
  act: '<path d="M4 10A8.5 8.5 0 1 1 5.4 17M3 4v6h5.5M12 7v5l3 2"/>',
  yield: '<path d="M4 19h16M7 15V9m5 6V5m5 10v-3"/>',
  manage:
    '<path d="M3 6h9m4 0h5M3 12h4m4 0h10M3 18h11m4 0h3"/><circle cx="14" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="16" cy="18" r="2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.3 2"/>',
  success: '<path d="m5.5 12 4.5 4.5 8.5-9"/>',
  info: '<path d="M12 6.5v7m0 3.5v.1"/>',
  run: '<path d="M2 12h5l3-9 4.2 18 3-9H22"/>',
  next: '<path d="m9 6 6 6-6 6"/>',
  user: '<circle cx="12" cy="7.5" r="4"/><path d="M4 21v-1a7 7 0 0 1 7-7h2a7 7 0 0 1 7 7v1"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3v.1"/>',
  report: '<path d="M4 18v-5m5 5V6m5 12V9m5 9V3"/>',
};

export function uiIconSvg(name, size = 17) {
  const path = UI_ICON_PATHS[name] || "";
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
}

const ROLE_CREST_PATHS = [
  '<path d="M7 36Q14 20 30 7M17 22Q25 18 34 19M14 26Q16 21 14 9" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M19 18Q17 7 23 3Q23 13 19 18M22 15Q31 7 41 11Q35 15 22 15M14 19Q6 14 7 5Q14 8 14 19M15 25Q22 24 27 40Q17 35 15 25M23 20Q34 19 39 31Q29 29 23 20M10 31Q8 22 3 21Q3 28 10 31"/>',
  Array.from(
    { length: 5 },
    (_, i) => `<path transform="rotate(${i * 72} 22 22)" d="M22 20C12 16 13 4 19 4L22 8 25 4C31 4 32 16 22 20Z"/>`,
  ).join("") + '<circle cx="22" cy="22" r="3"/>',
  '<circle cx="28" cy="12" r="5"/><path d="M3 31 17 11 31 31H3Zm14-15-5 9 4-3 2 2 2-2 3 3Z" fill-rule="evenodd"/><path d="M26 21 29 17 41 31H33Z"/><path d="M10 34Q22 32 35 34Q21 37 10 34" opacity=".65"/>',
  '<path d="M22 29C18 23 3 23 4 15C4 12 6 11 8 10Q10 6 13 7Q16 4 20 6Q19 13 22 17Q25 13 24 6Q28 4 31 7Q36 7 36 10Q40 11 40 15C41 22 27 23 22 29Z"/><path d="M22 24Q22 34 29 39" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M21 27 12 12M23 27 32 12" stroke="#fff" stroke-opacity=".55" stroke-width="1.2"/>',
];

export function roleCrestSvg(index = 0) {
  const i = Math.abs(Number(index) || 0) % ROLE_CREST_PATHS.length;
  return `<span class="crest crest-${i}" aria-hidden="true"><svg viewBox="0 0 44 44" fill="currentColor">${ROLE_CREST_PATHS[i]}</svg></span>`;
}
