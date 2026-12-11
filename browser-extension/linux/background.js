/*
 * The half that stays: the pairing, the connection to Harbor on this computer, and the
 * answers to its commands. The design and the list of commands: docs/linux/BROWSER_LINK.md.
 *
 * IMPORTANT rules:
 * - Until Harbor's proof has been checked, only the pairing's id and a random number are sent.
 * - Nothing from pairing is stored before Harbor's proof of the code has been checked.
 * - The commands are a closed list with exact arguments. Anything else is `unsupported`.
 * - An error says nothing was done. An action whose end is not known gets no answer at all.
 * - This script can be stopped at any moment and started again by an event, so what must
 *   outlive it is in IndexedDB (the pairing) or storage.session (a shared page).
 */
'use strict';

// Firefox loads these from the manifest instead.
if (typeof importScripts === 'function') importScripts('shared/private-filter.js', 'address.js', 'wire.js');

(function () {
  const NODE = typeof module !== 'undefined' && module.exports;
  const A = NODE ? require('./address.js') : globalThis.HarborAddress;
  const W = NODE ? require('./wire.js') : globalThis.HarborWire;
  const F = NODE ? require('../shared/private-filter.js') : globalThis.HarborPrivateFilter;

  // The same list as PORTS in service/browser/link/listener.py; a test compares them.
  const PORTS = [8768, 8769, 8771, 8772];
  const ALARM = 'harbor-link';
  const PAGE_FILES = ['shared/private-filter.js', 'shared/live-acquisition.js', 'shared/model-view.js',
    'address.js', 'page.js'];
  const ERRORS = new Set(['no_tab', 'not_allowed', 'private', 'changed', 'gone', 'forbidden', 'unsupported', 'failed']);
  // Harbor waits 20 seconds for a reading and 30 for an action, so each of these is shorter.
  const TIMES = {open: 2000, prove: 6000, page: 10000, click: 10000, load: 20000, look: 200,
    awake: 20000, again: 1000, steady: 5000, share: 5 * 60000};
  const RETRY_MINUTES = [0.5, 0.5, 1, 2];

  const within = (promise, ms) => {
    let timer;
    return Promise.race([promise, new Promise((_, no) => { timer = setTimeout(() => no(new Error('too late')), ms); })])
      .finally(() => clearTimeout(timer));
  };
  const exactly = (value, keys) => value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));

  // -- what each command takes ---------------------------------------------------------

  const whole = value => Number.isSafeInteger(value) && value >= 0;
  const ref = value => typeof value === 'string' && /^e[0-9]{1,9}$/.test(value);
  const ON_PAGE = {tab: whole, page: value => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)};
  const expect = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const string = value => typeof value === 'string';
  const COMMANDS = {
    tabs: {}, school: {}, forget: {},
    read: {tab: value => value === null || whole(value)},
    more: {...ON_PAGE, from: whole},
    describe: {...ON_PAGE, ref},
    open: {url: string},
    click: {...ON_PAGE, ref, expect},
    type: {...ON_PAGE, ref, expect, text: string},
    choose: {...ON_PAGE, ref, expect, option: string},
    scroll: {...ON_PAGE, to: value => value === 'up' || value === 'down' || ref(value)},
  };
  const ACTIONS = new Set(['open', 'click', 'type', 'choose', 'scroll']);
  function known(command, args) {
    const wants = string(command) && Object.hasOwn(COMMANDS, command) ? COMMANDS[command] : null;
    return wants !== null && exactly(args, Object.keys(wants)) &&
      Object.entries(wants).every(([name, good]) => good(args[name]));
  }

  // -- where the pairing is kept ----------------------------------------------------------

  /* IndexedDB, because it can hold a key that no code can read out; storage.local cannot. */
  function keeper() {
    const done = request => new Promise((yes, no) => {
      request.onsuccess = () => yes(request.result);
      request.onerror = () => no(request.error);
    });
    async function use(mode, work) {
      const opening = indexedDB.open('harbor', 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore('pairing');
      const db = await done(opening);
      try {
        const turn = db.transaction('pairing', mode);
        const ended = new Promise((yes, no) => {
          turn.oncomplete = yes;
          turn.onabort = () => no(turn.error);
        });
        const result = await done(work(turn.objectStore('pairing')));
        await ended;
        return result;
      } finally { db.close(); }
    }
    return {get: () => use('readonly', store => store.get('it')),
      put: value => use('readwrite', store => store.put(value, 'it')),
      clear: () => use('readwrite', store => store.delete('it'))};
  }

  function browserName() {
    const brands = (navigator.userAgentData?.brands || []).map(one => one.brand).join(' ') + ' ' + navigator.userAgent;
    const found = [['Edg', 'Edge'], ['Brave', 'Brave'], ['Vivaldi', 'Vivaldi'], ['Opera|OPR', 'Opera'],
      ['Firefox', 'Firefox'], ['Google Chrome', 'Chrome'], ['Chromium', 'Chromium']]
      .find(([sign]) => new RegExp(sign).test(brands));
    return found ? found[1] : 'Browser';
  }

  // -- one connection ------------------------------------------------------------------------

  /* A socket read one message at a time. next() throws once it is closed. */
  async function dial(Socket, port) {
    const socket = new Socket('ws://127.0.0.1:' + port + '/link');
    socket.binaryType = 'arraybuffer';
    const come = [], waiting = [];
    let closed = false;
    const line = {
      send: value => socket.send(value),
      close: () => socket.close(),
      next: () => come.length ? Promise.resolve(come.shift())
        : closed ? Promise.reject(new Error('closed')) : new Promise((yes, no) => waiting.push({yes, no})),
      /* One message of the opening exchange, with exactly these fields. */
      async said(...kinds) {
        const raw = await line.next();
        const value = string(raw) && raw.length <= 4096 ? JSON.parse(raw) : null;
        for (const [kind, ...fields] of kinds) if (value?.t === kind && exactly(value, ['t', ...fields])) return value;
        throw new W.WireError('unexpected message');
      },
    };
    const opened = new Promise((yes, no) => {
      socket.onopen = yes;
      socket.onclose = socket.onerror = () => {
        closed = true;
        no(new Error('closed'));
        for (const one of waiting.splice(0)) one.no(new Error('closed'));
      };
    });
    socket.onmessage = event => {
      if (waiting.length) waiting.shift().yes(event.data);
      else if (come.length < 32) come.push(event.data);
      else socket.close();                  // Harbor never has so many questions open
    };
    try { await within(opened, TIMES.open); } catch (error) { socket.close(); throw error; }
    return line;
  }

  function start({api, Socket = globalThis.WebSocket, keep = keeper(), ports = PORTS, name = browserName()}) {
    const origin = api.runtime.getURL('').replace(/\/$/, '');
    let pairing = null;         // {id, key}
    let live = null;            // the connection whose proofs both passed
    let trying = null, failures = 0, acting = false, awake = null;
    let shared = null;          // {tab, page, until}: one reading the person allowed
    let sharedRead = null;      // {tab, page}: that reading, so that `more` can finish it

    const ready = (async () => {
      const kept = await api.storage.session.get({shared: null, sharedRead: null, failures: 0}).catch(() => ({}));
      shared = kept.shared || null;
      sharedRead = kept.sharedRead || null;
      failures = kept.failures || 0;
      pairing = (await keep.get().catch(() => null)) || null;
    })();
    const remember = () => api.storage.session.set({shared, sharedRead, failures}).catch(() => {});

    // -- reaching Harbor -----------------------------------------------------------------

    async function pair(code) {
      await ready;
      if (pairing) return 'paired';
      if (!W.CODE.test(code)) return 'code';
      let refused = false;
      for (const port of ports) {
        let line = null, made = null;
        try {
          line = await dial(Socket, port);
          made = await within(offer(line, code), TIMES.prove);
        } catch (_) { continue; } finally { line?.close(); }
        if (made === null) { refused = true; continue; }
        try { await keep.put(made); } catch (_) { return 'storage'; }
        pairing = made;
        reach();
        return 'paired';
      }
      return refused ? 'code' : 'absent';
    }
    /* The new pairing, null when Harbor said no. Throws when the other side proves nothing. */
    async function offer(line, code) {
      const ours = await W.pairingKeys(), nonce = W.nonce();
      line.send(JSON.stringify({t: 'pair', v: 1, public: W.b64(ours.public), nonce: W.b64(nonce), name}));
      const said = await line.said(['pair', 'public', 'nonce']);
      const theirs = W.unb64(said.public, 65);
      const {proof, linkKey} = await W.finish(await W.agree(ours.secret, theirs), code, ours.public, theirs,
        nonce, W.unb64(said.nonce, 32), origin);
      line.send(JSON.stringify({t: 'proof', mac: await proof.make(name)}));
      const answer = await line.said(['paired', 'id', 'mac'], ['no']);
      if (answer.t === 'no') return null;
      if (!/^[0-9a-f]{32}$/.test(answer.id) || !await proof.check(answer.mac, answer.id)) throw new W.WireError('wrong proof');
      return {id: answer.id, key: linkKey};
    }

    /* Try every port once. One attempt at a time, whoever asks. */
    function reach() {
      if (live || !pairing) return Promise.resolve();
      trying ||= (async () => {
        const mine = pairing;
        for (const port of ports) {
          let line = null;
          try {
            line = await dial(Socket, port);
            const link = await within(greet(line, mine), TIMES.prove);
            if (pairing !== mine) throw new Error('disconnected meanwhile');
            begin(line, link);
            return;
          } catch (_) { line?.close(); }
        }
        later();
      })().finally(() => { trying = null; });
      return trying;
    }
    async function greet(line, {id, key}) {
      const nonce = W.nonce();
      line.send(JSON.stringify({t: 'hello', v: 1, id, nonce: W.b64(nonce)}));
      const said = await line.said(['hello', 'nonce', 'mac']);
      const link = await W.connection(key, id, nonce, W.unb64(said.nonce, 32), origin);
      if (!await link.proof.check(said.mac)) throw new W.WireError('wrong proof');
      line.send(JSON.stringify({t: 'proof', mac: await link.proof.make()}));
      return link;
    }
    /* A timer does not survive this script being stopped; an alarm starts it again. */
    function later() {
      if (!pairing) return;
      const minutes = RETRY_MINUTES[Math.min(failures, RETRY_MINUTES.length - 1)];
      failures += 1;
      remember();
      api.alarms.create(ALARM, {delayInMinutes: minutes, periodInMinutes: minutes});
    }

    function begin(line, link) {
      const since = Date.now();
      live = line;
      // The browser stops a background script after 30 quiet seconds, and Harbor's pings do
      // not count as activity. A call to the browser does; the alarm covers the rest.
      awake = setInterval(() => { Promise.resolve(api.runtime.getPlatformInfo()).catch(() => {}); }, TIMES.awake);
      api.alarms.create(ALARM, {delayInMinutes: 0.5, periodInMinutes: 0.5});
      listen(line, link).catch(() => {}).finally(() => {
        line.close();
        if (live !== line) return;
        live = null;
        clearInterval(awake);
        // One that ended at once was not wanted: then no faster than the usual attempts.
        if (Date.now() - since < TIMES.steady) return later();
        failures = 0;
        setTimeout(reach, TIMES.again);
      });
    }
    async function listen(line, link) {
      let sending = Promise.resolve();
      const say = answer => {                // sealed and sent in one order
        sending = sending.then(async () => line.send(await link.seal(answer))).catch(() => line.close());
        return sending;
      };
      for (;;) {
        const frame = await line.next();
        if (string(frame)) throw new W.WireError('not sealed');
        const asked = JSON.parse(new TextDecoder().decode(await link.open(frame)));
        if (!expect(asked) || !Number.isSafeInteger(asked.id)) throw new W.WireError('not a command');
        answer(asked).then(async result => {
          if (result === null) return;
          let raw = new TextEncoder().encode(JSON.stringify({id: asked.id, ...result}));
          if (raw.length > W.MAX_MESSAGE - 64) {
            raw = new TextEncoder().encode(JSON.stringify({id: asked.id, ok: false, error: 'failed'}));
          }
          await say(raw);
          if (asked.do === 'forget' && result.ok) line.close();
        }).catch(() => line.close());
      }
    }

    async function forget() {
      await ready;
      await keep.clear();
      pairing = null;
      shared = sharedRead = null;
      failures = 0;
      await remember();
      api.alarms.clear(ALARM);
    }

    // -- answering --------------------------------------------------------------------------

    /* What goes back, or null when an action's end is not known. */
    async function answer(asked) {
      const no = error => ({ok: false, error: ERRORS.has(error) ? error : 'failed'});
      if (!exactly(asked, ['id', 'do', 'args']) || !known(asked.do, asked.args)) return no('unsupported');
      const action = ACTIONS.has(asked.do);
      if (action && acting) return no('failed');
      if (action) acting = true;
      try {
        const result = await commands[asked.do](asked.args);
        return result === null ? null : result.error ? no(result.error) : {ok: true, data: result.data};
      } catch (_) {
        return no('failed');            // each command turns a doubtful end into null itself
      } finally { if (action) acting = false; }
    }

    const allowed = url => api.permissions.contains({origins: [A.pattern(url)]});
    /* The tab if Harbor may use it now, else {error}. A browser hides the address of a tab
     * on a site that was not allowed. */
    async function usable(id, once = false) {
      let tab;
      try { tab = await api.tabs.get(id); } catch (_) { return {error: 'no_tab'}; }
      if (tab.incognito !== false) return {error: 'private'};
      if (!/^https?:/.test(tab.url || '')) return {error: 'not_allowed'};
      const url = A.usable(tab.url);
      if (url === null) return {error: 'private'};
      return once || await allowed(url) ? {tab, url} : {error: 'not_allowed'};
    }
    async function listed(wanted) {
      const [front] = await api.tabs.query({active: true, lastFocusedWindow: true});
      const out = [];
      for (const tab of await api.tabs.query({})) {
        const url = tab.incognito === false ? A.usable(tab.url) : null;
        if (url === null || !wanted(url) || !await allowed(url)) continue;
        out.push({tab: tab.id, title: F.redact(tab.title || '').slice(0, 300), url: A.shown(url.href), active: tab.id === front?.id});
        if (out.length === 50) break;
      }
      return out;
    }
    /* A page that led to a site not allowed, or to a private address, has no address here. */
    async function addressOf(id) {
      const found = await usable(id);
      return found.error ? null : A.shown(found.url.href);
    }

    const inject = tab => within(api.scripting.executeScript({target: {tabId: tab}, files: PAGE_FILES}), TIMES.page);
    /* Run one command in the page; undefined when the page gave no answer. */
    async function inPage(tab, command, args) {
      const [got] = await within(api.scripting.executeScript({target: {tabId: tab}, args: [command, args],
        func: (name, given) => globalThis.HarborPage ? globalThis.HarborPage.run(name, given) : {error: 'changed'}}), TIMES.page);
      return got?.result || undefined;
    }
    async function ask(tab, command, args, once) {
      const found = await usable(tab, once);
      return found.error ? found : await inPage(tab, command, args) || {error: 'failed'};
    }
    async function onPage(command, {tab, ...args}) {
      const found = await usable(tab);
      if (found.error) return found;
      const got = await inPage(tab, command, args).catch(() => undefined);
      return !got || got.unknown ? null : got;
    }
    /* When the page has finished loading, or after `ms`. */
    async function settled(id, ms) {
      const end = Date.now() + ms;
      let calm = 0, last = null;
      while (calm < 2 && Date.now() < end) {
        await new Promise(yes => setTimeout(yes, TIMES.look));
        const tab = await api.tabs.get(id).catch(() => null);
        if (tab === null) return;
        calm = tab.status === 'complete' && tab.url === last ? calm + 1 : 0;
        last = tab.url;
      }
    }

    /* The shared page, if this reading may use it. It is used up before the page is read. */
    function takeShared(tab) {
      const one = shared;
      if (one === null || (tab !== null && tab !== one.tab)) return null;
      shared = null;
      remember();
      return Date.now() < one.until ? one : null;
    }

    const commands = {
      tabs: async () => ({data: await listed(() => true)}),
      school: async () => ({data: (await listed(url => A.school(url.href))).map(({active, ...tab}) => tab)}),
      async read({tab}) {
        const once = takeShared(tab);
        let id = once ? once.tab : tab;
        if (id === null) {
          const [front] = await api.tabs.query({active: true, lastFocusedWindow: true});
          if (!front) return {error: 'no_tab'};
          id = front.id;
        }
        const found = await usable(id, once !== null);
        if (found.error) return found;
        await inject(id);
        const got = await ask(id, 'read', once ? {page: once.page} : {}, once !== null);
        if (!got.data) return got;
        sharedRead = once ? {tab: id, page: once.page} : null;
        remember();
        return {data: {tab: id, ...got.data}};
      },
      more: ({tab, ...args}) =>
        ask(tab, 'more', args, sharedRead !== null && sharedRead.tab === tab && sharedRead.page === args.page),
      describe: ({tab, ...args}) => ask(tab, 'describe', args),
      async open({url}) {
        const to = A.usable(url);
        if (to === null) return {error: /^https?:/i.test(url) ? 'private' : 'forbidden'};
        const tab = await api.tabs.create({url: to.href, active: true});
        await settled(tab.id, TIMES.load);
        return {data: {tab: tab.id, url: await addressOf(tab.id).catch(() => null)}};
      },
      async click(args) {
        const got = await onPage('click', args);
        if (!got?.data) return got;
        await settled(args.tab, TIMES.click);
        return {data: {url: await addressOf(args.tab).catch(() => null)}};
      },
      type: args => onPage('type', args),
      choose: args => onPage('choose', args),
      scroll: args => onPage('scroll', args),
      async forget() {
        await forget();
        return {data: {}};
      },
    };

    // -- the popup -----------------------------------------------------------------------------

    /* The person pressed "Share this page": the browser lets this extension into that one
     * tab until it goes elsewhere, and this lets Harbor read it once in that time. */
    async function share(id) {
      const found = await usable(id, true);
      if (found.error) return 'no';
      await inject(id);
      const got = await inPage(id, 'look', {});
      if (!got?.data) return 'no';
      shared = {tab: id, page: got.data.page, until: Date.now() + TIMES.share};
      await remember();
      return 'shared';
    }
    const requests = {
      async state() {
        await ready;
        reach();
        return pairing === null ? 'unpaired' : live ? 'connected' : 'away';
      },
      pair: ({code}) => string(code) ? pair(code) : 'code',
      share: ({tab}) => whole(tab) ? share(tab) : 'no',
      async forget() {
        await forget();
        live?.close();
        return 'unpaired';
      },
    };
    api.runtime.onMessage.addListener((message, sender, reply) => {
      // Only our own popup. The scripts in pages have the same id but another address.
      if (sender.id !== api.runtime.id || sender.url !== api.runtime.getURL('popup.html') ||
          !string(message?.say) || !Object.hasOwn(requests, message.say)) return false;
      Promise.resolve().then(() => requests[message.say](message)).then(reply, () => reply('failed'));
      return true;
    });
    const wake = () => { ready.then(reach); };
    api.alarms.onAlarm.addListener(wake);
    api.runtime.onStartup.addListener(wake);
    wake();
    return {reach, ready, answer};
  }

  if (NODE) module.exports = {start, PORTS, TIMES, known};
  else start({api: globalThis.browser ?? globalThis.chrome});
})();
