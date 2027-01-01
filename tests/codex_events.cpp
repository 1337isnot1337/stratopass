#include "codex_events.hpp"

#include <iostream>
#include <stdexcept>
#include <string_view>

namespace {
constexpr size_t mib = 1024 * 1024;
constexpr auto id = "019abcde-1234-7123-8123-123456789abc";
const std::string thread = R"({"type":"thread.started","thread_id":")" + std::string(id) + "\"}\n";
const std::string start = "{\"type\":\"turn.started\"}\n";
const std::string head = thread + start;
const std::string answer = R"({"type":"item.completed","item":{"type":"agent_message","text":"abc"}})" "\n";
const std::string end = R"({"type":"turn.completed","usage":{"input_tokens":4,"extra":9}})";
const std::string tool = R"({"item":{"aggregated_output":")";
const std::string suffix = R"(","type":"command_execution"},"type":"item.completed"})" "\n";

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct Fixture {
    int ids = 0;
    sf::CodexEvents reader{[this](const sf::json& row) {
        if (row.at("remote_id") == id) ++ids;
    }};
    sf::Capture capture;
    Fixture() { capture.code = 0; }

    void feed(std::string_view bytes) { reader.append(bytes); }
    void fill(size_t n, char c = 'x') {
        std::string block(16384, c);
        while (n >= block.size()) {
            feed(block);
            n -= block.size();
        }
        feed(std::string_view(block).substr(0, n));
    }
    void command(size_t bytes) {
        feed(tool);
        fill(bytes - tool.size() - suffix.size());
        feed(suffix);
    }
    void verify(bool ok, bool usage = false) {
        check((reader.finish(capture) == nullptr) == ok, "completion mismatch");
        check(ids == 1, "missing or replaced recovery ID");
        check(reader.usage().is_null() == !usage, "incorrect usage");
        if (usage) check(reader.usage() == sf::json{{"input_tokens", 4}}, "usage fields");
        if (ok) check(reader.answer() == "abc", "changed answer");
    }
};
} // namespace

int main() try {
    for (const auto& tail : {std::string("!"), start, thread, answer, end,
                             std::string("{\"type\":\"error\"}"), std::string("\0", 1)}) {
        Fixture f;
        f.feed(head + answer + end + "\n" + tail);
        f.verify(false);
    }
    for (const std::string bad : {R"({"type":"turn.aborted"})", R"({"type":"turn.cancelled"})",
                                  R"({"type":"turn.canceled"})", R"({"type":"turn.interrupted"})",
                                  R"({"type":"error","\u0074ype":"tool"})",
                                  R"({"type":"item.completed","item":{"type":"agent_message","phase":false}})",
                                  R"({"type":"tool"}{})", R"({"type":"tool","x":"\ud800"})"}) {
        Fixture f;
        f.feed(head + bad + "\n" + answer + end);
        f.verify(false);
    }
    for (const auto& bad : {thread, answer + start, answer + answer, answer + end + "\n" + start,
                            R"({"type":"item.completed","item":{"type":"agent_message","text":""}})" "\n" + start,
                            std::string("{\"type\":\"tool\",\"x\":") + std::string(32, '[') +
                                std::string(32, ']') + "}\n"}) {
        Fixture f;
        f.feed(head + bad + answer + end);
        f.verify(false);
    }
    for (int mode = 0; mode != 4; ++mode) {
        Fixture f;
        f.feed(head);
        check(f.ids == 1, "thread ID arrived late");
        f.feed(answer + end + "\n");
        f.capture.stdout_truncated = mode == 0;
        f.capture.cancelled = mode == 1;
        f.capture.timed_out = mode == 2;
        if (mode == 3) f.capture.code = 9;
        f.verify(false);
    }
    {
        Fixture f;
        const auto split = head + tool + R"(\ud83d\ude00\\\"a)" + "\xe9\x9b\xaa" + suffix +
                           R"({"type":"item.completed","item":{"te\u0078t":"a\u0062c","type":"agent_message"}})"
                           "\r\n" + end;
        for (char c : split) f.feed({&c, 1});
        f.capture.stderr_truncated = f.capture.truncated = true;
        f.verify(true, true);
    }
    for (const auto& prefix : {thread, head + end + "\n" + start, head + start}) {
        Fixture f;
        f.feed(prefix + answer + end);
        f.verify(true);
    }
    for (size_t offset : {0u, 1u, 2u}) {
        const bool ok = offset <= 1;
        Fixture f;
        f.feed(head);
        const size_t first = 16 * mib + (offset ? 1u : 0u); // excluding LF, at or below 16 MiB
        f.command(first);
        f.command(32 * mib - 1 + offset - first - head.size() - answer.size() - end.size());
        f.feed(answer + end);
        f.verify(ok, ok);
    }
    for (size_t offset : {0u, 1u, 2u}) {
        const bool ok = offset <= 1;
        Fixture f;
        f.feed(head + answer + end + "\n");
        f.fill(8 * mib - head.size() - answer.size() - end.size() - 2 + offset, ' ');
        f.verify(ok, ok);
    }
    {
        // A valid-looking nested key must not earn any command-output credit.
        Fixture f;
        f.feed(head + R"({"type":"item.completed","item":{"type":"command_execution",)"
                      R"("nested":{"aggregated_output":")");
        f.fill(8 * mib);
        f.feed("\"}}}\n" + answer + end);
        f.verify(false);
    }
    for (size_t offset : {0u, 1u, 2u}) {
        const bool ok = offset <= 1;
        Fixture f;
        const auto prefix = head + R"({"type":"item.completed","item":{"type":"agent_message","text":")";
        const auto closing = "\"}}\n" + end;
        const size_t size = 8 * mib - prefix.size() - closing.size() - 1 + offset;
        f.feed(prefix);
        f.fill(size);
        f.feed(closing);
        check((f.reader.finish(f.capture) == nullptr) == ok, "decoded reply limit");
        if (ok) check(f.reader.answer().size() == size, "shortened reply");
    }
    // Match delimiters, escapes and multibyte characters exactly, including
    // when the input callback and the JSON fragment end at different places.
    for (size_t count : {16382u, 16383u, 16384u, 16385u, 32771u}) {
        const std::string body(count, 'q');
        const auto prefix = head + R"({"type":"item.completed","item":{"type":"agent_message","text":")";
        const auto tail = R"("}})" "\n" + end;
        const auto wire = prefix + body + R"(\\\"\u2603\n)" + "\xc3\xa9" + body + tail;
        const auto expected = body + "\\\"\xe2\x98\x83\n\xc3\xa9" + body;
        for (size_t chunk : {4093u, 16384u, 65536u}) {
            Fixture f;
            for (size_t i = 0; i < wire.size(); i += chunk)
                f.feed(std::string_view(wire).substr(i, chunk));
            check(!f.reader.finish(f.capture) && f.reader.answer() == expected, "split JSON text");
        }
        for (char bad : {'\0', '\x1f', '\n', '\r', '\t', '\x80'}) {
            Fixture f;
            f.feed(head + tool + body + bad + body + suffix + answer + end);
            f.verify(false);
        }
    }
    for (const auto* invalid : {"\\q", "\xc0\x80", "\x01", "\\udc00", "\\u123"}) {
        Fixture f;
        f.feed(head + tool);
        f.fill(16383);
        f.feed(invalid);
        f.feed(suffix + answer + end);
        f.verify(false);
    }
    {
        Fixture f;
        f.feed(head + tool);
        f.fill(16383);
        f.feed(R"(\ud83d\ude00)" + suffix + answer + end);
        f.verify(true, true);
    }
    {
        Fixture f;
        f.feed(head);
        f.command(16 * mib + 2);
        f.feed(answer + end);
        f.verify(false);
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
