#include "sf.hpp"
#include "directories.hpp"
#include "accounts.hpp"
#include "completions.hpp"
#include "drive_cache.hpp"
#include "outcome.hpp"
#include "transfer_stream.hpp"
#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <set>
#include <sstream>
#include <thread>
#ifdef _WIN32
#include "windows_host.hpp"
#include "windows_submit.hpp"
#include <bcrypt.h>
#include <io.h>
#include <clocale>
constexpr int STDOUT_FILENO = 1, STDERR_FILENO = 2;
#else
#include <csignal>
#include <poll.h>
#include <sys/file.h>
#ifndef __APPLE__
#include <sys/random.h>
#endif
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace sf {
namespace {
using namespace std::chrono_literals;
using Error = std::runtime_error;
using Runner = Outcome (*)(const Job &, const Save &);
struct Provider {
    const char *executable;
    const char *mode;
    bool workspace;
    Runner run;
};
const std::map<std::string, Provider> providers{{"ssh", {"ssh", "direct", true, run_ssh}},
                                                {"dock", {"dock", "direct", true, run_dock}},
                                                {"raft", {"raft", "direct", true, run_raft}},
                                                {"colab", {"colab", "direct", false, run_colab}},
                                                {"colab-ssh", {"colab", "direct", true, run_colab_ssh}},
                                                {"gemini", {"agy", "direct", true, run_gemini}},
                                                {"codex", {"ssh", "direct", true, run_ssh}},
                                                {"codex-agent", {"codex", "agent", false, run_codex}},
                                                {"claude", {"claude", "agent", false, run_claude}},
                                                {"grok", {"curl", "agent", false, run_grok}},
                                                {"local", {"", "local", false, run_local}}};

constexpr auto usage = R"(StratoPass 0.3.38  |  Run programs on cloud workspaces in your subscription

  stratopass run     [options] -- PROGRAM [ARG ...]
  stratopass submit  [options] -- PROGRAM [ARG ...]
  stratopass batch   FILE [--jobs N] [--one-per-account] [--dry-run] [--json]
  stratopass batch   FILE [--jobs N] [--one-per-account] --brief|--check
  stratopass run|submit [options] (--script|--python) FILE [-- ARG ...]
  stratopass status|cancel ID [--json]
  stratopass status|wait ID [ID ...] --brief   1 to 256 distinct jobs
  stratopass result ID --brief
  stratopass wait|result|logs ID [--tail BYTES|--json]
  stratopass wait|result ID --require-complete
  stratopass result ID --save-stdout FILE    save complete stdout to a new file on success
  stratopass collect ID FILE [--json]     use - for standard input
  stratopass push|pull (-w SSH_ALIAS | --account NAME) SOURCE DEST
  stratopass doctor [--json]
  stratopass stats [--by-account] [--timings] [--since SECONDS] [--provider NAME] [--account NAME] [--json]
  stratopass completion bash|fish        print the shell completion script
  stratopass list [--provider NAME] [--account NAME] [--state STATE] [--truncated]
                  [--limit N] [--brief|--json]
  stratopass accounts [--brief|--ready|--json]
  stratopass accounts add NAME --provider NAME [-w WORKSPACE] [--bin PATH]
                        [--env ID] [--launcher-dir DIR]
  stratopass accounts enable|disable|remove NAME
  stratopass accounts quota ABSOLUTE_PATH [--pin] [--lock-dir DIR]
  stratopass accounts quota off
  stratopass health [--since SECONDS] [--provider NAME] [--account NAME] [--brief|--json]
  stratopass prune --older-than SECONDS [--apply] [--json]

  --provider NAME     codex (default), ssh, dock, raft, gemini, colab, colab-ssh
                      codex-agent, claude and grok use agent turns, claude may need collect
                      local runs on this machine only when explicitly selected
  -w, --workspace ID  SSH alias, Dock portal, Raft box, Gemini remote conversation
                      UUID, or existing Colab session for colab-ssh
  --account NAME      use one registered remote account
  --wait-slot SEC     wait for that account's local lock, 0..86400 (default 0)
  --env ID            select a saved environment for codex-agent or grok
                      grok also takes an https repository URL
  --capture BYTES     retain only each stream's suffix on SSH (needs Python 3)
  --cache REMOTE:KEY:DIR
                      restore and save a build directory with rclone on SSH or Unix local
  --profile NAME      load a remote profile from stratopass/config.json
  --script FILE       send a shell script (- reads stdin), args follow --
  --python FILE       send a Python 3 script (- reads stdin), args follow --
  --file PATH         copy a relative file into a temporary directory (repeatable)
  --files0-from FILE  read NUL-terminated relative paths (use - for stdin)
                      use with -- PROGRAM and Python 3 on the execution host
                      1 MiB total including names and framing
  --stdin FILE        up to 1 MiB of binary input (- reads stdin)
                      batch requires files, 4 MiB total across distinct paths
                      input goes to the provider (in the prompt on codex-agent and grok)
  --cwd DIR           working directory on the execution host
  --pass-env NAME[=VALUE]
                      copy or set an environment variable for the program (repeatable)
  --check-git         warn if the remote checkout lacks local commits or edits
  --timeout SEC       program deadline, 1..86400 (default 900, raft 540)
  --tail BYTES        per-stream receipt limit, 0..1048576
  --dry-run           check the request offline without creating a job
  --check             validate a batch offline and print only the planned count
  --brief             for run and batch, print each job ID, state and exit code without logs
  --require-complete  for run, wait or result, reject incomplete output before printing it
  --json              print metadata, use logs ID for raw output

  stratopass run -w my-codex --dry-run -- make test
  stratopass run --provider colab --dry-run -- python3 -c 'print(6*7)'

Use only authorized targets. Provider quotas and charges may apply.
)";

long long now() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

std::string env(const char *key) {
    auto p = std::getenv(key);
    return p ? p : "";
}

} // namespace

bool executable(const std::string &name, std::string_view provider) {
    if (name.empty()) return false;
#ifdef _WIN32
    auto check = [](fs::path path) {
        std::error_code ec;
        add_exe_extension(path);
        const auto ext = path.extension().native();
        if (_wcsicmp(ext.c_str(), L".exe") && _wcsicmp(ext.c_str(), L".com")) return false;
        return fs::is_regular_file(path, ec);
    };
    if (fs::path(name).has_parent_path()) return check(name);
    constexpr char separator = ';';
#else
    auto check = [](const fs::path &path) {
        std::error_code ec;
        return ::access(path.c_str(), X_OK) == 0 && fs::is_regular_file(path, ec);
    };
    if (name.find('/') != name.npos) return check(name);
    constexpr char separator = ':';
#endif
    // These clients and their helpers start in a private directory. A tool
    // found relative to the caller cannot establish that it is available there.
    const bool isolated = provider == "codex-agent" || provider == "claude" || provider == "gemini";
    std::istringstream dirs(env("PATH"));
    for (std::string dir; std::getline(dirs, dir, separator);) {
#ifdef _WIN32
        unquote_windows_path_entry(dir);
#endif
        if (dir.empty()) continue;
        const fs::path base(dir);
        if ((!isolated || base.is_absolute()) && check(base / name)) return true;
    }
    return false;
}

ProviderTools provider_tools(const std::string &provider, const std::string &bin,
                             std::map<std::string, bool> *cache) {
    ProviderTools tools;
    if (provider == "local") return tools;
#ifdef _WIN32
    if (provider == "gemini") return {false, {}};
#endif
    auto require = [&](const std::string &tool) {
        if (cache) {
            auto [it, inserted] = cache->try_emplace(tool);
            if (inserted) it->second = executable(tool, provider);
            if (it->second) return;
        } else if (executable(tool, provider)) {
            return;
        }
        tools.missing.push_back(tool);
    };
    // Don't cache custom launchers or disclose their paths in an inventory.
    if (bin.empty()) require(providers.at(provider).executable);
    else if (!executable(bin, provider)) tools.missing.emplace_back("--bin");
    if (provider == "claude") require("git");
    if (provider == "gemini") require("tmux");
    return tools;
}

namespace {
void doctor(bool machine) {
    json report = json::array();
    for (const auto &[name, p] : providers) {
        const auto tools = provider_tools(name);
        if (machine) {
            report.push_back({{"provider", name},
                              {"mode", p.mode},
                              {"installed", tools.installed()},
                              {"supported", tools.supported},
                              {"missing", tools.missing},
                              {"workspace_required", p.workspace},
                              {"cli", p.executable}});
        } else {
            const char *state = !tools.supported ? "unsupported"
                                : tools.installed() ? "installed" : "missing";
            std::cout << name << '\t' << p.mode << '\t' << state;
            for (const auto &tool : tools.missing) std::cout << '\t' << tool;
            std::cout << '\n';
        }
    }
    if (machine)
        std::cout << report.dump() << '\n';
    else
        std::cout << "Local executable check only. No login, quota or VM checks.\n";
}

int number(const std::string &s, int lo, int hi) {
    unsigned v = 0;
    auto [end, ec] = std::from_chars(s.data(), s.data() + s.size(), v);
    if (ec != std::errc{} || end != s.data() + s.size() || v < static_cast<unsigned>(lo) ||
        v > static_cast<unsigned>(hi))
        throw Error("numeric option outside allowed range");
    return static_cast<int>(v);
}

struct Request {
    Job job;
    std::string cache_spec;
    bool dry = false, machine = false, compact = false, strict = false, check_git = false;
};

// Read once before submit detaches. Probe one extra byte to distinguish
// a full input from an oversized one without allocating the full limit.
std::string read_input(const std::string &path, size_t limit, const char *error) {
    if (path != "-") return read_file(path, limit);
    std::string data;
    std::array<char, 8192> buffer;
    for (;;) {
        const auto remaining = limit - data.size();
        const auto count = std::min(buffer.size(), remaining + 1);
#ifdef _WIN32
        std::cin.read(buffer.data(), static_cast<std::streamsize>(count));
        const auto got = static_cast<size_t>(std::cin.gcount());
        if (std::cin.bad() || got > remaining || (!std::cin && !std::cin.eof()))
            throw Error(error);
        data.append(buffer.data(), got);
        if (std::cin.eof()) return data;
#else
        // std::cin reports a failed read as end of input.
        const auto n = ::read(STDIN_FILENO, buffer.data(), count);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pollfd wait{STDIN_FILENO, POLLIN, 0};
            ::poll(&wait, 1, -1);
            continue;
        }
        if (n < 0 || static_cast<size_t>(n) > remaining) throw Error(error);
        if (n == 0) return data;
        data.append(buffer.data(), static_cast<size_t>(n));
#endif
    }
}

constexpr size_t stdin_limit = 1024 * 1024;

std::string read_stdin_body(const std::string &path, size_t limit = stdin_limit) {
    const auto error = limit < stdin_limit ? "invalid batch input or more than 4 MiB total for --stdin"
                                           : "invalid --stdin input or more than 1 MiB";
    try {
        return read_input(path, limit, error);
    } catch (const fs::filesystem_error &) {
        throw Error(error); // File errors include the private input path.
    }
}

struct BatchCache {
    // Weak ownership avoids retaining scripts that exceeded the snapshot cache.
    std::set<std::weak_ptr<const std::string>, std::owner_less<>> validated;
    struct Input {
        Script bytes;
        bool relative;
    };
    std::map<std::string, Input> inputs;
    std::map<std::string, Job> profiles;
    size_t remaining = 4 * stdin_limit;
    CommandPreview commands;
    // Preflight fixes the bytes of every path before dispatch. Reuse one
    // exact selection, including its order, without retaining every frame.
    struct Selection {
        Args paths;
        Script list;
        FileInput input{};
    } selection;

    // Resolve each named profile once during serial planning. Workers must not
    // switch targets if an earlier row rewrites the profile before dispatch.
    Job profile(const std::string &name, bool preflight) {
        if (preflight) {
            if (auto it = profiles.find(name); it != profiles.end()) return it->second;
            return profiles.emplace(name, load_profile(name)).first->second;
        }
        auto job = load_profile(name);
        const auto &saved = profiles.at(name);
        if (job.provider != saved.provider || job.workspace != saved.workspace || job.bin != saved.bin ||
            job.cwd != saved.cwd || job.timeout != saved.timeout || job.tail != saved.tail)
            throw Error("profile changed after batch preflight");
        return job;
    }

    // Only serial preflight reads files. Workers share those exact bytes even
    // if another job rewrites a file. Never spill binary input to batch storage.
    Script input(const std::string &path, bool preflight, bool relative = false) {
        if (path == "-") throw Error("batch requires a file for --stdin (use ./- for a file named -)");
        if (!preflight) return inputs.at(path).bytes;
        if (auto it = inputs.find(path); it != inputs.end()) {
            auto &saved = it->second;
            // An earlier --stdin may have read through a symlinked directory.
            if (relative && !saved.relative) {
                if (read_relative_file(path, saved.bytes->size()) != *saved.bytes)
                    throw Error("input changed during batch preflight");
                saved.relative = true;
            }
            return saved.bytes;
        }
        const auto limit = std::min(remaining, stdin_limit);
        auto bytes = relative ? read_relative_file(path, limit) : read_stdin_body(path, limit);
        remaining -= bytes.size();
        if (bytes.capacity() > bytes.size() + 64) bytes.shrink_to_fit();
        auto body = std::make_shared<const std::string>(std::move(bytes));
        inputs.emplace(path, Input{body, relative});
        return body;
    }
};

// Only accept a named remote, a case-stable key and one directory in the checkout.
// In particular an inline rclone backend, option or absolute path cannot be a target.
void check_cache(const std::string &spec) {
    constexpr std::string_view lower = "abcdefghijklmnopqrstuvwxyz0123456789";
    constexpr std::string_view alnum = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    auto valid = [](std::string_view part, std::string_view chars) {
        return !part.empty() && part.size() <= 128 && chars.find(part.front()) != chars.npos &&
               std::all_of(part.begin(), part.end(), [chars](char c) {
                   return chars.find(c) != chars.npos || c == '-' || c == '_' || c == '.';
               });
    };
    const std::string_view value(spec);
    const auto a = value.find(':'), b = value.rfind(':');
    if (a == b || !valid(value.substr(0, a), alnum) ||
        !valid(value.substr(a + 1, b - a - 1), lower) || !valid(value.substr(b + 1), alnum))
        throw Error("expected --cache REMOTE:lowercase-key:DIR with a single directory name");
}

Request parse(const Args &args, std::string_view action, json *preflight = nullptr,
              Script body = {}, BatchCache *cache = nullptr) {
    Request r;
    Args files, vars;
    std::map<std::string, std::string> options;
    static const std::set<std::string> allowed{
        "--account",  "--env",       "--capture", "--profile", "--provider", "--workspace",
        "--timeout",  "--tail",      "--script",  "--python",  "--cwd",      "--stdin",
        "--wait-slot", "--file",      "--files0-from", "--cache", "--pass-env"};
    auto it = args.begin();
    for (; it != args.end() && *it != "--"; ++it) {
        auto key = *it == "-w" ? "--workspace" : *it;
        if (key == "--dry-run") {
            r.dry = true;
            continue;
        }
        if (key == "--json") {
            r.machine = true;
            continue;
        }
        if (key == "--brief" && action == "run" && !r.compact) {
            r.compact = true;
            continue;
        }
        if (key == "--require-complete" && action == "run" && !r.strict) {
            r.strict = true;
            continue;
        }
        if (key == "--check-git" && action != "batch" && !r.check_git) {
            r.check_git = true;
            continue;
        }
        if (!allowed.contains(key)) throw Error("unknown option or missing -- before program");
        // A missing value must never turn a dry run into a live dispatch.
        if (++it == args.end() || it->empty() || *it == "--" || *it == "--dry-run" ||
            *it == "--check" || *it == "--require-complete" || *it == "--check-git" || (action == "run" && *it == "--brief") ||
            options.contains(key))
            throw Error("missing or duplicate option value");
        if (key == "--file") files.push_back(*it);
        else if (key == "--pass-env") vars.push_back(*it);
        else options[key] = *it;
    }
    if (r.strict && (r.compact || r.dry || r.machine))
        throw Error("run --require-complete cannot be combined with --brief, --dry-run or --json");
    if (r.compact && (r.dry || r.machine))
        throw Error("run --brief cannot be combined with --dry-run or --json");
    const auto selection = options.find("--files0-from");
    const bool staging = !files.empty() || selection != options.end();
    if (staging && (options.contains("--stdin") || options.contains("--script") || options.contains("--python")))
        throw Error("use --file or --files0-from with -- PROGRAM, without --stdin, --script or --python");
    if (options.contains("--python") && options.contains("--script"))
        throw Error("choose --python or --script");
    auto &j = r.job;
    if (options.contains("--account")) {
        if (options.contains("--profile") || options.contains("--provider") ||
            options.contains("--workspace"))
            throw Error("an account already selects its provider and workspace");
        j = load_account(options.at("--account"), preflight);
    } else if (options.contains("--profile")) {
        if (options.contains("--provider")) throw Error("choose a profile or a provider");
        const auto &name = options.at("--profile");
        j = cache ? cache->profile(name, preflight != nullptr) : load_profile(name);
    } else {
        j.provider = options.contains("--provider") ? options.at("--provider") : "codex";
        if (j.provider == "codex-agent" || j.provider == "claude" || j.provider == "grok") j.tail = 512;
    }
    if (!providers.contains(j.provider)) throw Error("unknown provider");
    const auto &p = providers.at(j.provider);
    if (j.bin.empty()) j.bin = p.executable;
    if (options.contains("--workspace")) j.workspace = options.at("--workspace");
    if (p.workspace != !j.workspace.empty())
        throw Error(p.workspace ? "provider requires -w WORKSPACE"
                                : "provider does not take a workspace");
    if (j.workspace.size() > 255 || j.workspace.find_first_of("\r\n\t\033") != std::string::npos)
        throw Error("invalid workspace");
    if (options.contains("--env")) {
        if (!j.env.empty() && options.at("--env") != j.env)
            throw Error("account already selects the environment");
        j.env = options.at("--env");
        check_environment(j);
    }
    if (options.contains("--capture")) {
        if ((j.provider != "codex" && j.provider != "ssh") || options.contains("--tail"))
            throw Error("--capture is for SSH or codex only and cannot be combined with --tail");
        j.capture = true;
        j.tail = number(options.at("--capture"), 0, 1048576);
    }
    if (options.contains("--cache")) {
        bool supported = j.provider == "ssh" || j.provider == "codex";
#ifndef _WIN32
        supported |= j.provider == "local";
#endif
        if (!supported || staging || options.contains("--python") || options.contains("--script"))
            throw Error("--cache requires -- PROGRAM on SSH, Codex SSH or Unix local without --file inputs");
        r.cache_spec = options.at("--cache");
        check_cache(r.cache_spec);
    }
    if (options.contains("--cwd")) j.cwd = options.at("--cwd");
    if (options.contains("--wait-slot")) {
        if (j.account.empty()) throw Error("--wait-slot requires --account");
        j.wait_slot = number(options.at("--wait-slot"), 0, 86400);
    }
    if (options.contains("--timeout")) j.timeout = number(options.at("--timeout"), 1, 86400);
    else if (j.provider == "raft" && j.profile.empty()) j.timeout = raft_timeout;
    if (options.contains("--tail")) j.tail = number(options.at("--tail"), 0, 1048576);
    for (const auto &spec : vars) add_variable(j, spec);
    if (r.check_git) {
        if (staging || j.provider == "local" || j.provider == "claude")
            throw Error("--check-git compares a remote checkout and excludes --file, local and claude");
        if ((j.capture || receipt_provider(j.provider)) && j.tail < 128)
            throw Error("--check-git needs at least 128 bytes of captured output");
        read_local_git(j);
    }
    j.python_script = options.contains("--python");
    if (j.python_script || options.contains("--script"))
        j.script = options.at(j.python_script ? "--python" : "--script");
    const auto input = options.find("--stdin");
    if (input != options.end() && input->second == "-" && j.script == "-")
        throw Error("cannot read both script and --stdin data from stdin");
    if (!j.script.empty()) {
        const size_t limit = j.provider == "dock" ? 96 * 1024 : 1024 * 1024;
        if (body) {
            // A previous row may have used a provider with a larger limit.
            if (body->size() > limit) throw Error("invalid or oversized script");
            j.script_body = std::move(body);
        } else {
            auto bytes = read_input(j.script, limit, "invalid or oversized script");
            if (j.script == "-" && bytes.empty()) throw Error("empty script on stdin");
            if (bytes.find('\0') != bytes.npos) throw Error("NUL in script");
            j.script_body = std::make_shared<const std::string>(std::move(bytes));
        }
    }
    if (it != args.end()) j.argv.assign(it + 1, args.end());
    if (j.provider == "codex-agent" || j.provider == "grok") {
        // Reject invalid text before creating a job or contacting the provider.
        try {
            if (j.script_body && (!cache || !cache->validated.contains(j.script_body))) {
                const auto &bytes = *j.script_body;
                if (std::any_of(bytes.begin(), bytes.end(), [](unsigned char c) { return c >= 128; }))
                    (void)json(bytes).dump();
                if (cache && preflight) cache->validated.insert(j.script_body);
            }
            (void)json(j.argv).dump();
        } catch (const json::type_error&) {
            throw Error(std::string(j.provider == "grok" ? "Grok" : "Codex") +
                        " agent scripts and arguments require UTF-8 text");
        }
    }
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        throw Error("expected -- PROGRAM [ARG ...], --script FILE or --python FILE");
    const bool preview = r.dry || preflight;
    const auto limit = command_limit(j.provider);
    if (staging) {
        Script names;
        if (selection != options.end()) {
            const auto &path = selection->second;
            if (cache && path == "-") throw Error("batch requires a named file for --files0-from");
            try {
                names = cache ? cache->input(path, preflight != nullptr)
                              : std::make_shared<const std::string>(read_stdin_body(path));
            } catch (const std::exception &) {
                throw Error("cannot read --files0-from list (1 MiB limit, 4 MiB across batch inputs)");
            }
        }
        const auto load = [&](const std::string &path) -> Script {
            if (cache) return cache->input(path, preflight != nullptr, true);
            return std::make_shared<const std::string>(read_relative_file(path, stdin_limit));
        };
        const bool validate_only = preview && !limit.bytes;
        const auto *previous = cache ? &cache->selection : nullptr;
        if (previous && previous->list == names && previous->paths == files &&
            (validate_only || previous->input.body)) {
            j.files = previous->input.count;
            if (!validate_only) j.stdin_body = previous->input.body;
        } else {
            auto staged = file_input(files, names, stdin_limit, validate_only, load);
            if (cache && preflight) cache->selection = {std::move(files), names, staged};
            j.files = staged.count;
            j.stdin_body = std::move(staged.body);
        }
    } else if (input != options.end()) {
        const auto &path = input->second;
        if (cache)
            j.stdin_body = cache->input(path, preflight != nullptr);
        else
            j.stdin_body = std::make_shared<const std::string>(read_stdin_body(path));
    }
    if (preview && limit.bytes) {
        // The wrapper contains the job ID as a fixed-width hex literal. Measure
        // the real encoding without allocating an ID or changing the user's argv.
        Job probe = j;
        probe.id.assign(16, '0');
        if (probe.files) file_command(probe);
        j.prepared_command = remote_command(probe, cache ? &cache->commands : nullptr);
        if (j.prepared_command.size() >= limit.bytes) throw Error(limit.message);
    }
    return r;
}

#ifndef _WIN32
fs::path state_root() {
    auto path = env("STRATO_STATE");
    if (path.empty()) {
        auto base = env("XDG_STATE_HOME");
        if (base.empty()) {
            if (env("HOME").empty()) throw Error("set STRATO_STATE or HOME");
            base = env("HOME") + "/.local/state";
        }
        path = base + "/stratopass";
    }
    return fs::absolute(path);
}

void private_dir(const fs::path &dir, bool create = false) {
    struct stat s{};
    int rc = ::lstat(dir.c_str(), &s);
    if (rc < 0 && create && errno == ENOENT) {
        create_private_directory(dir, true);
        rc = ::lstat(dir.c_str(), &s);
    }
    if (rc || !S_ISDIR(s.st_mode) || s.st_uid != ::geteuid() || (s.st_mode & 0077))
        throw Error("missing or unsafe state directory (must be owned by you and mode 0700)");
}

#endif
fs::path job_root(bool create = true) {
    const auto root = state_root();
    private_dir(root, create);
    private_dir(root / "jobs", create);
    return root / "jobs";
}

bool valid_id(const std::string &id) {
    return id.size() == 16 && id.find_first_not_of("0123456789abcdef") == id.npos;
}

std::string random_id() {
    std::array<unsigned char, 8> bytes{};
#ifdef _WIN32
    if (BCryptGenRandom(nullptr, bytes.data(), static_cast<ULONG>(bytes.size()),
                        BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0)
        throw Error("cannot generate job ID");
#elif defined(__APPLE__)
    ::arc4random_buf(bytes.data(), bytes.size());
#else
    if (::getrandom(bytes.data(), bytes.size(), 0) != static_cast<ssize_t>(bytes.size()))
        throw Error("cannot generate job ID");
#endif
    constexpr char hex[] = "0123456789abcdef";
    std::string id;
    for (auto b : bytes) {
        id += hex[b >> 4];
        id += hex[b & 15];
    }
    return id;
}

bool active(const json &m) {
    const auto *s = m.at("state").get_ptr<const std::string *>();
    // Never overwrite a contradictory saved exit during abandoned-worker recovery.
    const auto code = m.find("exit");
    return s && active_state(*s) && (code == m.end() || code->is_null());
}

json metadata(const fs::path &dir, std::string &input) {
    // read_file appends to its input. Reuse the allocation, never the bytes.
    input.clear();
    input = read_file(dir / "meta.json", 65536, std::move(input));
    auto m = json::parse(input);
    if (m.at("id") != dir.filename().string()) throw Error("job ID mismatch");
    return m;
}

json metadata(const fs::path &dir) {
    std::string input;
    return metadata(dir, input);
}

void persist(const fs::path &dir, const json &m) {
    atomic_write(dir / "meta.json", m.dump() + "\n");
}

// A reader can temporarily prevent deletion on Windows. Try every staged
// file and preserve the job outcome while cleanup is pending.
bool remove_staged_inputs(const fs::path &dir) {
    std::error_code ec;
    fs::remove(dir / "script", ec);
    bool clean = !ec;
#ifdef _WIN32
    for (const auto *name : {"request", "stdin"}) {
        fs::remove(dir / name, ec);
        if (ec) clean = false;
    }
#endif
    return clean;
}

void finish(const fs::path &dir, json &m, const Outcome &o) {
    m["state"] = o.state;
    m["exit"] = o.code ? json(*o.code) : json(nullptr);
    m["finished_ms"] = now();
    if (!o.message.empty())
        m["message"] = o.message;
    else
        m.erase("message");
    if (!remove_staged_inputs(dir)) m["input_cleanup_pending"] = true;
    if (m.at("provider") == "claude") {
        std::error_code ignored;
        // A killed worker misses the workspace destructor. Only remove a
        // workspace we created exclusively, under this job's worker lock.
        const auto marker = dir / "claude.owner";
        if (fs::is_regular_file(fs::symlink_status(marker, ignored))) {
            try {
                if (read_file(marker, 64) == dir.filename().string()) {
                    fs::remove_all(dir / "claude-work", ignored);
#ifndef _WIN32
                    clear_abandoned_claude(dir);
#endif
                    if (!ignored) fs::remove(marker, ignored);
                }
            } catch (const std::exception &) {
                // Never lose the outcome because cleanup failed.
            }
        }
    }
    // Publish the counts and exit together, after both stream files are complete.
    if (o.receipt) {
        m["stdout_dropped"] = o.receipt->out_dropped;
        m["stderr_dropped"] = o.receipt->err_dropped;
        if (!o.receipt->logs_sha256.empty()) m["logs_sha256"] = o.receipt->logs_sha256;
    }
    persist(dir, m);
}

enum class HistoryView { full, health };

// A lock covers the entire lifetime of a worker, including the fork handoff.
// Death between submission and acknowledgement must never trigger a replay.
json inspect(const fs::path &dir, std::string &input, [[maybe_unused]] bool wait = false,
             HistoryView view = HistoryView::full, const JobFilter &include = {}) {
    private_dir(dir);
    auto m = metadata(dir, input);
    // Exclude unrelated jobs before locking, recovering a worker or removing input.
    if (include && !include(m)) return nullptr;
    // Health counts an otherwise readable record with no state as unknown.
    // Do not repair the record or treat it as an abandoned worker.
    if (view == HistoryView::health && !m.contains("state")) return m;
    if (active(m) || m.value("input_cleanup_pending", false)) {
        Lock lock(dir / "worker.lock");
#ifndef _WIN32
        // The worker holds this lock through its final atomic metadata update.
        // Sleep in the kernel until completion or death, without polling the disk.
        if (wait) lock.wait();
#endif
        if (lock.held) {
            m = metadata(dir, input);
            if (include && !include(m)) return nullptr;
            if (view == HistoryView::health && !m.contains("state")) return m;
            if (active(m)) {
                if (m.at("provider") == "claude" && m.at("state") != "queued")
                    finish(dir, m, unconfirmed_claude(dir.filename().string(), "Claude worker stopped."));
                else
                    finish(dir, m, {"unknown", {}, "worker stopped; verify before retrying"});
            } else if (m.value("input_cleanup_pending", false) && remove_staged_inputs(dir)) {
                m.erase("input_cleanup_pending");
                persist(dir, m);
            }
        }
    }
    return m;
}

template<bool compact>
void keep_summary_fields(json &row) {
    // Keep just the sort key and displayed fields while accumulating rows.
    for (auto it = row.begin(); it != row.end();) {
        const auto &key = it.key();
        if (key == "created_ms" || key == "id" || key == "state" || key == "provider" ||
            key == "exit" || (compact ? key == "stdout_dropped" || key == "stderr_dropped"
                                      : key == "remote_id"))
            ++it;
        else
            it = row.erase(it);
    }
}

template<HistoryView view>
void scan_matching(const JobFilter &include, const JobVisitor &visit) {
    std::string input;
    for (const auto &item : fs::directory_iterator(job_root())) {
        if (!valid_id(item.path().filename().string())) continue;
        json row;
        try {
            row = inspect(item.path(), input, false, view, include);
            if (row.is_null()) continue;
        } catch (const std::exception &) {
            continue;
        } // incomplete or unsafe entry
        visit(std::move(row));
    }
}

void scan_locked(const LockedJobVisitor &visit) {
    std::string input;
    for (const auto &item : fs::directory_iterator(job_root())) {
        const auto &dir = item.path();
        if (!valid_id(dir.filename().string())) continue;
        std::unique_ptr<Lock> guard;
        json row;
        try {
            private_dir(dir);
            if (!fs::is_regular_file(fs::symlink_status(dir / "worker.lock")) ||
                !fs::is_regular_file(fs::symlink_status(dir / "meta.json")))
                continue;
            guard = std::make_unique<Lock>(dir / "worker.lock");
            if (!guard->held) continue;
            row = metadata(dir, input);
        } catch (const std::exception &) {
            continue;
        }
        visit(dir, std::move(row));
    }
}

#ifndef _WIN32
struct LogStream {
    int fd = -1, dest = -1;
    off_t left = 0;
    LogStream() = default;
    LogStream(const LogStream &) = delete;
    LogStream &operator=(const LogStream &) = delete;
    ~LogStream() { if (fd >= 0) ::close(fd); }

    [[nodiscard]] bool open(const fs::path &path, int destination, int tail, bool strict) {
        dest = destination;
        fd = ::open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
        if (fd < 0 && !strict && errno == ENOENT) return true;
        if (fd < 0) throw Error("cannot open job log");
        struct stat info{};
        if (::fstat(fd, &info) || !S_ISREG(info.st_mode)) throw Error("cannot open job log");
        for (int sink : {STDERR_FILENO, STDOUT_FILENO}) {
            struct stat target{};
            if (!::fstat(sink, &target) && info.st_dev == target.st_dev && info.st_ino == target.st_ino)
                return false;
        }
        left = info.st_size;
        if (tail >= 0 && left > tail) {
            if (::lseek(fd, left - tail, SEEK_SET) < 0) throw Error("cannot seek job log");
            left = tail;
        }
        return true;
    }

    size_t read(char *data, size_t size) const {
        ssize_t n;
        do {
            n = ::read(fd, data, size);
        } while (n < 0 && errno == EINTR);
        if (n < 0) throw Error("cannot read job log");
        return static_cast<size_t>(n);
    }

    void write(std::string_view bytes) const {
        while (!bytes.empty()) {
            const auto sent = ::write(dest, bytes.data(), bytes.size());
            if (sent < 0 && errno == EINTR) continue;
            if (sent <= 0) throw Error("cannot write job output");
            bytes.remove_prefix(static_cast<size_t>(sent));
        }
    }
};

#endif

void copy_log(LogStream &log, const auto &write) {
    std::array<char, 65536> buffer;
    while (log.left > 0) {
        const auto count = std::min<std::uint64_t>(log.left, buffer.size());
        const auto n = log.read(buffer.data(), static_cast<size_t>(count));
        if (!n) throw Error("job log shortened during replay");
        log.left -= n;
        write(std::string_view(buffer.data(), n));
    }
}

void replay_logs(LogStream &out, LogStream &err, const json &job, bool strict, const fs::path &destination) {
    const auto checksum = job.find("logs_sha256");
    const bool checked = strict && checksum != job.end();
    if (checked && (static_cast<std::uint64_t>(out.left) > 1048576 ||
                    static_cast<std::uint64_t>(err.left) > 1048576))
        throw Error("invalid saved log length");
    const auto verify = [&](const std::string &output, const std::string &diagnostic) {
        const auto expected = logs_digest(job.at("id").get_ref<const std::string &>(),
                                          job.at("exit").get<int>(), output, diagnostic);
        if (*checksum != expected) throw Error("saved job logs do not match the verified result");
    };
    if (!destination.empty()) {
        if (job.at("state") != "done") throw Error("saving stdout requires a successful job");
        // Do not copy a large log over a known collision. Publication also
        // refuses a competing creator or a dangling link.
        std::error_code ec;
        if (fs::symlink_status(destination, ec).type() != fs::file_type::not_found)
            throw Error("output path already exists or is inaccessible");
        // Keep the final name absent until both streams pass. The private
        // file holds the bytes we checked, so we never reread a mutable log.
        Download output(destination);
        if (checked) {
            StreamDigest data, diagnostic;
            copy_log(out, [&](std::string_view part) {
                data.update(part);
                output.write(part);
            });
            copy_log(err, [&](std::string_view part) { diagnostic.update(part); });
            verify(data.finish(), diagnostic.finish());
        } else {
            copy_log(out, [&](std::string_view part) { output.write(part); });
        }
        output.publish();
        return;
    }
    if (!checked) {
        copy_log(out, [&](std::string_view part) { out.write(part); });
        copy_log(err, [&](std::string_view part) { err.write(part); });
        return;
    }
    // A terminal cannot retract bytes. Check both snapshots before printing.
    auto snapshot = [](LogStream &log) {
        std::string bytes;
        bytes.reserve(static_cast<size_t>(log.left));
        copy_log(log, [&](std::string_view part) { bytes.append(part); });
        return bytes;
    };
    const auto output = snapshot(out);
    const auto diagnostic = snapshot(err);
    verify(sha256(output), sha256(diagnostic));
    out.write(output);
    err.write(diagnostic);
}

int job_exit(const json &m) {
    if (m.at("exit").is_number()) return m.at("exit").get<int>();
    return m.at("state") == "cancelled" ? 130 : 125;
}

json read_job(const fs::path &dir, bool wait) {
    std::string input;
    auto m = inspect(dir, input, wait);
#ifdef _WIN32
    // Windows workers own an exclusive file handle rather than a blocking flock.
    if (wait) {
        auto delay = 25ms;
        while (active(m)) {
            std::this_thread::sleep_for(delay);
            auto next = inspect(dir, input);
            delay = next.at("state") == m.at("state") ? std::min(delay * 2, 1000ms) : 50ms;
            m = std::move(next);
        }
    }
#endif
    return m;
}

std::string brief_summary(const json &m) {
    std::ostringstream text;
    text << m.at("id").get_ref<const std::string &>() << '\t';
    write_brief(text, m, true); // Older history records can omit a null exit.
    return text.str();
}

int list_jobs(const Args &args) {
    std::string_view account, provider, state;
    bool machine = false, compact = false, truncated = false;
    int limit = 0;
    for (size_t i = 0; i < args.size(); ++i) {
        const auto &key = args[i];
        if (key == "--json" && !machine && !compact) {
            machine = true;
        } else if (key == "--brief" && !machine && !compact) {
            compact = true;
        } else if (key == "--account" && account.empty() && i + 1 < args.size()) {
            check_account_name(args[++i]);
            account = args[i];
        } else if (key == "--provider" && provider.empty() && i + 1 < args.size()) {
            provider = args[++i];
            if (!known_provider(provider)) throw Error("unknown provider");
        } else if (key == "--state" && state.empty() && i + 1 < args.size()) {
            state = args[++i];
            if (!active_state(state) && state != "done" && state != "failed" && state != "unknown" &&
                state != "awaiting_receipt" && state != "cancelled" && state != "blocked")
                throw Error("unknown job state");
        } else if (key == "--truncated" && !truncated) {
            truncated = true;
        } else if (key == "--limit" && !limit && i + 1 < args.size()) {
            limit = number(args[++i], 1, 100000);
        } else {
            throw Error("expected list [--provider NAME] [--account NAME] [--state STATE] "
                        "[--truncated] [--limit N] [--brief|--json]");
        }
    }

    // Match the recorded provider, account and drops before recovery or cleanup.
    // An abandoned worker can change state during inspection, so apply the
    // state filter afterwards and the count limit last.
    const auto selected = [&](const json &m) {
        const auto *value = m.at("state").get_ptr<const std::string *>();
        return value && *value == state;
    };
    JobFilter include;
    if (!provider.empty() || !account.empty() || !state.empty() || truncated) {
        include = [&](const json &m) {
            if (!matches_target(m, account, provider)) return false;
            if (truncated && !output_truncated(m)) return false;
            return state.empty() || selected(m) || active(m);
        };
    }
    const ScanJobs scan = [&](const JobVisitor &visit) {
        if (state.empty()) return scan_matching<HistoryView::full>(include, visit);
        scan_matching<HistoryView::full>(include, [&](json m) {
            if (selected(m)) visit(std::move(m));
        });
    };
    const auto render = compact ? brief_summary : job_summary;
    if (!limit) {
        write_history(scan, machine, std::cout, render);
        return 0;
    }
    const auto project = compact ? keep_summary_fields<true> : keep_summary_fields<false>;
    const auto rows = latest(scan, limit, machine ? nullptr : project);
    if (machine)
        std::cout << rows << '\n';
    else
        for (const auto &row : rows) std::cout << render(row);
    return 0;
}

int brief_many(const Args &ids, bool wait) {
    if (ids.empty() || ids.size() > 256) throw Error("expected 1 to 256 job IDs");
    std::set<std::string> seen;
    for (const auto &id : ids)
        if (!valid_id(id) || !seen.insert(id).second) throw Error("invalid or duplicate job ID");

    struct Row {
        std::string line;
        int code;
        bool running;
    };
    auto format = [](const json &m) {
        std::ostringstream line;
        write_brief(line, m);
        return Row{line.str(), job_exit(m), active(m)};
    };
    // Validate every record before waiting. Keep only the bounded printable fields.
    const auto root = job_root(false);
    std::vector<Row> rows;
    rows.reserve(ids.size());
    for (const auto &id : ids) {
        const auto dir = root / id;
        rows.push_back(format(read_job(dir, false)));
    }

    int code = 0;
    std::ostringstream output;
    for (size_t i = 0; i < ids.size(); ++i) {
        auto &row = rows[i];
        if (wait && row.running) row = format(read_job(root / ids[i], true));
        output << row.line;
        if (wait && !code) code = row.code;
    }
    std::cout << output.str();
    return code;
}

std::string job_message(const json &m) {
    auto message = m.value("message", "");
    if (m.at("state") == "unknown" && valid_outcome(m)) {
        if (const auto signal = gemini_client_signal(m))
            return "Local Gemini client stopped on signal " + std::to_string(signal) + ". " + message;
    }
    return message;
}

void check_capture(const json &m) {
    const auto &provider = m.at("provider").get_ref<const std::string &>();
    if (!known_provider(provider)) throw Error("invalid or changed job metadata");
    const bool required = m.value("capture", false) || receipt_provider(provider);
    const auto dropped = [&](const char *key) {
        const auto field = m.find(key);
        if (field == m.end() && !required) return std::uint64_t{0};
        if (field == m.end() || !field->is_number_unsigned()) throw Error("complete job output unavailable");
        return field->get<std::uint64_t>();
    };
    const auto out = dropped("stdout_dropped"), err = dropped("stderr_dropped");
    if (out || err)
        throw Error("complete job output unavailable (dropped " + std::to_string(out) +
                    " stdout bytes and " + std::to_string(err) + " stderr bytes)");
}

void load_git_check(Job &j, const json &m) {
    if (const auto check = m.find("git_check"); check != m.end()) {
        j.git_commit = check->at("commit").get<std::string>();
        j.git_changes = check->at("changes").get<size_t>();
    }
}

void record_git_check(const Job &j, json &m, const Outcome &o) {
    if (j.git_commit.empty() || (o.state != "done" && o.state != "failed")) return;
    const auto remote = o.receipt ? o.receipt->git_commit : take_git_commit(j.dir / "stderr");
    auto &check = m["git_check"];
    if (!remote.empty()) check["remote_commit"] = remote;
    if (auto warning = git_warning(j, remote); !warning.empty()) check["warning"] = std::move(warning);
}

void show_warnings(const json &m) {
    // A Colab receipt carries no message of its own, so one here reports unconfirmed cleanup.
    if (m.contains("message") && m.contains("provider") && m.at("provider") == "colab" &&
        (m.at("state") == "done" || m.at("state") == "failed") && m.at("message").is_string())
        std::cerr << "stratopass: " << job_message(m) << '\n';
    const auto check = m.find("git_check");
    if (check == m.end() || !check->is_object()) return;
    const auto warning = check->find("warning");
    if (warning != check->end() && warning->is_string())
        std::cerr << "stratopass: warning: " << warning->get_ref<const std::string &>() << '\n';
}

int report(const fs::path &dir, const json &m, bool machine, const std::string &action = {},
           int tail = -1, bool strict = false, const fs::path &destination = {}) {
    const bool previous = !action.empty();
    const bool logs = action == "logs";
    if (previous && !logs && !valid_outcome(m)) {
        if (machine) {
            std::cout << m.dump() << '\n';
            return 125;
        }
        throw Error("invalid job metadata");
    }
    if (!machine && !logs) show_warnings(m);
    if (strict && m.at("state") != "done" && m.at("state") != "failed")
        throw Error("complete job output unavailable (" + m.at("state").get<std::string>() + ")");
    if (machine)
        std::cout << m.dump() << '\n';
    else {
        // Receipt streams are replaced separately. Only the final metadata
        // write publishes both, even after an interrupted collection.
        const bool unpublished = m.at("state") != "done" && m.at("state") != "failed" &&
                                 receipt_provider(m.value("provider", ""));
        if (!unpublished && (logs || m.at("exit").is_number())) {
            std::unique_ptr<Lock> replay_lock;
            if (previous && (strict || m.at("state") == "done")) {
                // A worker can publish "done" before releasing the lock shared
                // with prune. Only wait promises to wait through that handoff.
                const bool wait = action == "wait";
                auto delay = 10ms;
                for (int retries = 10;;) {
                    replay_lock = std::make_unique<Lock>(dir / "worker.lock");
#ifndef _WIN32
                    if (wait) replay_lock->wait();
#endif
                    if (replay_lock->held) break;
                    if (!wait && retries-- == 0) throw Error("job logs busy; retry result");
                    std::this_thread::sleep_for(delay);
                    if (wait) delay = std::min(delay * 2, 1000ms);
                }
                const auto saved = metadata(dir);
                if (saved.value("logs_pruned", false)) throw Error("job logs were pruned");
                if (strict && saved != m) throw Error("invalid or changed job metadata");
            }
            // A synchronous run still holds its own worker lock here.
            if (strict) check_capture(m);
            // Snapshot both lengths and pin both files before emitting bytes.
            // A slow consumer should not block pruning of a finished job.
            LogStream out, err;
            // Diagnostics could also append to a saved stream when stderr aliases it.
            if (!out.open(dir / "stdout", STDOUT_FILENO, tail, strict) ||
                !err.open(dir / "stderr", STDERR_FILENO, tail, strict))
                return 125;
            const bool recheck = previous && logs && !replay_lock;
            replay_lock.reset();
            replay_logs(out, err, m, strict, destination);
            if (recheck && metadata(dir).value("logs_pruned", false))
                throw Error("job logs were pruned");
        }
        if (!logs && !m.at("exit").is_number()) {
            std::cerr << m.at("id").get<std::string>() << " " << m.at("state").get<std::string>() << " "
                      << job_message(m) << '\n';
            if (m.contains("url")) std::cerr << m.at("url").get<std::string>() << '\n';
        }
    }
    return logs ? 0 : job_exit(m);
}

void work(Job &j, json &m, const CommandPreview *planned = nullptr) {
    auto save = [&](const json &patch) {
        m.merge_patch(patch);
        persist(j.dir, m);
    };
    Outcome o;
    std::unique_ptr<AccountSlot> slot;
    bool busy = false;
    const auto cancel = j.dir / "cancel";
    try {
        // A blocked command should never queue for an account or query its quota.
        const auto limit = command_limit(j.provider);
        if (limit.bytes && !fs::exists(cancel)) {
            // A miss updates only this worker's copy. Keep the shared plan read-only.
            if (planned) {
                auto local = *planned;
                j.prepared_command = remote_command(j, &local);
            } else {
                j.prepared_command = remote_command(j);
            }
            // These providers only need the encoded command after this point.
            j.script_body.reset();
            j.stdin_body.reset();
        }
        const bool oversized = limit.bytes && j.prepared_command.size() >= limit.bytes;
        if (!oversized && !j.account.empty() && !fs::exists(cancel)) {
            std::uint64_t waited = 0;
            try {
                slot = claim_account(j, &waited);
            } catch (const AccountBusy &) {
                busy = true;
            } catch (const std::exception &) {
                // An interrupted quota check cannot authorize dispatch.
            }
            if (j.wait_slot) m["slot_wait_ms"] = waited;
        }
        if (fs::exists(cancel))
            o = {"cancelled", 130, {}};
        else if (oversized) {
            m["command_bytes"] = j.prepared_command.size();
            if (j.wait_slot) m["slot_wait_ms"] = 0;
            o = {"blocked", {}, limit.message};
        } else if (busy)
            o = {"blocked", {}, "account slot busy"};
        else if (!j.account.empty() && !slot)
            o = {"blocked", {}, "account unavailable or changed; check stratopass accounts --brief"};
        else if (j.provider != "local" && !executable(j.bin, j.provider))
            o = {"blocked", {}, "provider executable is missing; run stratopass doctor"};
        else {
            m["started_ms"] = now();
            o = providers.at(j.provider).run(j, save);
        }
    } catch (const std::exception &) {
        o = m.at("state") == "queued" ? Outcome{"blocked", {}, "could not prepare job"}
                                      : Outcome{"unknown", {}, "transport error; check before retrying"};
    }
    try {
        record_git_check(j, m, o);
    } catch (const std::exception &) {
        // A failed comparison must not hide the outcome.
    }
    finish(j.dir, m, o);
}

#ifndef _WIN32
void detach(int worker_lock) {
    if (::setsid() < 0) throw Error("cannot detach worker");
    int fd = ::open("/dev/null", O_RDWR);
    if (fd < 0) throw Error("cannot open null device");
    for (int n = 0; n < 3; ++n)
        if (::dup2(fd, n) < 0) throw Error("cannot detach streams");
    if (fd > 2) ::close(fd);

    // The worker doesn't exec. Release the caller's pipes and locks now,
    // keeping the original worker.lock open across the entire job.
#if defined(__GLIBC__) && (__GLIBC__ > 2 || __GLIBC_MINOR__ >= 34)
    if ((worker_lock == 3 || ::close_range(3, worker_lock - 1, 0) == 0) &&
        ::close_range(worker_lock + 1U, ~0U, 0) == 0)
        return;
#endif
    // Older kernels may lack close_range. Snapshot only open descriptors
    // so closing them cannot disturb the directory iterator.
#ifdef __APPLE__
    constexpr auto descriptors = "/dev/fd";
#else
    constexpr auto descriptors = "/proc/self/fd";
#endif
    std::vector<int> inherited;
    for (const auto &entry : fs::directory_iterator(descriptors)) {
        const int n = std::stoi(entry.path().filename().string());
        if (n > STDERR_FILENO && n != worker_lock) inherited.push_back(n);
    }
    // The iterator has already closed its own descriptor.
    for (int n : inherited)
        if (::close(n) < 0 && errno != EBADF) throw Error("cannot close inherited descriptor");
}

#endif
#ifdef _WIN32
// The parent hands off the exclusive lock and only an opaque ID. The request
// is stored in the private job directory and consumed before any execution.
int worker(const Args &args) {
    if (args.size() != 2 || !valid_id(args[0])) throw Error("invalid worker handoff");
    uintptr_t n = 0;
    auto end = args[1].data() + args[1].size();
    auto result = std::from_chars(args[1].data(), end, n);
    if (result.ec != std::errc{} || result.ptr != end || !n) throw Error("missing worker lock");
    HANDLE handle = reinterpret_cast<HANDLE>(n);
    DWORD flags = 0;
    if (!GetHandleInformation(handle, &flags) || !(flags & HANDLE_FLAG_INHERIT) ||
        !SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0))
        throw Error("invalid worker lock");
    Job j;
    j.id = args[0];
    j.dir = job_root() / j.id;
    private_dir(j.dir);
    // Match volume and file identity, including when Windows supplies a short
    // path or a different spelling of the same local path to the worker.
    const auto actual = windows_host::inspect_handle(handle);
    // An attributes-only handle can match the file ID without owning a lock.
    char byte;
    DWORD count = 0;
    if (!ReadFile(handle, &byte, 1, &count, nullptr)) throw Error("unreadable worker lock");
    windows_host::Handle expected;
    expected.handle = ::CreateFileW((j.dir / "worker.lock").c_str(), 0,
                                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                                    OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    const auto info = windows_host::inspect_handle(expected.handle);
    if (actual.dwVolumeSerialNumber != info.dwVolumeSerialNumber ||
        actual.nFileIndexLow != info.nFileIndexLow || actual.nFileIndexHigh != info.nFileIndexHigh)
        throw Error("worker lock mismatch");
    auto m = metadata(j.dir);
    if (m.at("state") != "queued") throw Error("job already started");
    json request;
    try {
        request = json::parse(read_file(j.dir / "request", 1024 * 1024));
        if (!fs::remove(j.dir / "request")) throw Error("request unavailable");
        j.provider = m.at("provider");
        j.capture = m.value("capture", false);
        j.files = m.value("files", size_t{0});
        const auto &size = request.at("stdin_bytes");
        const auto &digest = request.at("stdin_sha256");
        if (!size.is_null() || !digest.is_null()) {
            auto bytes = read_file(j.dir / "stdin", stdin_limit);
            if (!size.is_number_unsigned() || size != bytes.size() ||
                digest.get_ref<const std::string &>() != sha256(bytes) || !fs::remove(j.dir / "stdin"))
                throw Error("invalid worker input");
            j.stdin_body = std::make_shared<const std::string>(std::move(bytes));
        }
    } catch (...) {
        finish(j.dir, m, {"blocked", {}, "could not load worker request"});
        return 125;
    }
    j.bin = request.at("bin");
    j.env = request.at("env");
    j.python_script = m.value("python_script", false);
    j.account = m.value("account", "");
    j.account_revision = request.at("revision");
    j.argv = request.at("argv").get<Args>();
    j.cwd = request.at("cwd");
    j.vars = request.value("vars", j.vars);
    load_git_check(j, m);
    j.workspace = request.at("workspace");
    j.timeout = m.at("timeout");
    j.wait_slot = m.value("wait_slot", 0);
    j.tail = m.at("tail");
    if (m.at("script") == true) j.script = (j.dir / "script").string();
    work(j, m);
    return 0;
}
#endif
int start(Request r, bool submit, json *result = nullptr, const CommandPreview *planned = nullptr) {
    auto &j = r.job;
    const auto &provider = providers.at(j.provider);
    json m = {{"provider", j.provider}, {"mode", provider.mode}, {"workspace", j.workspace},
              {"timeout", j.timeout},   {"tail", j.tail},        {"script", !j.script.empty()},
              {"argc", j.argv.size()},  {"state", "planned"},    {"exit", nullptr}};
    if (!j.account.empty()) m["account"] = j.account;
    if (j.wait_slot) m["wait_slot"] = j.wait_slot;
    if (j.capture) m["capture"] = true;
    if (!r.cache_spec.empty()) m["cache"] = true;
    if (j.python_script) m["python_script"] = true;
    if (j.files) m["files"] = j.files;
    if (!j.vars.empty()) m["env_vars"] = j.vars.size();
    if (!j.git_commit.empty()) m["git_check"] = {{"commit", j.git_commit}, {"changes", j.git_changes}};
    if (r.dry) {
        if (!j.prepared_command.empty()) m["command_bytes"] = j.prepared_command.size();
        if (result)
            *result = std::move(m);
        else {
#ifndef _WIN32
            std::signal(SIGPIPE, SIG_IGN);
#endif
            std::cout << m.dump(r.machine ? -1 : 2) << '\n';
            if (!std::cout.flush()) throw Error("cannot write job preview");
        }
        return 0;
    }
    if (j.files) file_command(j);
    if (!r.cache_spec.empty()) {
        // Isolated Python imports no code from the checkout. Preserve argv and stdin.
        j.argv.insert(j.argv.begin(), {"python3", "-I", "-S", "-c", drive_cache, r.cache_spec});
    }
    // Persist named SSH targets for reconciliation, never a free-form string.
    constexpr auto alias_chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if ((j.provider != "codex" && j.provider != "ssh") ||
        j.workspace.find_first_not_of(alias_chars) != std::string::npos ||
        j.workspace.find_first_of("_.-") == 0)
        m.erase("workspace");
    j.id = random_id();
    j.dir = job_root() / j.id;
    if (!create_private_directory(j.dir)) throw Error("cannot create job");
#ifdef _WIN32
    private_dir(j.dir);
#endif
    Lock owner(j.dir / "worker.lock");
    if (!owner.held) throw Error("new job already locked");
    m.update({{"id", j.id}, {"state", "queued"}, {"created_ms", now()}});
    // These synchronous paths have no account queue, worker handoff or on-disk input.
    // run_local saves "running" and run_ssh saves "submitting" before launching.
    const bool direct = !submit && j.account.empty() &&
                        ((j.provider == "local" && j.script.empty()) ||
                         j.provider == "ssh" || j.provider == "codex");
    if (!direct) persist(j.dir, m);
    auto deliver = [&](bool detached = false) {
        if (result) {
            *result = std::move(m);
            return job_exit(*result);
        }
#ifndef _WIN32
        // Only the exiting CLI changes SIGPIPE, after the worker or program
        // has started. A lost reader must not hide the local job ID.
        std::signal(SIGPIPE, SIG_IGN);
#endif
        try {
            int code = 0;
            if (detached) {
                std::cout << (r.machine ? m.dump() : j.id) << '\n';
            } else if (r.compact) {
                show_warnings(m);
                std::cout << brief_summary(m);
                code = job_exit(m);
            } else {
                code = report(j.dir, m, r.machine, {}, -1, r.strict);
            }
            if (!std::cout.flush()) throw Error("cannot write job output");
            return code;
        } catch (...) {
            std::cerr << "Do not resubmit. Check stratopass status " << j.id << " --json\n";
            throw;
        }
    };
    // A remote runner can consume the validated bytes directly. POSIX submit
    // inherits them at fork. A separate Windows worker needs a private file,
    // as does local execution where the interpreter opens the file by name.
    bool stage = j.provider == "local";
#ifdef _WIN32
    stage |= submit;
#endif
    if (!j.script.empty() && stage) {
        j.script = (j.dir / "script").string();
        try {
            atomic_write(j.dir / "script", *j.script_body);
            j.script_body.reset();
        } catch (...) {
            finish(j.dir, m, {"blocked", {}, "could not stage script"});
            return deliver();
        }
    }
    if (!submit) {
        try {
#ifndef _WIN32
            CancelOnSignal guard(j.dir / "cancel");
#endif
            work(j, m, planned);
        } catch (...) {
            if (!result) std::cerr << "Do not resubmit. Check stratopass status " << j.id << " --json\n";
            throw;
        }
        return deliver();
    }
#ifdef _WIN32
    try {
        // POSIX inherits the snapshot at fork. Only a detached Windows worker
        // needs a private file. Keep arbitrary binary bytes out of JSON.
        json input_size, input_digest;
        if (j.stdin_body) {
            input_size = j.stdin_body->size();
            input_digest = sha256(*j.stdin_body);
            atomic_write(j.dir / "stdin", *j.stdin_body);
            j.stdin_body.reset();
        }
        atomic_write(j.dir / "request", json{{"argv", j.argv},
                                             {"stdin_bytes", input_size},
                                             {"stdin_sha256", input_digest},
                                             {"bin", j.bin},
                                             {"env", j.env},
                                             {"revision", j.account_revision},
                                             {"cwd", j.cwd},
                                             {"vars", j.vars},
                                             {"workspace", j.workspace}}
                                            .dump());
        if (!launch_worker(j, owner.handle)) throw Error("cannot create worker");
    } catch (...) {
        finish(j.dir, m, {"blocked", {}, "could not create worker"});
        return deliver();
    }
#else
    // Only the detached child retains the lock after the submitting CLI exits.
    auto pid = ::fork();
    if (pid < 0) {
        finish(j.dir, m, {"blocked", {}, "could not create worker"});
        return deliver();
    }
    if (pid == 0) {
        try {
            try {
                detach(owner.fd);
            } catch (...) {
                finish(j.dir, m, {"blocked", {}, "could not detach worker"});
                ::_exit(125);
            }
            work(j, m);
            ::_exit(0);
        } catch (...) {
            ::_exit(125);
        }
    }
#endif
    return deliver(/*detached=*/true);
}

int command(const std::string &action, Args args) {
    if (action == "--help" || action == "help" || action == "-h") {
        std::cout << usage;
        return 0;
    }
    if (action == "--version") {
        std::cout << "stratopass 0.3.38\n";
        return 0;
    }
    if (action == "completion") {
        if (args.size() != 1 || (args.front() != "bash" && args.front() != "fish"))
            throw Error("expected stratopass completion bash|fish");
        std::cout << (args.front() == "bash" ? completions::bash : completions::fish);
        if (!std::cout.flush()) throw Error("cannot write completion script");
        return 0;
    }
#ifndef _WIN32
    // The installer retains a duplicate of this open directory description.
    // The kernel drops the lock when its last descriptor closes, even on a crash.
    if (action == "_install-lock" && args.empty()) {
        struct stat dir{};
        if (::fstat(STDIN_FILENO, &dir) || !S_ISDIR(dir.st_mode) || dir.st_uid != ::geteuid() ||
            (dir.st_mode & 0022))
            throw Error("unsafe installation directory");
        while (::flock(STDIN_FILENO, LOCK_EX) < 0)
            if (errno != EINTR) throw Error("cannot lock installation directory");
        return command("--version", {});
    }
#endif
    if (action == "run" || action == "submit") return start(parse(args, action), action == "submit");
#ifdef _WIN32
    if (action == "_worker") return worker(args);
#endif
    if (action == "batch") {
        // Preflight visits every row serially. Only this pass shares a registry.
        // Workers still reload, compare revisions and recheck quota under lock.
        json registry;
        BatchCache cache;
        return batch(args, [&registry, &cache](const Args &row, BatchPass pass, json &output,
                                               std::string &revision, Script body) {
            const bool dry = pass != BatchPass::execute;
#ifndef _WIN32
            if (!dry && interrupted()) {
                output = {{"state", "cancelled"}, {"exit", 130}, {"message", "batch interrupted"}};
                return 130;
            }
#endif
            Request req;
            try {
                req = parse(row, "batch", dry ? &registry : nullptr, std::move(body), &cache);
            } catch (const std::exception &) {
                if (dry) throw;
                // Profile changes and removed or disabled aliases can fail
                // before the account revision check. No job has started.
                output = {{"state", "blocked"}, {"exit", nullptr},
                          {"message", "batch entry no longer passes preflight"}};
                return 125;
            }
            if (pass == BatchPass::validate) {
                // Parsing checked the entire row. Live workers still need the original binding.
                revision = std::move(req.job.account_revision);
                return 0;
            }
            if (!dry && revision != req.job.account_revision) {
                output = {{"state", "blocked"},
                          {"exit", nullptr},
                          {"message", "account changed after batch preflight"}};
                return 125;
            }
            req.dry = dry;
            req.machine = true;
            return start(std::move(req), false, &output, &cache.commands);
        });
    }
    if (action == "push" || action == "pull") return transfer(action, args);
    if (action == "accounts") return accounts(args);
    if (action == "stats") return stats(scan_matching<HistoryView::full>, args);
    if (action == "health") return health(scan_matching<HistoryView::health>, args);
    if (action == "list") return list_jobs(args);
    bool machine = std::erase(args, "--json") > 0;
    if (action == "prune") return prune(args, scan_locked, machine);
    if (action == "doctor") {
        if (!args.empty()) throw Error("unexpected arguments");
        doctor(machine);
        return 0;
    }
    const std::set<std::string> verbs{"wait", "status", "logs", "result", "cancel", "collect"};
    if (!verbs.contains(action)) throw Error("unknown command, see --help");
#ifndef _WIN32
    // These commands only access saved jobs. No child inherits this disposition.
    std::signal(SIGPIPE, SIG_IGN);
#endif
    const auto delivered = [](int code) {
        if (!std::cout.flush()) throw Error("cannot write job output");
        return code;
    };
    if ((action == "status" || action == "wait") && args.size() > 2 && args.back() == "--brief") {
        if (machine) throw Error("choose --brief or --json");
        args.pop_back();
        return delivered(brief_many(args, action == "wait"));
    }
    const bool compact = (action == "status" || action == "wait" || action == "result") &&
                         args.size() == 2 && args[1] == "--brief";
    if (compact) {
        if (machine) throw Error("choose --brief or --json");
        args.resize(1);
    }
    const bool saving = action == "result" && args.size() == 3 && args[1] == "--save-stdout";
    const bool strict = saving || ((action == "result" || action == "wait") &&
                                   args.size() == 2 && args[1] == "--require-complete");
    fs::path destination;
    if (saving) {
        if (machine) throw Error("--save-stdout cannot be combined with --json");
        const auto &name = args[2];
        if (name.empty() || name.starts_with('-'))
            throw Error("--save-stdout requires a new file path (use ./ before a leading dash)");
#ifdef _WIN32
        destination = std::u8string(name.begin(), name.end());
#else
        destination = name;
#endif
        args.resize(1);
    } else if (strict) {
        if (machine) throw Error("--require-complete replays raw output and cannot be combined with --json");
        args.resize(1);
    }
    int tail = -1;
    if ((action == "logs" || action == "wait" || action == "result") &&
        args.size() == 3 && args[1] == "--tail") {
        if (machine) throw Error("--tail prints raw bytes and cannot be combined with --json");
        tail = number(args[2], 0, 1048576);
        args.resize(1);
    }
    if (args.size() != (action == "collect" ? 2U : 1U) || !valid_id(args[0]))
        throw Error("expected job ID and, for collect, receipt file");
    auto dir = job_root() / args[0];
    auto m = read_job(dir, action == "wait");
    if (compact) {
        if (action != "status") show_warnings(m);
        write_brief(std::cout, m);
        return delivered(action == "status" ? 0 : job_exit(m));
    }
    if (action == "status" || action == "cancel") {
        if (action == "cancel" && !valid_outcome(m, /*allow_omitted_exit=*/true))
            throw Error("invalid job metadata");
        if (action == "cancel" && active(m)) {
            atomic_write(dir / "cancel", "");
            m["cancel_requested"] = true;
        } else if (action == "cancel" && !m.at("exit").is_number())
            throw Error("no live local worker; check the provider directly");
        if (machine)
            std::cout << m.dump() << '\n';
        else {
            std::cout << job_summary(m);
            if (m.contains("message")) std::cout << job_message(m) << '\n';
            if (m.contains("url")) std::cout << m.at("url").get<std::string>() << '\n';
        }
        return delivered(0);
    }
    if (action == "collect") {
        Lock owner(dir / "worker.lock");
        if (!owner.held) throw Error("job still active");
        m = metadata(dir);
        if (!valid_outcome(m, /*allow_omitted_exit=*/true)) throw Error("invalid job metadata");
        if ((m.at("state") != "awaiting_receipt" && m.at("state") != "unknown") ||
            !receipt_provider(m.at("provider").get<std::string>()))
            throw Error("job cannot accept a receipt");
        // Manual input is one JSON document. Terminal extraction can discard
        // trailing bytes or remove control sequences inside the object.
        const auto receipt = read_input(args[1], 4 * 1024 * 1024, "invalid or oversized receipt");
        Job j;
        j.id = args[0];
        j.dir = dir;
        j.provider = m.at("provider").get<std::string>();
        j.tail = m.at("tail").get<int>();
        load_git_check(j, m);
        auto outcome = import_receipt(j, receipt);
        record_git_check(j, m, outcome);
        m["manual"] = true;
        finish(dir, m, outcome);
    }
    return delivered(report(dir, m, machine, action, tail, strict, destination));
}
} // namespace
} // namespace sf

int main(int argc, char **argv) {
#ifdef _WIN32
    std::setlocale(LC_ALL, ".UTF8");
    for (int i = 0; i < 3; ++i)
        _setmode(i, _O_BINARY);
#else
    ::umask(0077);
    // An inherited SIG_IGN can cause automatic reaping before waitpid.
    std::signal(SIGCHLD, SIG_DFL);
    // Reserve missing descriptors, but let writes to a closed stdout fail
    // so the caller still gets the recovery command on stderr.
    for (int i = 0; i < 3; ++i) {
        const int mode = i == STDOUT_FILENO ? O_RDONLY : O_RDWR;
        if (::fcntl(i, F_GETFD) < 0 && ::open("/dev/null", mode) != i) return 125;
    }
    if ((argc == 2 || argc == 3) && std::string_view(argv[1]) == "--gemini-title") {
        std::string title = "busy";
        try {
            title = sf::gemini_title(sf::read_stdin_body("-"), argc == 3 ? argv[2] : "");
        } catch (const std::exception &) {
            // Replace a stale idle title even on oversized or unreadable input.
        }
        std::cout << "stratopass " << title << '\n';
        return 0;
    }
#endif
    try {
        if (argc < 2) return sf::command("--help", {});
        return sf::command(argv[1], sf::Args(argv + 2, argv + argc));
    } catch (const std::filesystem::filesystem_error &e) {
        // what() can include private paths, even for metadata-only queries.
        std::cerr << "stratopass: file access failed (" << e.code().message() << ")\n";
    } catch (const sf::json::exception &) {
        std::cerr << "stratopass: invalid JSON or metadata\n";
    } catch (const std::exception &e) {
        std::cerr << "stratopass: " << e.what() << '\n';
    }
    return 125;
}
