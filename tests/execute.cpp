#include "sf.hpp"

#include <array>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#ifdef __linux__
#include <sys/prctl.h>
#endif
#include <sys/wait.h>
#include <unistd.h>

namespace {
namespace fs = std::filesystem;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct TempDir {
    char path[64] = "/tmp/stratopass execute.XXXXXX";
    TempDir() { check(::mkdtemp(path), "mkdtemp"); }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

struct SignalScope {
    int number;
    struct sigaction previous{}, action{};
    sigset_t previous_mask{};
    SignalScope(int sig, void (*handler)(int)) : number(sig) {
        action.sa_handler = handler;
        // Darwin provides the signal set operations as function-like macros.
        sigemptyset(&action.sa_mask);
        sigset_t one;
        sigemptyset(&one);
        sigaddset(&one, sig);
        check(::sigaction(sig, &action, &previous) == 0, "install test signal handler");
        check(::sigprocmask(SIG_UNBLOCK, &one, &previous_mask) == 0, "unblock test signal");
    }
    void verify() const {
        struct sigaction current{};
        sigset_t mask;
        check(::sigaction(number, nullptr, &current) == 0 && current.sa_handler == action.sa_handler,
              "changed caller's signal disposition");
        check(::sigprocmask(SIG_SETMASK, nullptr, &mask) == 0 && !sigismember(&mask, number),
              "changed caller's signal mask");
    }
    ~SignalScope() {
        ::sigaction(number, &previous, nullptr);
        ::sigprocmask(SIG_SETMASK, &previous_mask, nullptr);
    }
};

std::string contents(const fs::path& path) {
    std::ifstream file(path, std::ios::binary);
    check(file.is_open(), "missing spool");
    return {std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>()};
}

constexpr size_t block = 16384;
std::string payload(char tag) {
    std::string data;
    for (int i = 0; i < 128; ++i) {
        data.push_back(tag);
        data.append(block - 1, static_cast<char>(i));
    }
    return data;
}

// Each process must make progress on all three streams to avoid deadlock.
int pump() {
    const auto out = payload('O'), err = payload('E'), in = payload('I');
    std::string buf(block, '\0');
    for (size_t i = 0; i < in.size(); i += block) {
        std::cout.write(out.data() + i, block).flush();
        std::cerr.write(err.data() + i, block);
        if (!std::cin.read(buf.data(), block) || in.compare(i, block, buf) != 0) return 2;
    }
    // Closing one output must not lose the other. Closing both must not
    // stop delivery of the remaining input or the final EOF.
    ::close(STDOUT_FILENO);
    std::cerr << err;
    ::close(STDERR_FILENO);
    const std::string tail{std::istreambuf_iterator<char>(std::cin), std::istreambuf_iterator<char>()};
    return tail == in ? 0 : 3;
}

void streams(const fs::path& dir, const char* self) {
    sf::Proc p;
    p.args = {self, "pump"};
    p.input = payload('I') + payload('I');
    p.limit = block + 3;
    p.out_file = dir / "stdout";
    p.err_file = dir / "stderr";
    p.timeout = 8;
    auto r = sf::execute(p);
    check(r.code == 0 && !r.timed_out && !r.cancelled, "duplex transfer or stdin EOF");
    const auto out = payload('O'), err = payload('E');
    check(r.truncated && r.out == out.substr(0, p.limit) && r.err == err.substr(0, p.limit),
          "independent binary prefixes");
    check(contents(p.out_file) == out && contents(p.err_file) == err + err, "full binary spools");

    // Reuse the files to catch stale tails, even with capture disabled.
    p.args = {"/bin/sh", "-c", "exec 0<&-; printf ok; printf err >&2; exit 23"};
    p.limit = 0;
    SignalScope broken_pipe(SIGPIPE, SIG_DFL);
    r = sf::execute(p);
    broken_pipe.verify();
    check(r.code == 23 && r.out.empty() && r.err.empty() && r.truncated, "early stdin close");
    check(contents(p.out_file) == "ok" && contents(p.err_file) == "err", "zero-cap spools");

    // Keep the 4 MiB input pending while the child rejects it. Both output
    // pipes must still drain beyond their capacity before the child can exit.
    p.args = {self, "close-stdin"};
    p.limit = out.size();
    r = sf::execute(p);
    broken_pipe.verify();
    check(r.code == 37 && !r.timed_out && !r.cancelled, "lost status after stdin close");
    check(!r.truncated && r.out == out && r.err == err, "lost capture after stdin close");
    check(contents(p.out_file) == out && contents(p.err_file) == err, "lost spools after stdin close");
}

void borrowed_stdin(const char* self) {
    sf::Proc p;
    p.args = {self, "pump"};
    p.input = "exit 31\n";
    p.limit = 0;
    sf::Capture r;
    {
        // The pump checks embedded NULs and reads through EOF, including any stray suffix.
        const auto framed = std::string{"<"} + payload('I') + payload('I') + ">";
        r = sf::execute(p, std::string_view(framed).substr(1, framed.size() - 2));
    }
    check(r.code == 0, "borrowed binary stdin range");
    p.args = {"/bin/sh", "-s"};
    check(sf::execute(p, std::string_view{}).code == 0, "empty stdin view used owned input");
    check(sf::execute(p).code == 31, "borrowed stdin changed owned input");
}

void environment(const fs::path& dir) {
    const auto cwd = fs::current_path();
    check(::setenv("SF_KEEP", "keep", 1) == 0 && ::setenv("SF_DROP", "drop", 1) == 0 &&
          ::setenv("SF_CHANGE", "old", 1) == 0, "setenv");
    fs::create_symlink("/bin/sh", dir / "sf-shell");
    sf::Proc p;
    p.cwd = dir;
    p.unset = {"SF_DROP"};
    p.environment = {{"PATH", "."}, {"SF_CHANGE", "a='b' $HOME\n*"}};
    p.args = {"sf-shell", "-c", R"(pwd -P; printf '<%s>' "$SF_KEEP" "${SF_DROP+set}" "$SF_CHANGE" "$1" "$2")",
              "sf-shell", "", "$(echo expanded) *"};
    const auto expected = fs::canonical(dir).string() + "\n<keep><><a='b' $HOME\n*><><$(echo expanded) *>";
    p.limit = expected.size();
    const auto r = sf::execute(p);
    check(r.code == 0 && r.out == expected && r.err.empty() && !r.truncated, "cwd, env or argv");
    check(fs::current_path() == cwd && std::getenv("SF_CHANGE") && std::getenv("SF_DROP") &&
          std::string(std::getenv("SF_CHANGE")) == "old" && std::string(std::getenv("SF_DROP")) == "drop",
          "changed parent cwd or environment");
}

void launch_errors(const fs::path& dir) {
    // Exercise inherited PATH lookup after chdir, including a failed first entry.
    // An executable text file with no interpreter must never run through a shell.
    const auto text = dir / "plain-text";
    std::ofstream{text} << "printf shell-fallback; exit 19\n";
    fs::permissions(text, fs::perms::owner_read | fs::perms::owner_exec);
    std::optional<std::string> saved;
    if (const auto* path = std::getenv("PATH")) saved = path;
    check(::setenv("PATH", "missing:.", 1) == 0, "set test PATH");
    sf::Proc p;
    p.cwd = dir;
    p.args = {"plain-text"};
    const auto invalid = sf::execute(p);
    p.args = {"no-such-program"};
    const auto missing = sf::execute(p);
    check((saved ? ::setenv("PATH", saved->c_str(), 1) : ::unsetenv("PATH")) == 0, "restore PATH");
    check(invalid.launch_failed && invalid.code == 126 && invalid.out.empty() && !invalid.err.empty(),
          "executable text must fail without shell fallback");
    check(missing.launch_failed && missing.code == 127 && !missing.err.empty(), "missing executable");
    for (const int code : {126, 127}) {
        p.args = {"/bin/sh", "-c", "exit " + std::to_string(code)};
        const auto ran = sf::execute(p);
        check(!ran.launch_failed && ran.code == code, "mistook program exit for spawn failure");
    }
}

volatile std::sig_atomic_t interrupted = 0;

void interrupted_exit(const char* self) {
    SignalScope wake(SIGUSR1, [](int) { interrupted = 1; });
    sf::Proc p;
    p.args = {self, "interrupt", std::to_string(::getpid())};
    const auto run = [&] {
        interrupted = 0;
        const auto result = sf::execute(p);
        wake.verify();
        check(interrupted && result.code == 29 && result.out.empty() && result.err.empty(),
              "lost child status after interrupted wait with closed pipes");
    };
    run();
    // A vacant fd 0 forces the Linux pidfd optimization to use its portable
    // fallback. After both EOFs there is no other descriptor to wake poll.
    const int saved = ::dup(STDIN_FILENO);
    check(saved >= 0 || errno == EBADF, "save stdin");
    if (saved >= 0) check(::close(STDIN_FILENO) == 0, "close stdin");
    run();
    if (saved >= 0) {
        check(::dup2(saved, STDIN_FILENO) == STDIN_FILENO, "restore stdin");
        ::close(saved);
    }
}

#ifdef __linux__
void idle_waits(const fs::path& dir, const char* self) {
    using namespace std::chrono_literals;
    using Clock = std::chrono::steady_clock;
    sf::Proc p;
    p.cancel_file = dir / "watch" / "cancel";
    fs::create_directory(p.cancel_file.parent_path());
    const auto run = [&] {
        const auto start = Clock::now();
        auto result = sf::execute(p);
        check(Clock::now() - start < 4s, "late wakeup from idle wait");
        check(::waitpid(-1, nullptr, WNOHANG) == -1 && errno == ECHILD, "idle child left behind");
        return result;
    };

    // First wake on an unrelated file. The watcher must still notice the
    // marker moved into place while the child keeps both pipes silent.
    const auto staged = dir / "staged";
    std::ofstream{staged} << "cancel";
    p.timeout = 8;
    p.args = {self, "idle-rename", staged.string(), p.cancel_file.string()};
    const auto cancelled = run();
    check(cancelled.cancelled && !cancelled.timed_out && cancelled.code == 130,
          "missed atomic cancellation during idle wait");
    check(fs::remove(p.cancel_file), "missing renamed marker");

    p.timeout = 1;
    p.args = {"/bin/sleep", "10"};
    const auto start = Clock::now();
    const auto timeout = run();
    check(timeout.timed_out && !timeout.cancelled && timeout.code == 124 && Clock::now() - start >= 1s,
          "idle deadline");

    // Keep the pipes quiet across a full one-second watch recheck.
    p.timeout = 8;
    p.args = {"/bin/sleep", "2"};
    const auto done = run();
    check(!done.timed_out && !done.cancelled && done.code == 0, "normal exit after idle timeout");

    p.args = {self, "idle-signal"};
    const auto signalled = run();
    check(!signalled.timed_out && !signalled.cancelled && signalled.code == 128 + SIGTERM,
          "lost signal status after idle wait with closed pipes");
}
#endif

void stop(const fs::path& dir, bool cancel) {
    sf::Proc p;
    p.timeout = cancel ? 8 : 1;
    if (cancel) p.cancel_file = dir / "cancel";
    // Cancellation stops a live leader. On timeout only its descendant still
    // holds the pipes, so reaping the leader alone cannot finish the job.
    p.args = {"/bin/sh", "-c", R"(
        trap '' TERM
        /bin/sleep 10 &
        printf '%s %s\n' "$$" "$!"
        if [ -z "$1" ]; then exit 0; fi
        : > "$1"
        wait
    )", "stop", p.cancel_file.string()};
    const auto r = sf::execute(p);
    pid_t leader, sleeper;
    std::istringstream ids(r.out);
    check((ids >> leader >> sleeper) && leader > 1 && sleeper > 1, "missing child PIDs");
    check(::waitpid(leader, nullptr, WNOHANG) == -1 && errno == ECHILD, "unreaped child");
#ifdef __linux__
    int status;
    check(::waitpid(sleeper, &status, 0) == sleeper && WIFSIGNALED(status), "surviving descendant");
#else
    // The system reaps the orphan. Allow it to disappear after the group signal.
    for (int i = 0; i < 200 && ::kill(sleeper, 0) == 0; ++i) ::usleep(10000);
    check(::kill(sleeper, 0) == -1 && errno == ESRCH, "surviving descendant");
#endif
    check(r.cancelled == cancel && r.timed_out != cancel && r.code == (cancel ? 130 : 124),
          "wrong cancellation or timeout result");
}
void cancel_during_launch(const fs::path& dir) {
    SignalScope term(SIGTERM, SIG_DFL);
    std::array<std::optional<sf::CancelOnSignal>, 10> active;
    for (size_t i = 0; i < active.size(); ++i)
        active[i].emplace(dir / ("cancel-" + std::to_string(i)));
    check(std::raise(SIGTERM) == 0 && sf::interrupted(), "foreground interrupt");
    for (size_t i = 0; i < active.size(); ++i)
        check(fs::exists(dir / ("cancel-" + std::to_string(i))), "active job missed cancellation");

    // A late worker still needs its marker while the handler owns every slot.
    sf::CancelOnSignal late(dir / "late");
    check(fs::exists(dir / "late"), "late job missed cancellation");
    active[0].reset();
    sf::CancelOnSignal next(dir / "next");
    check(next.slot == -1 && fs::exists(dir / "next"), "interrupted worker reused a signal path");
}
} // namespace

int main(int argc, char** argv) try {
#ifdef __linux__
    if (argc == 4 && std::string(argv[1]) == "idle-rename") {
        ::usleep(150000);
        std::ofstream{fs::path(argv[3]).parent_path() / "unrelated"} << "not cancelled";
        ::usleep(150000);
        fs::rename(argv[2], argv[3]);
        // Withdraw before the one-second fallback can mask a missed wakeup.
        // Start this grace period at publication, independent of spawn time.
        ::usleep(700000);
        fs::remove(argv[3]);
        return 31;
    }
    if (argc == 2 && std::string(argv[1]) == "idle-signal") {
        SignalScope term(SIGTERM, SIG_DFL);
        ::close(STDOUT_FILENO);
        ::close(STDERR_FILENO);
        ::usleep(200000);
        ::raise(SIGTERM);
        return 32;
    }
#endif
    if (argc == 2 && std::string(argv[1]) == "pump") return pump();
    if (argc == 3 && std::string(argv[1]) == "interrupt") {
        ::close(STDOUT_FILENO);
        ::close(STDERR_FILENO);
        ::usleep(30000);
        const auto parent = ::getppid();
        if (parent <= 1 || std::to_string(parent) != argv[2] || ::kill(parent, SIGUSR1) < 0)
            return 30;
        ::usleep(30000);
        return 29;
    }
    if (argc == 2 && std::string(argv[1]) == "close-stdin") {
        check(::close(STDIN_FILENO) == 0, "close stdin");
        std::cout << payload('O') << std::flush;
        std::cerr << payload('E');
        return 37;
    }
    ::alarm(25);
    TempDir dir;
    streams(dir.path, argv[0]);
    borrowed_stdin(argv[0]);
    environment(dir.path);
    launch_errors(dir.path);
    interrupted_exit(argv[0]);
#ifdef __linux__
    // Adopt the orphan to distinguish a killed descendant from one still running.
    check(::prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0, "set child subreaper");
    idle_waits(dir.path, argv[0]);
#endif
    stop(dir.path, false);
    stop(dir.path, true);
    cancel_during_launch(dir.path);
    return 0;
} catch (const std::exception& e) {
    std::cerr << "execute test failed: " << e.what() << '\n';
    return 1;
}
