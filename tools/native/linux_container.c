#define _GNU_SOURCE
#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MAX_WINDOWS 512
typedef struct { Window id; int dialog; } Managed;
static Display *outer, *inner;
static Window parent, container, root, wm_check;
static Managed managed[MAX_WINDOWS];
static int managed_count, width, height, ready, errors, close_cancelled;
static pid_t server_pid, app_pid;
static Atom protocols, delete_window, take_focus, active_window, window_type, dialog_type, splash_type;
static char token[80], state_path[4096], authority[4096], nested_display[32];
static char app_tmp[64];
static dev_t app_tmp_device;
static ino_t app_tmp_inode;
static volatile sig_atomic_t signal_close;
static int imported_game, profile_setup, gpu_fallback;
static const char *display_backend = "compat";
static char *outer_authority;
static int family_action(int action);
static void cleanup_temporary(void);

static double monotonic(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static int x_error(Display *display, XErrorEvent *event) {
    (void)display; (void)event;
    errors++;
    return 0;
}

static void on_signal(int value) { signal_close = value; }

static void write_state(const char *phase, const char *error) {
    char temporary[4104];
    snprintf(temporary, sizeof temporary, "%s.tmp", state_path);
    FILE *out = fopen(temporary, "w");
    if (!out) return;
    fprintf(out, "{\"phase\":\"%s\",\"container\":%lu,\"helper_pid\":%ld,"
            "\"app_pid\":%ld,\"server_pid\":%ld,\"display\":\"%s\",\"tmpdir\":\"%s\",\"close_cancelled\":%d,"
            "\"display_backend\":\"%s\",\"gpu_fallback\":%d,\"error\":\"%s\"}\n",
              phase, container, (long)getpid(), (long)app_pid, (long)server_pid, nested_display,
              app_tmp, close_cancelled, display_backend, gpu_fallback, error ? error : "");
    fflush(out);
    fsync(fileno(out));
    fclose(out);
    rename(temporary, state_path);
}

static int x_io_error(Display *display) {
    (void)display;

    write_state("failed", "The private app display connection closed");
    family_action(SIGTERM);
    if (server_pid > 0) kill(server_pid, SIGTERM);
    double deadline = monotonic() + 1;
    while (family_action(0) && monotonic() < deadline) {
        while (waitpid(-1, NULL, WNOHANG) > 0) {}
        struct timespec pause = {0, 20000000}; nanosleep(&pause, NULL);
    }
    family_action(SIGKILL);
    unlink(authority);
    cleanup_temporary();
    _exit(4);
}

static int prepare_temporary(void) {

    const char *root = getenv("PS5_NATIVE_TMPDIR");
    if (!root || !*root) root = "/tmp";
    if (*root != '/' || strlen(root) > 26) return 0;
    snprintf(app_tmp, sizeof app_tmp, "%s/console-app-XXXXXX", root);
    if (!mkdtemp(app_tmp)) { app_tmp[0] = 0; return 0; }
    struct stat attributes;
    if (lstat(app_tmp, &attributes)) { rmdir(app_tmp); app_tmp[0] = 0; return 0; }
    app_tmp_device = attributes.st_dev;
    app_tmp_inode = attributes.st_ino;
    return 1;
}

static void empty_temporary(int fd, unsigned int depth) {
    if (depth > 64) { close(fd); return; }
    DIR *directory = fdopendir(fd);
    if (!directory) { close(fd); return; }
    struct dirent *entry;
    while ((entry = readdir(directory))) {
        if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, "..")) continue;
        struct stat attributes;
        if (fstatat(fd, entry->d_name, &attributes, AT_SYMLINK_NOFOLLOW)) continue;
        if (S_ISDIR(attributes.st_mode)) {

            if (attributes.st_dev != app_tmp_device) continue;
            int child = openat(fd, entry->d_name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
            if (child < 0) continue;
            empty_temporary(child, depth + 1);
            unlinkat(fd, entry->d_name, AT_REMOVEDIR);
        } else {
            unlinkat(fd, entry->d_name, 0);
        }
    }
    closedir(directory);
}

static void cleanup_temporary(void) {
    if (!app_tmp[0]) return;
    int fd = open(app_tmp, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return;
    struct stat attributes;
    if (fstat(fd, &attributes) || attributes.st_dev != app_tmp_device || attributes.st_ino != app_tmp_inode) {
        close(fd); return;
    }
    empty_temporary(fd, 0);
    rmdir(app_tmp);
}

static void field(FILE *out, const void *value, uint16_t length) {
    uint16_t network = htons(length);
    fwrite(&network, 2, 1, out);
    if (length) fwrite(value, length, 1, out);
}

static int write_authority(const char *number) {
    unsigned char cookie[16];
    const char *hex = token + strlen(token) - 32;
    for (int i = 0; i < 16; i++) {
        unsigned int value;
        if (sscanf(hex + i * 2, "%2x", &value) != 1) return 0;
        cookie[i] = (unsigned char)value;
    }
    FILE *out = fopen(authority, "wb");
    if (!out) return 0;
    uint16_t family = htons(65535);
    fwrite(&family, 2, 1, out);
    field(out, "", 0);
    field(out, number, (uint16_t)strlen(number));
    field(out, "MIT-MAGIC-COOKIE-1", 18);
    field(out, cookie, sizeof cookie);
    fclose(out);
    return 1;
}

static int control_socket(void) {
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0), enabled = 1;
    if (fd < 0) return -1;
    setsockopt(fd, SOL_SOCKET, SO_PASSCRED, &enabled, sizeof enabled);
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    snprintf(address.sun_path + 1, sizeof address.sun_path - 1, "ConsoleHost_%s", token);
    socklen_t length = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + 1 + strlen(address.sun_path + 1));
    if (bind(fd, (struct sockaddr *)&address, length)) { close(fd); return -1; }
    return fd;
}

static int receive_control(int fd, char *buffer, size_t capacity) {
    char ancillary[CMSG_SPACE(sizeof(struct ucred))];
    struct iovec io = {.iov_base = buffer, .iov_len = capacity - 1};
    struct msghdr message = {.msg_iov = &io, .msg_iovlen = 1,
                            .msg_control = ancillary, .msg_controllen = sizeof ancillary};
    ssize_t length = recvmsg(fd, &message, 0);
    if (length <= 0) return 0;
    for (struct cmsghdr *header = CMSG_FIRSTHDR(&message); header; header = CMSG_NXTHDR(&message, header)) {
        if (header->cmsg_level == SOL_SOCKET && header->cmsg_type == SCM_CREDENTIALS) {
            struct ucred *credentials = (struct ucred *)CMSG_DATA(header);
            if (credentials->uid == getuid()) { buffer[length] = 0; return 1; }
        }
    }
    return 0;
}

static int family_member(pid_t pid) {
    char path[64], text[16384], state;
    long ppid, group;
    snprintf(path, sizeof path, "/proc/%ld/stat", (long)pid);
    FILE *file = fopen(path, "r");
    if (!file) return 0;
    size_t length = fread(text, 1, sizeof text - 1, file);
    fclose(file);
    text[length] = 0;
    char *end = strrchr(text, ')');
    if (!end || sscanf(end + 2, "%c %ld %ld", &state, &ppid, &group) != 3 || state == 'Z' || state == 'X') return 0;
    if (pid == getpid() || pid == server_pid) return 0;
    if (group == app_pid || (ppid == getpid() && pid != server_pid)) return 1;
    snprintf(path, sizeof path, "/proc/%ld/environ", (long)pid);
    file = fopen(path, "r");
    if (!file) return 0;
    length = fread(text, 1, sizeof text - 1, file);
    fclose(file);
    text[length] = 0;
    char expected[128];
    snprintf(expected, sizeof expected, "CONSOLE_APP_INSTANCE=%s", token);
    for (size_t offset = 0; offset < length; offset += strlen(text + offset) + 1)
        if (!strcmp(text + offset, expected)) return 1;
    return 0;
}

static int family_action(int action) {
    DIR *directory = opendir("/proc");
    if (!directory) return 1;
    int count = 0;
    struct dirent *entry;
    while ((entry = readdir(directory))) {
        char *end;
        long value = strtol(entry->d_name, &end, 10);
        if (*end || value <= 0 || !family_member((pid_t)value)) continue;
        count++;
        if (action) {

            int fd = (int)syscall(SYS_pidfd_open, (pid_t)value, 0);
            if (fd >= 0) {
                if (family_member((pid_t)value)) syscall(SYS_pidfd_send_signal, fd, action, NULL, 0);
                close(fd);
            }
        }
    }
    closedir(directory);
    return count;
}

static int mapped(Window window) {
    XWindowAttributes attributes;
    return XGetWindowAttributes(inner, window, &attributes) && attributes.map_state == IsViewable;
}

static int is_dialog(Window window) {
    Window transient;
    if (XGetTransientForHint(inner, window, &transient)) return 1;
    Atom actual; int format; unsigned long count, remaining; unsigned char *data = NULL;
    int result = 0;
    if (XGetWindowProperty(inner, window, window_type, 0, 16, False, XA_ATOM,
                           &actual, &format, &count, &remaining, &data) == Success && data && format == 32) {
        for (unsigned long i = 0; i < count; i++) {
            Atom kind = ((Atom *)data)[i];
            if (kind == dialog_type || kind == splash_type) result = 1;
        }
    }
    if (data) XFree(data);
    return result;
}

static void send_protocol(Window window, Atom protocol) {
    Atom *supported = NULL; int count = 0;
    if (!XGetWMProtocols(inner, window, &supported, &count)) return;
    for (int i = 0; i < count; i++) if (supported[i] == protocol) {
        XEvent event = {0};
        event.xclient.type = ClientMessage;
        event.xclient.window = window;
        event.xclient.message_type = protocols;
        event.xclient.format = 32;
        event.xclient.data.l[0] = (long)protocol;
        event.xclient.data.l[1] = CurrentTime;
        XSendEvent(inner, window, False, NoEventMask, &event);
        break;
    }
    XFree(supported);
}

static void focus(Window window) {
    XSetInputFocus(inner, window, RevertToPointerRoot, CurrentTime);
    send_protocol(window, take_focus);
    XChangeProperty(inner, root, active_window, XA_WINDOW, 32, PropModeReplace, (unsigned char *)&window, 1);
}

static void position(Managed *window) {
    XWindowAttributes screen, attributes;
    if (!XGetWindowAttributes(inner, root, &screen) || !XGetWindowAttributes(inner, window->id, &attributes)) return;
    int w = screen.width, h = screen.height, x = 0, y = 0;
    if (window->dialog) {
        w = attributes.width < w ? attributes.width : w;
        h = attributes.height < h ? attributes.height : h;
        x = (screen.width - w) / 2; y = (screen.height - h) / 2;
    }
    XSetWindowBorderWidth(inner, window->id, 0);
    XMoveResizeWindow(inner, window->id, x, y, (unsigned int)w, (unsigned int)h);
}

static void remember(Window window) {
    for (int i = 0; i < managed_count; i++) if (managed[i].id == window) return;
    if (managed_count < MAX_WINDOWS) managed[managed_count++] = (Managed){window, is_dialog(window)};
}

static void forget(Window window) {
    for (int i = 0; i < managed_count; i++) if (managed[i].id == window) {
        memmove(managed + i, managed + i + 1, sizeof(Managed) * (size_t)(managed_count - i - 1));
        managed_count--; break;
    }
    for (int i = managed_count - 1; i >= 0; i--) if (mapped(managed[i].id)) { focus(managed[i].id); break; }
}

static int visible_windows(void) {
    int count = 0;
    for (int i = 0; i < managed_count; i++) count += mapped(managed[i].id);
    return count;
}

static int visible_kind(int dialog) {
    int count = 0;
    for (int i = 0; i < managed_count; i++)
        if (managed[i].dialog == dialog) count += mapped(managed[i].id);
    return count;
}

static void normal_close(void) {
    int count = 0;
    for (int i = managed_count - 1; i >= 0; i--)
        if (!managed[i].dialog) { send_protocol(managed[i].id, delete_window); count++; }
    if (!count && managed_count) send_protocol(managed[managed_count - 1].id, delete_window);
    XFlush(inner);
}

static void setup_wm(void) {
    root = DefaultRootWindow(inner);
    protocols = XInternAtom(inner, "WM_PROTOCOLS", False);
    delete_window = XInternAtom(inner, "WM_DELETE_WINDOW", False);
    take_focus = XInternAtom(inner, "WM_TAKE_FOCUS", False);
    active_window = XInternAtom(inner, "_NET_ACTIVE_WINDOW", False);
    window_type = XInternAtom(inner, "_NET_WM_WINDOW_TYPE", False);
    dialog_type = XInternAtom(inner, "_NET_WM_WINDOW_TYPE_DIALOG", False);
    splash_type = XInternAtom(inner, "_NET_WM_WINDOW_TYPE_SPLASH", False);
    XSelectInput(inner, root, SubstructureRedirectMask | SubstructureNotifyMask | StructureNotifyMask);
    wm_check = XCreateSimpleWindow(inner, root, 0, 0, 1, 1, 0, 0, 0);
    Atom check = XInternAtom(inner, "_NET_SUPPORTING_WM_CHECK", False);
    XChangeProperty(inner, root, check, XA_WINDOW, 32, PropModeReplace, (unsigned char *)&wm_check, 1);
    XChangeProperty(inner, wm_check, check, XA_WINDOW, 32, PropModeReplace, (unsigned char *)&wm_check, 1);
    Atom name = XInternAtom(inner, "_NET_WM_NAME", False), utf8 = XInternAtom(inner, "UTF8_STRING", False);
    XChangeProperty(inner, wm_check, name, utf8, 8, PropModeReplace, (unsigned char *)"Console App Host", 16);
    Atom supported[] = {active_window, window_type, dialog_type, splash_type,
        XInternAtom(inner, "_NET_WM_STATE", False), XInternAtom(inner, "_NET_WM_STATE_FULLSCREEN", False),
        XInternAtom(inner, "_NET_WM_STATE_MAXIMIZED_VERT", False), XInternAtom(inner, "_NET_WM_STATE_MAXIMIZED_HORZ", False)};
    XChangeProperty(inner, root, XInternAtom(inner, "_NET_SUPPORTED", False), XA_ATOM, 32,
                    PropModeReplace, (unsigned char *)supported, sizeof supported / sizeof *supported);
    long desktop = 0, desktops = 1;
    XChangeProperty(inner, root, XInternAtom(inner, "_NET_CURRENT_DESKTOP", False), XA_CARDINAL, 32,
                    PropModeReplace, (unsigned char *)&desktop, 1);
    XChangeProperty(inner, root, XInternAtom(inner, "_NET_NUMBER_OF_DESKTOPS", False), XA_CARDINAL, 32,
                    PropModeReplace, (unsigned char *)&desktops, 1);
    XSync(inner, False);
}

static void stop_server(void) {
    if (inner) { XCloseDisplay(inner); inner = NULL; }
    if (server_pid <= 0) return;
    kill(server_pid, SIGTERM);
    double deadline = monotonic() + 2;
    while (waitpid(server_pid, NULL, WNOHANG) == 0 && monotonic() < deadline) {
        struct timespec pause = {0, 20000000}; nanosleep(&pause, NULL);
    }
    if (waitpid(server_pid, NULL, WNOHANG) == 0) {
        kill(server_pid, SIGKILL);
        while (waitpid(server_pid, NULL, 0) < 0 && errno == EINTR) {}
    }
    server_pid = 0;
}

static int start_server(const char *xephyr, int control, int accelerated) {
    setenv("DISPLAY", DisplayString(outer), 1);
    if (outer_authority) setenv("XAUTHORITY", outer_authority, 1);
    else unsetenv("XAUTHORITY");
    int pipes[2];
    if (pipe(pipes)) return 0;
    server_pid = fork();
    if (server_pid == 0) {
        close(pipes[0]);
        prctl(PR_SET_PDEATHSIG, SIGTERM, 0, 0, 0);
        char screen[64], target[32], descriptor[32];
        snprintf(screen, sizeof screen, "%dx%d", width, height);
        snprintf(target, sizeof target, "%lu", container);
        snprintf(descriptor, sizeof descriptor, "%d", pipes[1]);
        if (accelerated) {
            execl(xephyr, xephyr, "-glamor", "-parent", target, "-screen", screen, "-resizeable", "-no-host-grab",
                  "-nolisten", "tcp", "-br", "-auth", authority, "-displayfd", descriptor,
                  "-title", token, "-name", "ConsoleAppHost", "-s", "0", (char *)NULL);
        } else {
            execl(xephyr, xephyr, "-parent", target, "-screen", screen, "-resizeable", "-no-host-grab",
                  "-nolisten", "tcp", "-noreset", "-br", "-auth", authority, "-displayfd", descriptor,
                  "-title", token, "-name", "ConsoleAppHost", "-s", "0", (char *)NULL);
        }
        _exit(127);
    }
    close(pipes[1]);
    if (server_pid < 0) { close(pipes[0]); return 0; }
    struct pollfd descriptors[] = {{pipes[0], POLLIN, 0}, {control, POLLIN, 0}};
    char number[16] = {0};
    size_t used = 0;
    int good = 0;
    double deadline = monotonic() + 10;
    while (!signal_close && monotonic() < deadline) {
        int result = poll(descriptors, 2, 100);
        if (result < 0 && errno != EINTR) break;
        if (descriptors[1].revents & POLLIN) {
            char command[128];
            if (receive_control(control, command, sizeof command) &&
                    (!strcmp(command, "abort") || !strcmp(command, "shutdown") || !strcmp(command, "close")))
                signal_close = SIGTERM;
        }
        if (descriptors[0].revents & (POLLIN | POLLHUP)) {

            ssize_t received = read(pipes[0], number + used, sizeof number - 1 - used);
            if (received < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            if (received <= 0) break;
            used += (size_t)received;
            number[used] = 0;
            if (strchr(number, '\n')) { good = 1; break; }
            if (used == sizeof number - 1) break;
        }
    }
    close(pipes[0]);
    if (!good || signal_close) return 0;
    number[strcspn(number, "\r\n")] = 0;
    for (size_t i = 0; i < strlen(number); i++) if (number[i] < '0' || number[i] > '9') return 0;
    if (!number[0] || !write_authority(number)) return 0;
    snprintf(nested_display, sizeof nested_display, ":%s", number);
    setenv("DISPLAY", nested_display, 1);
    setenv("XAUTHORITY", authority, 1);
    inner = XOpenDisplay(NULL);
    return inner != NULL;
}

static void app_environment(void) {
    const char *keys[] = {"HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR", "LD_LIBRARY_PATH"};
    for (size_t i = 0; i < sizeof keys / sizeof *keys; i++) {
        char source[80];
        snprintf(source, sizeof source, "CONSOLE_APP_%s", keys[i]);
        const char *value = getenv(source);
        if (value) setenv(keys[i], value, 1);
    }
    setenv("CONSOLE_APP_INSTANCE", token, 1);
    setenv("TMPDIR", app_tmp, 1);
    setenv("TMP", app_tmp, 1);
    setenv("TEMP", app_tmp, 1);
    setenv("WAYLAND_DISPLAY", "", 1);
    setenv("QT_QPA_PLATFORM", "xcb", 1);
    setenv("GDK_BACKEND", "x11", 1);
    setenv("SDL_VIDEODRIVER", "x11", 1);
    setenv("ELECTRON_OZONE_PLATFORM_HINT", "x11", 1);
    setenv("APPIMAGE_EXTRACT_AND_RUN", "1", 1);
    setenv("XDG_CURRENT_DESKTOP", "Console", 1);
    setenv("XDG_SESSION_TYPE", "x11", 1);
    setenv("XDG_SESSION_DESKTOP", "Console", 1);
    unsetenv("KDE_FULL_SESSION");
    unsetenv("KDE_SESSION_VERSION");
    unsetenv("KDE_SESSION_UID");
    unsetenv("DESKTOP_SESSION");
    unsetenv("GNOME_DESKTOP_SESSION_ID");
    if (!imported_game) {

        unsetenv("QT_QUICK_BACKEND");
        setenv("QSG_RHI_BACKEND", "opengl", 1);
        setenv("GSK_RENDERER", "cairo", 1);
    }
}

int main(int argc, char **argv) {
    if (argc < 12 || strcmp(argv[10], "--") || strlen(argv[1]) < 32 || strlen(argv[1]) > 64) return 2;
    for (const char *p = argv[1]; *p; p++) if (!((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'z') ||
            (*p >= 'A' && *p <= 'Z') || *p == '_')) return 2;
    umask(0077);
    snprintf(token, sizeof token, "%s", argv[1]);
    parent = strtoul(argv[2], NULL, 10);
    int x = atoi(argv[3]), y = atoi(argv[4]);
    width = atoi(argv[5]); height = atoi(argv[6]);
    if (!parent || width < 100 || height < 100 || width > 16384 || height > 16384) return 2;
    snprintf(state_path, sizeof state_path, "%s/state.json", argv[7]);
    snprintf(authority, sizeof authority, "%s/Xauthority", argv[7]);
    imported_game = !strcmp(argv[9], "imported-game");
    profile_setup = !strcmp(argv[9], "wine-profile-setup");
    if (getenv("XAUTHORITY")) outer_authority = strdup(getenv("XAUTHORITY"));
    XSetErrorHandler(x_error);
    XSetIOErrorHandler(x_io_error);
    signal(SIGTERM, on_signal); signal(SIGINT, on_signal); signal(SIGHUP, on_signal);
    prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0);
    int control = control_socket();
    outer = XOpenDisplay(NULL);
    if (!outer || control < 0 || !write_authority("")) { write_state("failed", "Host setup failed"); return 3; }

    int screen = DefaultScreen(outer);
    XSetWindowAttributes attributes = {.background_pixel = BlackPixel(outer, screen),
        .border_pixel = BlackPixel(outer, screen), .colormap = DefaultColormap(outer, screen)};
    container = XCreateWindow(outer, parent, x, y, (unsigned int)width, (unsigned int)height, 0,
        DefaultDepth(outer, screen), InputOutput, DefaultVisual(outer, screen),
        CWBackPixel | CWBorderPixel | CWColormap, &attributes);
    XStoreName(outer, container, token);
    XSelectInput(outer, container, StructureNotifyMask);
    XSync(outer, False);
    if (errors) { write_state("failed", "The console app window could not be created"); goto failed; }
    if (!prepare_temporary()) { write_state("failed", "The app's temporary folder could not be opened"); goto failed; }
    write_state("starting", NULL);
    const char *gpu = getenv("CONSOLE_APP_GPU_SERVER");
    const char *mode = getenv("CONSOLE_APP_DISPLAY_MODE");
    int started = 0;
    if (imported_game && mode && !strcmp(mode, "gpu") && !gpu) {
        write_state("failed", "GPU display unavailable; choose Compatibility in Game Performance"); goto failed;
    }
    if (imported_game && mode && !strcmp(mode, "auto") && !gpu) {
        gpu_fallback = 1;
        fprintf(stderr, "Verified GPU display unavailable; using the contained compatibility display\n");
    }
    if (imported_game && gpu && mode && strcmp(mode, "compat")) {
        display_backend = "gpu";
        started = start_server(gpu, control, 1);
        if (!started) {
            stop_server();
            if (!signal_close && !strcmp(mode, "auto")) {
                gpu_fallback = 1;
                fprintf(stderr, "GPU display unavailable; using the contained compatibility display\n");
            } else { write_state("failed", "GPU display unavailable; choose Compatibility in Game Performance"); goto failed; }
        }
    }
    if (!started && !signal_close) {
        display_backend = "compat";
        started = start_server(argv[8], control, 0);
    }
    if (!started) { write_state("failed", "Private app display did not start"); goto failed; }
    setup_wm();
    if (signal_close) { write_state("failed", "Opening was cancelled"); goto failed; }

    app_pid = fork();
    if (app_pid == 0) {
        setpgid(0, 0);
        prctl(PR_SET_PDEATHSIG, SIGTERM, 0, 0, 0);
        signal(SIGTERM, SIG_DFL); signal(SIGINT, SIG_DFL); signal(SIGHUP, SIG_DFL);
        app_environment();
        execvp(argv[11], argv + 11);
        _exit(127);
    }
    if (app_pid < 0) { write_state("failed", "App process did not start"); goto failed; }
    setpgid(app_pid, app_pid);
    write_state("starting", NULL);
    double since = monotonic(), next_family = since, close_since = 0, empty_since = 0, dialog_gone = 0;
    int alive = 1, closing = 0, aborting = 0, result = 0, terminated = 0;
    int had_dialog = 0;
    while (alive) {
        char command[128];
        while (receive_control(control, command, sizeof command)) {
            if (!strcmp(command, "close") || !strcmp(command, "shutdown") || !strcmp(command, "abort")) {
                if (!closing) {
                    close_since = monotonic(); closing = 1; normal_close();
                    write_state("closing", NULL);
                }
                if (!strcmp(command, "abort")) aborting = 1;
            }
        }
        if (signal_close) {
            if (!closing) { close_since = monotonic(); closing = 1; normal_close(); }
            aborting = 1; signal_close = 0;
        }
        while (XPending(outer)) {
            XEvent event; XNextEvent(outer, &event);
            if (event.type == DestroyNotify && event.xdestroywindow.window == container) {
                aborting = 1; closing = 1; close_since = monotonic(); normal_close();
            } else if (event.type == ConfigureNotify && event.xconfigure.window == container &&
                       (width != event.xconfigure.width || height != event.xconfigure.height)) {

                Window tree_root, tree_parent, *children = NULL;
                unsigned int count;
                if (XQueryTree(outer, container, &tree_root, &tree_parent, &children, &count)) {
                    width = event.xconfigure.width; height = event.xconfigure.height;
                    for (unsigned int i = 0; i < count; i++)
                        XMoveResizeWindow(outer, children[i], 0, 0, (unsigned int)width, (unsigned int)height);
                }
                if (children) XFree(children);
                XFlush(outer);
            }
        }
        while (XPending(inner)) {
            XEvent event; XNextEvent(inner, &event);
            if (event.type == MapRequest) {
                remember(event.xmaprequest.window);
                for (int i = 0; i < managed_count; i++) if (managed[i].id == event.xmaprequest.window) position(managed + i);
                XMapRaised(inner, event.xmaprequest.window);
                focus(event.xmaprequest.window);
                if (!ready) { ready = 1; write_state(closing ? "closing" : "ready", NULL); }
                if (closing) {
                    if (is_dialog(event.xmaprequest.window)) { had_dialog = 1; dialog_gone = 0; }
                    else send_protocol(event.xmaprequest.window, delete_window);
                }
            } else if (event.type == ConfigureRequest) {
                XConfigureRequestEvent *request = &event.xconfigurerequest;
                int found = 0;
                for (int i = 0; i < managed_count; i++) if (managed[i].id == request->window && !managed[i].dialog) {
                    position(managed + i); found = 1; break;
                }
                if (!found) {
                    XWindowChanges changes = {.x = request->x, .y = request->y, .width = request->width,
                        .height = request->height, .border_width = 0, .sibling = request->above, .stack_mode = request->detail};
                    XConfigureWindow(inner, request->window, (unsigned int)request->value_mask, &changes);
                }
            } else if (event.type == ConfigureNotify && event.xconfigure.window == root) {
                for (int i = 0; i < managed_count; i++) position(managed + i);
            } else if (event.type == DestroyNotify) {
                for (int i = 0; i < managed_count; i++)
                    if (managed[i].id == event.xdestroywindow.window && managed[i].dialog && had_dialog)
                        dialog_gone = monotonic();
                forget(event.xdestroywindow.window);
            } else if (event.type == UnmapNotify) {
                for (int i = 0; i < managed_count; i++)
                    if (managed[i].id == event.xunmap.window && managed[i].dialog && had_dialog)
                        dialog_gone = monotonic();
                for (int i = managed_count - 1; i >= 0; i--) if (mapped(managed[i].id)) { focus(managed[i].id); break; }
            } else if (event.type == ClientMessage) {
                if (event.xclient.message_type == active_window) {
                    XMapRaised(inner, event.xclient.window); focus(event.xclient.window);
                } else {
                    for (int i = 0; i < managed_count; i++) if (managed[i].id == event.xclient.window) position(managed + i);
                }
            }
        }
        XFlush(inner);
        double now = monotonic();
        int status; pid_t child;
        while ((child = waitpid(-1, &status, WNOHANG)) > 0) {
            if (child == server_pid) { server_pid = 0; aborting = 1; result = 4; closing = 1; close_since = now - 8; }
            else if (profile_setup && child == app_pid)
                result = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
        }
        if (now >= next_family) {
            int members = family_action(0);
            if (members) empty_since = 0;
            else if (!empty_since) empty_since = now;

            alive = members || now - empty_since < 1;
            next_family = now + .3;
            if (closing && !aborting && dialog_gone && now - dialog_gone > .3 && members &&
                    visible_kind(0) && !visible_kind(1)) {
                closing = 0; had_dialog = 0; dialog_gone = 0; close_since = 0;
                close_cancelled++;
                write_state("ready", NULL);
            }
            if (!closing && !profile_setup && now - since > 120 && !ready) { closing = aborting = 1; close_since = now; normal_close(); }
            if (closing && !terminated && ((aborting && now - close_since > 4) ||
                    (ready && !visible_windows() && now - close_since > 1))) {
                family_action(SIGTERM); terminated = 1;
            }
            if (aborting && now - close_since > 8) family_action(SIGKILL);
        }
        struct pollfd descriptors[] = {{ConnectionNumber(inner), POLLIN, 0}, {ConnectionNumber(outer), POLLIN, 0}, {control, POLLIN, 0}};
        poll(descriptors, 3, 20);
    }
    int completed = profile_setup ? !result : ready;
    write_state(completed ? "exited" : "failed", completed ? NULL :
                profile_setup ? "Wine profile setup command failed" : "App closed before opening a window");
    XCloseDisplay(inner); inner = NULL;
    stop_server();
    XDestroyWindow(outer, container);
    XCloseDisplay(outer);
    close(control);
    unlink(authority);
    cleanup_temporary();
    return result;
failed:
    stop_server();
    if (outer) { if (container) XDestroyWindow(outer, container); XCloseDisplay(outer); }
    if (control >= 0) close(control);
    unlink(authority);
    cleanup_temporary();
    return 3;
}
