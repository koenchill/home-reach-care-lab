/** The only place in the UI allowed to reach browser storage (see the narrow exception in eslint.config.js).
 *
 *  Why it exists: signing in with the organization's provider redirects the whole page away and back, and memory does not survive
 *  that. What goes here is the one-time sign-in record (PKCE verifier, state, nonce, return path). It holds no access token, no
 *  clinical data and no personal data, lives in sessionStorage (this tab only, gone when the tab closes), and `oidc.ts` removes it as soon
 *  as the provider sends the user back. Anything else stored in the browser is still a lint error. */
export function pendingStore(): Storage {
  return window.sessionStorage;
}
