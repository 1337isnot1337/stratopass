#include "sf.hpp"

#include <cerrno>
#include <exception>
#include <iostream>
#include <signal.h>
#include <stdexcept>
#include <string_view>
#include <sys/types.h>
#include <sys/wait.h>

namespace {
struct CallbackError : std::exception {};

void pre_cancelled() {
    sf::Proc p;
    // The marker already exists, and an attempted launch would fail with ENOTDIR.
    p.cancel_file = "/dev/null";
    p.args = {"/dev/null/never-launched"};
    bool called = false;
    p.next_input = [&]() -> std::string_view {
        called = true;
        return {};
    };
    p.stdout_sink = [&](std::string_view) { called = true; };

    const auto result = sf::execute(p);
    if (called) throw std::runtime_error("pre-cancelled process invoked a stream callback");
    if (!result.cancelled || result.code != 130 || result.timed_out || result.launch_failed ||
        !result.out.empty() || !result.err.empty())
        throw std::runtime_error("expected cancellation before launch");
}

[[noreturn]] void fail_stream() {
    // Observe the child without reaping it. execute owns its PID until cleanup.
    siginfo_t info{};
    while (::waitid(P_ALL, 0, &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
        if (errno != EINTR) throw std::runtime_error("cannot inspect child during the callback");
        info = {};
    }
    if (info.si_pid)
        throw std::runtime_error("expected a live child during the callback");
    throw CallbackError{};
}

void check(bool fail_input) {
    sf::Proc p;
    p.args = {"/bin/cat", "-u"};
    p.timeout = 5;
    p.input = "prefix";
    // Keep stdin open so cat cannot exit normally before either callback fails.
    p.next_input = [fail_input]() -> std::string_view {
        if (fail_input) fail_stream();
        return "more";
    };
    if (!fail_input) p.stdout_sink = [](std::string_view) { fail_stream(); };

    try {
        sf::execute(p);
    } catch (const CallbackError&) {
        pid_t child;
        do {
            child = ::waitpid(-1, nullptr, WNOHANG);
        } while (child < 0 && errno == EINTR);
        if (child != -1 || errno != ECHILD)
            throw std::runtime_error("callback failure left a running or unreaped child");
        return;
    }
    throw std::runtime_error(fail_input ? "missing next_input exception" : "missing stdout_sink exception");
}
} // namespace

int main() try {
    pre_cancelled();
    check(true);
    check(false);
    return 0;
} catch (const std::exception& e) {
    std::cerr << "execute stream error test failed: " << e.what() << '\n';
    return 1;
}
