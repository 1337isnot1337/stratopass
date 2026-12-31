#include "sf.hpp"

#include <iostream>

int main() {
    // Only the first two jobs and a final ID tie-break winner enter the heap.
    auto scan = [](const sf::JobVisitor &visit) {
        for (std::uint64_t t = 1000; t > 0; --t) {
            const auto id = std::to_string(1000000000000000ULL + t);
            visit({{"id", id}, {"created_ms", t}, {"message", "extra"}});
        }
        visit({{"id", "ffffffffffffffff"}, {"created_ms", 999u}, {"message", "extra"}});
    };
    static size_t projected = 0;
    auto trim = [](sf::json &row) {
        ++projected;
        row.erase("message");
    };
    const auto text = sf::latest(scan, 2, trim);
    if (projected != 3 || text.size() != 2 || text[0].at("created_ms") != 1000 ||
        text[1].at("id") != "ffffffffffffffff" || text[0].contains("message") ||
        text[1].contains("message")) {
        std::cerr << "Unexpected limited history selection or projection count\n";
        return 1;
    }
    const auto full = sf::latest(scan, 2);
    if (full.size() != 2 || full[0].at("message") != "extra" || full[1].at("message") != "extra") {
        std::cerr << "Limited JSON history lost metadata\n";
        return 1;
    }
}
