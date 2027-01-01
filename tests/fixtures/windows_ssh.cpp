// Offline ssh.exe stand-in. Inspect the remote command without executing it.
#include <algorithm>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>
#include <windows.h>

using namespace std::string_view_literals;

bool emit(DWORD stream, std::string_view data) {
    DWORD written = 0;
    return ::WriteFile(::GetStdHandle(stream), data.data(), static_cast<DWORD>(data.size()), &written,
                       nullptr) && written == data.size();
}

bool expect_input(std::string_view expected) {
    char bytes[16384];
    while (!expected.empty()) {
        DWORD count = 0;
        const auto size = static_cast<DWORD>(std::min(expected.size(), sizeof(bytes)));
        if (!::ReadFile(::GetStdHandle(STD_INPUT_HANDLE), bytes, size, &count, nullptr) ||
            !count || !expected.starts_with(std::string_view(bytes, count)))
            return false;
        expected.remove_prefix(count);
    }
    return true;
}

int main(int argc, char **argv) {
    if (argc < 4 || argv[argc - 3] != "--"sv) return 81;
    const auto end = argv + argc - 3;
    constexpr std::string_view options[] = {
        "-T", "BatchMode=yes", "StrictHostKeyChecking=yes", "RemoteCommand=none"};
    for (auto option : options)
        if (std::find(argv + 1, end, option) == end) return 82;

    const std::string_view host = argv[argc - 2], command = argv[argc - 1];
    if (host == "ssh-files.invalid" || host == "codex-files.invalid") {
        const bool push = command.ends_with(" 'push' '16777216'");
        if (!std::filesystem::path(argv[0]).is_absolute() ||
            !command.starts_with("exec 'python3' '-I' '-S' '-c' ") ||
            (!push && !command.ends_with(" 'pull' '16777216'")))
            return 90;

        char flag[2]{};
        const bool large = ::GetEnvironmentVariableA("SF_TEST_LARGE_TRANSFER", flag, sizeof(flag)) == 1 &&
                           flag[0] == '1';
        // hashlib.sha256(bytes(range(256)) * repetitions).hexdigest() for 65536 and 1.
        const auto digest = large ? "341aacac661ccb210720bedaa9ead5d668fe5ea41a73532fc147c71e34040df1"sv
                                  : "40aff2e9d2d8922e47afd4648e6967497158785fbd1da870e7110266bf944880"sv;
        const int blocks = large ? 256 : 1;
        std::string block(large ? 65536 : 256, '\0');
        for (size_t i = 0; i < block.size(); ++i) block[i] = static_cast<char>(i & 0xff);
        std::string request = "/work/" + std::string(host) + " file" + '\0';
        if (push) request += digest;
        if (!expect_input(request)) return 92;
        if (push) {
            for (int i = 0; i < blocks; ++i)
                if (!expect_input(block)) return 92;
        }
        char extra;
        DWORD count = 0;
        if (!::ReadFile(::GetStdHandle(STD_INPUT_HANDLE), &extra, 1, &count, nullptr)) {
            if (::GetLastError() != ERROR_BROKEN_PIPE) return 91;
        } else if (count) {
            return 93;
        }
        if (push) return emit(STD_OUTPUT_HANDLE, "OK " + std::string(digest)) ? 0 : 94;

        // Join the short payload and digest in one write. Fragment the 16 MiB transfer's trailer.
        if (!large) return emit(STD_OUTPUT_HANDLE, block.append(digest)) ? 0 : 94;
        for (int i = 0; i < blocks; ++i)
            if (!emit(STD_OUTPUT_HANDLE, block)) return 94;
        for (auto part : {digest.substr(0, 1), digest.substr(1, 62), digest.substr(63)})
            if (!emit(STD_OUTPUT_HANDLE, part)) return 94;
        return 0;
    }
    if (host == "capture.invalid") {
        // Disconnect after recording the complete upload. Never execute the remote command.
        std::ofstream record(std::filesystem::path(argv[0]).parent_path() / "capture.bin", std::ios::binary);
        if (!record || !command.starts_with("exec python3 -I -S -c ")) return 95;
        record << command << '\0';
        char bytes[16384];
        DWORD count = 0;
        while (::ReadFile(::GetStdHandle(STD_INPUT_HANDLE), bytes, sizeof(bytes), &count, nullptr) && count)
            record.write(bytes, count);
        return 255;
    }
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
