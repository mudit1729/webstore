/* Face ID for Master: a passkey (WebAuthn). On an iPhone it opens with Face ID,
 * on a Mac with Touch ID. Used by Master on the phone (app.js), the laptop's
 * unlock page and the dashboard. The server checks everything; this file only
 * turns the browser's bytes into text (base64url) and back.
 *
 * post(path, json) is the caller's own way to send JSON to the server: it
 * resolves with the answer and throws on an error. */
(() => {
  'use strict';

  const toBytes = (text) => {
    const b64 = String(text).replace(/-/g, '+').replace(/_/g, '/');
    const raw = atob(b64 + '==='.slice((b64.length + 3) % 4));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0)).buffer;
  };
  const toText = (bytes) => {
    if (!bytes) return null;
    let raw = '';
    new Uint8Array(bytes).forEach((b) => { raw += String.fromCharCode(b); });
    return btoa(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  };
  const withIds = (list) => (list || []).map((c) => ({ ...c, id: toBytes(c.id) }));

  // What the server reads: the credential as JSON, its bytes as base64url.
  function asJSON(cred) {
    const r = cred.response;
    const response = { clientDataJSON: toText(r.clientDataJSON) };
    if (r.attestationObject) {
      response.attestationObject = toText(r.attestationObject);
      response.transports = typeof r.getTransports === 'function' ? r.getTransports() : [];
    } else {
      response.authenticatorData = toText(r.authenticatorData);
      response.signature = toText(r.signature);
      response.userHandle = toText(r.userHandle);
    }
    return {
      id: cred.id, rawId: toText(cred.rawId), type: cred.type, response,
      authenticatorAttachment: cred.authenticatorAttachment || undefined, clientExtensionResults: {},
    };
  }

  // Safari opens Face ID only straight from a tap, not after waiting for the
  // server. So the unlock challenge is fetched while the lock screen shows
  // (prepareUnlock), and setting up is two steps: the owner password, then a
  // tap. The server keeps each challenge 5 minutes (several can wait at once,
  // each good once); this side uses one for 4.
  const FRESH_MS = 4 * 60e3;
  const fresh = (got) => !!got && Date.now() - got.at < FRESH_MS;
  let unlockReady = null; // { options, at }
  let unlockFetch = null;

  // This browser's note of its own Face ID, in the same storage as app.js's
  // (key 'rs1:faceidMine', JSON): the passkey's id from setting it up here, or
  // 'synced' when this device turned out to have one already (through iCloud
  // Keychain, say) without saying which.
  const MINE = 'rs1:faceidMine';
  const mine = () => {
    try { return String(JSON.parse(localStorage.getItem(MINE)) ?? ''); } catch (e) { return ''; }
  };
  const remember = (value) => {
    try { localStorage.setItem(MINE, JSON.stringify(value)); } catch (e) { /* private mode */ }
  };

  window.RangoliFaceID = {
    supported: () => !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext),
    // The person closed the Face ID sheet, or Face ID gave up (also what a
    // device with no passkey for Master says): nothing went wrong on our side.
    cancelled: (err) => !!err && (err.name === 'NotAllowedError' || err.name === 'AbortError'),
    // This device already has the passkey (perhaps through iCloud Keychain).
    already: (err) => !!err && err.name === 'InvalidStateError',
    // Does this device know it has Face ID for Master? Then Face ID leads on
    // the lock screens; elsewhere the password does.
    knownHere: () => !!mine(),
    fresh,

    // Fetch the unlock challenge ahead of the tap. Quiet: if it fails, the
    // tap fetches one itself and says what went wrong.
    prepareUnlock(post) {
      if (fresh(unlockReady) || unlockFetch) return;
      unlockFetch = post('/team/api/owner/faceid/options', {})
        .then((options) => { unlockReady = { options, at: Date.now() }; })
        .catch(() => {})
        .then(() => { unlockFetch = null; });
    },

    // Unlock Master. Resolves with the server's answer, as for the password.
    async unlock(post) {
      // A tap while that challenge is still on its way: wait for it, rather
      // than ask for a second one and leave the first to land afterwards.
      if (unlockFetch) await unlockFetch;
      let o = fresh(unlockReady) ? unlockReady.options : null;
      unlockReady = null; // a challenge works once
      if (!o) o = await post('/team/api/owner/faceid/options', {});
      const cred = await navigator.credentials.get({
        publicKey: {
          challenge: toBytes(o.challenge), rpId: o.rpId, timeout: o.timeout,
          userVerification: o.userVerification, allowCredentials: withIds(o.allowCredentials),
        },
      });
      const answer = await post('/team/api/owner/faceid', { credential: asJSON(cred) });
      // It opened with this device's own Face ID (not a phone held up to it),
      // so this device has one even if it was set up elsewhere.
      if (cred.authenticatorAttachment === 'platform' && !mine()) remember('synced');
      return answer;
    },

    // Setting Face ID up on this device (Master is open), step 1: the owner
    // password again. Resolves with what step 2 needs: { options, at }.
    async setupStart(post, password) {
      return { options: await post('/team/api/owner/passkeys/options', { password }), at: Date.now() };
    },

    // Step 2, from a tap: Face ID makes the passkey and the server keeps it.
    // Resolves with the new passkey: { id, name, created_at, last_used_at }.
    async setup(post, ready) {
      const o = ready.options;
      const cred = await navigator.credentials.create({
        publicKey: {
          ...o, challenge: toBytes(o.challenge), user: { ...o.user, id: toBytes(o.user.id) },
          excludeCredentials: withIds(o.excludeCredentials),
        },
      });
      return post('/team/api/owner/passkeys', { credential: asJSON(cred) });
    },
  };

  // The laptop's unlock page (unlock.html): its button above the password.
  const box = document.getElementById('faceid-unlock');
  if (!box || !window.RangoliFaceID.supported()) return;
  const button = box.querySelector('button');
  const error = box.querySelector('.error');
  const post = async (path, json) => {
    const res = await fetch(path, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'X-Stock-App': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(json),
    });
    if (res.status === 401) {
      location.href = '/team/login?next=' + encodeURIComponent(box.dataset.next);
      return new Promise(() => {}); // on its way to the sign-in page: nothing more to show
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'The server did not answer. Try again.');
    return data;
  };
  box.hidden = false;
  // One main button: Face ID where this laptop knows it has it, else the password.
  const here = window.RangoliFaceID.knownHere();
  const submit = box.closest('form').querySelector('button[type="submit"]');
  (here ? submit : button).classList.remove('btn-primary');
  window.RangoliFaceID.prepareUnlock(post);
  button.addEventListener('click', async () => {
    button.disabled = true;
    error.hidden = true;
    try {
      await window.RangoliFaceID.unlock(post);
      location.href = box.dataset.next;
      return;
    } catch (err) {
      let say = '';
      if (!window.RangoliFaceID.cancelled(err)) {
        say = err instanceof DOMException ? "Face ID didn't work. Use the owner password." : err.message;
      } else if (!here) {
        say = "Touch ID was closed, or isn't set up on this laptop. Use the owner password.";
      }
      error.textContent = say;
      error.hidden = !say;
    }
    button.disabled = false;
    window.RangoliFaceID.prepareUnlock(post); // ready for the next tap
  });
})();
