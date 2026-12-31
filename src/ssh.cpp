#include "sf.hpp"

#include <limits>
#include <string_view>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <unistd.h>
#endif

namespace sf {
namespace {
// OpenSSH uses exit 255 for connection errors. Remap *both* high exits to
// 254 and append one fixed-width record, so arbitrary user stderr (even an
// identical suffix) survives. A missing record is an inconclusive result.
// Keep the wrapper's own signal diagnostics out of the program's stderr.
constexpr auto wrapper = R"sh(if [ -n "$1" ]; then CDPATH= cd -P -- "$1" || exit 126; fi
shift
exec 3>&2 2>/dev/null
/bin/sh -c 'exec 2>&3 3>&-; exec "$@"' sh "$@"
rc=$?
exec 2>&3 3>&-
case "$rc" in
    254|255) printf 'stratopass-status=%s' "$rc" >&2 && exit 254; exit 255 ;;
esac
exit "$rc")sh";

int take_status(const fs::path &path) {
    char bytes[sizeof("stratopass-status=255") - 1];
#ifdef _WIN32
    // Keep the same exclusive handle from validation through truncation.
    const HANDLE file = ::CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                                      OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE) return -1;
    BY_HANDLE_FILE_INFORMATION info{};
    LARGE_INTEGER offset{}, start{};
    constexpr auto length = static_cast<DWORD>(sizeof(bytes));
    offset.QuadPart = -static_cast<LONGLONG>(length);
    DWORD count = 0;
    int code = -1;
    if (::GetFileType(file) == FILE_TYPE_DISK && ::GetFileInformationByHandle(file, &info) &&
        !(info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY)) &&
        info.nNumberOfLinks == 1 && ::SetFilePointerEx(file, offset, &start, FILE_END) &&
        ::ReadFile(file, bytes, length, &count, nullptr) && count == length) {
        const std::string_view record(bytes, sizeof(bytes));
        if (record == "stratopass-status=254") code = 254;
        if (record == "stratopass-status=255") code = 255;
        if (code >= 0 && (!::SetFilePointerEx(file, start, nullptr, FILE_BEGIN) || !::SetEndOfFile(file)))
            code = -1;
    }
    return ::CloseHandle(file) ? code : -1;
#else
    constexpr auto length = static_cast<off_t>(sizeof(bytes));
    const int fd = ::open(path.c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return -1;
    int code = -1;
    const auto end = ::lseek(fd, 0, SEEK_END);
    if (end >= length && ::pread(fd, bytes, sizeof(bytes), end - length) == length) {
        const std::string_view record(bytes, sizeof(bytes));
        if (record == "stratopass-status=254") code = 254;
        if (record == "stratopass-status=255") code = 255;
        if (code >= 0 && ::ftruncate(fd, end - length) != 0) code = -1;
    }
    ::close(fd);
    return code;
#endif
}
} // namespace

std::string shell_quote(const std::string &s) {
    std::string result = "'";
    for (char c : s) {
        if (c == '\0') throw std::invalid_argument("NUL in shell argument");
        // Escape backslashes outside quotes too, for login shells such as fish.
        if (c == '\'' || c == '\\') {
            result += "'\\";
            result += c;
            result += '\'';
        } else {
            result += c;
        }
    }
    result += '\'';
    return result;
}

std::string shell_join(const Args &args) {
    std::string result;
    for (const auto &arg : args) {
        if (!result.empty()) result += ' ';
        result += shell_quote(arg);
    }
    return result;
}

Outcome run_ssh(const Job &j, const Save &save) {
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (j.workspace.empty() || j.workspace.find_first_of("_.-") == 0 ||
        j.workspace.find_first_not_of(allowed) != std::string::npos)
        return {"blocked", {}, "SSH requires a named host alias"};
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        return {"blocked", {}, "SSH requires a command or script"};
    if (j.dir.empty()) return {"blocked", {}, "missing SSH job directory"};
#ifdef _WIN32
    if (j.bin.find('\0') != std::string::npos) return {"blocked", {}, "SSH executable unavailable"};
#else
    if (j.bin.find('\0') != std::string::npos ||
        (j.bin.find('/') != std::string::npos && ::access(j.bin.c_str(), X_OK) != 0))
        return {"blocked", {}, "SSH executable unavailable"};
#endif

    // Leave time for connection setup, remote TERM/KILL escalation and exit status.
    constexpr int grace = 40;
    if (j.timeout <= 0 || j.timeout > std::numeric_limits<int>::max() - grace)
        return {"blocked", {}, "invalid SSH timeout"};
    Proc p;
    p.timeout = j.timeout + grace;
    p.cancel_file = j.dir / "cancel";
    p.out_file = j.dir / "stdout";
    p.err_file = j.dir / "stderr";
    p.limit = 0;
    try {
#ifdef _WIN32
        // Leave bare names such as "ssh" to the process launcher's PATH search.
        if (j.bin.find_first_of("/\\") != std::string::npos) {
            fs::path bin(std::u8string(j.bin.begin(), j.bin.end()));
            if (!bin.has_extension()) bin += L".exe";
            std::error_code ec;
            if (!fs::is_regular_file(bin, ec)) return {"blocked", {}, "SSH executable unavailable"};
        }
#endif
        if (fs::exists(p.cancel_file)) return {"unknown", {}, "SSH cancelled before launch"};

        // GNU timeout manages a process group by default. Deliver one quoted
        // command string to the login shell since SSH joins extra arguments.
        Args command{"/bin/sh", "-c", wrapper, "stratopass", j.cwd,
                     "timeout", "-k", "5s",    "--",         std::to_string(j.timeout) + "s"};
        if (!j.script.empty()) {
            p.input = read_file(j.script, 1024 * 1024);
            if (p.input.find('\0') != std::string::npos) return {"blocked", {}, "NUL in shell script"};
            command.insert(command.end(), {"/bin/sh", "-s", "--"});
        }
        command.insert(command.end(), j.argv.begin(), j.argv.end());
        const auto remote = "exec " + shell_join(command);
        if (remote.size() >= 128 * 1024) return {"blocked", {}, "quoted command too long, use --script"};
        // Preserve the profile's proxy, identity and host-key settings. Replace
        // its interactive login command with our own non-interactive session.
        p.args = {j.bin.empty() ? "ssh" : j.bin,
                  "-T",
                  "-S",
                  "none",
                  "-o",
                  "BatchMode=yes",
                  "-o",
                  "ForwardAgent=no",
                  "-o",
                  "ClearAllForwardings=yes",
                  "-o",
                  "ForwardX11=no",
                  "-o",
                  "StrictHostKeyChecking=yes",
                  "-o",
                  "ConnectTimeout=30",
                  "-o",
                  "RemoteCommand=none",
                  "-o",
                  "SessionType=default",
                  "-o",
                  "ForkAfterAuthentication=no",
                  "-o",
                  "StdinNull=no",
                  "--",
                  j.workspace,
                  remote};
        save({{"state", "submitting"}});
    } catch (const std::exception &e) {
        return {"blocked", {}, e.what()};
    }

    Capture result;
    try {
        result = execute(p);
#ifdef _WIN32
        if (result.launch_failed) return {"blocked", {}, "Could not start SSH on Windows"};
    } catch (const std::invalid_argument &e) {
        return {"blocked", {}, e.what()};
#endif
    } catch (const std::exception &e) {
        return {"unknown", {}, e.what()};
    }
    if (result.cancelled) return {"unknown", {}, "SSH cancelled, remote status unknown"};
    if (result.timed_out) return {"unknown", {}, "SSH timed out awaiting remote status"};
    if (result.code == 254) {
        const int code = take_status(p.err_file);
        if (code >= 0) return {"failed", code, {}};
        return {"unknown", {}, "SSH did not return a complete status record"};
    }
    if (result.code < 0 || result.code >= 255)
        return {"unknown", {}, "SSH did not confirm the remote exit status"};
    return {result.code == 0 ? "done" : "failed", result.code, {}};
}

} // namespace sf
