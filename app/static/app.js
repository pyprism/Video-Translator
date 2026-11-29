// htmx does the work; this only covers upload progress, error messages and copy-to-clipboard.
const flash = (msg) => {
  const el = document.getElementById('flash');
  el.textContent = msg;
  el.hidden = !msg;
  if (msg) el.scrollIntoView({ block: 'nearest' });
};

document.body.addEventListener('htmx:beforeRequest', (e) => {
  if (e.detail.requestConfig.verb !== 'get') flash('');
});
document.body.addEventListener('htmx:responseError', (e) => {
  let msg = `Request failed (${e.detail.xhr.status})`;
  try { msg = JSON.parse(e.detail.xhr.responseText).detail || msg; } catch {}
  flash(msg);
});
document.body.addEventListener('htmx:sendError', () => flash('Network error'));

document.body.addEventListener('htmx:xhr:progress', (e) => {
  const bar = document.getElementById('upload-progress');
  if (!bar || !e.target.closest('#upload') || !e.detail.lengthComputable) return;
  bar.hidden = false;
  bar.value = (e.detail.loaded / e.detail.total) * 100;
});

document.body.addEventListener('click', (e) => {
  const button = e.target.closest('[data-copy]');
  if (!button) return;
  const done = () => { button.textContent = 'Copied'; };
  if (navigator.clipboard) {
    navigator.clipboard.writeText(button.dataset.copy).then(done);
  } else {              // plain http on a non-localhost address has no clipboard API
    button.parentElement.querySelector('input').select();
    document.execCommand('copy');
    done();
  }
});

document.body.addEventListener('htmx:afterRequest', (e) => {
  const bar = document.getElementById('upload-progress');
  if (!bar || e.detail.elt.id !== 'upload') return;
  bar.hidden = true;
  bar.value = 0;
});

// Some files of an upload were rejected: reload to show the saved ones, then report the rest.
document.body.addEventListener('uploadPartial', (e) => {
  sessionStorage.setItem('flash', e.detail.message);
  location.reload();
});
const pending = sessionStorage.getItem('flash');
if (pending) {
  sessionStorage.removeItem('flash');
  flash(pending);
}
