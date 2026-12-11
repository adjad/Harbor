/* Harbor's end of the link, written a second time with node:crypto so that wire.js is not
 * checked against itself, behind a made-up WebSocket. */
'use strict';
const crypto = require('node:crypto');
const VERSION = 'harbor-browser-link/1';

const join = (...parts) => Buffer.concat(parts.flatMap(part => {
  const raw = Buffer.from(part), size = Buffer.alloc(4);
  size.writeUInt32BE(raw.length);
  return [size, raw];
}));
const sha = raw => crypto.createHash('sha256').update(raw).digest();
const derive = (secret, salt, purpose) => Buffer.from(crypto.hkdfSync('sha256', secret, salt, VERSION + ' ' + purpose, 32));
const proof = (key, role, ...parts) => crypto.createHmac('sha256', key).update(join(VERSION, role, ...parts)).digest();

function turn(role, count) {
  const raw = Buffer.alloc(8);
  raw.writeBigUInt64BE(BigInt(count));
  return {raw, iv: Buffer.concat([Buffer.alloc(4), raw]), data: join(VERSION, role, raw)};
}
function seal(key, count, value) {
  const {raw, iv, data} = turn('harbor', count), box = crypto.createCipheriv('aes-256-gcm', key, iv);
  box.setAAD(data);
  return Buffer.concat([raw, box.update(typeof value === 'string' ? value : JSON.stringify(value)), box.final(), box.getAuthTag()]);
}
function unseal(key, count, frame) {
  const {raw, iv, data} = turn('extension', count), box = crypto.createDecipheriv('aes-256-gcm', key, iv);
  if (!raw.equals(frame.subarray(0, 8))) throw new Error('out of order');
  box.setAAD(data);
  box.setAuthTag(frame.subarray(-16));
  return JSON.parse(Buffer.concat([box.update(frame.subarray(8, -16)), box.final()]).toString());
}

/* `ports`: {number: behaviour}. A behaviour may change what Harbor does:
 * liar (proofs are noise), refuses (any code is wrong), repeats (sends back our own proof). */
function harbor({code, origin, ports}) {
  const said = [], live = [], pairings = new Map();
  let opened = 0;
  class Socket {
    constructor(url) {
      opened += 1;
      this.port = Number(/:(\d+)\/link$/.exec(url)[1]);
      this.how = ports[this.port];
      this.count = 0;
      setImmediate(() => this.how ? this.onopen({}) : this.close());
    }
    close() { if (!this.closed) { this.closed = true; setImmediate(() => this.onclose({})); } }
    give(data) { if (!this.closed) setImmediate(() => this.onmessage({data})); }
    tell(value) { this.give(JSON.stringify(value)); }
    send(raw) {
      said.push([this.port, raw]);
      if (typeof raw !== 'string') return this.answered(Buffer.from(raw));
      const value = JSON.parse(raw);
      if (value.t === 'pair') {
        const ecdh = crypto.createECDH('prime256v1'), ours = ecdh.generateKeys(), nonce = crypto.randomBytes(32);
        const theirs = Buffer.from(value.public, 'base64');
        const words = join(theirs, ours, Buffer.from(value.nonce, 'base64'), nonce, origin), salt = sha(words);
        const secret = join(ecdh.computeSecret(theirs), code);
        Object.assign(this, {words, name: value.name, key: derive(secret, salt, 'pairing proof'), link: derive(secret, salt, 'link key')});
        return this.tell({t: 'pair', public: ours.toString('base64'), nonce: nonce.toString('base64')});
      }
      if (value.t === 'hello') {
        const link = pairings.get(value.id) || crypto.randomBytes(32), nonce = crypto.randomBytes(32);
        const words = join(value.id, Buffer.from(value.nonce, 'base64'), nonce, origin), salt = sha(words);
        Object.assign(this, {words, key: derive(link, salt, 'connection proof'),
          ours: derive(link, salt, 'messages from harbor'), theirs: derive(link, salt, 'messages from extension')});
        const mac = this.how.liar ? crypto.randomBytes(32) : proof(this.key, this.how.repeats ? 'extension' : 'harbor', words);
        return this.tell({t: 'hello', nonce: nonce.toString('base64'), mac: mac.toString('base64')});
      }
      const good = proof(this.key, 'extension', this.words, ...(this.link ? [this.name] : [])).equals(Buffer.from(value.mac, 'base64'));
      if (!this.link) return good ? void live.push(this) : this.close();
      if (!good || this.how.refuses) return this.tell({t: 'no'});
      const id = crypto.randomBytes(16).toString('hex');
      pairings.set(id, this.link);
      const mac = this.how.liar ? crypto.randomBytes(32) : proof(this.key, 'harbor', this.words, id);
      this.tell({t: 'paired', id, mac: mac.toString('base64')});
    }
    answered(frame) {
      const value = unseal(this.theirs, this.heard || 0, frame);
      this.heard = (this.heard || 0) + 1;
      this.waiting?.(value);
    }
    /* One command and its answer, or null when none comes. */
    ask(command, args, more = {}, ms = 2500) {
      const id = this.count + 1;
      this.give(new Uint8Array(seal(this.ours, this.count++, {id, do: command, args, ...more})).buffer);
      return new Promise(yes => {
        const late = setTimeout(() => yes(null), ms);
        this.waiting = value => { clearTimeout(late); yes(value.id === id ? value : new Error('another answer')); };
      });
    }
  }
  return {Socket, said, live, pairings, opened: () => opened};
}
module.exports = {harbor, join, sha, derive, proof, seal, unseal};
