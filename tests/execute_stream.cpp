#include "sf.hpp"

#include <array>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unistd.h>

namespace {
void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

// Force progress on both output pipes while the parent still has input to send.
int echo() {
    char data[8191];
    const std::string diagnostics(sizeof data, 'E');
    while (std::cin.read(data, sizeof data) || std::cin.gcount()) {
        const auto n = std::cin.gcount();
        std::cerr.write(diagnostics.data(), n);
        std::cout.write(data, n).flush();
    }
    return std::cin.eof() && std::cout && std::cerr ? 23 : 1;
}

void duplex(const char* self) {
    sf::Proc p;
    p.args = {self, "echo"};
    p.timeout = 8;
    p.input = std::string("header\0", 7);
    std::string body;
    for (int i = 0; i < 256; ++i) body.append(8193, static_cast<char>(i));
    const std::array<std::string_view, 4> chunks{"x", body, std::string_view("\0\xff", 2), "end"};
    std::string expected = p.input;
    for (auto chunk : chunks) expected += chunk;
    p.limit = expected.size();

    // Reuse the same storage. The large view must survive multiple partial writes.
    std::string buffer, received, diagnostics;
    size_t calls = 0;
    p.next_input = [&]() -> std::string_view {
        const auto i = calls++;
        if (i >= chunks.size()) return {};
        buffer.assign(chunks[i]);
        return buffer;
    };
    p.stdout_sink = [&](std::string_view bytes) { received += bytes; };
    p.stderr_sink = [&](std::string_view bytes) { diagnostics += bytes; };
    const auto r = sf::execute(p);
    check(r.code == 23 && !r.timed_out && !r.cancelled, "duplex callback status");
    check(calls == chunks.size() + 1, "missing or repeated input EOF");
    check(received == expected && r.out.empty(), "streamed binary prefix and fragments");
    check(!r.truncated && r.err.empty() && diagnostics == std::string(p.limit, 'E'),
          "independent stderr sink at exact limit");
}

void input_only() {
    sf::Proc p;
    p.args = {"/bin/cat"};
    p.timeout = 8;
    p.input = "unused owned prefix";
    for (const auto& data : {std::string{}, std::string("a\0b", 3)}) {
        size_t calls = 0;
        p.next_input = [&]() -> std::string_view {
            if (calls++ == 0) return data;
            return {};
        };
        const auto r = sf::execute(p, std::string_view{});
        check(calls == (data.empty() ? 1u : 2u), "callback with empty prefix");
        check(r.code == 0 && r.out == data && r.err.empty() && !r.truncated, "callback-only stdin");
    }
}

void limited_sink() {
    sf::Proc p;
    p.args = {"/bin/cat"};
    p.timeout = 8;
    p.input = std::string("a\0b", 3) + std::string(512 * 1024, 'x');
    // No stderr here, so only a sink overflow can set the truncation flag.
    for (size_t limit : std::array<size_t, 3>{0, 65539, p.input.size()}) {
        p.limit = limit;
        std::string received;
        p.stdout_sink = [&](std::string_view bytes) { received += bytes; };
        const auto r = sf::execute(p);
        check(r.code == 0 && !r.timed_out && !r.cancelled && !r.launch_failed &&
              r.out.empty() && r.err.empty(), "stdout sink status");
        check(r.truncated == (limit < p.input.size()), "stdout sink truncation at limit");
        check(received == std::string_view(p.input).substr(0, limit), "stdout sink binary prefix");
    }
}
} // namespace

int main(int argc, char** argv) try {
    if (argc == 2 && std::string_view(argv[1]) == "echo") return echo();
    ::alarm(25);
    duplex(argv[0]);
    input_only();
    limited_sink();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "execute stream test failed: " << e.what() << '\n';
    return 1;
}
