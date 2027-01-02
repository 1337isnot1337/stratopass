#include "sf.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <climits>
#include <cstdlib>
#include <cstring>
#include <csignal>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#include <fcntl.h>
#include <functional>
#include <mutex>
#include <optional>
#include <poll.h>
#include <spawn.h>
#include <string_view>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#ifdef __linux__
#include <sys/inotify.h>
#include <sys/syscall.h>
#endif
#include <sys/wait.h>
#include <system_error>
#include <unistd.h>
#include <utility>

namespace sf {
namespace {
using Clock = std::chrono::steady_clock;

void check(int error, const char* operation) {
    if (error) throw std::system_error(error, std::generic_category(), operation);
}

struct Fd {
    int value = -1;
    Fd() = default;
    Fd(const Fd&) = delete;
    Fd& operator=(const Fd&) = delete;
    void close() noexcept {
        if (value >= 0) ::close(std::exchange(value, -1));
    }
    void above_stdio() {
        // A closed standard fd can be reused between pipe creations by another
        // batch worker. Keep every dup2 source outside the three destinations.
        if (value > STDERR_FILENO) return;
        const int copy = ::fcntl(value, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
        if (copy < 0) check(errno, "duplicate descriptor");
        close();
        value = copy;
    }
    ~Fd() { close(); }
};

#ifdef __linux__
void watch_cancel(Fd& fd, const fs::path& flag) {
    const auto dir = flag.has_parent_path() ? flag.parent_path() : fs::path(".");
    constexpr auto mask = IN_ONLYDIR | IN_DONT_FOLLOW | IN_ONESHOT | IN_CREATE | IN_MOVED_TO |
                          IN_DELETE_SELF | IN_MOVE_SELF;
    fd.value = ::inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (fd.value <= STDERR_FILENO || ::inotify_add_watch(fd.value, dir.c_str(), mask) < 0)
        fd.close();
}
#endif

struct Channel {
    Fd parent, child;
    enum Kind { read_output, write_input, empty_input, pseudo_terminal };
    explicit Channel(Kind kind, const fs::path& spool = {}, std::string_view bytes = {}) {
        if (kind == pseudo_terminal) {
            parent.value = ::posix_openpt(O_RDWR | O_NOCTTY);
            if (parent.value < 0) check(errno, "open pseudo-terminal");
            if (::fcntl(parent.value, F_SETFD, FD_CLOEXEC) < 0) check(errno, "set close-on-exec");
            parent.above_stdio();
            if (::grantpt(parent.value) || ::unlockpt(parent.value)) check(errno, "unlock pseudo-terminal");
            std::string name;
            {
                static std::mutex names; // ptsname may return shared storage.
                const std::lock_guard guard(names);
                const char* found = ::ptsname(parent.value);
                if (!found) check(errno, "name pseudo-terminal");
                name = found;
            }
            child.value = ::open(name.c_str(), O_RDWR | O_NOCTTY | O_CLOEXEC);
            if (child.value < 0) check(errno, "open pseudo-terminal");
            child.above_stdio();
            // A wide screen keeps links on one line.
            winsize size{};
            size.ws_row = 50;
            size.ws_col = 400;
            if (::ioctl(child.value, TIOCSWINSZ, &size) < 0) check(errno, "size pseudo-terminal");
            if (::fcntl(parent.value, F_SETFL, O_NONBLOCK) < 0) check(errno, "fcntl");
            return;
        }
        if (kind == write_input && !spool.empty()) {
            auto name = (spool / ".stdin-XXXXXX").string();
            child.value = ::mkstemp(name.data());
            if (child.value < 0) check(errno, "stage stdin");
            ::unlink(name.c_str());
            if (::fcntl(child.value, F_SETFD, FD_CLOEXEC) < 0) check(errno, "set close-on-exec");
            child.above_stdio();
            while (!bytes.empty()) {
                const auto n = ::write(child.value, bytes.data(), bytes.size());
                if (n < 0 && errno == EINTR) continue;
                if (n <= 0) check(n < 0 ? errno : EIO, "stage stdin");
                bytes.remove_prefix(static_cast<size_t>(n));
            }
            if (::lseek(child.value, 0, SEEK_SET) < 0) check(errno, "rewind stdin");
            return;
        }
        // Empty stdin needs only a read end. If /dev/null is unavailable,
        // fall back to closing the socket peer immediately after spawning.
        if (kind == empty_input) {
            child.value = ::open("/dev/null", O_RDONLY | O_CLOEXEC | O_NOCTTY);
            if (child.value >= 0) {
                child.above_stdio();
                return;
            }
        }
        const bool input = kind != read_output;
        int ends[2];
        // A socket for stdin lets us suppress SIGPIPE without changing signal handlers.
#ifdef __APPLE__
        if (input) {
            if (::socketpair(AF_UNIX, SOCK_STREAM, 0, ends) < 0) check(errno, "socketpair");
        } else if (::pipe(ends) < 0) {
            check(errno, "pipe");
        }
#else
        if (input) {
            if (::socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, ends) < 0)
                check(errno, "socketpair");
        } else if (::pipe2(ends, O_CLOEXEC) < 0) {
            check(errno, "pipe2");
        }
#endif
        parent.value = ends[input ? 1 : 0];
        child.value = ends[input ? 0 : 1];
#ifdef __APPLE__
        // Both ends are already owned if configuring either one fails.
        for (int fd : ends)
            if (::fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) check(errno, "set close-on-exec");
        if (input) {
            const int enabled = 1;
            if (::setsockopt(parent.value, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof enabled) < 0)
                check(errno, "disable socket SIGPIPE");
        }
#endif
        parent.above_stdio();
        child.above_stdio();
        if (::fcntl(parent.value, F_SETFL, O_NONBLOCK) < 0) check(errno, "fcntl");
    }
};

struct Output {
    using Sink = std::function<void(std::string_view)>;
    Fd file;
    std::string& prefix;
    size_t remaining;
    const Sink* sink;
    bool truncated = false;
    explicit Output(const fs::path& path, std::string& text, size_t limit,
                    const Sink* callback = nullptr)
        : prefix(text), remaining(limit), sink(callback) {
        if (path.empty()) return;
        file.value = ::open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC |
                            O_NOFOLLOW | O_NONBLOCK | O_NOCTTY, 0600);
        if (file.value < 0) check(errno, "open spool");
        file.above_stdio();
        struct stat info{};
        if (::fstat(file.value, &info) < 0) check(errno, "stat spool");
        if (!S_ISREG(info.st_mode)) throw std::invalid_argument("expected regular spool file");
    }

    void append(std::string_view bytes) {
        const auto n = std::min(bytes.size(), remaining);
        if (n) {
            if (sink) (*sink)(bytes.substr(0, n));
            else prefix.append(bytes.data(), n);
            remaining -= n;
        }
        if (n < bytes.size()) truncated = true;
        while (file.value >= 0 && !bytes.empty()) {
            const auto count = ::write(file.value, bytes.data(), bytes.size());
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) check(count < 0 ? errno : EIO, "write spool");
            bytes.remove_prefix(static_cast<size_t>(count));
        }
    }

    void finish() {
        if (file.value >= 0 && ::close(std::exchange(file.value, -1)) < 0)
            check(errno, "close spool");
    }
};

struct SpawnSetup {
    posix_spawnattr_t attr;
    posix_spawn_file_actions_t actions;
    SpawnSetup() {
        check(::posix_spawnattr_init(&attr), "spawn attributes");
        const int error = ::posix_spawn_file_actions_init(&actions);
        if (error) {
            ::posix_spawnattr_destroy(&attr);
            check(error, "spawn actions");
        }
    }
    ~SpawnSetup() {
        ::posix_spawn_file_actions_destroy(&actions);
        ::posix_spawnattr_destroy(&attr);
    }
};

std::vector<char*> pointers(const Args& strings) {
    std::vector<char*> result;
    result.reserve(strings.size() + 1);
    for (const auto& s : strings) {
        result.push_back(const_cast<char*>(s.c_str()));
    }
    result.push_back(nullptr);
    return result;
}

int launch(const Proc& p, int input, int out, int err, pid_t& pid) {
#ifdef __APPLE__
    auto env = *::_NSGetEnviron();
#else
    auto env = ::environ;
#endif
    // Pass the inherited environment directly unless this child needs edits.
    Args entries;
    std::vector<char*> modified;
    if (!env || !p.unset.empty() || !p.environment.empty()) {
        std::map<std::string, std::string> vars;
        for (auto entry = env; entry && *entry; ++entry) {
            std::string s(*entry);
            const auto eq = s.find('=');
            if (eq != std::string::npos) vars[s.substr(0, eq)] = s.substr(eq + 1);
        }
        for (const auto& name : p.unset) vars.erase(name);
        for (const auto& [name, value] : p.environment) vars[name] = value;
        entries.reserve(vars.size());
        for (const auto& [key, value] : vars) entries.push_back(key + "=" + value);
        modified = pointers(entries);
        env = modified.data();
    }
    const auto argv = pointers(p.args);

    SpawnSetup setup;
    short spawn_flags = POSIX_SPAWN_SETPGROUP;
#ifdef POSIX_SPAWN_SETSID
    // Keep a terminal client away from the caller's own terminal.
    if (p.terminal) spawn_flags = POSIX_SPAWN_SETSID;
#endif
#ifdef __APPLE__
    // Only the dup2 destinations survive, including during another worker's
    // interval between creating its channels and setting FD_CLOEXEC.
    spawn_flags |= POSIX_SPAWN_CLOEXEC_DEFAULT;
#endif
    check(::posix_spawnattr_setflags(&setup.attr, spawn_flags), "spawn flags");
    check(::posix_spawnattr_setpgroup(&setup.attr, 0), "spawn process group");
    auto* actions = &setup.actions;
    if (!p.cwd.empty()) {
#if defined(__APPLE__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 260000
        check(::posix_spawn_file_actions_addchdir(actions, p.cwd.c_str()), "spawn chdir");
#else
        check(::posix_spawn_file_actions_addchdir_np(actions, p.cwd.c_str()), "spawn chdir");
#endif
    }
    check(::posix_spawn_file_actions_adddup2(actions, input, STDIN_FILENO), "spawn stdin");
    check(::posix_spawn_file_actions_adddup2(actions, out, STDOUT_FILENO), "spawn stdout");
    check(::posix_spawn_file_actions_adddup2(actions, err, STDERR_FILENO), "spawn stderr");
#if defined(__GLIBC__) && (__GLIBC__ > 2 || __GLIBC_MINOR__ >= 34)
    check(::posix_spawn_file_actions_addclosefrom_np(actions, 3), "spawn closefrom");
#elif !defined(__APPLE__)
    // Older libc lacks closefrom. All descriptors created here are atomically
    // CLOEXEC, so concurrent batch workers need no cross-thread cleanup.
    for (const auto& entry : fs::directory_iterator("/proc/self/fd")) {
        const int fd = std::stoi(entry.path().filename().string());
        if (fd < 3) continue;
        const int flags = ::fcntl(fd, F_GETFD);
        if (flags < 0 && errno == EBADF) continue;
        if (flags < 0) check(errno, "inspect inherited descriptor");
        if (!(flags & FD_CLOEXEC))
            check(::posix_spawn_file_actions_addclose(actions, fd), "spawn close");
    }
#endif
    const auto spawn = [&](const std::string& path) {
        return ::posix_spawn(&pid, path.c_str(), actions, &setup.attr, argv.data(), env);
    };
    const auto& program = p.args.front();
    if (program.find('/') != std::string::npos) return spawn(program);
#if defined(__GLIBC__) && (__GLIBC__ > 2 || __GLIBC_MINOR__ >= 24)
    // Modern glibc searches PATH in one child without a shell fallback on
    // ENOEXEC. spawnp uses the caller's PATH, so keep child overrides explicit.
    if (!p.environment.contains("PATH") &&
        std::find(p.unset.begin(), p.unset.end(), "PATH") == p.unset.end())
        return ::posix_spawnp(&pid, program.c_str(), actions, &setup.attr, argv.data(), env);
#endif
    std::string_view path = "/bin:/usr/bin";
    for (auto entry = env; *entry; ++entry) {
        const std::string_view variable(*entry);
        if (variable.starts_with("PATH=")) {
            path = variable.substr(5);
            break;
        }
    }
    int failure = ENOENT;
    for (;;) {
        const auto colon = path.find(':');
        const auto dir = path.substr(0, colon);
        const int rc = spawn(dir.empty() ? program : std::string(dir) + "/" + program);
        if (rc == EACCES) failure = rc;
        else if (rc != ENOENT && rc != ENOTDIR) return rc;
        if (colon == path.npos) return failure;
        path.remove_prefix(colon + 1);
    }
}

struct Child {
    pid_t pid;
    void stop() noexcept {
        if (pid <= 0) return;
        ::kill(-pid, SIGKILL);
        ::kill(pid, SIGKILL);
        while (::waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
        pid = -1;
    }
    ~Child() { stop(); }
    bool exited(int& code) {
        // Pin the PID until stop() signals any remaining members of this group.
        siginfo_t info{};
        while (::waitid(P_PID, static_cast<id_t>(pid), &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
            if (errno == EINTR) {
                // Retry before testing the deadline. WNOHANG may leave info untouched.
                info = {};
                continue;
            }
            if (errno == ECHILD) pid = -1;
            check(errno, "waitid");
        }
        if (!info.si_pid) return false;
        // Darwin can report a full-width exit value. Match the shell's low byte.
        code = info.si_code == CLD_EXITED ? (info.si_status & 255) : 128 + info.si_status;
        return true;
    }
};
// One slot per batch worker. Static storage stays valid for a concurrent handler.
struct SignalSlot {
    std::atomic<bool> used{false}, armed{false};
    char path[PATH_MAX];
};
SignalSlot signal_slots[10];
std::atomic<int> signal_seen{0};
static_assert(std::atomic<int>::is_always_lock_free && std::atomic<bool>::is_always_lock_free);

void raise_cancel(const char* path) {
    const int fd = ::open(path, O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd >= 0) ::close(fd);
}

extern "C" void cancel_on_signal(int number) {
    const int saved = errno;
    signal_seen = number;
    for (auto& slot : signal_slots)
        if (slot.armed) raise_cancel(slot.path);
    errno = saved;
}
} // namespace

bool interrupted() { return signal_seen != 0; }

CancelOnSignal::CancelOnSignal(const fs::path& cancel_file) {
    static std::once_flag once;
    std::call_once(once, [] {
        for (int number : {SIGINT, SIGTERM, SIGHUP}) {
            struct sigaction action{};
            if (::sigaction(number, nullptr, &action) || action.sa_handler == SIG_IGN) continue;
            action = {};
            action.sa_handler = cancel_on_signal;
            action.sa_flags = SA_RESETHAND; // A second signal still ends the process.
            sigemptyset(&action.sa_mask);
            ::sigaction(number, &action, nullptr);
        }
    });
    const auto& path = cancel_file.native();
    if (path.size() >= PATH_MAX) return;
    for (int i = 0; i < 10 && !interrupted(); ++i) {
        auto& entry = signal_slots[i];
        if (entry.used.exchange(true)) continue;
        std::memcpy(entry.path, path.c_str(), path.size() + 1);
        entry.armed = true;
        slot = i;
        break;
    }
    // A worker can be past the batch check when the signal arrives.
    if (interrupted()) raise_cancel(path.c_str());
}

CancelOnSignal::~CancelOnSignal() {
    if (slot < 0) return;
    signal_slots[slot].armed = false;
    // The handler sets signal_seen before reading armed. If it may have
    // observed this slot, keep its path intact for the rest of the run.
    if (!interrupted()) signal_slots[slot].used = false;
}

Capture execute(const Proc& p, std::string_view stdin_bytes) {
    using namespace std::chrono_literals;
    if (p.args.empty() || p.args.front().empty()) throw std::invalid_argument("missing executable");
    const auto validate = [](const std::string& value) {
        if (value.find('\0') != std::string::npos) throw std::invalid_argument("embedded NUL");
    };
    const auto validate_name = [&](const std::string& name) {
        validate(name);
        if (name.empty() || name.find('=') != std::string::npos)
            throw std::invalid_argument("invalid environment variable name");
    };
    for (const auto& arg : p.args) validate(arg);
    for (const auto& name : p.unset) validate_name(name);
    for (const auto& [name, value] : p.environment) {
        validate_name(name);
        validate(value);
    }
    for (const auto* path : {&p.cwd, &p.out_file, &p.err_file, &p.cancel_file})
        validate(path->native());

    Capture result;
    const auto cancelled = [&] { return !p.cancel_file.empty() && fs::exists(p.cancel_file); };
    result.cancelled = cancelled();
    result.timed_out = !result.cancelled && p.timeout <= 0;
    if (result.cancelled || result.timed_out) {
        result.code = result.cancelled ? 130 : 124;
        return result;
    }

    const auto deadline = Clock::now() + std::chrono::seconds(p.timeout);
    Output out(p.out_file, result.out, p.stdout_limit.value_or(p.limit),
               p.stdout_sink ? &p.stdout_sink : nullptr);
    Output err(p.err_file, result.err, p.stderr_limit.value_or(p.limit),
               p.stderr_sink ? &p.stderr_sink : nullptr);
    Channel input(stdin_bytes.empty() && !p.next_input ? Channel::empty_input : Channel::write_input,
                  p.stdin_dir, stdin_bytes);
    Channel output(p.terminal ? Channel::pseudo_terminal : Channel::read_output), error(Channel::read_output);
    pid_t pid = -1;
    const int rc = p.terminal
        ? launch(p, output.child.value, output.child.value, output.child.value, pid)
        : launch(p, input.child.value, output.child.value, error.child.value, pid);
    if (rc) {
        switch (rc) {
        case ENOENT: case ENOTDIR: case EACCES: case ENOEXEC: case E2BIG: case ELOOP:
        case ENAMETOOLONG: case ETXTBSY: case EPERM:
#ifdef __APPLE__
        case EBADARCH: case EBADEXEC: case EBADMACHO:
#endif
            break;
        default: check(rc, "posix_spawn");
        }
        result.launch_failed = true;
        result.code = rc == ENOENT || rc == ENOTDIR ? 127 : 126;
        err.append("cannot execute: " + std::generic_category().message(rc) + "\n");
        err.finish();
        result.set_truncation(out.truncated, err.truncated);
        return result;
    }
    // Keep both callbacks under the child guard so exceptions kill the group and reap the leader.
    Child child{pid};
    input.child.close();
    // macOS discards unread output when the last terminal descriptor closes.
    if (!p.terminal) output.child.close();
    error.child.close();
    auto remaining = stdin_bytes;

    // Take one read of up to 64 KiB per ready pipe to amortize polling and
    // cancellation checks during bursts. After stopping, drain only queued
    // bytes so an escaped descendant cannot hold us open.
    const auto receive = [&](Fd& fd, Output& sink, bool drain = false) {
        if (fd.value < 0) return;
        char buffer[64 * 1024];
        int pending = sizeof buffer;
        if (drain && p.terminal) {
            pending = 4 * 1024 * 1024;
        } else if (drain) {
            while (::ioctl(fd.value, FIONREAD, &pending) < 0)
                if (errno != EINTR) check(errno, "pipe size");
        }
        while (pending > 0) {
            const auto size = std::min(sizeof buffer, static_cast<size_t>(pending));
            const auto n = ::read(fd.value, buffer, size);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && errno == EAGAIN) return;
            if (n < 0 && errno == EIO && p.terminal) {
                fd.close();
                return;
            }
            if (n < 0) check(errno, "read pipe");
            if (n == 0) {
                fd.close();
                return;
            }
            sink.append({buffer, static_cast<size_t>(n)});
            if (!drain) return;
            pending -= static_cast<int>(n);
        }
    };
    // With no cancellation marker the pipes themselves can wake us at EOF.
    const auto fallback_wait = p.cancel_file.empty() && !p.terminal ? std::chrono::milliseconds{INT_MAX} : 25ms;
    auto exit_delay = 1ms;
    std::optional<Fd> pidfd;
    Fd cancel_watch;
#ifdef __linux__
    bool can_watch = !p.cancel_file.empty();
#endif
    for (;;) {
        // The held terminal descriptor never reports EOF, so watch the child.
        const bool outputs_closed = p.terminal || (output.parent.value < 0 && error.parent.value < 0);
        const bool refill = input.parent.value >= 0 && remaining.empty() && p.next_input;
        Clock::time_point now;
        const auto finished = [&] {
            if (cancelled()) {
                result.cancelled = true;
                result.code = 130;
                return true;
            }
            if (p.stop && *p.stop) {
                result.cancelled = true;
                result.code = 130;
                return true;
            }
            if ((outputs_closed || refill) && child.exited(result.code)) {
                if (outputs_closed) return true;
                // Stop feeding an exited leader, but keep draining both pipes.
                // Descendants holding them remain subject to cancellation and timeout.
                input.parent.close();
            }
            now = Clock::now();
            if (now < deadline) return false;
            result.timed_out = true;
            result.code = 124;
            return true;
        };
        if (finished()) break;
        if (refill && input.parent.value >= 0) {
            // Reuse the producer's buffer only after its last partial send.
            // Reading a block can take time. Recheck before sending or polling.
            remaining = p.next_input();
            if (finished()) break;
        }
        if (remaining.empty()) input.parent.close();
#ifdef SYS_pidfd_open
        // Only request a notification if EOF beat the leader's exit. Watching
        // an exited leader earlier would spin while descendants hold the pipes.
        if (outputs_closed && !pidfd) {
            auto& fd = pidfd.emplace();
            fd.value = static_cast<int>(::syscall(SYS_pidfd_open, pid, 0));
            if (fd.value <= STDERR_FILENO) fd.close();
        }
#endif
        const int exit_fd = pidfd ? pidfd->value : -1;
        const int cancel_fd = cancel_watch.value;
        pollfd fds[] = {{input.parent.value, POLLOUT, 0},
                        {output.parent.value, POLLIN, 0},
                        {error.parent.value, POLLIN, 0},
                        {exit_fd, POLLIN, 0},
                        {cancel_fd, POLLIN, 0}};
        // A watch may succeed even when remote filesystem changes are silent.
        const auto cap = cancel_fd >= 0 ? 1000ms : fallback_wait;
        auto wait = std::min(cap, std::chrono::ceil<std::chrono::milliseconds>(deadline - now));
        // When pidfds are unavailable, stdin alone may never signal child exit.
        const bool timed_recheck = outputs_closed && exit_fd < 0;
        if (timed_recheck) wait = std::min(wait, exit_delay);
        const nfds_t count = cancel_fd >= 0 ? 5 : (exit_fd < 0 ? 3 : 4);
        const int ready = ::poll(fds, count, static_cast<int>(wait.count()));
        if (ready < 0) {
            if (errno == EINTR) continue;
            check(errno, "poll");
        }
        if (ready == 0) {
            if (timed_recheck) exit_delay = std::min(25ms, exit_delay * 2);
#ifdef __linux__
            // Arm only after an idle interval. A failed attempt keeps the 25ms fallback.
            else if (can_watch && cancel_fd < 0 && Clock::now() < deadline) {
                watch_cancel(cancel_watch, p.cancel_file);
                can_watch = cancel_watch.value >= 0;
            }
#endif
            continue; // Recheck the flag after registration, before any longer wait.
        }
        // Any one-shot event, including overflow or watch loss, is only a hint.
        // Drop it and let the next iteration test the actual cancellation path.
        if (fds[4].revents) cancel_watch.close();
        if (fds[0].revents) {
#ifdef __APPLE__
            const auto n = ::send(input.parent.value, remaining.data(), remaining.size(), 0);
#else
            const auto n = ::send(input.parent.value, remaining.data(), remaining.size(), MSG_NOSIGNAL);
#endif
            if (n > 0) remaining.remove_prefix(static_cast<size_t>(n));
            else if (n == 0 || errno == EPIPE || errno == ECONNRESET || errno == ENOTCONN)
                input.parent.close();
            else if (errno != EAGAIN && errno != EINTR) check(errno, "send stdin");
        }
        if (fds[1].revents) receive(output.parent, out);
        if (fds[2].revents) receive(error.parent, err);
    }
    input.parent.close();
    if (p.grace > 0 && (result.cancelled || result.timed_out) && child.pid > 0) {
        ::kill(pid, SIGTERM);
        const auto until = Clock::now() + std::chrono::seconds(p.grace);
        int ignored;
        while (!child.exited(ignored) && Clock::now() < until) {
            pollfd fds[] = {{output.parent.value, POLLIN, 0}, {error.parent.value, POLLIN, 0}};
            if (::poll(fds, 2, 25) <= 0) continue;
            if (fds[0].revents) receive(output.parent, out);
            if (fds[1].revents) receive(error.parent, err);
        }
    }
    child.stop();
    receive(output.parent, out, true);
    if (p.terminal) {
        // Closing the last descriptor flushes anything Linux still buffers.
        output.child.close();
        receive(output.parent, out, true);
    }
    receive(error.parent, err, true);
    out.finish();
    err.finish();
    result.set_truncation(out.truncated, err.truncated);
    return result;
}
} // namespace sf
