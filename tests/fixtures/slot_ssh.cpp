// A native transport stub for all platforms, including Windows detached workers.
#include <chrono>
#include <fstream>
#include <string_view>
#include <thread>

int main(int argc, char **argv) {
    if (argc < 4 || std::string_view(argv[argc - 2]) != "slot.invalid") return 81;
    const std::string_view command = argv[argc - 1];
    if (command.ends_with(" 'first'") || command.ends_with(" 'peer'")) {
        // Each first row must reach its own account while the other is active.
        const bool first = command.ends_with(" 'first'");
        const char *mine = first ? "first.ready" : "peer.ready";
        const char *other = first ? "peer.ready" : "first.ready";
        std::ofstream(mine, std::ios::app) << 'x';
        const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(5);
        while (!std::ifstream(other)) {
            if (std::chrono::steady_clock::now() >= until) return 82;
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }
        return first ? 17 : 19;
    }
    if (command.ends_with(" 'after-first'") || command.ends_with(" 'after-peer'")) {
        const bool first = command.ends_with(" 'after-first'");
        if (!std::ifstream(first ? "first.ready" : "peer.ready")) return 83;
        std::ofstream(first ? "first.done" : "peer.done", std::ios::app) << 'x';
        return 0;
    }
    const bool hold = command.ends_with(" 'hold'");
    std::ofstream("calls", std::ios::app) << (hold ? 'H' : command.ends_with(" 'next'") ? 'N' : 'X');
    if (hold) std::this_thread::sleep_for(std::chrono::seconds(45));
}
