/*
 * harbor-wl-helper: a small Wayland client for Harbor's Linux build.
 *
 * Reports when the person has been idle (ext-idle-notify-v1) and which application is in front
 * (wlr-foreign-toplevel-management), and can hold the screen awake (idle-inhibit). The Harbor
 * service spawns it with pipes. Output is one JSON object per line on stdout; commands arrive
 * one per line on stdin. See README.md for the contract.
 *
 * Privacy: window titles are never stored or printed; only app_id leaves this process.
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/prctl.h>
#endif

#include <wayland-client.h>
#include "ext-idle-notify-v1-client-protocol.h"
#include "idle-inhibit-unstable-v1-client-protocol.h"
#include "wlr-foreign-toplevel-management-unstable-v1-client-protocol.h"

#include "jsonesc.h"

#define UNUSED __attribute__((unused))
#define MAX_SEATS 8
#define APP_ID_MAX 1024
#define LINE_MAX_BYTES 128
#define TOPLEVEL_STATE_ACTIVATED 2u

struct toplevel {
    struct zwlr_foreign_toplevel_handle_v1 *handle;
    char *app_id;          /* committed by `done` */
    char *pending_app_id;
    bool activated;        /* committed */
    bool pending_activated;
    bool ready;            /* has seen its first `done` */
    struct toplevel *next;
};

struct seat_entry {
    uint32_t name;
    struct wl_seat *seat;
};

static struct {
    struct wl_display *dpy;
    struct wl_registry *registry;
    struct wl_compositor *compositor;
    uint32_t compositor_name;

    struct ext_idle_notifier_v1 *notifier;
    uint32_t notifier_name;
    struct ext_idle_notification_v1 *notification;
    bool idled;

    struct zwlr_foreign_toplevel_manager_v1 *tl_mgr;
    uint32_t tl_mgr_name;
    struct toplevel *toplevels;
    struct toplevel *front;

    struct zwp_idle_inhibit_manager_v1 *inhib_mgr;
    uint32_t inhib_mgr_name;
    struct zwp_idle_inhibitor_v1 *inhibitor;
    struct wl_surface *inhib_surface;
    bool want_inhibit;

    struct seat_entry seats[MAX_SEATS];
    int nseats;

    int idle_secs;
    bool use_windows;
    bool ready_sent;
    bool has_last_front;
    char last_front[APP_ID_MAX + 1];
} g;

static volatile sig_atomic_t quit_flag;

/* ---------- output ---------- */

static void out_line(const char *line, size_t n)
{
    if (fwrite(line, 1, n, stdout) != n || fputc('\n', stdout) == EOF || fflush(stdout) != 0)
        exit(0); /* the parent stopped reading: nothing left to do */
}

static void emit_ready(bool idle, bool windows, bool inhibit)
{
    char buf[128];
    int n = snprintf(buf, sizeof buf, "{\"event\":\"ready\",\"idle\":%s,\"windows\":%s,\"inhibit\":%s}",
                     idle ? "true" : "false", windows ? "true" : "false", inhibit ? "true" : "false");
    out_line(buf, (size_t)n);
}

static void emit_idle(void)
{
    char buf[64];
    int n = snprintf(buf, sizeof buf, "{\"event\":\"idle\",\"after\":%d}", g.idle_secs);
    out_line(buf, (size_t)n);
}

static void emit_active(void)
{
    static const char s[] = "{\"event\":\"active\"}";
    out_line(s, sizeof s - 1);
}

static void emit_front(const char *app_id)
{
    char esc[6 * APP_ID_MAX + 1];
    char buf[sizeof esc + 40];
    size_t el = hw_json_escape(esc, sizeof esc, app_id, strlen(app_id));
    int n = snprintf(buf, sizeof buf, "{\"event\":\"front\",\"app_id\":\"%.*s\"}", (int)el, esc);
    out_line(buf, (size_t)n);
}

/* ---------- idle ---------- */

static void on_idled(void *data UNUSED, struct ext_idle_notification_v1 *n UNUSED)
{
    g.idled = true;
    emit_idle();
}

static void on_resumed(void *data UNUSED, struct ext_idle_notification_v1 *n UNUSED)
{
    if (g.idled) {
        g.idled = false;
        emit_active();
    }
}

static const struct ext_idle_notification_v1_listener idle_listener = {
    .idled = on_idled,
    .resumed = on_resumed,
};

static void idle_destroy(void)
{
    if (!g.notification) return;
    ext_idle_notification_v1_destroy(g.notification);
    g.notification = NULL;
    if (g.idled) { /* do not leave the consumer stuck on "idle" */
        g.idled = false;
        emit_active();
    }
}

static void idle_create(void)
{
    if (g.notification || !g.notifier || g.nseats == 0) return;
    uint32_t ms = (uint32_t)g.idle_secs * 1000u;
    struct wl_seat *seat = g.seats[0].seat;
    /* Version 2 adds the input-only variant, which ignores idle inhibitors: a video player
     * inhibiting idle must not hide that the person walked away. */
    if (wl_proxy_get_version((struct wl_proxy *)g.notifier) >= 2)
        g.notification = ext_idle_notifier_v1_get_input_idle_notification(g.notifier, ms, seat);
    else
        g.notification = ext_idle_notifier_v1_get_idle_notification(g.notifier, ms, seat);
    ext_idle_notification_v1_add_listener(g.notification, &idle_listener, NULL);
}

/* ---------- idle inhibit ---------- */

/* The protocol ties an inhibitor to a wl_surface. We create one and never map it. Compositors
 * are allowed to ignore inhibitors on surfaces that are not visible, so `inhibit on` may be a
 * no-op on some of them; the helper cannot tell. */
static void inhibit_apply(void)
{
    bool can = g.inhib_mgr && g.compositor;
    if (g.want_inhibit && can && !g.inhibitor) {
        g.inhib_surface = wl_compositor_create_surface(g.compositor);
        g.inhibitor = zwp_idle_inhibit_manager_v1_create_inhibitor(g.inhib_mgr, g.inhib_surface);
    } else if ((!g.want_inhibit || !can) && g.inhibitor) {
        zwp_idle_inhibitor_v1_destroy(g.inhibitor);
        g.inhibitor = NULL;
        wl_surface_destroy(g.inhib_surface);
        g.inhib_surface = NULL;
    }
}

/* ---------- toplevels ---------- */

static void tl_title(void *d UNUSED, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED, const char *t UNUSED) {}
static void tl_output(void *d UNUSED, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED, struct wl_output *o UNUSED) {}
static void tl_parent(void *d UNUSED, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED,
                      struct zwlr_foreign_toplevel_handle_v1 *p UNUSED) {}

static void tl_app_id(void *data, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED, const char *app_id)
{
    struct toplevel *t = data;
    free(t->pending_app_id);
    t->pending_app_id = strndup(app_id, APP_ID_MAX);
}

static void tl_state(void *data, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED, struct wl_array *state)
{
    struct toplevel *t = data;
    t->pending_activated = false;
    if (!state->data) return;
    uint32_t *p;
    wl_array_for_each(p, state)
        if (*p == TOPLEVEL_STATE_ACTIVATED) t->pending_activated = true;
}

static void tl_done(void *data, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED)
{
    struct toplevel *t = data;
    bool was = t->ready && t->activated;
    if (t->pending_app_id) {
        free(t->app_id);
        t->app_id = t->pending_app_id;
        t->pending_app_id = NULL;
    }
    t->activated = t->pending_activated;
    t->ready = true;
    if (t->activated && !was) g.front = t; /* the most recently activated one wins */
}

static void tl_free(struct toplevel *t)
{
    struct toplevel **pp = &g.toplevels;
    while (*pp && *pp != t) pp = &(*pp)->next;
    if (*pp) *pp = t->next;
    if (g.front == t) g.front = NULL;
    zwlr_foreign_toplevel_handle_v1_destroy(t->handle);
    free(t->app_id);
    free(t->pending_app_id);
    free(t);
}

static void tl_closed(void *data, struct zwlr_foreign_toplevel_handle_v1 *h UNUSED)
{
    tl_free(data);
}

static const struct zwlr_foreign_toplevel_handle_v1_listener tl_listener = {
    .title = tl_title,
    .app_id = tl_app_id,
    .output_enter = tl_output,
    .output_leave = tl_output,
    .state = tl_state,
    .done = tl_done,
    .closed = tl_closed,
    .parent = tl_parent,
};

static void mgr_toplevel(void *data UNUSED, struct zwlr_foreign_toplevel_manager_v1 *m UNUSED,
                         struct zwlr_foreign_toplevel_handle_v1 *h)
{
    struct toplevel *t = calloc(1, sizeof *t);
    if (!t) {
        zwlr_foreign_toplevel_handle_v1_destroy(h);
        return;
    }
    t->handle = h;
    t->next = g.toplevels;
    g.toplevels = t;
    zwlr_foreign_toplevel_handle_v1_add_listener(h, &tl_listener, t);
}

static void tl_drop_all(void)
{
    while (g.toplevels) tl_free(g.toplevels);
    g.front = NULL;
}

static void mgr_drop(void)
{
    tl_drop_all();
    if (g.tl_mgr) wl_proxy_destroy((struct wl_proxy *)g.tl_mgr);
    g.tl_mgr = NULL;
}

static void mgr_finished(void *data UNUSED, struct zwlr_foreign_toplevel_manager_v1 *m UNUSED)
{
    mgr_drop();
}

static const struct zwlr_foreign_toplevel_manager_v1_listener mgr_listener = {
    .toplevel = mgr_toplevel,
    .finished = mgr_finished,
};

/* Emits `front` when the activated toplevel's app_id differs from the last one reported. */
static void front_update(void)
{
    if (!g.ready_sent || !g.use_windows) return;
    if (g.front && !(g.front->ready && g.front->activated)) g.front = NULL;
    if (!g.front) {
        for (struct toplevel *t = g.toplevels; t; t = t->next)
            if (t->ready && t->activated) { g.front = t; break; }
    }
    const char *now = (g.front && g.front->app_id) ? g.front->app_id : "";
    if (g.has_last_front && strcmp(now, g.last_front) == 0) return;
    snprintf(g.last_front, sizeof g.last_front, "%s", now);
    g.has_last_front = true;
    emit_front(now);
}

/* ---------- registry ---------- */

static uint32_t min_u32(uint32_t a, uint32_t b) { return a < b ? a : b; }

static void on_global(void *data UNUSED, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver)
{
    if (strcmp(iface, wl_seat_interface.name) == 0) {
        if (g.nseats >= MAX_SEATS) return;
        struct wl_seat *s = wl_registry_bind(reg, name, &wl_seat_interface, 1);
        g.seats[g.nseats].name = name;
        g.seats[g.nseats].seat = s;
        g.nseats++;
        idle_create(); /* a no-op unless this is the first seat */
    } else if (strcmp(iface, wl_compositor_interface.name) == 0 && !g.compositor) {
        g.compositor = wl_registry_bind(reg, name, &wl_compositor_interface, 1);
        g.compositor_name = name;
        inhibit_apply();
    } else if (strcmp(iface, ext_idle_notifier_v1_interface.name) == 0 && !g.notifier) {
        g.notifier = wl_registry_bind(reg, name, &ext_idle_notifier_v1_interface, min_u32(ver, 2));
        g.notifier_name = name;
        idle_create();
    } else if (strcmp(iface, zwlr_foreign_toplevel_manager_v1_interface.name) == 0 && !g.tl_mgr && g.use_windows) {
        g.tl_mgr = wl_registry_bind(reg, name, &zwlr_foreign_toplevel_manager_v1_interface, min_u32(ver, 3));
        g.tl_mgr_name = name;
        zwlr_foreign_toplevel_manager_v1_add_listener(g.tl_mgr, &mgr_listener, NULL);
    } else if (strcmp(iface, zwp_idle_inhibit_manager_v1_interface.name) == 0 && !g.inhib_mgr) {
        g.inhib_mgr = wl_registry_bind(reg, name, &zwp_idle_inhibit_manager_v1_interface, 1);
        g.inhib_mgr_name = name;
        inhibit_apply();
    }
}

static void on_global_remove(void *data UNUSED, struct wl_registry *reg UNUSED, uint32_t name)
{
    for (int i = 0; i < g.nseats; i++) {
        if (g.seats[i].name != name) continue;
        if (i == 0) idle_destroy();
        wl_seat_destroy(g.seats[i].seat);
        for (int j = i; j + 1 < g.nseats; j++) g.seats[j] = g.seats[j + 1];
        g.nseats--;
        if (i == 0) idle_create(); /* falls over to the next seat, if any */
        return;
    }
    if (g.notifier && name == g.notifier_name) {
        idle_destroy();
        ext_idle_notifier_v1_destroy(g.notifier);
        g.notifier = NULL;
    } else if (g.tl_mgr && name == g.tl_mgr_name) {
        mgr_drop();
    } else if (g.inhib_mgr && name == g.inhib_mgr_name) {
        zwp_idle_inhibit_manager_v1_destroy(g.inhib_mgr);
        g.inhib_mgr = NULL;
        inhibit_apply();
    } else if (g.compositor && name == g.compositor_name) {
        bool had = g.inhibitor != NULL;
        g.compositor = NULL; /* not destroyed: the inhibitor surface still needs it to go away cleanly */
        if (had) {
            zwp_idle_inhibitor_v1_destroy(g.inhibitor);
            g.inhibitor = NULL;
            wl_surface_destroy(g.inhib_surface);
            g.inhib_surface = NULL;
        }
    }
}

static const struct wl_registry_listener registry_listener = {
    .global = on_global,
    .global_remove = on_global_remove,
};

/* ---------- stdin commands ---------- */

static void handle_command(const char *line)
{
    if (strcmp(line, "quit") == 0) {
        quit_flag = 1;
    } else if (strcmp(line, "inhibit on") == 0) {
        g.want_inhibit = true;
        inhibit_apply();
    } else if (strcmp(line, "inhibit off") == 0) {
        g.want_inhibit = false;
        inhibit_apply();
    }
    /* anything else is ignored */
}

/* Returns false on EOF. */
static bool read_stdin(void)
{
    static char line[LINE_MAX_BYTES];
    static size_t len;
    static bool overflow;
    char buf[256];
    ssize_t n = read(STDIN_FILENO, buf, sizeof buf);
    if (n == 0) return false;
    if (n < 0) return errno == EAGAIN || errno == EINTR || errno == EWOULDBLOCK;
    for (ssize_t i = 0; i < n; i++) {
        char c = buf[i];
        if (c == '\n') {
            if (!overflow) {
                if (len > 0 && line[len - 1] == '\r') len--;
                line[len] = '\0';
                handle_command(line);
            }
            len = 0;
            overflow = false;
        } else if (len < sizeof line - 1) {
            line[len++] = c;
        } else {
            overflow = true; /* an over-long line is dropped whole */
        }
    }
    return true;
}

/* ---------- main ---------- */

static void on_signal(int sig UNUSED) { quit_flag = 1; }

static int parse_idle(const char *s)
{
    char *end;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (errno || end == s || *end != '\0' || v < 1 || v > 86400) return -1;
    return (int)v;
}

static int usage(void)
{
    fputs("usage: harbor-wl-helper [--idle SECONDS (1..86400, default 60)] [--no-windows]\n", stderr);
    return 2;
}

static void cleanup(void)
{
    g.want_inhibit = false;
    inhibit_apply();
    tl_drop_all();
    if (g.dpy) {
        wl_display_flush(g.dpy);
        wl_display_disconnect(g.dpy);
    }
}

/* Exit code for a dead connection: 0 when the compositor went away, 1 for a protocol error. */
static int connection_exit(void)
{
    int err = wl_display_get_error(g.dpy);
    if (err == EPROTO) {
        const struct wl_interface *iface = NULL;
        uint32_t id = 0;
        uint32_t code = wl_display_get_protocol_error(g.dpy, &iface, &id);
        fprintf(stderr, "harbor-wl-helper: Wayland protocol error %u on %s\n", code, iface ? iface->name : "?");
        return 1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    g.idle_secs = 60;
    g.use_windows = true;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--no-windows") == 0) {
            g.use_windows = false;
        } else if (strcmp(argv[i], "--idle") == 0 && i + 1 < argc) {
            if ((g.idle_secs = parse_idle(argv[++i])) < 0) return usage();
        } else if (strncmp(argv[i], "--idle=", 7) == 0) {
            if ((g.idle_secs = parse_idle(argv[i] + 7)) < 0) return usage();
        } else {
            return usage();
        }
    }

    pid_t parent = getppid();
#ifdef __linux__
    prctl(PR_SET_PDEATHSIG, SIGTERM);
#endif
    if (getppid() != parent) return 0; /* the parent died before the prctl took effect */

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal; /* no SA_RESTART: poll must return so the flag is seen */
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    int fl = fcntl(STDIN_FILENO, F_GETFL);
    if (fl >= 0) fcntl(STDIN_FILENO, F_SETFL, fl | O_NONBLOCK);

    g.dpy = wl_display_connect(NULL);
    if (!g.dpy) {
        fputs("harbor-wl-helper: cannot connect to a Wayland display\n", stderr);
        return 3;
    }
    g.registry = wl_display_get_registry(g.dpy);
    wl_registry_add_listener(g.registry, &registry_listener, NULL);
    /* First round trip: the globals. Second: what binding them sends (toplevels, idle state). */
    if (wl_display_roundtrip(g.dpy) < 0 || wl_display_roundtrip(g.dpy) < 0) {
        int rc = connection_exit();
        wl_display_disconnect(g.dpy);
        return rc;
    }

    bool idle = g.notifier != NULL;
    bool windows = g.use_windows && g.tl_mgr != NULL;
    bool inhibit = g.inhib_mgr != NULL && g.compositor != NULL;
    emit_ready(idle, windows, inhibit);
    g.ready_sent = true;
    if (!idle && !windows && !inhibit) {
        cleanup();
        return 0;
    }
    front_update(); /* the initial state, whether or not a window is active */

    int rc = 0;
    bool stdin_open = true;
    while (!quit_flag) {
        if (getppid() != parent) break;

        while (wl_display_prepare_read(g.dpy) != 0)
            if (wl_display_dispatch_pending(g.dpy) < 0) { rc = connection_exit(); goto out; }

        short wl_events = POLLIN;
        if (wl_display_flush(g.dpy) < 0) {
            if (errno == EAGAIN) {
                wl_events |= POLLOUT;
            } else {
                wl_display_cancel_read(g.dpy);
                rc = connection_exit();
                goto out;
            }
        }

        struct pollfd fds[2];
        fds[0].fd = wl_display_get_fd(g.dpy);
        fds[0].events = wl_events;
        fds[0].revents = 0;
        fds[1].fd = STDIN_FILENO;
        fds[1].events = POLLIN;
        fds[1].revents = 0;
        int pr = poll(fds, stdin_open ? 2 : 1, 1000); /* the timeout drives the parent check */
        if (pr < 0) {
            wl_display_cancel_read(g.dpy);
            if (errno == EINTR) continue;
            break;
        }

        if (fds[0].revents & (POLLIN | POLLHUP | POLLERR)) {
            if (wl_display_read_events(g.dpy) < 0) { rc = connection_exit(); goto out; }
        } else {
            wl_display_cancel_read(g.dpy);
        }
        if (wl_display_dispatch_pending(g.dpy) < 0) { rc = connection_exit(); goto out; }
        front_update();

        if (stdin_open && (fds[1].revents & (POLLIN | POLLHUP | POLLNVAL | POLLERR))) {
            if (!read_stdin()) break; /* EOF: the parent is done with us */
        }
    }
out:
    cleanup();
    return rc;
}
