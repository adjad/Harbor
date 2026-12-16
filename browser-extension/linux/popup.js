/* The panel behind Harbor's button. background.js holds the connection; this asks it.
 * Words from a page or a site are put in with textContent only. */
'use strict';

(function () {
  const api = globalThis.browser ?? globalThis.chrome;
  const A = globalThis.HarborAddress;
  const at = id => document.getElementById(id);
  const STATES = {unpaired: 'Not connected', connected: 'Connected', away: 'Harbor isn’t running'};
  const PAIRING = {
    code: 'That code didn’t work. Check it, or get a new one in Harbor.',
    absent: 'Harbor isn’t showing a code. Choose Connect a browser in Harbor first.',
    storage: 'This browser couldn’t save the connection. Try again.',
    failed: 'That didn’t work. Try again.',
  };
  let tab = null, url = null, state = null;

  const ask = message => api.runtime.sendMessage(message).catch(() => 'failed');
  function say(words, bad = false) {
    at('said').textContent = words;
    at('said').classList.toggle('bad', bad);
  }

  async function draw() {
    const allowed = url !== null && await api.permissions.contains({origins: [A.pattern(url)]});
    at('state').textContent = STATES[state] || 'Something went wrong';
    at('unpaired').hidden = state !== 'unpaired';
    at('away').hidden = state !== 'away';
    at('paired').hidden = state !== 'connected' && state !== 'away';
    at('site').hidden = state !== 'connected' && !(state === 'away' && allowed);
    at('host').textContent = url === null ? 'This page' : url.hostname;
    at('about').textContent = url === null ? 'Harbor can’t use this page.'
      : allowed ? 'Harbor can read this site when you ask it to. It asks you before it clicks or types.'
        : 'Allow Harbor here, or share only this page, once.';
    at('allow').hidden = url === null || allowed;
    at('share').hidden = url === null || allowed || state !== 'connected';
    at('stop').hidden = !allowed;
  }
  async function refresh() {
    const now = await ask({say: 'state'});
    if (now === state) return;
    state = now;
    await draw();
    if (state === 'unpaired') at('code').focus();
  }

  at('unpaired').addEventListener('submit', async event => {
    event.preventDefault();
    const code = at('code').value.toUpperCase().replace(/[\s-]/g, '');
    if (!/^[A-Z0-9]{12}$/.test(code)) return say('The code has 12 letters and numbers.', true);
    const button = event.target.querySelector('button');
    button.disabled = true;
    say('Connecting…');
    const result = await ask({say: 'pair', code});
    button.disabled = false;
    if (result !== 'paired') return say(PAIRING[result] || PAIRING.failed, true);
    say('This browser is connected. Harbor can’t see any site until you allow it.');
    await refresh();
  });
  // The browser shows its own question, and only if it is asked straight from the press.
  at('allow').addEventListener('click', () => {
    api.permissions.request({origins: [A.pattern(url)]}).then(given => {
      say(given ? 'Harbor can now read this site when you ask.' : '');
      return draw();
    }).catch(() => say(PAIRING.failed, true));
  });
  at('stop').addEventListener('click', async () => {
    const gone = await api.permissions.remove({origins: [A.pattern(url)]}).catch(() => false);
    say(gone ? 'Harbor can no longer use this site.' : PAIRING.failed, !gone);
    await draw();
  });
  at('share').addEventListener('click', async () => {
    const shared = await ask({say: 'share', tab: tab.id}) === 'shared';
    say(shared ? 'Harbor can read this page once in the next 5 minutes. Ask it about the page now.'
      : 'Harbor can’t read this page.', !shared);
  });
  at('forget').addEventListener('click', async () => {
    const done = await ask({say: 'forget'}) === 'unpaired';
    say(done ? 'Disconnected. You can also remove this browser in Harbor.' : PAIRING.failed, !done);
    await refresh();
  });

  (async () => {
    // Opening this panel lets the extension see the address of the tab it was opened on.
    [tab] = await api.tabs.query({active: true, currentWindow: true});
    url = tab && tab.incognito === false ? A.usable(tab.url) : null;
    await refresh();
    setInterval(refresh, 1000);
  })();
})();
