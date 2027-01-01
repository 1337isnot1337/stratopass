#include "sf.hpp"

#include <iostream>

namespace {
void check(bool ok, const char *reason) {
    if (!ok) throw std::runtime_error(reason);
}

void test_claude_echo() {
    const std::string id = "job-1";
    const sf::json receipt = {{"job", id}, {"exit", 0}, {"stdout", "T0s="}, {"stderr", ""},
                              {"stdout_sha256", sf::sha256("OK")}, {"stderr_sha256", sf::sha256("")},
                              {"stdout_dropped", 0}, {"stderr_dropped", 0}};
    const auto raw = receipt.dump();
    const auto pair = "Tool output\n" + raw + "\nFinal reply\n" + raw;
    auto other = receipt;
    other["job"] = "job-10";
    auto failed = receipt;
    failed["exit"] = 1;

    auto reject = [&](const std::string &screen, const char *reason) {
        check(!sf::find_receipt(screen, id, true), reason);
    };
    reject(other.dump(), "accepted a different job");
    reject(other.dump() + "\n" + other.dump(), "accepted an echoed job with a shared ID prefix");
    reject(R"({"job":"wrong",)" + raw.substr(1), "accepted a duplicate job key");
    reject("[" + raw + "]", "accepted a nested receipt");
    reject(raw + "\n" + failed.dump(), "accepted conflicting exits");
    reject(failed.dump() + "\n" + pair, "ignored a conflict before two identical copies");
    reject(raw + "\n" + failed.dump() + "\n" + raw, "ignored a conflict between identical copies");
    reject(pair + "\n" + failed.dump(), "ignored a conflict after two identical copies");
    reject(pair + "\n" + raw, "accepted a third identical copy");
    reject(raw + "\n" + receipt.dump(2), "accepted a reformatted echo");
    reject(raw + "\n" + raw.substr(0, raw.size() - 1), "accepted an unclosed echo");
    reject(pair + "\n[", "ignored an unclosed array after the echo");
    reject(pair + "\x1b[31", "ignored an incomplete ANSI sequence");

    auto moved = raw;
    moved.replace(raw.find("T0s="), 4, "T\x1b[2C0s=");
    reject(moved, "joined a payload across an ANSI cursor move");

    check(sf::find_receipt(raw, id, true) == raw, "lost a single receipt");
    check(sf::find_receipt(pair, id, true) == raw, "lost an exact echo");
    check(!sf::find_receipt(pair, id), "default extraction accepted a duplicate");
    auto styled = raw;
    styled.replace(raw.find("T0s="), 4, "T\x1b[32m0s=\x1b[0m");
    const auto screen = styled + "\n" + other.dump() + "\n" + raw;
    check(sf::find_receipt(screen, id, true) == raw, "lost a styled echo among unrelated jobs");
    check(!sf::find_receipt(screen, id), "default extraction accepted a styled duplicate");
}

void test_wrapped_compact_receipt() {
    const std::string id = "0123456789abcdef";
    std::string bytes(64 * 1024, '\0');
    for (size_t i = 0; i < bytes.size(); i += 1024) bytes[i] = static_cast<char>(i / 1024);
    const auto out = sf::b64_encode(bytes);
    const auto err = sf::b64_encode(std::string(bytes.rbegin(), bytes.rend()));
    // Keep the digest in wire order, but put the ID after the long stderr
    // tail in a reply whose keys are neither sorted nor in wire order.
    const auto digest = sf::sha256_base64(id + "\n17\n" + out + "\n7\n" + err + "\n13");
    const nlohmann::ordered_json receipt = {{"ed", 13}, {"e", err}, {"job", id}, {"exit", 17},
                                            {"h", digest}, {"od", 7}, {"o", out}};
    const auto raw = receipt.dump();
    std::string screen = R"({"job":"0123456789abcdee","exit":0})" "\r\n\x1b[32mTool output\x1b[0m\r\n";
    auto wrap = [&](std::string_view text) {
        constexpr size_t width = 4096 - 4; // Leave room for the pane borders and padding.
        for (size_t i = 0; i < text.size(); i += width)
            screen.append("│ ").append(text.substr(i, width)).append(" │\r\n");
    };
    const auto split = raw.find(id) + id.size() / 2;
    wrap(std::string_view(raw).substr(0, split));
    wrap(std::string_view(raw).substr(split));
    screen += "\x1b[2mSession complete\x1b[0m\r\n";
    check(screen.find(id) == std::string::npos, "fixture did not split the job ID");
    check(sf::find_receipt(screen, id, true) == raw, "lost or altered a wrapped compact receipt");

    using enum sf::ClaudeFrame;
    sf::Capture capture;
    capture.code = 0;
    capture.out = screen;
    auto observe = [&](sf::ClaudeFrame frame) { return sf::observe_claude(capture, id, frame); };
    check(observe(pane).receipt == raw, "observer rejected a wrapped receipt among unrelated jobs");
    capture.out += "\nDo you \x1b[31mTRU\x1b[0mST this folder?";
    check(observe(pane).rejected, "ignored a styled trust prompt");
    capture.out = std::string(4090, 'x') + " Please run\n/login\n" + raw;
    check(observe(pane).rejected, "lost a notice across the block boundary");
    capture.out = "\x1b]0;" + raw + "\x07";
    check(observe(pane).rejected, "read an invisible window title");
    capture.out = raw.substr(0, raw.size() - 1);
    const auto partial = observe(pane);
    check(!partial.receipt && !partial.rejected, "blocked an incomplete redraw");
    capture.out = raw + "\n" + raw;
    check(observe(pane).receipt == raw, "rejected the exact tool echo");
    check(observe(final_reply).rejected, "accepted two final replies");
    capture.out = raw + "\r\n";
    check(observe(final_reply).receipt == capture.out, "lost a complete stdout reply");
    capture.err = raw;
    check(observe(final_reply).rejected, "ignored a second stream");
    capture.out = raw.substr(0, split);
    capture.err = raw.substr(split);
    check(observe(final_reply).rejected, "spliced pipes");
    capture.err.clear();
    capture.out = "Do you trust this folder?\n" + raw;
    check(observe(final_reply).rejected, "accepted surrounding prose");
    capture.out = raw;
    capture.code = 1;
    check(observe(final_reply).rejected, "accepted stdout after an observer failure");
    capture.code = 0;
    capture.truncated = true;
    check(observe(final_reply).rejected, "accepted a truncated capture");
}
} // namespace

int main() {
    try {
        test_claude_echo();
        test_wrapped_compact_receipt();
    } catch (const std::exception &e) {
        std::cerr << "Claude receipt test failed: " << e.what() << '\n';
        return 1;
    }
}
