// Keycloak SSO session state (same pattern as the tenant onboarding portal).
// The backend runs the OIDC flow and gives the browser an HttpOnly session cookie, so no tokens are handled here.

const SESSION_REFRESH_INTERVAL_MS = 2 * 60 * 1000;
const SIGNED_OUT = { isAuthenticated: false, hasAccess: false, user: null };

const state = {
  config: null,
  isInitialized: false,
  isAuthenticated: false,
  hasAccess: false,
  requiredRole: '',
  user: null,
  error: null,
};
const listeners = new Set();
let configPromise = null;
let refreshTimer = null;
let recheck = null;

export const getAuthState = () => ({ ...state });

// Register a listener for auth state changes; returns an unsubscribe function.
export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setState(patch) {
  Object.assign(state, patch);
  const snapshot = getAuthState();
  listeners.forEach((listener) => listener(snapshot));
}

async function errorDetail(res, fallback) {
  try {
    const detail = (await res.json()).detail;
    return typeof detail === 'string' && detail ? detail : fallback;
  } catch {
    return fallback;
  }
}

// Fetch and cache the public auth config; the cache is cleared on failure so a retry can succeed.
export function getAuthConfig() {
  if (!configPromise) {
    configPromise = fetch('/api/auth/config', { credentials: 'same-origin' })
      .then(async (res) => {
        if (!res.ok) throw new Error(await errorDetail(res, 'Unable to load sign-in configuration.'));
        return res.json();
      })
      .catch((err) => {
        configPromise = null;
        throw err;
      });
  }
  return configPromise;
}

// Path + query + hash only, so the backend never receives an absolute redirect target.
function toReturnTo(url) {
  const target = new URL(url, window.location.origin);
  return target.pathname + target.search + target.hash;
}

export const buildLoginUrl = (currentUrl = window.location.href) =>
  '/api/auth/login?return_to=' + encodeURIComponent(toReturnTo(currentUrl));

export const buildLogoutUrl = (currentUrl = window.location.origin + '/') =>
  '/api/auth/logout?return_to=' + encodeURIComponent(toReturnTo(currentUrl));

function stopRefreshTimer() {
  if (refreshTimer !== null) {
    clearInterval(refreshTimer);
    refreshTimer = null;
  }
}

function ensureRefreshTimer() {
  if (refreshTimer === null) refreshTimer = setInterval(() => { void refreshSession(); }, SESSION_REFRESH_INTERVAL_MS);
}

// fetch() rejects with a TypeError when the server can't be reached at all.
const describeError = (err, fallback) =>
  err instanceof TypeError ? 'Unable to reach the RTaaS server.' : err.message || fallback;

// Reload the session from the backend (which also refreshes Keycloak tokens server-side).
// Only a definitive answer signs the user out; a transient failure keeps the current state so a
// network blip doesn't interrupt a live run.
export async function refreshSession() {
  try {
    const res = await fetch('/api/session', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (res.status === 401) {
      stopRefreshTimer();
      setState(SIGNED_OUT);
      return;
    }
    if (!res.ok) throw new Error(await errorDetail(res, 'Unable to load session.'));
    const session = await res.json();
    setState({
      isAuthenticated: Boolean(session.authenticated),
      hasAccess: Boolean(session.hasAccess),
      requiredRole: session.requiredRole || state.requiredRole,
      user: session.user,
      error: null,
    });
    if (session.authenticated) ensureRefreshTimer();
    else stopRefreshTimer();
  } catch (err) {
    if (state.isAuthenticated) return;
    stopRefreshTimer();
    setState({ ...SIGNED_OUT, error: describeError(err, 'Unable to load session.') });
  }
}

// Load auth config and the current session once, before the app renders.
export async function initAuth() {
  if (state.isInitialized) return;
  try {
    const config = await getAuthConfig();
    setState({ config, requiredRole: config.requiredRole || '' });
    await refreshSession();
  } catch (err) {
    setState({ ...SIGNED_OUT, error: describeError(err, 'Authentication bootstrap failed.') });
  } finally {
    setState({ isInitialized: true });
  }
}

// An API call returned 401/403. Ask /api/session rather than assume, because a 401 can also come
// from a downstream service (for example a promptfoo run-token mismatch).
export function recheckSession() {
  if (!state.isAuthenticated) return Promise.resolve();
  if (!recheck) recheck = refreshSession().finally(() => { recheck = null; });
  return recheck;
}

export function login() {
  window.location.assign(buildLoginUrl(window.location.href));
}

export function logout() {
  stopRefreshTimer();
  setState(SIGNED_OUT);
  window.location.assign(buildLogoutUrl());
}
