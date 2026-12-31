#include "sf.hpp"

#include <cerrno>
#include <csignal>
#include <exception>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <sys/wait.h>

namespace {
struct CallbackError : std::exception {};

[[noreturn]] void fail_stream() {
    // Observe the child without reaping it. execute owns its PID until cleanup.
    siginfo_t info{};
    if (::waitid(P_ALL, 0, &info, WEXITED | WNOHANG | WNOWAIT) != 0 || info.si_pid)
        throw std::runtime_error("expected a live child during the callback");
    throw CallbackError{};
}

void check(bool fail_input) {
    sf::Proc p;
    p.args = {"/bin/cat"};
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
        if (::waitpid(-1, nullptr, WNOHANG) != -1 || errno != ECHILD)
            throw std::runtime_error("callback failure left a running or unreaped child");
        return;
    }
    throw std::runtime_error(fail_input ? "missing next_input exception" : "missing stdout_sink exception");
}
} // namespace

int main() try {
    check(true);
    check(false);
    return 0;
} catch (const std::exception& e) {
    std::cerr << "execute stream error test failed: " << e.what() << '\n';
    return 1;
}
