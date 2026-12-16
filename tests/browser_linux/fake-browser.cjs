/* The parts of the extension API background.js uses, over made-up tabs. A tab's `page` is a
 * fake page (fake-page.cjs), in which the real page.js runs. */
'use strict';
const P = require('../../browser-extension/linux/page.js');

const ID = 'a'.repeat(32), ROOT = 'chrome-extension://' + ID + '/';

function browser({tabs = [], granted = []} = {}) {
  const heard = [], alarms = {}, worlds = new WeakMap(), session = {}, calls = [];
  const sites = new Set(granted);
  const view = tab => {
    const url = tab.page ? tab.page.win.location.href : tab.url;
    const seen = sites.has(new URL(url).origin) || tab.pressed;     // activeTab, or a site that was allowed
    const {page, pressed, ...plain} = tab;
    return {incognito: false, status: 'complete', active: false, ...plain, url: seen ? url : undefined, title: seen ? 'A page' : undefined};
  };
  const find = id => {
    const tab = tabs.find(one => one.id === id);
    if (!tab) throw new Error('No tab with id');
    return tab;
  };
  const listener = list => ({addListener: one => list.push(one)});
  const wakes = [];
  const api = {
    runtime: {id: ID, getURL: path => ROOT + path, getPlatformInfo: async () => ({}), onMessage: listener(heard), onStartup: listener(wakes)},
    alarms: {create: (name, when) => { alarms[name] = when; }, clear: name => { delete alarms[name]; }, onAlarm: listener(wakes)},
    storage: {session: {get: async keys => ({...keys, ...structuredClone(session)}), set: async values => { Object.assign(session, structuredClone(values)); }}},
    permissions: {contains: async ({origins}) => origins.every(origin => sites.has(origin.slice(0, -2)))},
    tabs: {
      get: async id => view(find(id)),
      query: async wanted => tabs.filter(tab => !wanted.active || tab.active).map(view),
      create: async ({url}) => {
        const tab = {id: 90 + tabs.length, url: tabs.leadsTo || url};
        calls.push(['open', url]);
        tabs.push(tab);
        return view(tab);
      },
    },
    scripting: {executeScript: async ({target, files, func, args}) => {
      const tab = find(target.tabId);
      if (view(tab).url === undefined) throw new Error('Cannot access contents of the page');
      if (files) {
        if (!worlds.has(tab.page)) worlds.set(tab.page, P.create(tab.page.win));
        return [{}];
      }
      calls.push([args[0], target.tabId]);
      if (api.breaks === args[0]) throw new Error('Frame with ID 0 was removed.');
      // As func does in a page, with what can cross as JSON.
      const world = worlds.get(tab.page);
      return [{result: JSON.parse(JSON.stringify(world ? world.run(...JSON.parse(JSON.stringify(args))) : {error: 'changed'}))}];
    }},
  };
  const popup = (message, sender = {id: ID, url: ROOT + 'popup.html'}) => new Promise(yes => {
    if (heard[0](message, sender, yes) !== true) yes('refused');
  });
  return {api, tabs, sites, alarms, session, calls, popup, wake: () => wakes.forEach(one => one())};
}
module.exports = {browser, ORIGIN: ROOT.slice(0, -1)};
