'use strict';
// background.js with a made-up browser and a Harbor written a second time (fake-harbor.cjs).
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {start, TIMES, PORTS, known} = require('../../browser-extension/linux/background.js');
const {browser, ORIGIN} = require('./fake-browser.cjs');
const {harbor} = require('./fake-harbor.cjs');
const {open, h} = require('./fake-page.cjs');

Object.assign(TIMES, {look: 5, again: 5, steady: 0, prove: 300, open: 300, click: 300, load: 300});
const CODE = 'ABCDEFGHJK23', SITE = 'https://shop.example.com';
const no = error => ({ok: false, error});

function setup({ports = {[PORTS[0]]: {}}, kept = null, url = SITE + '/cart', granted = [SITE], tabs, ...more} = {}) {
  const page = open(url, h('p', {}, 'Two lamps'), h('button', {type: 'button'}, 'Next'), h('a', {href: 'https://other.example.org/'}, 'Away'));
  const made = browser({tabs: tabs || [{id: 1, active: true, page, ...more}], granted});
  const far = harbor({code: CODE, origin: ORIGIN, ports});
  const keep = {kept, get: async () => keep.kept, put: async value => { keep.kept = value; }, clear: async () => { keep.kept = null; }};
  const it = {...made, far, page, keep};
  it.start = () => start({api: made.api, Socket: far.Socket, keep, name: 'Chromium'});
  it.running = it.start();
  return it;
}
async function until(ready) {
  for (let i = 0; i < 400; i++) { if (ready()) return; await new Promise(yes => setTimeout(yes, 5)); }
  assert.fail('it did not happen');
}
async function connected(options) {
  const it = setup(options);
  assert.equal(await it.popup({say: 'pair', code: CODE}), 'paired');
  await until(() => it.far.live.length > 0);
  it.ask = async (command, args, extra, ms) => {
    const answer = await it.far.live.at(-1).ask(command, args, extra, ms);
    if (answer) delete answer.id;
    return answer;
  };
  it.read = async () => (await it.ask('read', {tab: 1})).data;
  it.describe = async label => {
    const {page, elements} = await it.read();
    const where = {tab: 1, page, ref: elements.find(e => e.label === label).ref};
    return {...where, expect: (await it.ask('describe', where)).data};
  };
  return it;
}
// A connection keeps a timer, as it must in a browser.
const it = (name, work) => test(name, {timeout: 15000}, work);
test.after(() => setImmediate(() => process.exit(process.exitCode)));

it('unpaired, it opens no connection and asks for no alarm', async () => {
  const one = setup();
  assert.equal(await one.popup({say: 'state'}), 'unpaired');
  one.wake();
  await new Promise(yes => setTimeout(yes, 30));
  assert.equal(one.far.opened(), 0);
  assert.deepEqual(one.alarms, {});
});

it('pairing keeps only an id and a key that cannot be exported, then connects', async () => {
  const one = await connected();
  assert.deepEqual(Object.keys(one.keep.kept).sort(), ['id', 'key']);
  assert.equal(one.keep.kept.key.extractable, false);
  assert.equal(await one.popup({say: 'state'}), 'connected');
  assert.ok(!JSON.stringify(one.far.said.filter(([, raw]) => typeof raw === 'string')).includes(CODE), 'the code crossed the port');
  assert.equal(await one.popup({say: 'pair', code: CODE}), 'paired');
});

it('a wrong code, no Harbor, and one that cannot prove itself each store nothing', async () => {
  for (const [ports, code, result] of [[{[PORTS[0]]: {refuses: 1}}, CODE, 'code'], [{[PORTS[0]]: {}}, 'ABCDEFGHJK24', 'code'],
    [{}, CODE, 'absent'], [{[PORTS[1]]: {liar: 1}}, CODE, 'absent'], [{[PORTS[0]]: {}}, 'short', 'code']]) {
    const one = setup({ports});
    assert.equal(await one.popup({say: 'pair', code}), result);
    assert.equal(one.keep.kept, null);
  }
});

it('someone else on the first ports is passed over, when pairing and when connecting', async () => {
  const one = await connected({ports: {[PORTS[0]]: {liar: 1}, [PORTS[1]]: {repeats: 1}, [PORTS[3]]: {}}});
  assert.equal(one.far.live.at(-1).port, PORTS[3]);
  const told = one.far.said.filter(([port, raw]) => port !== PORTS[3] && typeof raw === 'string' && JSON.parse(raw).t !== 'pair').map(([, raw]) => JSON.parse(raw));
  const hellos = told.filter(value => value.t === 'hello');
  assert.ok(hellos.length >= 2);
  for (const hello of hellos) assert.deepEqual(Object.keys(hello).sort(), ['id', 'nonce', 't', 'v']);
  assert.ok(one.far.said.every(([port, raw]) => port === PORTS[3] || typeof raw === 'string'), 'nothing sealed went to them');
});

it('a message out of place ends the connection, and it connects again', async () => {
  for (const bad of ['{"id":1,"do":"tabs","args":{}}', new Uint8Array(40).buffer]) {
    const one = await connected(), line = one.far.live[0];
    line.give(bad);
    await until(() => line.closed && one.far.live.length === 2);
    assert.ok((await one.ask('tabs', {})).ok);
  }
});

it('after being stopped it connects again by itself with what it kept', async () => {
  const one = await connected();
  assert.deepEqual(one.alarms['harbor-link'], {delayInMinutes: 0.5, periodInMinutes: 0.5});
  one.start();
  await until(() => one.far.live.length === 2);
});

it('with Harbor away it tries less and less often, and at once when the popup opens', async () => {
  const one = setup({ports: {}});
  one.keep.kept = {id: 'b'.repeat(32), key: {}};
  const late = one.start(), waits = [];
  await late.ready;
  for (let i = 0; i < 5; i++) { await late.reach(); waits.push(one.alarms['harbor-link'].delayInMinutes); }
  assert.deepEqual(waits, [0.5, 0.5, 1, 2, 2]);
});

it('only its own list of commands, with exactly their fields', async () => {
  const one = await connected(), page = 'c'.repeat(32), on = {tab: 1, page, ref: 'e1'};
  for (const [command, args] of [['eval', {}], ['toString', {}], ['tabs', {x: 1}], ['read', {}], ['read', {tab: '1'}], ['read', {tab: 1, deep: true}],
    ['read', []], ['read', null], ['more', {tab: 1, page}], ['more', {tab: 1, page, from: -1}], ['describe', {tab: 1, ref: 'e1'}],
    ['describe', {...on, ref: 'body'}], ['describe', {...on, page: 'x'}], ['open', {url: 5}], ['click', on], ['click', {...on, expect: 'x'}],
    ['type', {...on, expect: {}}], ['choose', {...on, expect: {}, option: 1}], ['scroll', {tab: 1, page, to: 'left'}], ['forget', {now: true}]]) {
    assert.equal(known(command, args), false, command + JSON.stringify(args));
    assert.deepEqual(await one.ask(command, args), no('unsupported'));
  }
  assert.deepEqual(await one.ask('tabs', {}, {also: 1}), no('unsupported'));
  assert.deepEqual(one.calls, []);
});

it('tabs and school name only tabs on allowed sites', async () => {
  const tabs = [{id: 1, url: SITE + '/a?token=abcdef#top', active: true}, {id: 2, url: 'https://secret.example.org/'},
    {id: 3, url: SITE + '/private', incognito: true}, {id: 4, url: 'http://192.168.0.1/'}, {id: 5, url: 'https://canvas.example.edu/courses/1'}];
  const one = await connected({tabs, granted: [SITE, 'http://192.168.0.1', 'https://canvas.example.edu']});
  const school = {tab: 5, title: 'A page', url: 'https://canvas.example.edu/courses/1'};
  assert.deepEqual((await one.ask('tabs', {})).data, [{tab: 1, title: 'A page', url: SITE + '/a', active: true}, {...school, active: false}]);
  assert.deepEqual((await one.ask('school', {})).data, [school]);
  one.sites.clear();
  assert.deepEqual((await one.ask('tabs', {})).data, []);
});

it('reading needs a tab, a grant at that moment, no private window and a public address', async () => {
  assert.deepEqual(await (await connected()).ask('read', {tab: 7}), no('no_tab'));
  assert.deepEqual(await (await connected({granted: []})).ask('read', {tab: null}), no('not_allowed'));
  assert.deepEqual(await (await connected({incognito: true})).ask('read', {tab: 1}), no('private'));
  assert.deepEqual(await (await connected({url: 'http://10.0.0.1/', granted: ['http://10.0.0.1']})).ask('read', {tab: 1}), no('private'));
  const one = await connected(), got = (await one.ask('read', {tab: null})).data;
  assert.deepEqual([got.tab, got.url, got.next], [1, SITE + '/cart', null]);
  assert.match(got.text, /^Two lamps/);
  assert.equal((await one.ask('more', {tab: 1, page: got.page, from: 0})).data.text, got.text);
  one.sites.clear();
  for (const [command, args] of [['read', {tab: 1}], ['more', {tab: 1, page: got.page, from: 0}], ['describe', {tab: 1, page: got.page, ref: 'e1'}]]) {
    assert.deepEqual(await one.ask(command, args), no('not_allowed'), command);
  }
});

it('Share this page allows one reading of that page, and nothing else', async () => {
  const one = await connected({granted: []});
  assert.equal(await one.popup({say: 'share', tab: 1}), 'no', 'the browser had not let it in');
  one.tabs[0].pressed = true;
  assert.equal(await one.popup({say: 'share', tab: 1}), 'shared');
  assert.deepEqual((await one.ask('tabs', {})).data, []);
  const {page, text} = (await one.ask('read', {tab: null})).data;
  assert.match(text, /Two lamps/);
  assert.ok((await one.ask('more', {tab: 1, page, from: 0})).ok);
  assert.deepEqual(await one.ask('describe', {tab: 1, page, ref: 'e1'}), no('not_allowed'));
  assert.deepEqual(await one.ask('read', {tab: null}), no('not_allowed'));
  assert.equal(await one.popup({say: 'share', tab: 1}), 'shared');
  one.page.goTo(SITE + '/other');
  assert.deepEqual(await one.ask('read', {tab: 1}), no('changed'), 'another page in the same tab');
  assert.equal(await one.popup({say: 'share', tab: 1}), 'shared');
  const now = Date.now;
  Date.now = () => now() + TIMES.share + 1;
  try { assert.deepEqual(await one.ask('read', {tab: 1}), no('not_allowed'), 'too late'); } finally { Date.now = now; }
});

it('a click answers with the address after it, unless Harbor may not know it', async () => {
  const one = await connected();
  assert.deepEqual(await one.ask('click', await one.describe('Next')), {ok: true, data: {url: SITE + '/cart'}});
  assert.equal(one.page.find('button')._clicks, 1);
  const away = await one.describe('Away');
  one.page.win.location.assign = to => one.page.goTo(to);
  assert.deepEqual(await one.ask('click', away), {ok: true, data: {url: null}});
});

it('an action whose end is not known gets no answer, and the next one still works', async () => {
  const one = await connected(), next = await one.describe('Next');
  one.api.breaks = 'click';
  assert.equal(await one.ask('click', next, {}, 300), null);
  one.api.breaks = 'describe';        // a question may fail: nothing was done
  assert.deepEqual(await one.ask('describe', {tab: 1, page: next.page, ref: next.ref}), no('failed'));
  one.api.breaks = null;
  assert.ok((await one.ask('click', next)).ok);
});

it('one action at a time; a second is refused, not queued', async () => {
  const one = await connected(), next = await one.describe('Next');
  const [first, second] = await Promise.all([one.running.answer({id: 1, do: 'click', args: next}), one.running.answer({id: 2, do: 'click', args: next})]);
  assert.ok(first.ok);
  assert.deepEqual(second, no('failed'));
  assert.equal(one.page.find('button')._clicks, 1);
});

it('open makes a tab, never at an address Harbor leaves alone', async () => {
  const one = await connected();
  for (const url of ['http://127.0.0.1/', 'http://nas.local/']) assert.deepEqual(await one.ask('open', {url}), no('private'));
  for (const url of ['javascript:alert(1)', 'file:///etc/passwd', 'chrome://settings/', 'x']) assert.deepEqual(await one.ask('open', {url}), no('forbidden'));
  assert.deepEqual(one.calls, []);
  assert.deepEqual(await one.ask('open', {url: SITE + '/new'}), {ok: true, data: {tab: 91, url: SITE + '/new'}});
  assert.deepEqual(await one.ask('open', {url: 'https://unknown.example.org/'}), {ok: true, data: {tab: 92, url: null}});
});

it('forget, from Harbor or the popup, drops the key and the connection', async () => {
  for (const how of [one => one.ask('forget', {}), one => one.popup({say: 'forget'})]) {
    const one = await connected();
    await how(one);
    await until(() => one.far.live[0].closed);
    assert.equal(one.keep.kept, null);
    assert.deepEqual(one.alarms, {});
    const opened = one.far.opened();
    one.wake();
    await new Promise(yes => setTimeout(yes, 40));
    assert.equal(one.far.opened(), opened);
    assert.equal(await one.popup({say: 'state'}), 'unpaired');
  }
});

it('only the popup is listened to', async () => {
  const one = setup(), id = one.api.runtime.id;
  for (const sender of [{id, url: SITE + '/'}, {id: 'other', url: ORIGIN + '/popup.html'}, {id}]) {
    assert.equal(await one.popup({say: 'state'}, sender), 'refused');
  }
  for (const message of [{say: 'constructor'}, {}, null, 'state']) assert.equal(await one.popup(message), 'refused');
});
