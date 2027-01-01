#include "sf.hpp"

#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

int main(int argc, char** argv) try {
    constexpr size_t size = 256 * 1024;
    if (argc == 2 && std::string_view(argv[1]) == "emit") {
        // Fill a pipe before sending stdout. A zero limit must still drain stderr.
        std::cerr << std::string(size, 'E');
        std::cout << "ok";
        return 23;
    }

    sf::Proc p;
    p.args = {argv[0], "emit"};
    p.timeout = 8;
    p.limit = 1;
    p.stdout_limit = 2;
    p.stderr_limit = 0;
    auto r = sf::execute(p);
    if (r.code != 23 || r.out != "ok" || !r.err.empty() ||
        r.stdout_truncated || !r.stderr_truncated || !r.truncated)
        throw std::runtime_error("discarding stderr affected stdout");

    std::string seen;
    p.stdout_sink = [&](std::string_view chunk) { seen += chunk; };
    p.stdout_limit = 1;
    p.stderr_limit = size;
    r = sf::execute(p);
    if (r.code != 23 || !r.out.empty() || seen != "o" || r.err != std::string(size, 'E') ||
        !r.stdout_truncated || r.stderr_truncated || !r.truncated)
        throw std::runtime_error("stdout sink limit affected stderr");

    p.stdout_sink = {};
    p.stdout_limit.reset();
    p.stderr_limit.reset();
    r = sf::execute(p);
    if (r.code != 23 || r.out != "o" || r.err != "E" ||
        !r.stdout_truncated || !r.stderr_truncated || !r.truncated)
        throw std::runtime_error("default limit must apply to each stream");

    p.args = {std::string(argv[0]) + ".missing.exe"};
    p.stderr_limit = 0;
    r = sf::execute(p);
    if (!r.launch_failed || r.code != 127 || !r.err.empty() ||
        r.stdout_truncated || !r.stderr_truncated || !r.truncated)
        throw std::runtime_error("launch diagnostic ignored stderr limit");
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
