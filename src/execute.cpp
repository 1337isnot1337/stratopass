#include "sf.hpp"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#include <string_view>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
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

struct Channel {
    Fd parent, child;
    explicit Channel(bool input) {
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
    Fd file;
    std::string& prefix;
    explicit Output(const fs::path& path, std::string& text) : prefix(text) {
        if (path.empty()) return;
        file.value = ::open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC |
                            O_NOFOLLOW | O_NONBLOCK | O_NOCTTY, 0600);
        if (file.value < 0) check(errno, "open spool");
        file.above_stdio();
        struct stat info{};
        if (::fstat(file.value, &info) < 0) check(errno, "stat spool");
        if (!S_ISREG(info.st_mode)) throw std::invalid_argument("expected regular spool file");
    }

    void append(std::string_view bytes, size_t limit, bool& truncated) {
        const auto n = std::min(bytes.size(), limit - prefix.size());
        prefix.append(bytes.data(), n);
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
    for (const auto& s : strings) {
        result.push_back(const_cast<char*>(s.c_str()));
    }
    result.push_back(nullptr);
    return result;
}

int launch(const Proc& p, int input, int out, int err, pid_t& pid) {
    std::map<std::string, std::string> vars;
#ifdef __APPLE__
    const auto inherited = *::_NSGetEnviron();
#else
    const auto inherited = ::environ;
#endif
    for (auto entry = inherited; entry && *entry; ++entry) {
        std::string s(*entry);
        const auto eq = s.find('=');
        if (eq != std::string::npos) vars[s.substr(0, eq)] = s.substr(eq + 1);
    }
    for (const auto& name : p.unset) vars.erase(name);
    for (const auto& [name, value] : p.environment) vars[name] = value;
    Args entries;
    for (const auto& [key, value] : vars) entries.push_back(key + "=" + value);
    const auto env = pointers(entries);
    const auto argv = pointers(p.args);

    SpawnSetup setup;
    short spawn_flags = POSIX_SPAWN_SETPGROUP;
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
        return ::posix_spawn(&pid, path.c_str(), actions, &setup.attr, argv.data(), env.data());
    };
    // Search the child's PATH relative to its cwd. Never retry ENOEXEC with a shell.
    const auto& program = p.args.front();
    if (program.find('/') != std::string::npos) return spawn(program);
    std::string_view path = "/bin:/usr/bin";
    if (const auto it = vars.find("PATH"); it != vars.end()) path = it->second;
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
} // namespace

Capture execute(const Proc& p) {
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
    Output out(p.out_file, result.out), err(p.err_file, result.err);
    Channel input(true), output(false), error(false);
    pid_t pid = -1;
    const int rc = launch(p, input.child.value, output.child.value, error.child.value, pid);
    if (rc) {
        if (rc != ENOENT && rc != ENOTDIR && rc != EACCES && rc != ENOEXEC)
            check(rc, "posix_spawn");
        result.code = rc == ENOENT || rc == ENOTDIR ? 127 : 126;
        err.append("cannot execute: " + std::generic_category().message(rc) + "\n",
                   p.limit, result.truncated);
        err.finish();
        return result;
    }
    Child child{pid};
    input.child.close();
    output.child.close();
    error.child.close();
    std::string_view remaining(p.input);
    if (remaining.empty()) input.parent.close();

    // Read one chunk per ready descriptor. After stopping, drain only the queued
    // bytes so a descendant that escaped the process group cannot hold us open.
    const auto receive = [&](Fd& fd, Output& sink, bool drain = false) {
        if (fd.value < 0) return;
        char buffer[16384];
        int pending = sizeof buffer;
        if (drain) {
            while (::ioctl(fd.value, FIONREAD, &pending) < 0)
                if (errno != EINTR) check(errno, "pipe size");
        }
        while (pending > 0) {
            const auto size = std::min(sizeof buffer, static_cast<size_t>(pending));
            const auto n = ::read(fd.value, buffer, size);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && errno == EAGAIN) return;
            if (n < 0) check(errno, "read pipe");
            if (n == 0) {
                fd.close();
                return;
            }
            sink.append({buffer, static_cast<size_t>(n)}, p.limit, result.truncated);
            if (!drain) return;
            pending -= static_cast<int>(n);
        }
    };
    auto exit_delay = 1ms;
    for (;;) {
        if (cancelled()) {
            result.cancelled = true;
            result.code = 130;
            break;
        }
        // Descendants holding either pipe can still produce output. Keep the
        // group cancellable until both EOFs, even if the leader already exited.
        const bool outputs_closed = output.parent.value < 0 && error.parent.value < 0;
        if (outputs_closed && child.exited(result.code)) break;
        const auto now = Clock::now();
        if (now >= deadline) {
            result.timed_out = true;
            result.code = 124;
            break;
        }
        pollfd fds[] = {{input.parent.value, POLLOUT, 0},
                        {output.parent.value, POLLIN, 0},
                        {error.parent.value, POLLIN, 0}};
        // EOF can precede a waitable exit. An inherited stdin socket may stay
        // open without waking poll, so recheck the leader after both output EOFs.
        auto wait = std::min(25ms, std::chrono::ceil<std::chrono::milliseconds>(deadline - now));
        if (outputs_closed) wait = std::min(wait, exit_delay);
        const int ready = ::poll(fds, 3, static_cast<int>(wait.count()));
        if (ready < 0) {
            if (errno == EINTR) continue;
            check(errno, "poll");
        }
        if (outputs_closed && ready == 0) exit_delay = std::min(25ms, exit_delay * 2);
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
            if (remaining.empty()) input.parent.close();
        }
        if (fds[1].revents) receive(output.parent, out);
        if (fds[2].revents) receive(error.parent, err);
    }
    child.stop();
    input.parent.close();
    receive(output.parent, out, true);
    receive(error.parent, err, true);
    out.finish();
    err.finish();
    return result;
}
} // namespace sf
