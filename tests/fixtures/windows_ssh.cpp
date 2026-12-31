// Offline ssh.exe stand-in. Inspect the remote command without executing it.
#include <algorithm>
#include <string_view>
#include <windows.h>

using namespace std::string_view_literals;

bool emit(DWORD stream, std::string_view data) {
    DWORD written = 0;
    return ::WriteFile(::GetStdHandle(stream), data.data(), static_cast<DWORD>(data.size()), &written,
                       nullptr) && written == data.size();
}

int main(int argc, char **argv) {
    if (argc < 4 || argv[argc - 3] != "--"sv) return 81;
    const auto end = argv + argc - 3;
    constexpr std::string_view options[] = {
        "-T", "BatchMode=yes", "StrictHostKeyChecking=yes", "RemoteCommand=none"};
    for (auto option : options)
        if (std::find(argv + 1, end, option) == end) return 82;

    const std::string_view host = argv[argc - 2], command = argv[argc - 1];
    if (host == "script.invalid") {
        if (!command.starts_with("exec '/bin/sh' '-c' ") ||
            command.find("exec </dev/null") == command.npos ||
            !command.ends_with(" '/bin/sh' 'two words'"))
            return 87;
        char bytes[4096];
        DWORD count = 0;
        for (;;) {
            if (!::ReadFile(::GetStdHandle(STD_INPUT_HANDLE), bytes, sizeof(bytes), &count, nullptr))
                return ::GetLastError() == ERROR_BROKEN_PIPE ? 23 : 88;
            if (!count) return 23;
            if (!emit(STD_OUTPUT_HANDLE, std::string_view(bytes, count))) return 89;
        }
    }
    constexpr std::string_view suffix =
        R"args( 'stratopass' '/work/Team'\''s Folder' 'timeout' '-k' '5s' '--' '17s' )args"
        R"args('Probe' '' 'two words' 'a'\''b' 'a"b' 'one'\\'two' '%PATH%' '$(echo)' '--json' '--')args";
    if (!command.starts_with("exec '/bin/sh' '-c' ") || !command.ends_with(suffix)) return 83;
    if (!emit(STD_OUTPUT_HANDLE, "out\0\xff\n\x1a\r\n"sv) ||
        !emit(STD_ERROR_HANDLE, "err\x80\0\r\n\x1a"sv))
        return 84;
    if (host == "missing.invalid") return 254;

    // This first marker belongs to the program and must survive byte-for-byte.
    if (!emit(STD_ERROR_HANDLE, "stratopass-status=255")) return 85;
    if (host == "disconnect.invalid") return 255;
    if (host == "Success.invalid") return 0;
    if (host == "exit254.invalid" && emit(STD_ERROR_HANDLE, "stratopass-status=254")) return 254;
    if (host == "exit255.invalid" && emit(STD_ERROR_HANDLE, "stratopass-status=255")) return 254;
    return 86;
}
