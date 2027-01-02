#include "sf.hpp"

#include <limits>
#include <string_view>
#include <utility>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace sf {
namespace {
// OpenSSH uses exit 255 for connection errors. Remap *both* high exits to
// 254 and append one fixed-width record, so arbitrary user stderr (even an
// identical suffix) survives. A missing record is an inconclusive result.
// A subshell restores the program's stderr without loading a second /bin/sh.
// The waiting shell sends its own signal diagnostics to /dev/null.
constexpr auto invoke = R"sh(exec 3>&2 2>/dev/null
(exec 2>&3 3>&-; exec "$@")
rc=$?
)sh";

// Only the upload reader can write to fd 5. Confirm that it received all
// bytes before interpreting the exit code, including an intentional 125.
// Redirect stdout back to the client before timeout or the script can run.
constexpr auto invoke_script = R"sh(exec 3>&2 4>&1 2>/dev/null
ready=$(exec 5>&1 1>&4 4>&- 2>&3 3>&-; exec "$@")
rc=$?
[ "$ready" = . ] || exit 255
)sh";

// Explicit stdin precedes the optional source on the SSH stream. Read only
// the advertised prefix, without stdio read-ahead. For scripts fd 6 retains
// the rest of the stream until the interpreter checks its length and signals fd 5.
// Use an anonymous file so a program that never reads cannot stall delivery.
constexpr auto stage_stdin = R"py( python3 -I -S -c 'import os,signal,sys
left=int(sys.argv[1])
script=sys.argv[2]=="1"
if script: os.dup2(0,6)
try: f=os.fdopen(os.memfd_create("stdin"),"w+b")
except (AttributeError,OSError):
 import tempfile
 f=tempfile.TemporaryFile()
with f:
 while left:
  chunk=os.read(0,min(left,65536))
  if not chunk: sys.exit(125)
  f.write(chunk)
  left-=len(chunk)
 if not script and os.read(0,1): sys.exit(125)
 f.seek(0)
 os.dup2(f.fileno(),0)
if not script:
 os.write(5,b".")
 os.close(5)
for name in ("SIGPIPE","SIGXFZ","SIGXFSZ"):
 if hasattr(signal,name): signal.signal(getattr(signal,name),signal.SIG_DFL)
try: os.execvp(sys.argv[3],sys.argv[3:])
except OSError as e:
 print(sys.argv[3]+": "+e.strerror,file=sys.stderr)
 sys.exit(127 if e.errno==2 else 126)' )py";

constexpr auto finish = R"sh(case "$rc" in
    254|255) printf "stratopass-status=%s" "$rc" >&3 && exit 254; exit 255 ;;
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
    struct stat info{};
    if (::fstat(fd, &info) == 0 && S_ISREG(info.st_mode) && info.st_nlink == 1 &&
        info.st_size >= length && ::pread(fd, bytes, sizeof(bytes), info.st_size - length) == length) {
        const std::string_view record(bytes, sizeof(bytes));
        if (record == "stratopass-status=254") code = 254;
        if (record == "stratopass-status=255") code = 255;
        if (code >= 0 && ::ftruncate(fd, info.st_size - length) != 0) code = -1;
    }
    return ::close(fd) == 0 ? code : -1;
#endif
}

void append_quoted(std::string &result, std::string_view s) {
    result += '\'';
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
}

void append_args(std::string &result, const Args &args) {
    for (const auto &arg : args) {
        if (!result.empty()) result += ' ';
        append_quoted(result, arg);
    }
}
} // namespace

std::string shell_quote(const std::string &s) {
    std::string result;
    append_quoted(result, s);
    return result;
}

std::string shell_join(const Args &args) {
    std::string result;
    append_args(result, args);
    return result;
}

Args ssh_args(const Job &j) {
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (j.workspace.empty() || j.workspace.find_first_of("_.-") == 0 ||
        j.workspace.find_first_not_of(allowed) != std::string::npos)
        throw std::invalid_argument("SSH requires a named host alias");
    // Preserve the profile's proxy, identity and host-key settings. Replace
    // its interactive login command with our own non-interactive session.
    return {j.bin.empty() ? "ssh" : j.bin,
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
            j.workspace};
}

Outcome run_ssh(const Job &j, const Save &save) {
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
    CaptureInputs frames;
    std::string_view initial, suffix, last;
    p.timeout = j.timeout + grace;
    p.cancel_file = j.dir / "cancel";
    try {
        p.args = ssh_args(j);
#ifdef _WIN32
        // Leave bare names such as "ssh" to the process launcher's PATH search.
        if (j.bin.find_first_of("/\\") != std::string::npos) {
            fs::path bin(std::u8string(j.bin.begin(), j.bin.end()));
            add_exe_extension(bin);
            std::error_code ec;
            if (!fs::is_regular_file(bin, ec)) return {"blocked", {}, "SSH executable unavailable"};
        }
#endif
        if (fs::exists(p.cancel_file)) return {"cancelled", 130, "SSH cancelled before launch"};

        std::string remote;
        if (j.capture) {
            // Only the receipt importer writes job logs in bounded mode.
            p.input = python_source(j, &frames);
            initial = p.input;
            if (frames.script) suffix = *frames.script;
            if (frames.input) last = *frames.input;
            // A partial wrapper can still be valid Python. Read every frame
            // and check EOF before running it. Only lengths appear in argv.
            remote = "exec python3 -I -S -c 'import sys\nn,m=" + std::to_string(initial.size()) +
                     "," + std::to_string(last.size()) + "\nf=sys.stdin.buffer\nsource=f.read(n)\n";
            if (frames.script) {
                remote += "k=" + std::to_string(suffix.size()) +
                          "\nscript=f.read(k)\nif len(script)!=k: sys.exit(125)\n";
            }
            remote += R"py(payload=f.read(m+1)
if len(source)!=n or len(payload)!=m: sys.exit(125)
exec(source)')py";
            p.limit = 4 * 1024 * 1024;
        } else {
            p.out_file = j.dir / "stdout";
            p.err_file = j.dir / "stderr";
            p.limit = 0;

            // SSH joins remote arguments. Cache only the constant, quoted prefixes
            // and leave cwd handling off the wire when no directory was requested.
            remote.reserve(256);
            const bool upload = j.stdin_body || !j.script.empty();
            const auto prefix = [](bool verify, bool cwd, bool git = false) {
                std::string wrapper;
                if (cwd) wrapper = "CDPATH= cd -P -- \"$1\" || exit 126\nshift\n";
                if (git)
                    wrapper += "g=$(git rev-parse --verify -q HEAD </dev/null 2>/dev/null)\n"
                               "g=$(printf %.12s \"$g\")\n[ ${#g} -eq 12 ] || g=------------\n";
                wrapper += verify ? invoke_script : invoke;
                if (git) wrapper += "printf '[stratopass-git:%s]' \"$g\" >&3\n";
                wrapper += finish;
                return "exec " + shell_join({"/bin/sh", "-c", wrapper, "stratopass"});
            };
            if (!j.git_commit.empty()) {
                remote += prefix(upload, !j.cwd.empty(), true);
                if (!j.cwd.empty()) {
                    remote += ' ';
                    append_quoted(remote, j.cwd);
                }
            } else if (j.cwd.empty()) {
                static const auto program = prefix(false, false);
                static const auto verified = prefix(true, false);
                remote += upload ? verified : program;
            } else {
                static const auto program = prefix(false, true);
                static const auto verified = prefix(true, true);
                remote += upload ? verified : program;
                remote += ' ';
                append_quoted(remote, j.cwd);
            }
            // GNU timeout manages the remote process group.
            remote += " 'timeout' '-k' '5s' '--' '";
            remote += std::to_string(j.timeout);
            remote += "s'";
            if (!j.vars.empty()) {
                std::string exports;
                for (const auto &[name, value] : j.vars)
                    exports += "export " + name + "=" + shell_quote(value) + "\n";
                append_args(remote, {"/bin/sh", "-c", exports + "exec \"$@\"", "stratopass"});
            }
            if (j.stdin_body) {
                initial = *j.stdin_body;
                // The --file reader checks the entire upload and signals fd 5
                // itself, so it needs no intermediate spool or interpreter.
                if (!j.files) {
                    remote += stage_stdin;
                    remote += std::to_string(initial.size());
                    remote += j.script.empty() ? " 0" : " 1";
                }
            }
            if (!j.script.empty()) {
                if (!j.script_body) p.input = read_file(j.script, 1024 * 1024);
                const auto& body = j.script_body ? *j.script_body : p.input;
                if (body.find('\0') != std::string::npos)
                    return {"blocked", {}, j.python_script ? "NUL in Python script" : "NUL in shell script"};
                if (j.stdin_body) suffix = body;
                else initial = body;
                if (j.python_script) {
                    // Read and acknowledge in the interpreter itself. A second
                    // pipe can fail after a successful first-stage length check.
                    remote += " python3 -X utf8 -c 'import os,sys\n";
                    remote += j.stdin_body ? "with open(6,\"rb\") as src: data=src.read()\ndel src\n"
                                           : "data=sys.stdin.buffer.read()\n";
                    remote += "if len(data)!=";
                    remote += std::to_string(body.size());
                    remote += R"py(: sys.exit(125)
os.write(5,b".")
os.close(5)
sys.argv[0]="-"
if hasattr(sys,"orig_argv"): sys.orig_argv[3:5]=["-"]
__file__="<stdin>"
del os,sys
exec(compile(globals().pop("data"),__file__,"exec"))')py";
                } else {
                    // Keep binary stdin out of command substitution and eval. A
                    // sentinel preserves the final newlines of the source alone.
                    remote += R"sh( '/bin/sh' '-c' 'set -- "$(/bin/cat)sh";
                    if (j.stdin_body) remote += " <&6";
                    remote += R"sh( && printf . || printf x)" "$@"
case "$1" in *.) ;; *) exit 125 ;; esac
(LC_ALL=C; [ "${#1}" -eq )sh";
                    remote += std::to_string(body.size() + 1);
                    remote += " ]) || exit 125\n";
                    remote += j.stdin_body ? "exec 6<&-\n" : "exec </dev/null\n";
                    remote += R"sh(printf . >&5 || exit 125
exec 5>&-
eval "shift
${1%.}"' '/bin/sh')sh";
                }
            }
            append_args(remote, j.argv);
            if (remote.size() >= 128 * 1024)
                return {"blocked", {}, "quoted command too long, use --script"};
        }
        // Keep all snapshots alive until execute() joins the Windows writer.
        if (suffix.empty()) std::swap(suffix, last);
        if (!suffix.empty())
            p.next_input = [suffix, last]() mutable {
                const auto chunk = suffix;
                suffix = std::exchange(last, std::string_view{});
                return chunk;
            };
        p.args.push_back(std::move(remote));
        save({{"state", "submitting"}});
        // Cancellation may arrive during preparation. After execute starts, dispatch is uncertain.
        if (fs::exists(p.cancel_file)) return {"cancelled", 130, "SSH cancelled before launch"};
    } catch (const std::exception &e) {
        return {"blocked", {}, e.what()};
    }

    Capture result;
    try {
        result = execute(p, initial);
#ifdef _WIN32
        if (result.launch_failed && !j.capture) return {"blocked", {}, "Could not start SSH on Windows"};
    } catch (const std::invalid_argument &e) {
        return {j.capture ? "unknown" : "blocked", {}, e.what()};
#endif
    } catch (const std::exception &e) {
        return {"unknown", {}, e.what()};
    }
    if (result.cancelled) return {"unknown", {}, "SSH cancelled, remote status unknown"};
    if (result.timed_out) return {"unknown", {}, "SSH timed out awaiting remote status"};
    if (j.capture) {
        // The SSH status belongs to Python. Only an intact, standalone receipt
        // on stdout can confirm the program's exit, including 254 and 255.
        if (result.launch_failed || result.code != 0 || result.truncated)
            return {"unknown", {}, "SSH did not deliver a complete capture receipt"};
        try {
            return import_receipt(j, result.out);
        } catch (const std::exception &) {
            return {"unknown", {}, "Could not verify or save SSH capture receipt"};
        }
    }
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
