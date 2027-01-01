#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#include "sf.hpp"

#include <windows.h>
#include <algorithm>
#include <chrono>
#include <climits>
#include <cwchar>
#include <exception>
#include <memory>
#include <string_view>
#include <system_error>
#include <thread>
#include <utility>

namespace sf {
namespace {
using Clock = std::chrono::steady_clock;

[[noreturn]] void fail(const char *operation, DWORD error = GetLastError()) {
    throw std::system_error(static_cast<int>(error), std::system_category(), operation);
}

struct Handle {
    HANDLE value = nullptr;
    Handle() = default;
    Handle(const Handle &) = delete;
    Handle &operator=(const Handle &) = delete;
    void close() noexcept {
        if (value && value != INVALID_HANDLE_VALUE) CloseHandle(std::exchange(value, nullptr));
    }
    ~Handle() { close(); }
};

std::wstring wide(const std::string &text) {
    if (text.empty()) return {};
    if (text.size() > INT_MAX || text.find('\0') != text.npos)
        throw std::invalid_argument("invalid process string");
    const int size = static_cast<int>(text.size());
    const int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), size, nullptr, 0);
    if (!n) fail("decode UTF-8");
    std::wstring result(n, L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), size, result.data(), n))
        fail("decode UTF-8");
    return result;
}

// The Microsoft CRT treats argv[0] specially. Inside each remaining quoted argument,
// double runs of backslashes before quotes (including the closing delimiter).
std::wstring command_line(const Args &args, const std::wstring &program) {
    if (program.find(L'"') != program.npos) throw std::invalid_argument("quote in executable name");
    std::wstring line = L"\"" + program + L"\"";
    if (line.size() >= 32767) throw std::invalid_argument("Windows command line too long");
    for (size_t i = 1; i < args.size(); ++i) {
        line += L" \"";
        size_t slashes = 0;
        for (const wchar_t c : wide(args[i])) {
            if (c == L'\\') {
                ++slashes;
                continue;
            }
            line.append(c == L'"' ? 2 * slashes + 1 : slashes, L'\\');
            line += c;
            slashes = 0;
        }
        line.append(2 * slashes, L'\\');
        line += L'"';
        if (line.size() >= 32767) throw std::invalid_argument("Windows command line too long");
    }
    return line;
}

struct IgnoreCase {
    bool operator()(const std::wstring &a, const std::wstring &b) const {
        return CompareStringOrdinal(a.c_str(), -1, b.c_str(), -1, TRUE) == CSTR_LESS_THAN;
    }
};
using Variables = std::map<std::wstring, std::wstring, IgnoreCase>;

Variables environment(const Proc &p) {
    std::unique_ptr<wchar_t, decltype(&FreeEnvironmentStringsW)> block(GetEnvironmentStringsW(),
                                                                       FreeEnvironmentStringsW);
    if (!block) fail("read environment");
    Variables vars;
    for (auto entry = block.get(); *entry; entry += std::wcslen(entry) + 1) {
        const std::wstring pair(entry);
        // Windows also supplies per-drive directories with names like "=C:".
        const auto eq = pair.find(L'=', 1);
        if (eq != pair.npos) vars[pair.substr(0, eq)] = pair.substr(eq + 1);
    }
    auto key = [](const std::string &name) {
        if (name.empty() || name.find('=') != name.npos)
            throw std::invalid_argument("invalid environment variable name");
        return wide(name);
    };
    for (const auto &name : p.unset)
        vars.erase(key(name));
    for (const auto &[name, value] : p.environment)
        vars[key(name)] = wide(value);
    return vars;
}

// CreateProcessW would search the caller's PATH and current directory. Resolve
// relative entries against the child's cwd without changing global process state.
fs::path executable(fs::path program, const fs::path &cwd, const Variables &vars) {
    if (!program.has_extension()) program += L".exe";
    if (program.has_parent_path()) return cwd / program;
    auto it = vars.find(L"PATH");
    if (it == vars.end()) return {};
    std::wstring_view path = it->second;
    for (;;) {
        const auto end = path.find(L';');
        auto dir = path.substr(0, end);
        unquote_windows_path_entry(dir);
        if (!dir.empty()) {
            const auto candidate = cwd / fs::path(dir) / program;
            const DWORD attrs = GetFileAttributesW(candidate.c_str());
            if (attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY)) return candidate;
        }
        if (end == path.npos) return {};
        path.remove_prefix(end + 1);
    }
}

struct Pipe {
    Handle parent, child;
    explicit Pipe(bool input = false) {
        auto &reader = input ? child : parent;
        auto &writer = input ? parent : child;
        if (!CreatePipe(&reader.value, &writer.value, nullptr, 65536)) fail("create pipe");
        if (!SetHandleInformation(child.value, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT))
            fail("set pipe inheritance");
    }
};

bool disconnected(DWORD error) {
    return error == ERROR_BROKEN_PIPE || error == ERROR_NO_DATA || error == ERROR_PIPE_NOT_CONNECTED;
}

// A child may close stdin early. Stop pulling input but keep draining its output.
bool write_all(HANDLE file, std::string_view bytes, bool input) {
    while (!bytes.empty()) {
        const auto count = static_cast<DWORD>(std::min<size_t>(bytes.size(), 65536));
        DWORD written = 0;
        if (!WriteFile(file, bytes.data(), count, &written, nullptr)) {
            const auto error = GetLastError();
            if (input && disconnected(error)) return false;
            fail(input ? "write stdin" : "write spool", error);
        }
        if (!written) fail("short write", ERROR_WRITE_FAULT);
        bytes.remove_prefix(written);
    }
    return true;
}

struct Output {
    using Sink = std::function<void(std::string_view)>;
    Handle file;
    std::string &prefix;
    size_t remaining;
    const Sink *sink;
    bool truncated = false;
    Output(const fs::path &path, std::string &text, size_t cap, const Sink *callback = nullptr)
        : prefix(text), remaining(cap), sink(callback) {
        if (path.empty()) return;
        file.value = CreateFileW(path.c_str(), GENERIC_WRITE | FILE_READ_ATTRIBUTES, FILE_SHARE_READ,
                                 nullptr, OPEN_ALWAYS, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (file.value == INVALID_HANDLE_VALUE) fail("open spool");
        BY_HANDLE_FILE_INFORMATION info{};
        if (!GetFileInformationByHandle(file.value, &info)) fail("inspect spool");
        // Validate the same handle we truncate, opened without write or delete sharing.
        if (GetFileType(file.value) != FILE_TYPE_DISK || info.nNumberOfLinks != 1 ||
            (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT |
                                      FILE_ATTRIBUTE_DEVICE)))
            throw std::invalid_argument("expected single-link regular spool file");
        if (!SetEndOfFile(file.value)) fail("truncate spool");
    }

    void append(std::string_view bytes) {
        const auto keep = std::min(bytes.size(), remaining);
        if (keep) {
            if (sink) (*sink)(bytes.substr(0, keep));
            else prefix.append(bytes.data(), keep);
            remaining -= keep;
        }
        if (keep < bytes.size()) truncated = true;
        if (file.value) write_all(file.value, bytes, false);
    }

    void receive(HANDLE pipe) {
        char buffer[16384];
        for (;;) {
            DWORD n = 0;
            if (!ReadFile(pipe, buffer, sizeof buffer, &n, nullptr)) {
                const auto error = GetLastError();
                if (disconnected(error)) return;
                fail("read pipe", error);
            }
            if (!n) return;
            append({buffer, n});
        }
    }
};

DWORD launch(const Proc &p, HANDLE job, HANDLE (&streams)[3], Handle &process) {
    const auto program = wide(p.args.front());
    auto line = command_line(p.args, program);
    const auto vars = environment(p);
    const auto cwd = p.cwd.empty() ? fs::current_path() : fs::absolute(p.cwd);
    const auto image = executable(program, cwd, vars);
    if (image.empty()) return ERROR_FILE_NOT_FOUND;
    // Never allow an implicit command interpreter for a batch file.
    const auto ext = image.extension().native();
    if (CompareStringOrdinal(ext.c_str(), -1, L".exe", -1, TRUE) != CSTR_EQUAL &&
        CompareStringOrdinal(ext.c_str(), -1, L".com", -1, TRUE) != CSTR_EQUAL)
        return ERROR_BAD_EXE_FORMAT;

    std::wstring block;
    for (const auto &[key, value] : vars) {
        block += key + L'=' + value;
        block += L'\0';
    }
    block += L'\0';

    // Restrict inheritance even when other batch workers launch concurrently.
    // Assign the job atomically, before the child can run or spawn descendants.
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(nullptr, 2, 0, &size);
    if (!size) fail("size process attributes");
    std::vector<unsigned char> storage(size);
    auto list = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(storage.data());
    if (!InitializeProcThreadAttributeList(list, 2, 0, &size)) fail("initialize process attributes");
    struct Cleanup {
        LPPROC_THREAD_ATTRIBUTE_LIST attributes;
        ~Cleanup() { DeleteProcThreadAttributeList(attributes); }
    } cleanup{list};
    if (!UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, streams, sizeof streams,
                                   nullptr, nullptr))
        fail("restrict process handles");
    if (!UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST, &job, sizeof job, nullptr,
                                   nullptr))
        fail("assign process job");

    STARTUPINFOEXW start{};
    start.StartupInfo.cb = sizeof start;
    start.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    start.StartupInfo.hStdInput = streams[0];
    start.StartupInfo.hStdOutput = streams[1];
    start.StartupInfo.hStdError = streams[2];
    start.lpAttributeList = list;
    PROCESS_INFORMATION info{};
    constexpr DWORD flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW;
    if (!CreateProcessW(image.c_str(), line.data(), nullptr, nullptr, TRUE, flags, block.data(),
                        cwd.c_str(), &start.StartupInfo, &info))
        return GetLastError();
    process.value = info.hProcess;
    CloseHandle(info.hThread);
    return ERROR_SUCCESS;
}

// Anonymous pipes are synchronous. Give each direction its own blocking worker
// so a child can fill either output before reading any of its input.
struct Pump {
    std::exception_ptr error;
    std::jthread thread;

    template <typename F> void start(Handle &pipe, F transfer) {
        thread = std::jthread([this, &pipe, transfer] {
            try {
                transfer(pipe.value);
            } catch (...) {
                error = std::current_exception();
            }
            pipe.close();
        });
    }
    void finish() {
        if (thread.joinable()) thread.join();
        if (error) std::rethrow_exception(error);
    }
};
} // namespace

Capture execute(const Proc &p, std::string_view stdin_bytes) {
    using namespace std::chrono_literals;
    if (p.args.empty() || p.args.front().empty()) throw std::invalid_argument("missing executable");
    for (const auto *path : {&p.cwd, &p.out_file, &p.err_file, &p.cancel_file})
        if (path->native().find(L'\0') != std::wstring::npos)
            throw std::invalid_argument("embedded NUL in path");

    Capture result;
    const auto cancelled = [&] { return !p.cancel_file.empty() && fs::exists(p.cancel_file); };
    result.cancelled = cancelled();
    result.timed_out = !result.cancelled && p.timeout <= 0;
    if (result.cancelled || result.timed_out) {
        result.code = result.cancelled ? 130 : 124;
        return result;
    }

    const auto started = Clock::now();
    const auto timeout = std::chrono::seconds(p.timeout);
    Output out(p.out_file, result.out, p.stdout_limit.value_or(p.limit),
               p.stdout_sink ? &p.stdout_sink : nullptr);
    Output err(p.err_file, result.err, p.stderr_limit.value_or(p.limit),
               p.stderr_sink ? &p.stderr_sink : nullptr);
    Pipe input(true), output, error;
    Pump writer, reader, diagnostics;
    // Close the job before joining workers on every exceptional path. Terminating
    // its members releases the opposite pipe ends, including inherited copies.
    Handle process, job;
    job.value = CreateJobObjectW(nullptr, nullptr);
    if (!job.value) fail("create process job");
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!SetInformationJobObject(job.value, JobObjectExtendedLimitInformation, &limits, sizeof limits))
        fail("configure process job");

    HANDLE streams[] = {input.child.value, output.child.value, error.child.value};
    const DWORD rc = launch(p, job.value, streams, process);
    input.child.close();
    output.child.close();
    error.child.close();
    if (rc != ERROR_SUCCESS) {
        result.launch_failed = true;
        result.code = rc == ERROR_FILE_NOT_FOUND || rc == ERROR_PATH_NOT_FOUND || rc == ERROR_DIRECTORY
                          ? 127
                          : 126;
        err.append("cannot execute: Windows error " + std::to_string(rc) + "\n");
        result.set_truncation(out.truncated, err.truncated);
        return result;
    }

    // A pump can rethrow a callback failure while the child is still running.
    // Kill the job and wait for the leader before the other pumps are joined.
    struct ReapOnFailure {
        Handle &job;
        HANDLE process;
        ~ReapOnFailure() {
            if (!job.value) return;
            job.close();
            WaitForSingleObject(process, INFINITE);
        }
    } reap{job, process.value};

    if (stdin_bytes.empty() && !p.next_input)
        input.parent.close();
    else
        writer.start(input.parent, [&](HANDLE pipe) {
            auto chunk = stdin_bytes;
            while (write_all(pipe, chunk, true) && p.next_input) {
                chunk = p.next_input();
                if (chunk.empty()) break;
            }
        });
    reader.start(output.parent, [&](HANDLE pipe) { out.receive(pipe); });
    diagnostics.start(error.parent, [&](HANDLE pipe) { err.receive(pipe); });

    const HANDLE writing = writer.thread.joinable() ? writer.thread.native_handle() : nullptr;
    HANDLE pending[] = {process.value, reader.thread.native_handle(), diagnostics.thread.native_handle(),
                        writing};
    DWORD count = writing ? 4 : 3;
    // An exited leader can leave descendants producing output. Wait for both
    // EOFs, but do not wait for a writer blocked on a descendant's unused stdin.
    while (count && (count > 1 || pending[0] != writing)) {
        if (cancelled()) {
            result.cancelled = true;
            break;
        }
        const auto elapsed = Clock::now() - started;
        if (elapsed >= timeout) {
            result.timed_out = true;
            break;
        }
        const auto wait = std::min(25ms, std::chrono::ceil<std::chrono::milliseconds>(timeout - elapsed));
        const DWORD status =
            WaitForMultipleObjects(count, pending, FALSE, static_cast<DWORD>(wait.count()));
        if (status == WAIT_TIMEOUT) continue;
        if (status == WAIT_FAILED) fail("wait for process or pipe");
        const DWORD index = status - WAIT_OBJECT_0;
        if (index >= count) fail("unexpected wait result", ERROR_INVALID_DATA);
        const HANDLE done = pending[index];
        pending[index] = pending[--count];
        for (auto *pump : {&writer, &reader, &diagnostics})
            if (pump->thread.joinable() && pump->thread.native_handle() == done) pump->finish();
    }

    if (result.cancelled || result.timed_out) {
        result.code = result.cancelled ? 130 : 124;
        if (!TerminateJobObject(job.value, static_cast<UINT>(result.code))) fail("stop process job");
        if (WaitForSingleObject(process.value, INFINITE) == WAIT_FAILED) fail("wait for process");
    } else {
        DWORD code = 0;
        if (!GetExitCodeProcess(process.value, &code)) fail("read process status");
        result.code = static_cast<int>(code);
    }
    job.close();
    writer.finish();
    reader.finish();
    diagnostics.finish();
    result.set_truncation(out.truncated, err.truncated);
    return result;
}

} // namespace sf
