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
} // namespace

int main() {
    try {
        test_claude_echo();
    } catch (const std::exception &e) {
        std::cerr << "Claude receipt test failed: " << e.what() << '\n';
        return 1;
    }
}
