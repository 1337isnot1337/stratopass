// A native transport stub for all platforms, including Windows detached workers.
#include <chrono>
#include <fstream>
#include <string_view>
#include <thread>

int main(int argc, char **argv) {
    if (argc < 4 || std::string_view(argv[argc - 2]) != "slot.invalid") return 81;
    const std::string_view command = argv[argc - 1];
    const bool hold = command.ends_with(" 'hold'");
    std::ofstream("calls", std::ios::app) << (hold ? 'H' : command.ends_with(" 'next'") ? 'N' : 'X');
    if (hold) std::this_thread::sleep_for(std::chrono::seconds(45));
}
