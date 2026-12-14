'use strict';
// wire.js against vectors.json, which test_extension.py computes with service/browser/link/wire.py.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const W = require('../../browser-extension/linux/wire.js');
const V = require('./vectors.json');
const bytes = hex => new Uint8Array(Buffer.from(hex, 'hex'));
const text = value => new TextEncoder().encode(value);
const C = V.connection;
const connect = async () => W.connection(await W.secretInput(bytes(V.pairing.link_key)), C.id, bytes(C.extension_nonce),
  bytes(C.harbor_nonce), V.origin);

test('the two key pairs agree, and the code gives the same proofs and link key', async () => {
  const p = V.pairing, curve = {name: 'ECDH', namedCurve: 'P-256'};
  const secret = await crypto.subtle.importKey('jwk', p.extension_jwk, curve, false, ['deriveBits']);
  const shared = await W.agree(secret, bytes(p.harbor_public));
  assert.equal(Buffer.from(shared).toString('hex'), p.shared);
  const made = await W.finish(shared, p.code, bytes(p.extension_public), bytes(p.harbor_public),
    bytes(p.extension_nonce), bytes(p.harbor_nonce), V.origin);
  assert.equal(await made.proof.make(p.name), p.extension_mac);
  assert.equal(await made.proof.check(p.harbor_mac, C.id), true);
  assert.equal(await made.proof.check(p.extension_mac, p.name), false, 'our own proof sent back');
  assert.equal(await made.proof.check(p.harbor_mac, '0'.repeat(32)), false, 'another id');
  const link = await W.connection(made.linkKey, C.id, bytes(C.extension_nonce), bytes(C.harbor_nonce), V.origin);
  assert.equal(await link.proof.make(), C.extension_mac);
});
test('the link key cannot be read out of the browser', async () => {
  const p = V.pairing;
  const made = await W.finish(bytes(p.shared), p.code, bytes(p.extension_public), bytes(p.harbor_public),
    bytes(p.extension_nonce), bytes(p.harbor_nonce), V.origin);
  assert.equal(made.linkKey.extractable, false);
  for (const format of ['raw', 'jwk']) await assert.rejects(crypto.subtle.exportKey(format, made.linkKey));
});
test('a connection has the same proofs and the same sealed messages', async () => {
  const link = await connect();
  assert.equal(await link.proof.make(), C.extension_mac);
  assert.equal(await link.proof.check(C.harbor_mac), true);
  assert.equal(await link.proof.check(C.extension_mac), false);
  for (const {text: message, frame} of C.from_extension) {
    assert.equal(Buffer.from(await link.seal(text(message))).toString('hex'), frame);
  }
  for (const {text: message, frame} of C.from_harbor) {
    assert.equal(new TextDecoder().decode(await link.open(bytes(frame).buffer)), message);
  }
});
test('a message changed, repeated, dropped, reordered or played back is refused', async () => {
  const [one, two] = C.from_harbor.map(({frame}) => bytes(frame));
  const changed = one.slice();
  changed[changed.length - 1] ^= 1;
  const recounted = two.slice();
  recounted.set(one.slice(0, 8));
  for (const bad of [changed, two, recounted, one.slice(0, 23), new Uint8Array(), bytes(C.from_extension[0].frame)]) {
    await assert.rejects((await connect()).open(bad.buffer), W.WireError);
  }
  const link = await connect();
  await link.open(one.buffer);
  await assert.rejects(link.open(one.buffer), W.WireError);
});
test('fields have one spelling and one size', () => {
  assert.deepEqual([...W.unb64('AAEC', 3)], [0, 1, 2]);
  for (const [value, size] of [['AAEC', 4], ['AAE', 2], ['AA\nEC', 3], ['AA-_', 3], [null, 0], ['A'.repeat(2000), 1500]]) {
    assert.throws(() => W.unb64(value, size), W.WireError);
  }
  assert.notDeepEqual(W.join('ab', 'c'), W.join('a', 'bc'));
});
test('a code is twelve of the characters Harbor uses', () => {
  assert.ok(W.CODE.test('ABCDEFGHJKLM') && W.CODE.test('NPQRSTUVWXYZ') && W.CODE.test('234567892345'));
  for (const bad of ['ABCDEFGHJKL', 'ABCDEFGHJKLI', 'ABCDEFGHJKLO', 'ABCDEFGHJKL0', 'ABCDEFGHJKL1', 'abcdefghjklm', 'ABCDEFGHJKLMN']) {
    assert.ok(!W.CODE.test(bad), bad);
  }
});
