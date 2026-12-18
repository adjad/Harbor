/*
 * Which addresses Harbor may use, and how one is written down. No DOM, network or storage.
 *
 * A browser does not tell an extension which IP address a name led to, so only the address
 * itself is judged here. Names that lead to a private network are Harbor's to catch
 * (docs/linux/BROWSER_LINK.md, "What is accepted").
 */
'use strict';

(function () {
  const NODE = typeof module !== 'undefined' && module.exports;
  const F = NODE ? require('../shared/private-filter.js') : globalThis.HarborPrivateFilter;
  const MAX = 4096;

  // Names that only mean something on this computer or the network it is on.
  const LOCAL_NAME = /(?:^|\.)(?:localhost|localdomain|local|internal|intranet|lan|home|corp|private|home\.arpa)$/;

  function publicIPv4(host) {
    const [a, b, c] = host.split('.').map(Number);
    return !(a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b < 128) ||
      (a === 169 && b === 254) || (a === 172 && b >= 16 && b < 32) || (a === 192 && b === 168) ||
      (a === 192 && b === 0 && (c === 0 || c === 2)) || (a === 192 && b === 88 && c === 99) ||
      (a === 198 && (b === 18 || b === 19)) || (a === 198 && b === 51 && c === 100) ||
      (a === 203 && b === 0 && c === 113));
  }
  // Only 2000::/3 is public, less the parts that carry or document other addresses.
  function publicIPv6(host) {
    const [first, second] = host.split('::')[0].split(':').map(part => Number.parseInt(part || '0', 16));
    const next = second || 0;
    return first >= 0x2000 && first <= 0x3fff && first !== 0x2002 &&
      !(first === 0x2001 && (next < 0x200 || next === 0xdb8)) && !(first === 0x3fff && next < 0x1000);
  }

  /* The address as a URL object when Harbor may use it, else null. The URL parser has by
   * then turned every spelling of an IP address (0x7f.1, 2130706433) into the usual one. */
  function usable(value, base) {
    if (typeof value !== 'string' || value.length > MAX) return null;
    let url;
    try { url = new URL(value, base); } catch (_) { return null; }
    if ((url.protocol !== 'http:' && url.protocol !== 'https:') || url.username || url.password ||
        url.href.length > MAX) return null;
    const host = url.hostname.replace(/\.+$/, '');
    if (host.startsWith('[')) return publicIPv6(host.slice(1, -1)) ? url : null;
    if (/^[0-9]+(?:\.[0-9]+){3}$/.test(host)) return publicIPv4(host) ? url : null;
    return host.includes('.') && !LOCAL_NAME.test(host) ? url : null;
  }

  /* A page's address as Harbor is told it: without its fragment, and without a query that
   * carries a secret. A path that looks secret leaves only the site. */
  function shown(value) {
    const url = usable(value);
    return url === null ? null : F.pageURL(url.href) || url.origin + '/';
  }

  /* What chrome.permissions calls this site: every port of it, under http or https. */
  function pattern(url) { return url.protocol + '//' + url.hostname + '/*'; }

  // The same rule as is_school_url in service/study/canvas_parse.py; a test compares them.
  const SCHOOL_SUFFIX = ['instructure.com', 'schoology.com', 'powerschool.com', 'blackboard.com',
    'brightspace.com', 'd2l.com', 'edstem.org', 'gradescope.com'];
  function school(value) {
    let url;
    try { url = new URL(value); } catch (_) { return false; }
    if (url.protocol !== 'https:') return false;
    const host = url.hostname.replace(/\.+$/, ''), labels = host.split('.');
    return labels.includes('canvas') || labels.at(-1) === 'edu' || host === 'classroom.google.com' ||
      (labels.length >= 3 && labels.at(-1).length === 2 && ['edu', 'ac', 'sch'].includes(labels.at(-2))) ||
      (labels.length >= 3 && labels.at(-1) === 'us' && labels.slice(0, -2).includes('k12')) ||
      SCHOOL_SUFFIX.some(name => host.endsWith('.' + name) || (host === name && name !== 'instructure.com')) ||
      labels.some(label => label.startsWith('moodle'));
  }

  const api = Object.freeze({usable, shown, pattern, school});
  if (NODE) module.exports = api;
  else globalThis.HarborAddress = api;
})();
