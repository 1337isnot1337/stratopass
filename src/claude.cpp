#include "sf.hpp"
#include "directories.hpp"

#include <algorithm>
#include <limits>
#include <regex>
#include <string_view>
#include <chrono>
#include <thread>
#include <utility>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <cwchar>
#include <memory>
#else
#include "accounts.hpp"
#include "terminal.hpp"
#include <unistd.h>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#endif

namespace sf {
namespace {
#ifdef _WIN32
struct Workspace {
    fs::path path;
    ~Workspace() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};
#else
fs::path workspace_path(const fs::path& job_dir) {
    return fs::absolute(job_dir).parent_path().parent_path() / "claude-workspace";
}

void clear_workspace(const fs::path& path) {
    for (const auto& entry : fs::directory_iterator(path)) fs::remove_all(entry.path());
}

// Claude remembers trust by path, so every job rebuilds its repository in
// the same private directory. The lock covers preparation and submission.
struct Workspace {
    fs::path path;
    Lock lock{path.string() + ".lock"};
    bool owned = false;
    ~Workspace() { release(); }
    void release() {
        if (!owned) return;
        owned = false;
        try {
            clear_workspace(path);
        } catch (const std::exception&) {
        }
        ::flock(lock.fd, LOCK_UN);
    }
};
#endif

#ifdef _WIN32
std::string env_utf8(std::wstring_view text) {
    const int length = static_cast<int>(text.size());
    const int size = ::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), length,
                                           nullptr, 0, nullptr, nullptr);
    if (!size) throw std::runtime_error("Invalid Windows environment text");
    std::string bytes(static_cast<size_t>(size), '\0');
    if (!::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), length,
                               bytes.data(), size, nullptr, nullptr))
        throw std::runtime_error("Cannot encode Windows environment text");
    return bytes;
}
#endif

void configure_environment(Proc& p) {
    p.unset = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_REMOTE", "OLDPWD"};
#ifdef _WIN32
    p.environment = {{"GIT_CONFIG_NOSYSTEM", "1"}, {"GIT_CONFIG_GLOBAL", "NUL"},
                     {"GIT_CEILING_DIRECTORIES", env_utf8(p.cwd.parent_path().native())},
                     {"NO_COLOR", "1"}, {"PWD", env_utf8(p.cwd.native())}};
    // Match the case-insensitive environment used by the Windows launcher.
    // It removes inherited names before applying the overrides above.
    std::unique_ptr<wchar_t, decltype(&::FreeEnvironmentStringsW)> block(
        ::GetEnvironmentStringsW(), ::FreeEnvironmentStringsW);
    if (!block) throw std::runtime_error("Cannot read Windows environment");
    for (auto entry = block.get(); *entry; entry += std::wcslen(entry) + 1) {
        const std::wstring_view var(entry);
        const auto eq = var.find(L'=');
        if (eq != var.npos && eq >= 4 &&
            ::CompareStringOrdinal(entry, 4, L"GIT_", 4, TRUE) == CSTR_EQUAL)
            p.unset.push_back(env_utf8(var.substr(0, eq)));
    }
#else
    p.environment = {{"GIT_CONFIG_NOSYSTEM", "1"}, {"GIT_CONFIG_GLOBAL", "/dev/null"},
                     {"GIT_CEILING_DIRECTORIES", p.cwd.parent_path().string()},
                     {"NO_COLOR", "1"}, {"PWD", p.cwd.string()}};
#ifdef __APPLE__
    auto entry = *::_NSGetEnviron();
#else
    auto entry = ::environ;
#endif
    for (; entry && *entry; ++entry) {
        std::string_view var(*entry);
        if (var.starts_with("GIT_")) {
            std::string key(var.substr(0, var.find('=')));
            if (!p.environment.contains(key)) p.unset.push_back(key);
        }
    }
#endif
}

// Upload progress can dwarf the acknowledgement. Keep one candidate per
// pipe and defer an unterminated ID until the next byte or a confirmed EOF.
struct SessionIds {
    std::string line, id;
    bool continued = false, conflict = false;

    void scan(size_t end) {
        if ((continued || line.find("Session ID:") == line.npos) &&
            line.find("https://claude.ai/code/") == line.npos) return;
        // Capture a non-space immediately before a URL. A nested link is
        // ambiguous even if the next window starts exactly at "https://".
        static const std::regex ack(
            R"((?:^[ \t]{0,32}Session ID:[ \t]{0,32}|([^ \t])?https://claude\.ai/code/))"
            R"(((?:session|cse)_[a-zA-Z0-9_-]{8,96})(?=[?\s]|$))");
        const auto flags = continued ? std::regex_constants::match_not_bol : std::regex_constants::match_default;
        for (std::sregex_iterator it(line.cbegin(), line.cend(), ack, flags), last; it != last; ++it) {
            if (static_cast<size_t>(it->position()) >= end) break;
            const auto& candidate = (*it)[2];
            if ((*it)[1].matched || (!id.empty() && candidate != id)) {
                conflict = true;
                return;
            }
            if (id.empty()) id = candidate.str();
        }
    }

    void append(std::string_view bytes) {
        constexpr size_t window = 4096, overlap = 192;
        while (!bytes.empty() && !conflict) {
            const auto part = bytes.substr(0, window - line.size());
            const auto eol = part.find_first_of("\r\n");
            line += part.substr(0, eol);
            bytes.remove_prefix(eol == part.npos ? part.size() : eol + 1);
            if (eol == part.npos && line.size() < window) break;

            // The longest label plus ID is 179 bytes. For a long line, leave
            // enough lookahead to check the delimiter even at a window edge.
            const auto end = line.size() - (eol == part.npos ? overlap : 0);
            scan(end);
            line.erase(0, end);
            continued = eol == part.npos;
        }
    }
};

#ifdef _WIN32
std::pair<int, std::string> submit_claude(Proc p) {
    // Windows pumps the streams concurrently. Keep the sinks local to this
    // invocation so the later help and terminal calls use normal captures.
    SessionIds out, err;
    p.stdout_sink = [&](std::string_view bytes) { out.append(bytes); };
    p.stderr_sink = [&](std::string_view bytes) { err.append(bytes); };
    // Both sinks discard progress. Read to EOF so a late conflict is visible.
    p.limit = std::numeric_limits<size_t>::max();
    const auto result = execute(p);
    if (result.timed_out || result.cancelled || result.truncated || result.launch_failed)
        return {result.code, {}};
    // Only a complete capture can terminate a final line without a newline.
    out.append("\n");
    err.append("\n");
    if (out.conflict || err.conflict || (!out.id.empty() && !err.id.empty() && out.id != err.id))
        return {result.code, {}};
    return {result.code, out.id.empty() ? err.id : out.id};
}
#else
enum class Question { none, trust, upload, setup };

struct Submission {
    int code;
    std::string id;
    Question question = Question::none;
};

// Reduce terminal output to plain text. Claude can draw the spaces between
// words as cursor movements and wrap links in invisible hyperlink codes.
struct LaunchScreen {
    SessionIds ids;
    Question question = Question::none;
    bool stop = false;
    enum { text, escape, csi, osc, osc_escape, charset } mode = text;
    std::string seen; // Recent lowercase text without spaces, for recognizing questions.
    bool created = false;

    void emit(char c, std::string& plain) {
        plain += c;
        if (!created && c != ' ' && c != '\t' && c != '\r' && c != '\n')
            seen += c >= 'A' && c <= 'Z' ? static_cast<char>(c + ('a' - 'A')) : c;
    }

    void append(std::string_view bytes) {
        std::string plain;
        plain.reserve(bytes.size());
        for (const char c : bytes) {
            const auto byte = static_cast<unsigned char>(c);
            switch (mode) {
            case text:
                if (c == '\x1b') mode = escape;
                else if (byte >= 32 || c == '\t' || c == '\r' || c == '\n') emit(c, plain);
                break;
            case escape:
                mode = c == '[' ? csi : c == ']' ? osc : (c == '(' || c == ')') ? charset : text;
                break;
            case charset:
                mode = text;
                break;
            case csi:
                if (byte < 0x40 || byte > 0x7e) break;
                mode = text;
                if (c == 'C' || c == 'G') emit(' ', plain);
                else if (std::string_view("ABEFfH").find(c) != std::string_view::npos) emit('\n', plain);
                break;
            case osc:
                if (c == '\a') mode = text;
                else if (c == '\x1b') mode = osc_escape;
                break;
            case osc_escape:
                mode = text;
                break;
            }
        }
        ids.append(plain);
        if (stop || created) return;
        const auto shows = [&](const char* marker) { return seen.find(marker) != seen.npos; };
        // These questions come before Claude creates a session.
        if (!ids.id.empty() || ids.conflict || shows("createdcloudsession")) {
            created = true;
            return;
        }
        if (shows("trustthisfolder?") || shows("itrustthisfolder") || shows("doyoutrust"))
            question = Question::trust;
        else if (shows("uploadthisrepositorytoanthropic")) question = Question::upload;
        else if (shows("choosethetextstyle") || shows("selectloginmethod")) question = Question::setup;
        stop = question != Question::none;
        if (seen.size() > 4096) seen.erase(0, seen.size() - 64);
    }
};

// claude --cloud refuses to create a session without a terminal.
Submission submit_claude(Proc p) {
    LaunchScreen screen;
    p.terminal = true;
    p.stop = &screen.stop;
    p.stdout_sink = [&](std::string_view bytes) { screen.append(bytes); };
    p.limit = std::numeric_limits<size_t>::max();
    p.environment["TERM"] = "xterm-256color";
    p.unset.push_back("CLAUDECODE");
    // The repository holds only the job the caller asked to send.
    if (!std::getenv("CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD"))
        p.environment["CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD"] = "0";
    const auto result = execute(p);
    auto& ids = screen.ids;
    if (screen.question != Question::none && ids.id.empty() && !ids.conflict)
        return {result.code, {}, screen.question};
    if (result.timed_out || result.cancelled || result.truncated || result.launch_failed)
        return {result.code, {}};
    // Only a complete capture can terminate a final line without a newline.
    ids.append("\n");
    return {result.code, ids.conflict ? std::string{} : ids.id};
}
#endif

Outcome manual_collection(const Job& j, const std::string& reason) {
    return {"awaiting_receipt", {},
            reason + " Open the existing Claude session and pipe its final JSON receipt to\n"
                     "stratopass collect " + j.id + " -"};
}

// Preserve word boundaries when CLI help wraps descriptions to the terminal width.
std::string normalized_text(std::string_view text) {
    std::string result;
    result.reserve(text.size());
    for (char c : text) {
        if (c == ' ' || (c >= '\t' && c <= '\r')) {
            if (!result.empty() && result.back() != ' ') result += ' ';
        } else {
            result += c;
        }
    }
    return result;
}

bool supports_attachment(const Capture& help) {
    if (help.code || help.cancelled || help.truncated || help.timed_out) return false;
    // --cloud can also create a task. Require distinct option declarations
    // and the complete, possibly wrapped description of session-ID attachment.
    if (help.launch_failed || !help.err.empty() || help.out.find('\0') != help.out.npos ||
        help.out.find('\x1b') != help.out.npos) return false;
    bool safe = false, reader = false, in_cloud = false;
    std::string cloud;
    for (std::string_view lines(help.out); !lines.empty();) {
        const auto end = lines.find('\n');
        auto line = normalized_text(lines.substr(0, end));
        lines.remove_prefix(end == lines.npos ? lines.size() : end + 1);
        if (line.empty()) continue;
        if (!line.ends_with(' ')) line += ' ';
        // Count aliased declarations when checking for conflicts, but
        // keep the original spelling for the exact syntax check below.
        auto option = std::string_view(line);
        if (option.starts_with('-') && option.find(", --") == 2) option.remove_prefix(4);
        if (option.starts_with("--")) {
            if (line.starts_with("--safe-mode ")) safe = true;
            if (line.starts_with("--ax-screen-reader ")) reader = true;
            in_cloud = option.starts_with("--cloud ");
            if (in_cloud && !cloud.empty()) return false;
        }
        if (in_cloud) cloud += line;
    }
    constexpr std::string_view syntax = "--cloud [description|session_id|url] ";
    if (!safe || !reader || !cloud.starts_with(syntax)) return false;
    auto description = std::string_view(cloud).substr(syntax.size());
    if (description.ends_with(' ')) description.remove_suffix(1);
    if (description.ends_with('.')) description.remove_suffix(1);
    return description == "Create a session or attach to an existing one by session ID or URL" ||
           description == "Create a cloud session with the given description, or attach to an existing "
                          "one by session ID or claude.ai/code URL";
}

// An attached session is observed only. Never type, confirm a trust dialog,
// send another prompt, teleport a checkout or interpret a launch as a result.
Outcome watch_claude(const Job& j, Proc p, const std::string& cli, const std::string& id) {
    using namespace std::chrono_literals;
    // Older clients interpret --cloud arguments as task descriptions.
    // Insist on the documented attach syntax, and only a canonical ID.
    static const std::regex canonical(R"((session|cse)_[A-Za-z0-9]{16,96})");
    if (!std::regex_match(id, canonical))
        return manual_collection(j, "Cannot safely attach using this Claude session ID.");
#ifndef _WIN32
    // tmux parses options and command separators even with separate argv entries.
    if (cli.empty() || cli.starts_with('-') || cli.find(';') != std::string::npos)
        return manual_collection(j, "Cannot safely pass this Claude executable path to tmux.");
    p.unset.insert(p.unset.end(), {"TMUX", "TMUX_PANE", "BASH_ENV", "ENV", "CLAUDECODE"});
#endif
    p.args = {cli, "--help"};
    p.timeout = 5;
    p.limit = 256 * 1024;
    if (!supports_attachment(execute(p)))
        return manual_collection(j, "Could not confirm attachment support in the Claude CLI.");
    p.limit = 4 * 1024 * 1024;
#ifdef _WIN32
    // One read-only attempt in the same workspace. execute closes empty
    // stdin and drains both pipes. Never interpret a live prefix as a reply.
    p.args = {cli, "--safe-mode", "--ax-screen-reader", "--cloud", id};
    p.timeout = std::min(j.timeout, 10);
    const auto reply = observe_claude(execute(p), j.id, ClaudeFrame::final_reply);
    if (reply.rejected || !reply.receipt || fs::exists(p.cancel_file))
        return manual_collection(j, "Claude did not return a single complete receipt.");
    return import_receipt(j, *reply.receipt);
#else
    Terminal terminal(std::move(p));
    terminal.call({"new-session", "-d", "-x", "4096", "-y", "80", cli,
                   "--safe-mode", "--ax-screen-reader", "--cloud", id});
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(j.timeout) + 45s;
    auto delay = 200ms;
    bool retried_capture = false;
    std::string previous;
    while (std::chrono::steady_clock::now() < deadline && !fs::exists(j.dir / "cancel")) {
        Capture frame;
        try {
            frame = terminal.capture();
        } catch (const std::runtime_error&) {
            // Retry only this read on the same private terminal. The loop
            // rechecks the deadline and cancellation after the pause.
            const auto retry_at = std::chrono::steady_clock::now() + 200ms;
            if (retried_capture || retry_at >= deadline || fs::exists(j.dir / "cancel")) throw;
            retried_capture = true;
            std::this_thread::sleep_until(retry_at);
            continue;
        }
        // Repeated captures while the VM is busy need no JSON or notice parsing.
        if (!frame.err.empty() || frame.out != previous) {
            const auto observation = observe_claude(frame, j.id, ClaudeFrame::pane);
            if (observation.rejected)
                return manual_collection(j, "Claude requires interaction or returned ambiguous output.");
            if (observation.receipt) return import_receipt(j, *observation.receipt);
            previous = std::move(frame.out);
        }
        std::this_thread::sleep_for(delay);
        delay = std::min(delay * 2, 2000ms);
    }
    return manual_collection(j, "Stopped waiting for a Claude receipt. The cloud job may still be running.");
#endif
}
} // namespace

Outcome unconfirmed_claude(const std::string& id, const std::string& reason) {
    return {"unknown", {},
            reason + " Do not resubmit. Look for job " + id +
                " in existing Claude cloud sessions and pipe its final JSON receipt to\n"
                "stratopass collect " + id + " -"};
}

#ifndef _WIN32
void clear_abandoned_claude(const fs::path& job_dir) {
    const auto path = workspace_path(job_dir);
    struct stat st{};
    if (::lstat(path.c_str(), &st) || !S_ISDIR(st.st_mode)) return;
    // Another job holding the lock has already cleared this one's leftovers.
    const Lock lock(path.string() + ".lock");
    if (lock.held) clear_workspace(path);
}
#endif

Outcome run_claude(const Job& j, const Save& save) {
    const auto unknown = unconfirmed_claude(j.id, "Claude submission unconfirmed.");
    const Outcome cancelled{"cancelled", {}, "Cancelled before Claude submission."};
    bool submitting = false;
    try {
        if (j.provider != "claude")
            return {"blocked", {}, "Claude cloud requires an explicit Claude job."};
        if (fs::exists(j.dir / "cancel")) return cancelled;
        // --cloud may upload every branch, tracked edit and commit. Never run
        // it from the caller's repository or inherit that repository's Git env.
#ifdef _WIN32
        const auto path = fs::absolute(j.dir / "claude-work");
        if (!create_private_directory(path))
            return {"blocked", {}, "Claude requires a fresh Git workspace."};
        Workspace workspace{path};
#else
        const auto path = workspace_path(j.dir);
        Workspace workspace{path};
        const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(150);
        while (!workspace.lock.held) {
            if (fs::exists(j.dir / "cancel")) return cancelled;
            if (std::chrono::steady_clock::now() >= until)
                return {"blocked", {}, "Another Claude submission is using " + path.string()};
            std::this_thread::sleep_for(std::chrono::milliseconds(200));
            workspace.lock.held = ::flock(workspace.lock.fd, LOCK_EX | LOCK_NB) == 0;
        }
        create_private_directory(path);
        struct stat st{};
        if (::lstat(path.c_str(), &st) || !S_ISDIR(st.st_mode) || st.st_uid != ::geteuid() ||
            (st.st_mode & 0077))
            return {"blocked", {}, "Claude requires a private directory at " + path.string()};
        clear_workspace(path);
        workspace.owned = true;
#endif
        atomic_write(j.dir / "claude.owner", j.id);
        Proc p;
        p.cwd = path;
        configure_environment(p);
        p.args = {"git", "init", "-q", "--template=", "--initial-branch=main"};
        if (execute(p).code != 0)
            return {"blocked", {}, "Cannot initialize the isolated Claude workspace. Check Git."};

        // Check sign-in in the empty repository before encoding or staging user input.
        fs::path cli = j.bin.empty() ? "claude" : j.bin;
        if (cli.has_parent_path()) cli = fs::absolute(cli);
        p.cancel_file = j.dir / "cancel";
        {
            p.args = {cli.string(), "auth", "status", "--json"};
            const auto auth = execute(p);
            if (auth.cancelled) return cancelled;
            const auto login = json::parse(auth.out, nullptr, false);
            const auto method = login.is_object() ? login.value("authMethod", "") : "";
            if (auth.code != 0 || auth.truncated || auth.timed_out ||
                (method != "claude.ai" && method != "oauth_token") || !login.value("loggedIn", false))
                return {"blocked", {}, "Claude cloud requires a signed-in Anthropic account. Check claude auth status."};
        }

        // Keep potentially large payloads out of the CLI argument list. This
        // generated wrapper is the only file that will be bundled for upload.
        atomic_write(path / "stratopass_job.py", python_source(j));
        p.args = {"git", "add", "--force", "--", "stratopass_job.py"};
        if (const auto stage = execute(p); stage.code != 0)
            return stage.cancelled ? cancelled : Outcome{"blocked", {}, "Cannot stage the Claude job wrapper."};
        // Skip reflogs and automatic maintenance in this disposable single-commit repository.
        p.args = {"git", "-c", "user.name=StratoPass", "-c", "user.email=job@localhost",
                  "-c", "maintenance.auto=false", "-c", "core.logAllRefUpdates=false",
                  "commit", "-q", "-m", "Run StratoPass job"};
        if (const auto commit = execute(p); commit.code != 0)
            return commit.cancelled ? cancelled : Outcome{"blocked", {}, "Cannot create the isolated Claude workspace commit."};

        p.args = {cli.string(), "--safe-mode", "--effort", "low", "--cloud", make_prompt(j)};
        p.timeout = 120;
        if (fs::exists(p.cancel_file)) return cancelled;
        save({{"state", "submitting"}});
        submitting = true;
#ifdef _WIN32
        const auto [code, id] = submit_claude(p);
#else
        const auto [code, id, question] = submit_claude(p);
        workspace.release();
        const auto setup = "cd " + shell_quote(path.string()) + " && " + shell_quote(cli.string());
        if (question == Question::trust)
            return {"blocked", {}, "Claude needs you to trust its workspace once. Run `" + setup +
                                       "`, accept the trust prompt, exit Claude and try again."};
        if (question == Question::setup)
            return {"blocked", {}, "Claude needs setup or sign-in. Run `" + setup +
                                       "`, finish it, exit Claude and try again."};
        if (question == Question::upload)
            return {"blocked", {}, "Claude asked whether to upload the generated job repository. "
                                   "Set CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD=0 to allow it."};
#endif
        if (id.empty()) return unknown;

        const auto url = "https://claude.ai/code/" + id;
        if (code != 0) {
            // A failed submission can still have created a session. Keep its
            // recovery link, but never attach to it or launch another job here.
            save({{"remote_id", id}, {"url", url}});
            return unknown;
        }
        save({{"remote_id", id}, {"url", url}, {"state", "running"}});
        try {
            return watch_claude(j, std::move(p), cli.string(), id);
        } catch (const std::exception&) {
#ifdef _WIN32
            return manual_collection(j, "Could not collect a verified Claude receipt on Windows.");
#else
            return manual_collection(j, "Could not collect a verified Claude receipt through tmux.");
#endif
        }
    } catch (const std::exception&) {
        if (submitting) return unknown;
        return {"blocked", {}, "Unable to prepare the isolated Claude submission."};
    }
}
} // namespace sf
