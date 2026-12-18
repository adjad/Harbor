'use strict';
// Deterministic private-filter unit tests. Synthetic strings only.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const F = require('../../browser-extension/shared/private-filter.js');

const el = (tag, attrs = {}) => ({tagName: tag.toUpperCase(),
  getAttribute: n => (Object.hasOwn(attrs, n) ? attrs[n] : null), hasAttribute: n => Object.hasOwn(attrs, n)});
const style = (s = {}) => Object.assign({display: 'block', visibility: 'visible', opacity: '1',
  clip: 'auto', clipPath: 'none', contentVisibility: 'visible'}, s);

test('secret-like substrings are redacted and counted by kind', () => {
  const cases = [
    ['Authorization: Bearer abcDEF123456789xyz', 'auth_header'],
    ['token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlMQ', 'jwt'],
    ['key sk-ant-api03-abcdefghijklmnopqrstu', 'api_key'],
    ['ghs_abcdefghijklmnopqrstuvwxyz0123', 'api_key'],
    ['xoxb-1234567890-abcdefghij', 'api_key'],
    ['AKIAABCDEFGHIJKLMNOP', 'api_key'],
    ['AIzaSyA1234567890abcdefghijklmnopqrstu', 'api_key'],
    ['open https://x.invalid/cb?access_token=abc123def&x=1', 'url_secret'],
    ['password = correct-horse', 'assignment'],
    ['client_secret: s3cr3tvalue', 'assignment'],
    ['Your verification code is 123-456', 'one_time_code'],
    ['Visa 4242 4242 4242 4242', 'card_number'],
    ['SSN 123-45-6789', 'ssn'],
    ['blob Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZg', 'high_entropy'],
    ['hash 0123456789abcdef0123456789abcdef', 'high_entropy'],
    ['-----BEGIN RSA PRIVATE KEY----- MIIB abc -----END RSA PRIVATE KEY-----', 'private_key'],
  ];
  for (const [input, kind] of cases) {
    const counts = {};
    const out = F.redact(input, counts);
    assert.ok(out.includes(F.MARK), input + ' -> ' + out);
    assert.ok(counts[kind] >= 1, input + ' counted as ' + JSON.stringify(counts));
    assert.equal(F.looksSecret(input), true);
  }
});

test('one secret is counted once, not again by a later rule that re-matches the mark', () => {
  const cases = [
    ['x?token=abc123def', {url_secret: 1}],
    ['Open https://x.invalid/cb?token=abc123def now', {url_secret: 1}],
    ['password: hunter22', {assignment: 1}],
    ['Your verification code is 123-456', {one_time_code: 1}],
    ['password: hunter22 and https://x.invalid/cb?token=abc123def', {assignment: 1, url_secret: 1}],
  ];
  for (const [input, expected] of cases) {
    const counts = {};
    F.redact(input, counts);
    assert.deepEqual(counts, expected, input);
  }
  // Text that already carries the mark holds no new secret.
  const again = {};
  F.redact('x?token=[redacted] password: [redacted]', again);
  assert.deepEqual(again, {});
  assert.equal(F.looksSecret('x?token=[redacted]'), false);
});

test('ordinary course text is preserved', () => {
  const benign = [
    'Assignment 4 is due Oct 2 by 5pm.',
    'Read chapters 3 and 4; bring two questions.',
    'See /courses/101/assignments/4 for details.',
    'Contact help@course.invalid or call 555-0100.',
    'Points 20 | Available until Oct 9 at 11:59pm',
    'Room 1203, building 42, ISBN 0-306-40615-2',
    'Supercalifragilisticexpialidociousness',
    'Order number 1234 5678 9012 3456',
    'Tokenization and passwords are discussed in week 5.',
    'Unit 2: Basic Statistics review',
    'CS 101 Basic Programming',
    'Basic Programming.',
    'Basic Self-Assessment due Friday',
    'BASIC STATISTICS',
    'Token Authentication overview',
    'Course code: BIO-2210-F24',
    'course code ENGL1010',
    'Section code: ENGL1010-02',
    'Department code: CSCI-0420',
    'Zip code 90210',
  ];
  for (const text of benign) {
    assert.equal(F.redact(text), text.replace(/\s+/g, ' ').trim(), text);
    assert.equal(F.looksSecret(text), false, text);
  }
});

test('credentials and qualified codes keep their redaction beside plain course words', () => {
  const cases = [
    ['Basic Math/Statistics', 'Basic [redacted]'],
    ['Authorization: Bearer abcDEF123456789xyz', 'Authorization: Bearer [redacted]'],
    ['Authorization: Basic dXNlcjpwYXNz', 'Authorization: Basic [redacted]'],
    ['Authorization: Basic Statistics', 'Authorization: Basic [redacted]'],
    ['Basic dXNlcjpwYXNz', 'Basic [redacted]'],
    ['Basic dXNlcjpwYXNzd29yZA==', 'Basic [redacted]'],
    ['Bearer abcdefghij', 'Bearer [redacted]'],
    ['Bearer abc12345', 'Bearer [redacted]'],
    ['Token ghijklmnopqrst', 'Token [redacted]'],
    ['Digest username=alice', 'Digest [redacted]'],
    ['bearer Zm9vYmFy', 'bearer [redacted]'],
    ['Authorization: bearer abcdefghij', 'Authorization: bearer [redacted]'],
    ['Proxy-Authorization: Basic abcdefghij', 'Proxy-Authorization: Basic [redacted]'],
    ['Room code 1203 in building 42', 'Room code [redacted] in building 42'],
    ['Promo code SAVE2024', 'Promo code [redacted]'],
    ['Invite code: X7K2M9PQ', 'Invite code: [redacted]'],
    ['Source code 12345 lines', 'Source code [redacted] lines'],
    ['Verification code 482913', 'Verification code [redacted]'],
    ['verification code: ab12cd34ef', 'verification code: [redacted]'],
    ['Course verification code: 482913', 'Course verification code: [redacted]'],
    ['Course recovery code: ab12-cd34', 'Course recovery code: [redacted]'],
    ['recovery code: ab12-cd34', 'recovery code: [redacted]'],
    ['Backup code 12345678', 'Backup code [redacted]'],
    ['Code: 482913', 'Code: [redacted]'],
    ['Login code 4829', 'Login code [redacted]'],
    ['Reset code ab12cd34ef', 'Reset code ab12cd34ef'],
    ['Your code is 482913', 'Your code is [redacted]'],
    ['Subject code MATH101A', 'Subject code MATH101A'],
    ['Course code MATH 101', 'Course code MATH 101'],
    ['Room code: 1203', 'Room code: [redacted]'],
    ['Product code: 7KJ2M-9PQXR-4TW8N', 'Product code: [redacted]'],
    ['Item code ABCD1234EFGH', 'Item code [redacted]'],
    ['Bearer ABCDEFGHJKLMNPQR', 'Bearer [redacted]'],
    ['Bearer AbCdEfGhIjKlMn', 'Bearer [redacted]'],
    ['X-Auth: Bearer Abcdefghijklmnop', 'X-Auth: Bearer [redacted]'],
    ['{"Authorization": "Bearer Abcdefghijklmnop"}', '{"Authorization": "Bearer [redacted]"}'],
    ['Authorization: Basic Abcdefghijklmnop', 'Authorization: Basic [redacted]'],
    ['Basic ABCDEFGHJKLMNPQR', 'Basic [redacted]'],
  ];
  for (const [input, expected] of cases) assert.equal(F.redact(input), expected, input);
});

test('normalization removes controls and lone surrogates without changing content', () => {
  assert.equal(F.normalize('  a\u0000b​ c\n\t d  '), 'ab c d');
  assert.equal(F.normalize('x\uD800y\uDC00z'), 'x�y�z');
  assert.equal(F.normalize('emoji 😀 ok'), 'emoji 😀 ok');
  assert.equal(F.normalize(42), '');
});

test('element exclusion covers controls, drafts, hidden and frames', () => {
  const expect = [
    [el('input', {type: 'password'}), style(), 'secret_control'],
    [el('input', {type: 'hidden'}), style(), 'secret_control'],
    [el('input', {type: 'text', autocomplete: 'cc-number'}), style(), 'secret_control'],
    [el('input', {type: 'text', autocomplete: 'one-time-code'}), style(), 'secret_control'],
    [el('input', {type: 'text', name: 'user_password'}), style(), 'secret_control'],
    [el('input', {type: 'tel', 'aria-label': 'Card number'}), style(), 'secret_control'],
    [el('textarea'), style(), 'form_control'],
    [el('select'), style(), 'form_control'],
    [el('div', {contenteditable: 'true'}), style(), 'editable'],
    [el('div', {contenteditable: 'plaintext-only'}), style(), 'editable'],
    [el('div', {'aria-hidden': 'true'}), style(), 'aria_hidden'],
    [el('div', {hidden: ''}), style(), 'hidden'],
    [el('div', {inert: ''}), style(), 'hidden'],
    [el('span', {class: 'x screenreader-only'}), style(), 'visually_hidden'],
    [el('div'), style({display: 'none'}), 'hidden'],
    [el('div'), style({visibility: 'collapse'}), 'hidden'],
    [el('div'), style({opacity: '0'}), 'hidden'],
    [el('div'), style({contentVisibility: 'hidden'}), 'hidden'],
    [el('div'), style({clip: 'rect(0px 0px 0px 0px)'}), 'visually_hidden'],
    [el('div'), style({clipPath: 'inset(100%)'}), 'visually_hidden'],
    [el('iframe'), style(), 'frame'],
    [el('script'), style(), 'non_content'],
    [el('dialog'), style(), 'hidden'],
  ];
  for (const [node, s, reason] of expect) assert.equal(F.exclusionReason(node, s), reason, node.tagName);
  for (const [node, s] of [[el('p'), style()], [el('input', {type: 'text', name: 'q'}), style()],
    [el('div', {contenteditable: 'false'}), style()], [el('div', {'aria-hidden': 'false'}), style()],
    [el('dialog', {open: ''}), style()]]) {
    assert.equal(F.exclusionReason(node, s), null, node.tagName);
  }
});

test('safeURL keeps ordinary HTTP(S) links and withholds secret- or fragment-bearing ones', () => {
  const base = 'https://course.invalid/courses/1/assignments/2';
  assert.deepEqual(F.safeURL('/courses/1/modules#x', base), {url: null, withheld: true});
  assert.deepEqual(F.safeURL('/courses/1/modules#', base), {url: null, withheld: true});
  assert.deepEqual(F.safeURL('/courses/1/modules', base),
    {url: 'https://course.invalid/courses/1/modules', withheld: false});
  assert.deepEqual(F.safeURL('../pages/intro?module_item_id=5', base),
    {url: 'https://course.invalid/courses/1/pages/intro?module_item_id=5', withheld: false});
  for (const href of ['/x?token=abc', '/x?nonce=1', '/x?authenticity_token=a', '/x?X-Amz-Signature=a',
    '/x?q=Bearer%20abcdefghijkl', '/join/code/X7K2M9PQ', '/redeem/code/AB12CD34',
    '/code/A1B2C3D4E5', '/x?v=Reset%20code%20ab12cd34ef', 'https://u:p@course.invalid/', '/reset/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlMQ']) {
    assert.deepEqual(F.safeURL(href, base), {url: null, withheld: true}, href);
  }
  for (const href of ['javascript:alert(1)', 'mailto:a@b.invalid', 'data:text/html,x', 'ftp://x.invalid/',
    'http://[::1]/', '', 'x'.repeat(5000)]) {
    assert.equal(F.safeURL(href, base).url, null, href.slice(0, 40));
  }
  assert.equal(F.pageURL('https://portal.invalid/a?session=abc&tab=1#f'), 'https://portal.invalid/a');
  assert.equal(F.pageURL('https://portal.invalid/a?tab=1#f'), 'https://portal.invalid/a?tab=1');
  assert.equal(F.pageURL('https://u:p@portal.invalid/a'), null);
  assert.equal(F.pageURL('chrome://settings'), null);
});

test('a Luhn-valid card is redacted even beside CVV, expiry, dates or small numbers', () => {
  const cases = ['Card 4111 1111 1111 1111 123', '4111111111111111 123', 'Visa 4111-1111-1111-1111 09',
    'Qty 3 4111111111111111', 'Paid 2026-09-28 4111111111111111 thanks', '123 4111 1111 1111 1111',
    'Card 4111 1111 1111 1111 exp 09 30', 'card 4111 1111 1111 1111'];
  for (const input of cases) {
    const counts = {};
    const out = F.redact(input, counts);
    assert.ok(!out.replace(/[ -]/g, '').includes('4111111111111111'), input + ' -> ' + out);
    assert.ok(counts.card_number >= 1, input);
  }
  assert.equal(F.redact('Qty 3 4111111111111111'), 'Qty 3 [redacted]');
  assert.equal(F.redact('Card 4111 1111 1111 1111 123'), 'Card [redacted] 123');
  assert.equal(F.redact('Order 2026-09-28 build 12345 room 7'), 'Order 2026-09-28 build 12345 room 7');
});

test('title-slug page URLs are kept; token-shaped path runs are still withheld', () => {
  const base = 'https://s.instructure.invalid/courses/123/pages/x';
  for (const slug of ['week-3-reading-and-discussion-prompts-for-unit-2',
    'introduction-to-machine-learning-2024-syllabus-final']) {
    const href = '/courses/123/pages/' + slug;
    assert.equal(F.safeURL(href, base).url, 'https://s.instructure.invalid' + href, slug);
    assert.equal(F.pageURL('https://s.instructure.invalid' + href), 'https://s.instructure.invalid' + href, slug);
  }
  for (const run of ['aB3xY9zLmQ2rT7vW5nK8pD4fH6jC1gS0eU', 'a8Fk2-xQ9zLm_p3Rt7Yw5Nv1Bc4Hd6Jg0Ks']) {
    assert.deepEqual(F.safeURL('/reset/' + run, base), {url: null, withheld: true}, run);
  }
});

test('code-first, unlabeled-separator and unusual secret shapes are redacted', () => {
  const gone = [
    ['123456 is your Google verification code', '123456'],
    ['code: 123456', '123456'],
    ['Password hunter2hunter2', 'hunter2hunter2'],
    ['recovery code a1b2c3d4e5', 'a1b2c3d4e5'],
    ['Card 4111.1111.1111.1111 on file', '4111.1111'],
    ['SSN 123 45 6789', '123 45 6789'],
    ['key ' + 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'bPxRfiCYEXAMPLEKEY'],
  ];
  for (const [input, secret] of gone) {
    const out = F.redact(input);
    assert.ok(!out.includes(secret), input + ' -> ' + out);
    assert.ok(out.includes(F.MARK));
  }
  for (const ordinary of ['Password reset instructions', 'Enter the code of conduct section', 'Room 101 is open']) {
    assert.equal(F.redact(ordinary), ordinary);
  }
});

test('consonant-only dash tokens in a path are not exempt slugs', () => {
  assert.equal(F.safeURL('https://school.invalid/reset/kqzmwvhb-pfxtrlcd-ndsgjyae-vbxkzqrt').url, null);
  assert.ok(F.safeURL('https://school.invalid/pages/week-3-reading-and-discussion-prompts').url);
});

test('path-prefixed hex tokens are still redacted and URL false positives stay readable', () => {
  const hex = '5d41402abc4b2a76b9719d911017c592';
  assert.ok(!F.redact('open /api/' + hex + ' now').includes(hex));
  assert.ok(!F.redact('path /a/' + hex + hex).includes(hex));
  assert.equal(F.safeURL('https://school.invalid/x?next=/f/' + hex).withheld, true);
  const canvas = 'See https://canvas.school.invalid/courses/123456/assignments/7891011 for details';
  assert.equal(F.redact(canvas), canvas);
  const path = 'Open /courses/123456/assignments/7891011/submissions/4455 now';
  assert.equal(F.redact(path), path);
  assert.ok(F.safeURL('https://c.invalid/x?return_to=%2Fcourses%2F123456%2Fassignments%2F7891011%2Fdetails').url);
  const grades = '92.5 88.25 91.0 77.75 80.5 99.125';
  assert.equal(F.redact(grades), grades);
});

test('dash-prefixed and unqualified "your code is" one-time codes are redacted', () => {
  const gone = [
    ['G-482913 is your Google verification code.', 'G-[redacted] is your Google verification code.'],
    ['G-482913 is your Google verification code', 'G-[redacted] is your Google verification code'],
    ['Your code is 482913', 'Your code is [redacted]'],
    ['Your code is 482913.', 'Your code is [redacted].'],
    ['Your code is 482 913', 'Your code is [redacted]'],
    ['Your code is 482-913 and expires in 10 minutes', 'Your code is [redacted] and expires in 10 minutes'],
    ['My code is 48291357', 'My code is [redacted]'],
    ['Your code is: 482913', 'Your code is: [redacted]'],
    ['Ref A-123456 is your booking code', 'Ref A-[redacted] is your booking code'],
  ];
  for (const [input, expected] of gone) assert.equal(F.redact(input), expected, input);
  // Boundary shapes keep the result they had before.
  const same = [
    ['123456 is your Google verification code', '[redacted] is your Google verification code'],
    ['Your verification code is 482913', 'Your verification code is [redacted]'],
    ['Pages 10-12 is the code review section', 'Pages [redacted] is the code review section'],
    ['Call 555-1234 is your pin', 'Call [redacted] is your pin'],
    ['Is your code 482913?', 'Is your code [redacted]?'],
    ['Version 2-482913 is your build code', 'Version [redacted] is your build code'],
    ['Your code is 4111 1111 1111 1111', 'Your code is [redacted]'],
    ['Your code is 4821', 'Your code is 4821'],
    ['Your code is 48291', 'Your code is 48291'],
    ['My code is 4821, use it at the door', 'My code is 4821, use it at the door'],
    ['Your code is ready', 'Your code is ready'],
    ['Your code is 12', 'Your code is 12'],
    ['Your code is 2000 lines long', 'Your code is 2000 lines long'],
    ['The source code is 2000 lines long', 'The source code is 2000 lines long'],
    ['The code is 482913', 'The code is 482913'],
    ['Model X-2024 is the code name', 'Model X-2024 is the code name'],
    ['X-2024 is the code name', 'X-2024 is the code name'],
    ['Your promo code is SAVE20', 'Your promo code is SAVE20'],
    ['Your zip code is 94110', 'Your zip code is 94110'],
    ['Your code is 1234567890123', 'Your code is 1234567890123'],
    ['PR-1234 is your code review', 'PR-1234 is your code review'],
    ['JIRA-1234 is your code review', 'JIRA-1234 is your code review'],
    ['Use G-482913 as your code', 'Use G-482913 as your code'],
    ['Unit A-12 is your classroom', 'Unit A-12 is your classroom'],
    ['G-48 is your code', 'G-48 is your code'],
    ['Room 101 is open', 'Room 101 is open'],
  ];
  for (const [input, expected] of same) assert.equal(F.redact(input), expected, input);
});

test('a one-time code named in another language is masked', () => {
  for (const text of ['Ihr Bestätigungscode lautet 482913', 'Tu código de verificación es 482 913',
    'Votre code de vérification est 482913', '您的验证码是482913', '482913 は認証コードです', 'Код подтверждения: 482913']) {
    const out = F.redact(text);
    assert.ok(!/482 ?913/.test(out), text + ' -> ' + out);
  }
  assert.equal(F.redact('Der Kurs beginnt 2027 in Berlin'), 'Der Kurs beginnt 2027 in Berlin');
});
