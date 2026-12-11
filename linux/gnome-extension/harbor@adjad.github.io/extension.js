// Harbor's GNOME Shell extension. It holds no Harbor logic: it places the card, senses the top
// edge, shows a panel button, carries the keys and lists windows, all for Harbor and nobody else.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const HARBOR_NAME = 'com.harbor.assistant';
const OWN_NAME = 'com.harbor.assistant.Shell';
const SHELL_PATH = '/com/harbor/assistant/Shell';
const SHELL_IFACE = 'com.harbor.assistant.Shell1';
const WINDOWS_PATH = '/com/harbor/assistant/Windows';
const DENIED = 'org.freedesktop.DBus.Error.AccessDenied';

const CARD_TITLE = 'Harbor card';
const CARD_GAP = 8;
const EDGE_WIDTH = 240;
const EDGE_HEIGHT = 2;
const EDGE_DWELL_MS = 200;
const HOLD_MS = 500;
const MAX_ROWS = 20;
const MAX_WALK = 32;
const STATES = ['none', 'ready', 'due', 'setup', 'working', 'recording', 'downloading'];
const STATE_WORDS = {
    none: 'Harbor', ready: 'Harbor, something is ready', due: 'Harbor, items are due',
    setup: 'Harbor, setup is not finished', working: 'Harbor is working',
    recording: 'Harbor is recording', downloading: 'Harbor is downloading',
};
const KEYS = ['ask', 'ask-voice', 'look', 'search'];

const SHELL_XML = `
<node>
  <interface name="${SHELL_IFACE}">
    <method name="PlaceCard"><arg type="i" direction="in" name="monitor"/><arg type="b" direction="in" name="focus"/></method>
    <method name="ClearCard"/>
    <method name="SetStatus">
      <arg type="s" direction="in" name="kind"/><arg type="i" direction="in" name="count"/>
      <arg type="d" direction="in" name="progress"/><arg type="s" direction="in" name="label"/>
    </method>
    <method name="SetMenu"><arg type="a(ss)" direction="in" name="rows"/></method>
    <method name="WorkAreas"><arg type="a(iiii)" direction="out" name="areas"/></method>
    <method name="FocusedMonitor"><arg type="i" direction="out" name="monitor"/></method>
    <method name="GrabKeys"><arg type="b" direction="in" name="on"/></method>
    <method name="Version"><arg type="i" direction="out" name="version"/></method>
    <signal name="EdgeTriggered"><arg type="i" name="monitor"/></signal>
    <signal name="KeyActivated"><arg type="s" name="action"/></signal>
    <signal name="ButtonClicked"><arg type="i" name="button"/><arg type="i" name="monitor"/></signal>
    <signal name="MenuChosen"><arg type="s" name="id"/></signal>
  </interface>
</node>`;

const WINDOWS_XML = `
<node>
  <interface name="com.harbor.assistant.Windows1">
    <method name="List"><arg type="s" direction="out" name="windows"/></method>
    <method name="Act">
      <arg type="s" direction="in" name="id"/><arg type="s" direction="in" name="action"/>
      <arg type="b" direction="out" name="ok"/><arg type="s" direction="out" name="message"/>
    </method>
  </interface>
</node>`;

function readPpid(pid) {
    try {
        const [ok, bytes] = GLib.file_get_contents(`/proc/${pid}/stat`);
        if (!ok)
            return 0;
        const text = new TextDecoder().decode(bytes);
        // "pid (name) state ppid ..." and the name may hold spaces or brackets.
        const rest = text.slice(text.lastIndexOf(')') + 2).split(' ');
        return parseInt(rest[1], 10) || 0;
    } catch (_e) {
        return 0;
    }
}

function rectOf(r) {
    return {x: r.x, y: r.y, width: r.width, height: r.height};
}

class Core {
    constructor(extension) {
        this._ext = extension;
        this._links = [];
        this._timers = new Set();
        this._watched = new Map();
        this._trust = new Map();
        this._owner = '';
        this._ownerPid = 0;
        this._card = null;
        this._target = null;
        this._wantFocus = false;
        this._sensors = [];
        this._keyNames = [];
        this._settings = null;
        this._state = 'none';
        this._menu = null;
        this._rows = 0;
        this._shownRows = '';
        this._nextRows = null;
        this._hold = 0;
        this._ownId = 0;
    }

    start() {
        const bus = Gio.DBus.session;
        this._exports = [
            [SHELL_XML, this._shellImpl(), SHELL_PATH],
            [WINDOWS_XML, this._windowsImpl(), WINDOWS_PATH],
        ].map(([xml, impl, path]) => {
            const exported = Gio.DBusExportedObject.wrapJSObject(xml, impl);
            exported.export(bus, path);
            return exported;
        });
        this._nocId = bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged',
            '/org/freedesktop/DBus', null, Gio.DBusSignalFlags.NONE, (_c, _s, _p, _i, _n, params) => {
                const [name, , next] = params.deepUnpack();
                if (next === '')
                    this._trust.delete(name);
            });
        this._buildButton();
        this._link(global.window_manager, 'map', (_wm, actor) => this._mapped(actor));
        this._link(global.display, 'window-created', (_d, win) => this._watchWindow(win));
        this._link(Main.layoutManager, 'monitors-changed', () => this._buildSensors());
        for (const actor of global.get_window_actors())
            this._watchWindow(actor.meta_window);
        this._watchId = Gio.bus_watch_name(Gio.BusType.SESSION, HARBOR_NAME, Gio.BusNameWatcherFlags.NONE,
            (_c, _n, owner) => this._ownerAppeared(owner), () => this._ownerVanished());
    }

    // Last, once it is known who Harbor is: from here on Harbor calls, and hides its own icon.
    _ready() {
        if (!this._ownId && this._button)
            this._ownId = Gio.bus_own_name_on_connection(Gio.DBus.session, OWN_NAME, Gio.BusNameOwnerFlags.NONE, null, null);
    }

    stop() {
        if (this._watchId)
            Gio.bus_unwatch_name(this._watchId);
        this._watchId = 0;
        this._dropKeys();
        this._clearSensors();
        for (const [win, ids] of this._watched)
            ids.forEach(id => win.disconnect(id));
        this._watched.clear();
        for (const [obj, id] of this._links)
            obj.disconnect(id);
        this._links = [];
        for (const id of this._timers)
            GLib.source_remove(id);
        this._timers.clear();
        if (this._nocId)
            Gio.DBus.session.signal_unsubscribe(this._nocId);
        this._nocId = 0;
        if (this._ownId)
            Gio.bus_unown_name(this._ownId);
        this._ownId = 0;
        for (const exported of this._exports ?? [])
            exported.unexport();
        this._exports = [];
        this._menu?.destroy();
        this._menu = null;
        this._button?.destroy();
        this._button = null;
        this._trust.clear();
        this._card = null;
        this._settings = null;
    }

    _link(obj, signal, fn) {
        this._links.push([obj, obj.connect(signal, fn)]);
    }

    _later(ms, fn) {
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._timers.delete(id);
            fn();
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(id);
        return id;
    }

    _cancel(id) {
        if (id && this._timers.delete(id))
            GLib.source_remove(id);
    }

    // Who is calling

    _pidOf(name, done) {
        Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'GetConnectionUnixProcessID', new GLib.Variant('(s)', [name]), new GLib.VariantType('(u)'),
            Gio.DBusCallFlags.NONE, 2000, null, (conn, res) => {
                try {
                    done(conn.call_finish(res).deepUnpack()[0]);
                } catch (_e) {
                    done(0);
                }
            });
    }

    _isDescendant(pid) {
        for (let step = 0; step <= MAX_WALK && pid > 1; step++) {
            if (pid === this._ownerPid)
                return true;
            pid = readPpid(pid);
        }
        return false;
    }

    _authorized(sender, done) {
        const owner = this._owner;
        if (!owner || !sender)
            return done(false);
        if (sender === owner)
            return done(true);
        if (this._trust.has(sender))
            return done(this._trust.get(sender));
        const judge = pid => {
            const verdict = owner === this._owner && this._ownerPid > 0 && pid > 0 && this._isDescendant(pid);
            if (owner === this._owner)
                this._trust.set(sender, verdict);
            done(verdict);
        };
        const ask = () => this._pidOf(sender, judge);
        if (this._ownerPid > 0)
            ask();
        else
            this._pidOf(owner, pid => {
                if (owner === this._owner)
                    this._ownerPid = pid;
                ask();
            });
    }

    _guard(invocation, run) {
        this._authorized(invocation.get_sender(), ok => {
            try {
                if (!ok)
                    invocation.return_dbus_error(DENIED, 'Only Harbor may use this.');
                else
                    run();
            } catch (e) {
                try {
                    invocation.return_dbus_error('org.freedesktop.DBus.Error.Failed', String(e?.message ?? e));
                } catch (_e2) {
                    // already answered
                }
            }
        });
    }

    _emit(name, signature, args) {
        if (!this._owner)
            return;
        try {
            Gio.DBus.session.emit_signal(this._owner, SHELL_PATH, SHELL_IFACE, name,
                new GLib.Variant(signature, args));
        } catch (e) {
            console.error(`Harbor: could not send ${name}: ${e.message}`);
        }
    }

    _ownerAppeared(owner) {
        if (owner !== this._owner) {
            this._trust.clear();
            this._ownerPid = 0;
        }
        this._owner = owner;
        this._pidOf(owner, pid => {
            if (owner !== this._owner)
                return;
            this._ownerPid = pid;
            for (const actor of global.get_window_actors())
                this._adopt(actor.meta_window);
        });
        if (this._button)
            this._button.visible = true;
        this._buildSensors();
        this._ready();
    }

    _ownerVanished() {
        this._owner = '';
        this._ownerPid = 0;
        this._trust.clear();
        this._card = null;
        this._target = null;
        this._wantFocus = false;
        this._dropKeys();
        this._clearSensors();
        this._applyStatus('none', 0, 0, '');
        this._setMenu([]);
        if (this._button)
            this._button.visible = false;
        this._ready();
    }

    // The bus objects

    _shellImpl() {
        const reply = (invocation, signature = null, value = null) =>
            invocation.return_value(signature ? new GLib.Variant(signature, value) : null);
        return {
            PlaceCardAsync: ([monitor, focus], invocation) => this._guard(invocation, () => {
                this._placeRequest(monitor, focus);
                reply(invocation);
            }),
            ClearCardAsync: (_a, invocation) => this._guard(invocation, () => {
                this._target = null;
                this._wantFocus = false;
                reply(invocation);
            }),
            SetStatusAsync: ([kind, count, progress, label], invocation) => this._guard(invocation, () => {
                this._applyStatus(kind, count, progress, label);
                reply(invocation);
            }),
            SetMenuAsync: ([rows], invocation) => this._guard(invocation, () => {
                if (!this._menu)
                    throw new Error('There is no button to hold a menu.');
                this._setMenu(rows);
                reply(invocation);
            }),
            WorkAreasAsync: (_a, invocation) => this._guard(invocation, () => {
                const areas = Main.layoutManager.monitors.map((_m, i) => {
                    const r = this._workArea(i);
                    return [r.x, r.y, r.width, r.height];
                });
                reply(invocation, '(a(iiii))', [areas]);
            }),
            FocusedMonitorAsync: (_a, invocation) => this._guard(invocation, () =>
                reply(invocation, '(i)', [this._focusedMonitor()])),
            GrabKeysAsync: ([on], invocation) => this._guard(invocation, () => {
                if (on)
                    this._grabKeys();
                else
                    this._dropKeys();
                reply(invocation);
            }),
            VersionAsync: (_a, invocation) => this._guard(invocation, () => reply(invocation, '(i)', [2])),
        };
    }

    _windowsImpl() {
        return {
            ListAsync: (_a, invocation) => this._guard(invocation, () =>
                invocation.return_value(new GLib.Variant('(s)', [JSON.stringify(this._listWindows())]))),
            ActAsync: ([id, action], invocation) => this._guard(invocation, () => {
                const [ok, message] = this._act(id, action);
                invocation.return_value(new GLib.Variant('(bs)', [ok, message]));
            }),
        };
    }

    // Windows

    _normalWindows() {
        return global.get_window_actors().map(a => a.meta_window)
            .filter(w => w && w.get_window_type() === Meta.WindowType.NORMAL);
    }

    _listWindows() {
        return this._normalWindows().map(win => {
            const r = win.get_frame_rect();
            return {
                id: String(win.get_stable_sequence()),
                app_id: win.get_gtk_application_id?.() || win.get_wm_class?.() || '',
                title: win.get_title() ?? '',
                pid: win.get_pid(),
                focused: win.has_focus(),
                minimized: win.minimized,
                visible: !win.minimized && win.showing_on_its_workspace(),
                x: r.x, y: r.y, width: r.width, height: r.height,
            };
        });
    }

    _isMaximized(win) {
        if (typeof win.is_maximized === 'function')
            return win.is_maximized();
        return win.get_maximized() === Meta.MaximizeFlags.BOTH;
    }

    // Meta.Window.maximize took flags until GNOME 48 or so and takes none after.
    _setMaximized(win, on) {
        const method = on ? 'maximize' : 'unmaximize';
        if (Meta.MaximizeFlags !== undefined) {
            try {
                win[method](Meta.MaximizeFlags.BOTH);
                return;
            } catch (_e) {
                // fall through to the form without flags
            }
        }
        win[method]();
    }

    _act(id, action) {
        const win = this._normalWindows().find(w => String(w.get_stable_sequence()) === String(id));
        if (!win)
            return [false, 'No such window.'];
        switch (action) {
        case 'close':
            win.delete(global.get_current_time());
            break;
        case 'minimize':
            win.minimize();
            break;
        case 'zoom':
            this._setMaximized(win, !this._isMaximized(win));
            break;
        case 'fullscreen':
            win.make_fullscreen();
            break;
        case 'exit_fullscreen':
            win.unmake_fullscreen();
            break;
        case 'left':
        case 'right': {
            if (win.is_fullscreen())
                win.unmake_fullscreen();
            if (this._isMaximized(win))
                this._setMaximized(win, false);
            const wa = win.get_work_area_current_monitor();
            const half = Math.floor(wa.width / 2);
            win.move_resize_frame(true, action === 'left' ? wa.x : wa.x + wa.width - half, wa.y, half, wa.height);
            break;
        }
        case 'focus':
            Main.activateWindow(win);
            break;
        default:
            return [false, `Unknown action: ${action}`];
        }
        return [true, ''];
    }

    // The card

    _workArea(index) {
        const wa = global.workspace_manager.get_active_workspace().get_work_area_for_monitor(index);
        return rectOf(wa);
    }

    _focusedMonitor() {
        const focus = global.display.focus_window;
        let index = focus ? focus.get_monitor() : -1;
        if (index < 0)
            index = global.display.get_current_monitor();
        return index >= 0 && index < Main.layoutManager.monitors.length ? index : Main.layoutManager.primaryIndex;
    }

    _watchWindow(win) {
        if (!win || this._watched.has(win))
            return;
        const ids = [
            win.connect('notify::title', () => this._adopt(win)),
            win.connect('size-changed', () => {
                if (this._card === win && this._target !== null)
                    this._centre(win);
            }),
            win.connect('unmanaged', () => {
                ids.forEach(id => win.disconnect(id));
                this._watched.delete(win);
                if (this._card === win)
                    this._card = null;
            }),
        ];
        this._watched.set(win, ids);
        this._adopt(win);
    }

    _adopt(win) {
        if (this._card === win || !this._ownerPid || !win)
            return;
        if (win.get_pid() === this._ownerPid && win.get_title() === CARD_TITLE &&
            win.get_window_type() === Meta.WindowType.NORMAL)
            this._card = win;
    }

    _mapped(actor) {
        const win = actor.meta_window;
        if (!win)
            return;
        this._watchWindow(win);
        this._adopt(win);
        if (this._card === win)
            this._place(this._target ?? this._focusedMonitor(), this._wantFocus);
    }

    _placeRequest(monitor, focus) {
        this._wantFocus = focus;
        if (this._card)
            this._place(monitor >= 0 ? monitor : this._focusedMonitor(), focus);
        else
            this._target = monitor >= 0 ? monitor : this._focusedMonitor();
    }

    _place(monitor, focus) {
        const win = this._card;
        if (!win)
            return;
        this._target = Math.min(Math.max(monitor, 0), Main.layoutManager.monitors.length - 1);
        this._centre(win);
        win.make_above();
        win.stick();
        // Keeping it out of Alt-Tab and the overview has no setter in the shell's API; try, don't rely.
        win.set_skip_taskbar?.(true);
        if (focus)
            Main.activateWindow(win);
        this._wantFocus = false;
    }

    // The frame can be larger than the visible card; the content sits top-centre, so centre the frame.
    _centre(win) {
        const wa = this._workArea(this._target);
        const frame = win.get_frame_rect();
        const x = wa.x + Math.round((wa.width - frame.width) / 2);
        const y = wa.y + CARD_GAP;
        if (frame.x !== x || frame.y !== y)
            win.move_frame(true, x, y);
    }

    // The top edge

    _clearSensors() {
        for (const sensor of this._sensors) {
            this._cancel(sensor.timer);
            Main.layoutManager.removeChrome(sensor.actor);
            sensor.actor.destroy();
        }
        this._sensors = [];
    }

    _buildSensors() {
        this._clearSensors();
        if (!this._owner)
            return;
        const monitors = Main.layoutManager.monitors;
        monitors.forEach((m, index) => {
            const covered = monitors.some(o => o !== m && o.y + o.height <= m.y &&
                o.x < m.x + m.width && o.x + o.width > m.x);
            if (covered)
                return;
            const width = Math.min(EDGE_WIDTH, m.width);
            const actor = new Clutter.Actor({
                reactive: true, width, height: EDGE_HEIGHT,
                x: m.x + Math.round((m.width - width) / 2), y: m.y,
            });
            const sensor = {actor, index, armed: true, timer: 0};
            actor.connect('enter-event', () => {
                if (sensor.armed && !sensor.timer) {
                    sensor.timer = this._later(EDGE_DWELL_MS, () => {
                        sensor.timer = 0;
                        if (this._edgeAllowed(sensor)) {
                            sensor.armed = false;
                            this._emit('EdgeTriggered', '(i)', [index]);
                        }
                    });
                }
                return Clutter.EVENT_PROPAGATE;
            });
            actor.connect('leave-event', () => {
                this._cancel(sensor.timer);
                sensor.timer = 0;
                sensor.armed = true;
                return Clutter.EVENT_PROPAGATE;
            });
            Main.layoutManager.addTopChrome(actor, {trackFullscreen: true});
            this._sensors.push(sensor);
        });
    }

    _edgeAllowed(sensor) {
        if (!this._owner || Main.overview.visible)
            return false;
        const monitor = Main.layoutManager.monitors[sensor.index];
        if (!monitor || monitor.inFullscreen || global.display.get_monitor_in_fullscreen?.(sensor.index))
            return false;
        const [x, y, mods] = global.get_pointer();
        const buttons = Clutter.ModifierType.BUTTON1_MASK | Clutter.ModifierType.BUTTON2_MASK |
            Clutter.ModifierType.BUTTON3_MASK;
        if (mods & buttons)
            return false;
        const a = sensor.actor;
        return x >= a.x && x < a.x + a.width && y >= a.y && y < a.y + a.height;
    }

    // The panel button

    _buildButton() {
        const button = new PanelMenu.Button(0.5, 'Harbor', true);
        const box = new St.BoxLayout({style_class: 'harbor-panel-box'});
        this._icon = new St.Icon({
            gicon: Gio.icon_new_for_string(`${this._ext.path}/icons/harbor-symbolic.svg`),
            style_class: 'system-status-icon harbor-icon',
        });
        this._dot = new St.Widget({style_class: 'harbor-dot', y_align: Clutter.ActorAlign.CENTER, visible: false});
        this._count = new St.Label({style_class: 'harbor-count', y_align: Clutter.ActorAlign.CENTER, visible: false});
        box.add_child(this._icon);
        box.add_child(this._dot);
        box.add_child(this._count);
        button.add_child(box);
        button.visible = false;
        button.accessible_name = STATE_WORDS.none;
        button.connect('button-press-event', (_a, event) => {
            const which = event.get_button();
            if (which !== 3 || !this._openMenu())
                this._clicked(which);
            return Clutter.EVENT_STOP;
        });
        button.connect('touch-event', (_a, event) => this._touched(event));
        button.connect('key-press-event', (_a, event) => {
            const key = event.get_key_symbol();
            const shift = (event.get_state() & Clutter.ModifierType.SHIFT_MASK) !== 0;
            if ((key === Clutter.KEY_Menu || (key === Clutter.KEY_F10 && shift)) && this._openMenu())
                return Clutter.EVENT_STOP;
            if (key === Clutter.KEY_Return || key === Clutter.KEY_KP_Enter || key === Clutter.KEY_space) {
                this._clicked(1);
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
        Main.panel.addToStatusArea('harbor-assistant', button, 0, 'right');
        this._button = button;
        // Its own menu, not the button's: GNOME would open that on every press.
        this._menu = new PopupMenu.PopupMenu(button, 0.5, St.Side.TOP);
        this._menu.actor.add_style_class_name('panel-menu');
        this._menu.actor.hide();
        // A moment later: with animations off this comes before the menu counts as closed, and from within a row.
        this._menu.connect('menu-closed', () => this._later(0, () => {
            if (this._nextRows)
                this._setMenu(this._nextRows);
        }));
        Main.uiGroup.add_child(this._menu.actor);
        Main.panel.menuManager.addMenu(this._menu);
        this._applyStatus('none', 0, 0, '');
    }

    // Harbor says what is in the menu and does what is chosen. A row without an id is a line between.
    _setMenu(rows) {
        if (!this._menu)
            return;
        // Never under the pointer: a press meant for one row would land on another. See 'menu-closed'.
        this._nextRows = null;
        if (rows.length > 0 && (this._menu.isOpen || this._menu.actor.visible)) {
            this._nextRows = rows;
            return;
        }
        const shown = JSON.stringify(rows);
        if (shown === this._shownRows)
            return;
        this._shownRows = shown;
        if (rows.length === 0)
            this._menu.close();
        this._menu.removeAll();
        this._rows = 0;
        for (const [id, title] of rows.slice(0, MAX_ROWS)) {
            if (id === '') {
                this._menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
                continue;
            }
            this._menu.addAction(title, () => this._emit('MenuChosen', '(s)', [id]));
            this._rows++;
        }
    }

    _openMenu() {
        if (!this._menu || !this._rows)
            return false;
        this._menu.open();
        return true;
    }

    // GNOME sends a finger as touch events only. A tap is a click; holding opens the menu.
    _touched(event) {
        switch (event.type()) {
        case Clutter.EventType.TOUCH_BEGIN:
            if (!this._hold) {
                this._hold = this._later(HOLD_MS, () => {
                    this._hold = 0;
                    this._openMenu();
                });
            }
            break;
        case Clutter.EventType.TOUCH_END:
            if (this._hold && this._overButton(event))
                this._clicked(1);
            this._cancel(this._hold);
            this._hold = 0;
            break;
        case Clutter.EventType.TOUCH_CANCEL:
            this._cancel(this._hold);
            this._hold = 0;
            break;
        }
        return Clutter.EVENT_STOP;
    }

    _overButton(event) {
        const [x, y] = event.get_coords();
        const [left, top] = this._button.get_transformed_position();
        const [width, height] = this._button.get_transformed_size();
        return x >= left && x < left + width && y >= top && y < top + height;
    }

    _clicked(which) {
        if (which < 1 || which > 3)
            return;
        let monitor = Main.layoutManager.findIndexForActor?.(this._button) ?? -1;
        if (monitor < 0)
            monitor = Main.layoutManager.primaryIndex;
        this._emit('ButtonClicked', '(ii)', [which, monitor]);
    }

    _applyStatus(kind, count, progress, label) {
        if (!this._button)
            return;
        const state = STATES.includes(kind) ? kind : 'none';
        for (const s of STATES)
            this._button.remove_style_class_name(`harbor-state-${s}`);
        this._button.add_style_class_name(`harbor-state-${state}`);
        let text = '';
        if (state === 'setup')
            text = '!';
        else if (count > 0)
            text = String(count);
        else if (state === 'downloading' && progress > 0 && progress <= 1)
            text = `${Math.round(progress * 100)}%`;
        this._count.text = text;
        this._count.visible = text !== '';
        this._dot.visible = state === 'ready' || state === 'working' || state === 'recording';
        this._button.accessible_name = label || STATE_WORDS[state];
        this._state = state;
    }

    // Keys

    _grabKeys() {
        if (!this._owner || this._keyNames.length)
            return;
        try {
            this._settings = this._ext.getSettings();
        } catch (e) {
            console.error(`Harbor: keys are unavailable (no compiled settings): ${e.message}`);
            return;
        }
        for (const name of KEYS) {
            Main.wm.addKeybinding(name, this._settings, Meta.KeyBindingFlags.NONE, Shell.ActionMode.NORMAL,
                () => this._emit('KeyActivated', '(s)', [name]));
            this._keyNames.push(name);
        }
    }

    _dropKeys() {
        for (const name of this._keyNames)
            Main.wm.removeKeybinding(name);
        this._keyNames = [];
        this._settings = null;
    }
}

export default class HarborExtension extends Extension {
    enable() {
        this._core = new Core(this);
        this._core.start();
    }

    disable() {
        this._core?.stop();
        this._core = null;
    }
}
