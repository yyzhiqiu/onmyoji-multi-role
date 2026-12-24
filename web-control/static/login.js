'use strict';

const form = document.querySelector('#form');
if (form) {
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const button = form.querySelector('button');
    const errorEl = document.querySelector('#error');
    button.disabled = true;
    errorEl.textContent = '';
    try {
      const data = Object.fromEntries(new FormData(form));
      const rememberBox = document.getElementById('f-remember');
      data.remember = Boolean(rememberBox && rememberBox.checked);
      const r = await fetch('login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      const j = await r.json();
      if (!r.ok) {
        throw new Error(j.error || '登录失败');
      }
      const nextParam = new URLSearchParams(location.search).get('next');
      location.replace(nextParam === 'tasks' ? './tasks/' : './');
    } catch (err) {
      errorEl.textContent = err.message || '登录失败';
    } finally {
      button.disabled = false;
    }
  });
}
