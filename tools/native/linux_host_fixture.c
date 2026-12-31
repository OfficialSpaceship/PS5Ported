#define _POSIX_C_SOURCE 200809L
#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#include <poll.h>
#include <signal.h>
#include <sys/random.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static Display *display;
static Window window, dialog;
static Atom delete_window;
static char *state_path;
static int clicks, keys, width = 640, height = 360, close_requests, confirmed, exited, confirm_close, cancelled;
static int game_mode, player_x = 80, player_y = 150, unlocked;
static volatile sig_atomic_t stopped;

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static void stop(int signal) { (void)signal; stopped = 1; }
static void json_string(FILE *out, const char *text) {
    fputc('"', out);
    for (const unsigned char *p = (const unsigned char *)(text ? text : ""); *p; p++) {
        if (*p == '"' || *p == '\\') fprintf(out, "\\%c", *p);
        else if (*p < 32) fprintf(out, "\\u%04x", *p);
        else fputc(*p, out);
    }
    fputc('"', out);
}
static void award(const char *identity, int bit) {
    const char *events = getenv("PS5_TROPHY_EVENTS"), *token = getenv("PS5_TROPHY_TOKEN");
    if (!game_mode || (unlocked & bit) || !events || !token) return;
    unsigned char random[16];
    if (getrandom(random, sizeof random, 0) != (ssize_t)sizeof random) return;
    char name[33], path[4096], temporary[4096];
    for (int i = 0; i < 16; i++) snprintf(name + i * 2, 3, "%02x", random[i]);
    if (snprintf(path, sizeof path, "%s/%s.json", events, name) >= (int)sizeof path ||
            snprintf(temporary, sizeof temporary, "%s/%s.pending", events, name) >= (int)sizeof temporary) return;
    FILE *out = fopen(temporary, "wx"); if (!out) return;
    fputs("{\"token\":", out); json_string(out, token);
    fputs(",\"trophy_id\":", out); json_string(out, identity); fputs("}\n", out);
    fclose(out);
    if (!rename(temporary, path)) unlocked |= bit;
}
static void save(void) {
    char temporary[4096]; snprintf(temporary, sizeof temporary, "%s.tmp", state_path);
    FILE *out = fopen(temporary, "w"); if (!out) return;
    fprintf(out, "{\"pid\":%ld,\"clicks\":%d,\"keys\":%d,\"width\":%d,\"height\":%d,"
            "\"close_requests\":%d,\"dialog\":%s,\"confirmed\":%s,\"cancelled\":%d,\"exited\":%s,"
            "\"game\":%s,\"player_x\":%d,\"player_y\":%d,\"tmpdir\":",
            (long)getpid(), clicks, keys, width, height, close_requests,
            dialog ? "true" : "false", confirmed ? "true" : "false", cancelled, exited ? "true" : "false",
            game_mode ? "true" : "false", player_x, player_y);
    json_string(out, getenv("TMPDIR"));
    char cwd[4096]; fputs(",\"cwd\":", out); json_string(out, getcwd(cwd, sizeof cwd));
    const char *environment[] = {"HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "WINEPREFIX", "PS5_PLAYER_ID", "PS5_GAME_ID", "APPIMAGE", "APPDIR"};
    for (size_t i = 0; i < sizeof environment / sizeof *environment; i++) {
        fprintf(out, ",\"%s\":", environment[i]); json_string(out, getenv(environment[i]));
    }
    fputs("}\n", out);
    fclose(out); rename(temporary, state_path);
}
static void paint(Window target) {
    XWindowAttributes attributes; XGetWindowAttributes(display, target, &attributes);
    GC gc = XCreateGC(display, target, 0, NULL);
    XSetForeground(display, gc, target == dialog ? 0x233b53 : 0x184b73);
    XFillRectangle(display, target, gc, 0, 0, (unsigned int)attributes.width, (unsigned int)attributes.height);
    XSetForeground(display, gc, 0xe8eff8);
    const char *title = target == dialog ? "Keep your changes?" : game_mode ? "Native Linux Game" : "Native Linux App";
    const char *hint = target == dialog ? "Press C to confirm, or Escape to keep playing." : game_mode ?
        "Arrow keys move your player. Click the target to score. Ctrl+Esc opens the console menu." :
        "Click here, then press K. Your app is running live inside the console.";
    XDrawString(display, target, gc, 40, 55, title, (int)strlen(title));
    XDrawString(display, target, gc, 40, 90, hint, (int)strlen(hint));
    if (target != dialog) {
        char status[128]; snprintf(status, sizeof status, "Mouse: %d   Keyboard: %d   Size: %d x %d", clicks, keys, width, height);
        XDrawString(display, target, gc, 40, 125, status, (int)strlen(status));
        XSetForeground(display, gc, 0x36cdb0);
        XFillRectangle(display, target, gc, (attributes.width - 160) / 2, (attributes.height - 100) / 2, 160, 100);
        if (game_mode) {
            XSetForeground(display, gc, 0xf1bb57);
            XFillRectangle(display, target, gc, player_x, player_y, 38, 38);
        }
    }
    XFreeGC(display, gc); XFlush(display);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    state_path = argv[1]; int delay = 0; char *launcher_path = NULL;
    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--confirm-close")) confirm_close = 1;
        else if (!strcmp(argv[i], "--game")) game_mode = 1;
        else if (!strcmp(argv[i], "--launch-child") && i + 1 < argc) launcher_path = argv[++i];
        else delay = atoi(argv[i]);
    }
    if (launcher_path) {
        pid_t child = fork();
        if (child < 0) return 3;
        if (child > 0) {
            FILE *out = fopen(launcher_path, "w");
            if (out) { fprintf(out, "{\"launcher_pid\":%ld,\"child_pid\":%ld}\n", (long)getpid(), (long)child); fclose(out); }
            return 0;
        }
    }
    signal(SIGTERM, stop); signal(SIGINT, stop); signal(SIGHUP, stop);
    display = XOpenDisplay(NULL); if (!display) return 4;
    window = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0, width, height, 0, 0, 0x184b73);
    XStoreName(display, window, "Console Native Host Fixture");
    long pid = getpid();
    XChangeProperty(display, window, XInternAtom(display, "_NET_WM_PID", False), XA_CARDINAL, 32, PropModeReplace, (unsigned char *)&pid, 1);
    XSelectInput(display, window, ExposureMask | ButtonPressMask | KeyPressMask | StructureNotifyMask);
    delete_window = XInternAtom(display, "WM_DELETE_WINDOW", False);
    XSetWMProtocols(display, window, &delete_window, 1);
    award("begin", 1); save(); double started = now(); int mapped = 0, finished = 0;
    while (!finished && !stopped && now() - started < 120) {
        if (!mapped && (now() - started) * 1000 >= delay) { XMapWindow(display, window); XFlush(display); mapped = 1; }
        while (XPending(display)) {
            XEvent event; XNextEvent(display, &event);
            if (event.type == Expose) paint(event.xexpose.window);
            else if (event.type == ConfigureNotify && event.xconfigure.window == window) {
                width = event.xconfigure.width; height = event.xconfigure.height; save(); paint(window);
            } else if (event.type == ButtonPress) { clicks++; award("mouse", 2); save(); paint(event.xbutton.window); }
            else if (event.type == KeyPress) {
                KeySym key = XLookupKeysym(&event.xkey, 0);
                keys++;
                if (game_mode && !dialog) {
                    if (key == XK_Right) player_x += 20;
                    if (key == XK_Left && player_x >= 20) player_x -= 20;
                    if (key == XK_Down) player_y += 20;
                    if (key == XK_Up && player_y >= 20) player_y -= 20;
                    award("keyboard", 4);
                }
                if (dialog && (key == XK_c || key == XK_C)) { confirmed = 1; finished = 1; }
                if (dialog && key == XK_Escape) { XDestroyWindow(display, dialog); dialog = 0; cancelled++; }
                save(); if (dialog || event.xkey.window == window) paint(event.xkey.window);
            } else if (event.type == ClientMessage && (Atom)event.xclient.data.l[0] == delete_window) {
                close_requests++;
                if (confirm_close && !dialog) {
                    dialog = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0, 600, 220, 0, 0, 0x233b53);
                    XSetTransientForHint(display, dialog, window);
                    XStoreName(display, dialog, "Keep your changes?");
                    Atom kind = XInternAtom(display, "_NET_WM_WINDOW_TYPE_DIALOG", False);
                    XChangeProperty(display, dialog, XInternAtom(display, "_NET_WM_WINDOW_TYPE", False), XA_ATOM, 32,
                                    PropModeReplace, (unsigned char *)&kind, 1);
                    XSelectInput(display, dialog, ExposureMask | ButtonPressMask | KeyPressMask);
                    XSetWMProtocols(display, dialog, &delete_window, 1);
                    XMapRaised(display, dialog); XFlush(display);
                } else if (!confirm_close) finished = 1;
                save();
            }
        }
        struct pollfd input = {ConnectionNumber(display), POLLIN, 0}; poll(&input, 1, 20);
    }
    exited = 1; save(); XCloseDisplay(display); return 0;
}
