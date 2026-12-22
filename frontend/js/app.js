import { initNewRun } from './new-run.js';
import { initLiveRun, showRun, stopPolling } from './live-run.js';
import { initExport, showExport } from './export.js';
import { getHealth } from './api.js';
import { getAuthState, initAuth, login, logout, subscribe } from './auth.js';
import { $ } from './dom.js';
import { getInfo, startJob } from './promptfoo-api.js';
import { initPfCommands, showPfCommands } from './pf-commands.js';
import { initPfRun, showPfRun, stopPfRun } from './pf-run.js';
import { initPfResults, showPfResults } from './pf-results.js';
import { initPyritResults, showPyritResults } from './pyrit-results.js';

const VIEWS = ['new', 'live', 'pyrit-results', 'export', 'pf-commands', 'pf-run', 'pf-results'];
const GATES = ['signin', 'denied'];

// Which gate screen blocks the app, or null when the user is signed in with the required role.
function currentGate() {
  const { isAuthenticated, hasAccess } = getAuthState();
  if (!isAuthenticated) return 'signin';
  return hasAccess ? null : 'denied';
}

// Hash routes:  #/new  #/live[/<runId>]  #/pyrit-results[/<reportName>]  #/export  #/pf-commands  #/pf-run/<jobId>  #/pf-results[/<name>]
function route() {
  const gate = currentGate();
  GATES.forEach((g) => { $('view-' + g).hidden = g !== gate; });
  $('app-toolbar').hidden = gate !== null;
  if (gate) {
    VIEWS.forEach((v) => { $('view-' + v).hidden = true; });
    stopPolling();
    stopPfRun();
    return;
  }

  const [, raw, id] = location.hash.split('/');
  const view = VIEWS.includes(raw) ? raw : 'new';
  const param = id ? decodeURIComponent(id) : null;
  const navView = view === 'pf-run' ? 'pf-commands' : view;
  VIEWS.forEach((v) => { document.getElementById('view-' + v).hidden = v !== view; });
  document.querySelectorAll('.app-nav__button').forEach((a) => {
    const active = a.dataset.view === navView;
    a.classList.toggle('app-nav__button--active', active);
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  if (view === 'live') showRun(param); else stopPolling();
  if (view === 'pf-run') showPfRun(param); else stopPfRun();
  if (view === 'pyrit-results') showPyritResults(param);
  if (view === 'export') showExport();
  if (view === 'pf-commands') showPfCommands();
  if (view === 'pf-results') showPfResults(param);
}

async function checkEngines() {
  if (currentGate()) return;
  const [pyrit, pf] = await Promise.allSettled([getHealth(), getInfo()]);
  const set = (id, ok, title) => {
    const dot = document.getElementById(id);
    dot.className = 'dot ' + (ok ? 'ok' : 'bad');
    dot.title = title;
  };
  set('eng-pyrit', pyrit.status === 'fulfilled', pyrit.status === 'fulfilled' ? 'PyRIT reachable' : 'PyRIT unreachable');
  const pfOk = pf.status === 'fulfilled' && pf.value.status === 'ok';
  set('eng-promptfoo', pfOk, pfOk ? 'promptfoo ' + pf.value.version : 'Promptfoo unreachable');
}

const openRun = (id) => { location.hash = '#/pf-run/' + encodeURIComponent(id); };

let started = false;

// Views load data as soon as they initialise, so only start them once the user has access.
function startApp() {
  if (started) return;
  started = true;
  initLiveRun();
  initExport();
  initNewRun({ onStarted: (id) => { location.hash = '#/live/' + encodeURIComponent(id); } });
  initPyritResults();
  initPfCommands({ onJob: openRun });
  initPfRun();
  initPfResults({
    onRerun: (values) => startJob('eval', values).then((job) => openRun(job.id))
      .catch((err) => alert('Could not start: ' + err.message)),
  });
  window.addEventListener('hashchange', route);
  checkEngines();
  setInterval(checkEngines, 30000);
}

function renderAuth() {
  const { user, requiredRole, error, isAuthenticated } = getAuthState();
  const who = user ? user.name || user.email || user.preferred_username : '';
  $('auth-box').hidden = !isAuthenticated;
  $('auth-signin-box').hidden = isAuthenticated;
  $('auth-user').textContent = who;
  $('auth-user').title = user && user.email ? user.email : '';
  $('auth-error').hidden = !error;
  $('auth-error').textContent = error || '';
  $('denied-user').textContent = who;
  $('denied-role').textContent = requiredRole;
}

let lastGate;

// Re-route only when access changes, so the 2-minute session refresh doesn't reload the current view.
function onAuthChange() {
  renderAuth();
  const gate = currentGate();
  if (gate === lastGate) return;
  lastGate = gate;
  if (!gate) startApp();
  route();
}

// The skip link targets #main-content, which the hash router would otherwise treat as a route.
document.querySelector('.skip-link').addEventListener('click', (event) => {
  event.preventDefault();
  $('main-content').focus();
});
$('footer-year').textContent = String(new Date().getFullYear());
$('auth-signin').addEventListener('click', login);
$('auth-signin-header').addEventListener('click', login);
$('auth-signout').addEventListener('click', logout);
$('denied-signout').addEventListener('click', logout);
await initAuth();
subscribe(onAuthChange);
onAuthChange();
