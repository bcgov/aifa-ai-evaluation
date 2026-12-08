// SSO gate for classic.html: send signed-out users to Keycloak and users without access to the main
// UI (which explains what is missing). The API rejects unauthenticated calls regardless.
import { getAuthState, initAuth, login } from './auth.js';

await initAuth();
const { isAuthenticated, hasAccess, error } = getAuthState();
if (!isAuthenticated && !error) login();
else if (!hasAccess) window.location.replace('/');
else document.documentElement.classList.remove('auth-pending');
