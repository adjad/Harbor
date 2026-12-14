/* The real background.js and page.js in Node, over a real socket, with a made-up browser and
 * page. test_extension.py starts it with the ports as JSON and writes the popup's messages
 * to it, one a line; each answer is one line back. */
'use strict';
const {start} = require('../../browser-extension/linux/background.js');
const {browser, ORIGIN} = require('./fake-browser.cjs');
const {open, h} = require('./fake-page.cjs');

const page = open('https://shop.example.com/cart', h('h1', {}, 'Cart'), h('form', {action: '/talk', method: 'post'},
  h('textarea', {name: 'words', 'aria-label': 'Message', value: 'Grüße 世界'}), h('button', {}, 'Send')));
const made = browser({tabs: [{id: 1, active: true, page}], granted: ['https://shop.example.com']});
// A browser sets an extension's Origin itself.
class Socket extends WebSocket { constructor(url) { super(url, {headers: {origin: ORIGIN}}); } }
let kept = null;
start({api: made.api, Socket, ports: JSON.parse(process.argv[2]), name: 'Chromium',
  keep: {get: async () => kept, put: async value => { kept = value; }, clear: async () => { kept = null; }}});
require('node:readline').createInterface({input: process.stdin}).on('line', async line => {
  process.stdout.write(JSON.stringify(await made.popup(JSON.parse(line))) + '\n');
});
