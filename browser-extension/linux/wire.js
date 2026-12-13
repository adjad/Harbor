/*
 * The browser link's cryptography, the extension's end: pairing with a typed code, proofs,
 * sealed messages. service/browser/link/wire.py is the other end and says why each part is
 * as it is; tests/browser_linux/vectors.json holds results both must meet.
 *
 * IMPORTANT rules:
 * - The link key exists only as a CryptoKey that cannot be exported.
 * - A proof is compared by crypto.subtle.verify, which takes the same time whatever differs.
 * - A counter is never reused under one key: each connection has fresh keys for each direction.
 */
'use strict';

(function () {
  const NODE = typeof module !== 'undefined' && module.exports;
  const subtle = globalThis.crypto.subtle;
  const VERSION = 'harbor-browser-link/1', HARBOR = 'harbor', EXTENSION = 'extension';
  const MAX_MESSAGE = 256 * 1024;
  const CODE = /^[A-HJ-NP-Z2-9]{12}$/;          // no I, O, 0 or 1, as Harbor makes them
  const CURVE = {name: 'ECDH', namedCurve: 'P-256'};
  const HMAC = {name: 'HMAC', hash: 'SHA-256'};
  const text = new TextEncoder();

  class WireError extends Error {}

  const nonce = () => globalThis.crypto.getRandomValues(new Uint8Array(32));

  function b64(raw) { return btoa(String.fromCharCode(...new Uint8Array(raw))); }
  function unb64(value, size) {
    if (typeof value !== 'string' || value.length > 1024 || value.length % 4 || !/^[A-Za-z0-9+/]*={0,2}$/.test(value)) {
      throw new WireError('bad field');
    }
    let raw;
    try { raw = Uint8Array.from(atob(value), c => c.charCodeAt(0)); } catch (_) { throw new WireError('bad field'); }
    if (raw.length !== size) throw new WireError('bad field');
    return raw;
  }

  /* The parts with their lengths, so that no two lists of parts give the same bytes. */
  function join(...parts) {
    const raws = parts.map(part => typeof part === 'string' ? text.encode(part) : new Uint8Array(part));
    const out = new Uint8Array(raws.reduce((sum, raw) => sum + 4 + raw.length, 0));
    let at = 0;
    for (const raw of raws) {
      new DataView(out.buffer).setUint32(at, raw.length);
      out.set(raw, at + 4);
      at += 4 + raw.length;
    }
    return out;
  }

  const secretInput = raw => subtle.importKey('raw', raw, 'HKDF', false, ['deriveKey', 'deriveBits']);
  const derivation = (salt, purpose) =>
    ({name: 'HKDF', hash: 'SHA-256', salt, info: text.encode(VERSION + ' ' + purpose)});

  /* Our proof, and the check of Harbor's. `words` is everything said so far. */
  async function proofs(secret, salt, purpose, words) {
    const key = await subtle.deriveKey(derivation(salt, purpose), secret,
      {...HMAC, length: 256}, false, ['sign', 'verify']);
    return {
      make: async (...more) => b64(await subtle.sign('HMAC', key, join(VERSION, EXTENSION, words, ...more))),
      check: (mac, ...more) => subtle.verify('HMAC', key, unb64(mac, 32), join(VERSION, HARBOR, words, ...more)),
    };
  }

  // -- pairing ---------------------------------------------------------------------

  async function pairingKeys() {
    const made = await subtle.generateKey(CURVE, false, ['deriveBits']);
    return {secret: made.privateKey, public: new Uint8Array(await subtle.exportKey('raw', made.publicKey))};
  }
  async function agree(secret, theirs) {
    let key;
    try { key = await subtle.importKey('raw', theirs, CURVE, false, []); } catch (_) { throw new WireError('bad public key'); }
    return new Uint8Array(await subtle.deriveBits({name: 'ECDH', public: key}, secret, 256));
  }
  /* {proof, linkKey}. The code is part of the secret input, never of `info`. The link key
   * must not be kept before Harbor's proof has been checked. */
  async function finish(shared, code, ours, theirs, ourNonce, theirNonce, origin) {
    const words = join(ours, theirs, ourNonce, theirNonce, origin);
    const salt = await subtle.digest('SHA-256', words);
    const secret = await secretInput(join(shared, code));
    // Raw for this one moment: a key for HKDF can be imported, but not derived directly.
    const raw = new Uint8Array(await subtle.deriveBits(derivation(salt, 'link key'), secret, 256));
    const linkKey = await secretInput(raw);
    raw.fill(0);
    shared.fill(0);
    return {proof: await proofs(secret, salt, 'pairing proof', words), linkKey};
  }

  // -- a connection ------------------------------------------------------------------

  async function connection(linkKey, pairing, ourNonce, theirNonce, origin) {
    const words = join(pairing, ourNonce, theirNonce, origin);
    const salt = await subtle.digest('SHA-256', words);
    const messages = (role, use) => subtle.deriveKey(derivation(salt, 'messages from ' + role), linkKey,
      {name: 'AES-GCM', length: 256}, false, [use]);
    return {
      proof: await proofs(linkKey, salt, 'connection proof', words),
      seal: sealer(await messages(EXTENSION, 'encrypt')),
      open: opener(await messages(HARBOR, 'decrypt')),
    };
  }
  function turn(role, count) {
    const raw = new Uint8Array(8);
    new DataView(raw.buffer).setBigUint64(0, count);
    const iv = new Uint8Array(12);
    iv.set(raw, 4);
    return {raw, how: {name: 'AES-GCM', iv, additionalData: join(VERSION, role, raw), tagLength: 128}};
  }
  function sealer(key) {
    let next = 0n;
    return async message => {
      const {raw, how} = turn(EXTENSION, next++);
      const sealed = new Uint8Array(await subtle.encrypt(how, key, message));
      const frame = new Uint8Array(8 + sealed.length);
      frame.set(raw);
      frame.set(sealed, 8);
      return frame;
    };
  }
  /* Call it for one frame at a time, in the order they came. It throws when one was
   * changed, repeated, dropped or reordered, and the connection must then end. */
  function opener(key) {
    let next = 0n;
    return async buffer => {
      const frame = new Uint8Array(buffer), {raw, how} = turn(HARBOR, next);
      if (frame.length < 24 || raw.some((byte, i) => byte !== frame[i])) throw new WireError('out of order');
      let message;
      try { message = await subtle.decrypt(how, key, frame.subarray(8)); } catch (_) { throw new WireError('changed on the way'); }
      next += 1n;
      return new Uint8Array(message);
    };
  }

  const api = Object.freeze({CODE, MAX_MESSAGE, WireError, nonce, b64, unb64, join, pairingKeys, agree,
    finish, connection, secretInput});
  if (NODE) module.exports = api;
  else globalThis.HarborWire = api;
})();
