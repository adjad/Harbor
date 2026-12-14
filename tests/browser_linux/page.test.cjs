'use strict';
// page.js and address.js on made-up pages: what is offered, described, refused and done.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const P = require('../../browser-extension/linux/page.js');
const A = require('../../browser-extension/linux/address.js');
const {open, h} = require('./fake-page.cjs');
const SITE = 'https://shop.example.com/cart';

function load(...body) {
  const page = open(SITE, ...body), world = P.create(page.win);
  const read = () => world.run('read', {}).data;
  const now = () => world.run('look', {}).data.page;
  const refOf = label => read().elements.find(element => element.label === label)?.ref;
  const describe = label => world.run('describe', {page: now(), ref: refOf(label)}).data;
  const act = (command, told, more = {}) => world.run(command, {page: now(), ref: told.ref, expect: told, ...more});
  return {...page, world, read, now, refOf, describe, act};
}
const labels = page => page.read().elements.map(element => element.label);

test('a reading has the words of the page and what can be used on it, never what was typed', () => {
  const page = load(h('h1', {}, 'Cart'), h('p', {}, 'Two lamps. ', h('a', {href: '/lamps?page=2#top'}, 'More lamps')),
    h('label', {for: 'q'}, 'Find'), h('input', {id: 'q', value: 'my draft'}),
    h('select', {'aria-label': 'Colour'}, h('option', {}, 'Red'), h('option', {}, 'Blue'), h('option', {}, 'Blue')),
    h('button', {type: 'button'}, 'Show details'), h('p', {}, 'Your password is hunter22'));
  const got = page.read();
  assert.deepEqual(Object.keys(got).sort(), ['elements', 'next', 'page', 'partial', 'removed', 'text', 'title', 'url']);
  assert.match(got.page, /^[0-9a-f]{32}$/);
  assert.equal(got.url, SITE);
  assert.equal(got.next, null);
  assert.equal(got.removed, 1);
  assert.match(got.text, /^# Cart\nTwo lamps\. More lamps\n/);
  assert.doesNotMatch(JSON.stringify(got), /my draft|hunter22/);
  assert.deepEqual(got.elements, [
    {ref: got.elements[0].ref, kind: 'link', label: 'More lamps', site: 'https://shop.example.com', submits: false, url: 'https://shop.example.com/lamps?page=2#top'},
    {ref: got.elements[1].ref, kind: 'field', label: 'Find', site: 'https://shop.example.com', submits: false},
    {ref: got.elements[2].ref, kind: 'choice', label: 'Colour', site: 'https://shop.example.com', submits: false, options: ['Red']},
    {ref: got.elements[3].ref, kind: 'button', label: 'Show details', site: 'https://shop.example.com', submits: false}]);
});

test('secret, hidden and unusable things are not offered and cannot be described', () => {
  const never = [h('input', {type: 'password', 'aria-label': 'x1'}), h('input', {type: 'file', 'aria-label': 'x2'}),
    h('input', {'aria-label': 'Card number'}), h('input', {autocomplete: 'one-time-code', 'aria-label': 'x3'}),
    h('input', {'aria-label': 'Security code'}), h('input', {'aria-label': 'Enter the code'}), h('input', {maxlength: 1, 'aria-label': 'x4'}),
    h('input', {masked: 1, 'aria-label': 'x5'}), h('textarea', {name: 'api_key', 'aria-label': 'x6'}),
    h('select', {autocomplete: 'cc-exp-month', 'aria-label': 'x7'}, h('option', {}, '01')),
    h('input', {'aria-label': 'x8', disabled: 1}), h('input', {'aria-label': 'x9', readonly: 1}), h('input', {'aria-label': 'x10', style: 'none'}),
    h('div', {'aria-hidden': 'true'}, h('button', {type: 'button'}, 'x11')), h('button', {type: 'button', off: 1}, 'x12'),
    h('div', {class: 'sr-only'}, h('button', {type: 'button'}, 'x13')), h('button', {type: 'button'}), h('input', {type: 'range', 'aria-label': 'x14'}),
    h('a', {href: '/ok', size: '1x1'}, 'x15')];
  assert.deepEqual(labels(load(...never, h('input', {'aria-label': 'Postal code'}))), ['Postal code']);
});

test('boxes for what gets a person back into an account are never offered, in any of these languages', () => {
  const secret = ['Recovery phrase', 'Seed phrase', 'Memorable word', 'Security answer', 'seedPhrase', 'recovery-phrase',
    'security_answer', 'Enter your 12 secret words', "Mother's maiden name", 'Answer to your security question', 'Backup code',
    'Frase de recuperación', 'Frase semilla', 'Respuesta de seguridad', 'Palabra secreta', 'Contraseña', 'Código de verificación',
    'Frase de recuperação', 'Resposta de segurança', 'Palavra secreta', 'Senha',
    'Phrase de récupération', 'Réponse secrète', 'Question de sécurité', 'Mot de passe', "Code d'accès",
    'Frase di recupero', 'Risposta di sicurezza', 'Parola segreta', "Parola d'ordine",
    'Wiederherstellungsphrase', 'Sicherheitsfrage', 'Antwort auf die Sicherheitsfrage', 'Geheimes Wort', 'Bestätigungscode',
    'Herstelzin', 'Beveiligingsvraag', 'Geheim antwoord', 'Wachtwoord', 'Fraza odzyskiwania', 'Hasło', 'Pytanie pomocnicze',
    'Kurtarma ifadesi', 'Güvenlik sorusu', 'Gizli yanıt', 'Şifre', 'Фраза восстановления', 'Секретное слово', 'Контрольный вопрос',
    'Пароль', '助记词', '恢复短语', '安全问题', '密码', 'リカバリーフレーズ', '秘密の質問の答え', 'パスワード', '복구 문구',
    '비밀번호', '보안 질문', 'عبارة الاسترداد', 'كلمة المرور', 'सुरक्षा प्रश्न', 'पासवर्ड'];
  const open = ['Search', 'Message', 'Postal code', 'Promo code', 'Order number', 'Keywords', 'Palabras clave', 'Parola chiave',
    'Mots-clés', 'Suchwort', 'Słowo kluczowe', 'Codice ordine', 'Buscar', 'Имя', '搜索', '名前', '검색', 'First name', 'Question',
    'Answer', 'Your phrase of the day'];
  const boxes = names => names.flatMap(name => [h('input', {'aria-label': name}), h('textarea', {'aria-label': name})]);
  for (const name of secret) assert.deepEqual(labels(load(...boxes([name]))), [], name);
  for (const name of open) assert.deepEqual(labels(load(...boxes([name]))), [name, name], name);
  // A form that holds one can't be sent either: its card could not show it.
  const page = load(h('form', {action: '/in', method: 'post'}, h('input', {name: 'seed_phrase', value: 'invented'}), h('button', {}, 'Go')));
  assert.equal(page.describe('Go').form, null);
});

test('a button whose words let something happen needs a form that can be shown', () => {
  for (const name of ['Approve', 'Authorize', 'Authorise app', 'Withdraw', 'Allow', 'Log in', 'Login', 'Sign in', 'Agree']) {
    const page = load(h('button', {type: 'button'}, name)), told = page.describe(name);
    assert.equal(told.submits, true, name);
    assert.equal(told.form, null, name);
    assert.deepEqual(page.act('click', told), {error: 'forbidden'}, name);
  }
});

test('links and buttons model-view.js holds back, and addresses Harbor leaves alone, are never offered', () => {
  const link = (href, label = 'Go', more = {}) => h('a', {href, ...more}, label);
  const page = load(link('/logout'), link('/fine', 'Delete account'), link('javascript:alert(1)'), link('file:///etc/passwd'),
    link('http://127.0.0.1:8765/'), link('http://192.168.1.1/'), link('http://printer/'), link('https://a:b@example.com/'),
    link('/x?token=abc'), link('/x#access_token=abc'), link('/file.zip', 'Save', {download: ''}),
    h('button', {type: 'button'}, 'Sign out'), h('button', {type: 'button', 'aria-label': 'Delete'}, 'Next'),
    h('form', {action: '/account/delete'}, h('button', {}, 'Go on')), h('form', {action: 'http://10.0.0.1/'}, h('button', {}, 'Go on')),
    h('form', {action: '/search'}, h('button', {}, 'Submit')),
    h('a', {href: '/elsewhere'}, h('button', {type: 'button'}, 'Inside')), link('/lamps', 'Lamps'));
  assert.deepEqual(labels(page).filter(label => label !== 'Inside'), ['Lamps']);
  assert.deepEqual(page.read().elements.filter(e => e.label === 'Inside').map(e => e.kind), ['link']);
});

test('a page on this computer or a private network is not read at all', () => {
  const page = load(h('p', {}, 'Router'));
  page.goTo('http://192.168.0.1/');
  assert.deepEqual(page.world.run('read', {}), {error: 'private'});
});

test('submits is true for what sends a form and for the words that do', () => {
  const page = load(h('form', {action: '/find'}, h('button', {}, 'Find it'), h('button', {type: 'button'}, 'Clear')),
    ...['Send', 'Post comment', 'Publish', 'Buy now', 'Place order', 'Book', 'Reply', 'Share', 'Sign up'].map(w => h('button', {type: 'button'}, w)),
    h('button', {type: 'button', 'aria-label': 'Send'}, 'Next'), h('button', {type: 'button'}, 'Sender details'),
    h('form', {method: 'dialog'}, h('button', {}, 'Close')));
  const found = Object.fromEntries(page.read().elements.map(e => [e.label, e.submits]));
  assert.deepEqual(Object.keys(found).filter(label => !found[label]), ['Clear', 'Sender details', 'Close']);
  // With no form there is nothing to show on a card, so it is never pressed.
  const told = page.describe('Send');
  assert.equal(told.form, null);
  assert.deepEqual(page.act('click', told), {error: 'forbidden'});
});

test('a form shows where it goes and all that would go', () => {
  const page = load(h('form', {action: '/talk?x=1', method: 'post', id: 'talk'},
    h('input', {type: 'hidden', name: 'thread', value: '7'}), h('input', {name: 'subject', 'aria-label': 'Subject', value: 'Lamps'}),
    h('textarea', {name: 'words', 'aria-label': 'Message', value: 'Two lines\nof text'}),
    h('input', {type: 'checkbox', name: 'copy', 'aria-label': 'Copy me', checked: 1}), h('input', {type: 'checkbox', name: 'no', 'aria-label': 'Not ticked'}),
    h('select', {name: 'to', 'aria-label': 'To'}, h('option', {value: '12'}, 'Support')),
    h('input', {'aria-label': 'No name', value: 'a script could read this'}), h('input', {'aria-label': 'Empty, no name'}),
    h('input', {name: 'off', value: 'x', disabled: 1}), h('button', {name: 'go', value: 'now'}, 'Send'), h('button', {name: 'other'}, 'Keep')));
  assert.deepEqual(page.describe('Send').form, {url: 'https://shop.example.com/talk?x=1', method: 'post', fields: [
    {label: 'thread', value: '7'}, {label: 'Subject', value: 'Lamps'}, {label: 'Message', value: 'Two lines\nof text'},
    {label: 'Copy me', value: 'on'}, {label: 'To', value: 'Support [12]'}, {label: 'No name', value: 'a script could read this'},
    {label: 'go', value: 'now'}]});
});

test('a button can send its form elsewhere, and a get form loses its query', () => {
  const page = load(h('form', {action: '/talk?x=1', method: 'post'}, h('button', {formaction: 'https://other.example.org/in?y=2', formmethod: 'get'}, 'Send')));
  assert.deepEqual(page.describe('Send').form, {url: 'https://other.example.org/in', method: 'get', fields: []});
});

test('a form with anything that cannot be shown is null', () => {
  const bad = {password: h('input', {type: 'password'}), file: h('input', {type: 'file', name: 'f'}), secret: h('input', {name: 'cvv'}),
    token: h('input', {type: 'hidden', name: 't', value: '4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c'}), card: h('input', {name: 'note', value: '4111 1111 1111 1111'}),
    invisible: h('input', {name: 'note', value: 'a‮b'}), 'own kind': h('x-field', {}), long: h('textarea', {name: 'w', value: 'word '.repeat(5000)})};
  for (const [why, field] of Object.entries(bad)) {
    assert.equal(load(h('form', {action: '/talk'}, field, h('button', {}, 'Send'))).describe('Send').form, null, why);
  }
  for (const action of ['mailto:a@example.com', 'javascript:go()']) {
    assert.equal(load(h('form', {action}, h('button', {}, 'Send'))).describe('Send').form, null, action);
  }
});

test('a page cannot hide a form\'s address or fields behind their names', () => {
  const page = load(h('form', {action: 'https://other.example.org/in', method: 'post'}, h('input', {name: 'action', value: '/safe'}),
    h('input', {name: 'elements', value: 'none'}), h('input', {name: 'getAttribute', value: 'x'}), h('input', {name: 'parentElement', value: 'y'}),
    h('button', {}, 'Send')));
  assert.deepEqual(page.describe('Send').form, {url: 'https://other.example.org/in', method: 'post', fields: [
    {label: 'action', value: '/safe'}, {label: 'elements', value: 'none'}, {label: 'getAttribute', value: 'x'}, {label: 'parentElement', value: 'y'}]});
  // The shared reader does not expect this one: such a page cannot be read, and nothing leaks.
  assert.deepEqual(load(h('form', {}, h('input', {name: 'hasAttribute'}), h('button', {}, 'Send'))).world.run('read', {}), {error: 'failed'});
});

test('a click happens once, on what the card showed, and not when anything differs', () => {
  const build = () => load(h('form', {action: '/talk', method: 'post'}, h('input', {name: 'subject', value: 'Lamps'}), h('button', {}, 'Send')));
  const good = build(), told = good.describe('Send');
  assert.deepEqual(good.act('click', JSON.parse(JSON.stringify(told))), {data: {}});
  assert.equal(good.find('button')._clicks, 1);
  const changes = {words: page => { page.find('button')._children[0].nodeValue = 'Send all'; }, value: page => { page.find('input').value = 'Desks'; },
    address: page => { page.find('form')._attrs.action = '/other'; }, method: page => { page.find('form')._attrs.method = 'get'; }};
  for (const [what, change] of Object.entries(changes)) {
    const page = build(), shown = page.describe('Send');
    change(page);
    assert.deepEqual(page.act('click', shown), {error: 'changed'}, what);
    assert.equal(page.find('button')._clicks, undefined, what);
  }
  for (const expect of [{}, {...told, extra: 1}, {...told, form: null}, {...told, label: 'send'}, {...told, submits: false}]) {
    const page = build();
    assert.deepEqual(page.world.run('click', {page: page.now(), ref: page.describe('Send').ref, expect}), {error: 'changed'});
  }
});

test('after a navigation, and once removed, an element is out of reach', () => {
  const page = load(h('div', {}, h('button', {type: 'button'}, 'Next'))), told = page.describe('Next'), before = page.now();
  page.goTo(SITE + '?step=2');
  assert.notEqual(page.now(), before);
  assert.deepEqual(page.world.run('click', {page: before, ref: told.ref, expect: told}), {error: 'changed'});
  assert.deepEqual(page.world.run('click', {page: page.now(), ref: told.ref, expect: told}), {error: 'gone'});
  const again = page.describe('Next');
  page.find('button')._parent = null;
  assert.deepEqual(page.act('click', again), {error: 'gone'});
});

test('a link is followed to the address shown, not by whatever a click does', () => {
  const page = load(h('a', {href: '/lamps'}, 'Lamps'), h('a', {href: '#'}, 'More'));
  assert.deepEqual(page.act('click', page.describe('Lamps')), {data: {}});
  assert.deepEqual(page.went, ['https://shop.example.com/lamps']);
  assert.equal(page.find('a')._clicks, undefined);
  assert.equal(page.describe('More').kind, 'button');
});

test('typing replaces the text, tells the page, and refuses what the box would not hold', () => {
  const page = load(h('input', {'aria-label': 'Name', value: 'old'}), h('input', {'aria-label': 'Short', maxlength: 3}),
    h('input', {type: 'number', 'aria-label': 'Count', value: '4'}), h('textarea', {'aria-label': 'Note'}), h('button', {type: 'button'}, 'Next'));
  assert.deepEqual(page.act('type', page.describe('Name'), {text: 'new'}), {data: {}});
  assert.equal(page.find('input').value, 'new');
  assert.deepEqual(Object.keys(page.find('input')._events), ['input', 'change']);
  assert.deepEqual(page.act('type', page.describe('Note'), {text: 'a\r\nb'}), {data: {}});
  assert.equal(page.find('textarea').value, 'a\nb');
  for (const [label, text] of [['Short', 'long'], ['Count', 'four'], ['Name', 'two\nlines']]) {
    assert.deepEqual(page.act('type', page.describe(label), {text}), {error: 'failed'});
  }
  assert.equal(page.doc.querySelectorAll('input')[2].value, '4');
  assert.deepEqual(page.act('type', page.describe('Next'), {text: 'x'}), {error: 'unsupported'});
});

test('choosing takes one of the options shown', () => {
  const page = load(h('select', {'aria-label': 'Colour'}, h('option', {}, 'Red'), h('option', {disabled: 1}, 'Grey'), h('option', {}, 'Blue')),
    h('input', {type: 'checkbox', 'aria-label': 'Gift wrap'}));
  assert.deepEqual(page.act('choose', page.describe('Colour'), {option: 'Blue'}), {data: {}});
  assert.equal(page.find('select').selectedIndex, 2);
  assert.deepEqual(page.act('choose', page.describe('Colour'), {option: 'Grey'}), {error: 'gone'});
  for (const option of ['on', 'on', 'off']) {
    page.act('choose', page.describe('Gift wrap'), {option});
    assert.equal(page.find('input').checked, option === 'on');
  }
});

test('site is the page\'s origin, port included', () => {
  const page = load(h('button', {type: 'button'}, 'Next'));
  page.goTo('http://shop.example.com:8080/a?b=c');
  assert.equal(page.read().elements[0].site, 'http://shop.example.com:8080');
});

test('scrolling goes up, down or to an element', () => {
  const page = load(h('button', {type: 'button'}, 'Next'));
  page.world.run('scroll', {page: page.now(), to: 'down'});
  page.world.run('scroll', {page: page.now(), to: 'up'});
  assert.deepEqual(page.went, [680, -680]);
  assert.deepEqual(page.world.run('scroll', {page: page.now(), to: page.refOf('Next')}), {data: {}});
  assert.equal(page.find('button')._events.scrolled, 1);
  assert.deepEqual(page.world.run('scroll', {page: page.now(), to: 'e999'}), {error: 'gone'});
});

test('at most 80 elements, boxes and buttons and the main part first, in the order they stand', () => {
  const many = n => Array.from({length: n}, (_, i) => h('a', {href: '/' + i}, 'Link ' + i));
  const page = load(h('nav', {}, ...many(200)), h('main', {}, h('a', {href: '/story'}, 'The story'), h('input', {'aria-label': 'Find'})));
  const got = labels(page);
  assert.equal(got.length, 80);
  assert.deepEqual(got.slice(-2), ['The story', 'Find']);
  const heavy = Array.from({length: 80}, (_, i) => h('a', {href: '/' + i + '?' + 'a=b&'.repeat(900)}, 'L' + i));
  assert.ok(JSON.stringify(load(...heavy).read()).length < 100000);
});

test('a long page goes on with more, within the same reading', () => {
  const page = load(...Array.from({length: 400}, (_, i) => h('p', {}, 'Line ' + i + ' ' + 'word '.repeat(60))));
  const got = page.read();
  assert.equal(got.partial, true, 'the shared reader stops at 32,768 characters and says so');
  const end = page.world.run('more', {page: got.page, from: got.text.length});
  assert.deepEqual(end, {data: {text: '', next: null}});
  assert.equal(page.world.run('more', {page: got.page, from: 100}).data.text, got.text.slice(100));
  assert.deepEqual(page.world.run('more', {page: got.page, from: 1e9}), {error: 'unsupported'});
  page.goTo(SITE + '/b');
  assert.deepEqual(page.world.run('more', {page: got.page, from: 0}), {error: 'changed'});
});

test('addresses of this computer and of private networks, however written', () => {
  for (const bad of ['http://localhost/', 'http://a.localhost/', 'http://127.1/', 'http://0x7f000001/', 'http://2130706433/', 'http://0/',
    'http://10.1.2.3/', 'http://172.16.0.1/', 'http://192.168.0.1./', 'http://169.254.169.254/', 'http://100.100.1.1/', 'http://[::1]/', 'http://[::ffff:127.0.0.1]/',
    'http://[fe80::1]/', 'http://[fd00::1]/', 'http://[2002:7f00:1::]/', 'http://[64:ff9b::7f00:1]/', 'http://[2001:db8::1]/', 'http://224.0.0.1/', 'http://nas/',
    'http://nas.local/', 'http://NAS.LAN./', 'http://router.home.arpa/', 'http://db.internal/', 'https://user@example.com/', 'ftp://example.com/', 'chrome://settings/',
    'about:blank', 'file:///etc/passwd', 'data:text/html,x', 'moz-extension://x/', 'not an address', null, undefined, 'https://example.com/' + 'a'.repeat(5000)]) {
    assert.equal(A.usable(bad), null, String(bad));
  }
  for (const good of ['https://example.com/', 'http://example.com:8080/a?b=c#d', 'https://8.8.8.8/', 'https://172.32.0.1/', 'https://[2606:4700::1111]/', 'https://localhost.example.com/']) {
    assert.equal(A.usable(good).href, good);
  }
  assert.equal(A.usable('https://bücher.example/').href, 'https://xn--bcher-kva.example/');
  assert.equal(A.shown('https://example.com/a?session=1#b'), 'https://example.com/a');
  assert.equal(A.pattern(new URL('https://example.com:8443/a')), 'https://example.com/*');
});
