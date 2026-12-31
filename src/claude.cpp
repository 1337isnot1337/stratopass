#include "sf.hpp"

#include <algorithm>
#include <regex>
#include <set>
#include <string_view>
#include <chrono>
#include <thread>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <cwchar>
#include <memory>
#else
#include "terminal.hpp"
#include <unistd.h>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#endif

namespace sf {
namespace {
struct Workspace {
    fs::path path;
    ~Workspace() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};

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

// Claude prints a session label, a link, or both. Ignore query strings and
// require every recognized identifier to agree before saving a canonical URL.
std::string session_id(const std::string& text) {
    static const std::regex ack(
        R"((?:^[ \t]{0,32}Session ID:[ \t]{0,32}|https://claude\.ai/code/)((?:session|cse)_[a-zA-Z0-9_-]{8,96})(?=[?\s]|$))",
        std::regex_constants::ECMAScript | std::regex_constants::multiline);
    std::set<std::string> ids;
    for (std::sregex_iterator it(text.begin(), text.end(), ack), end; it != end; ++it)
        ids.insert((*it)[1].str());
    return ids.size() == 1 ? *ids.begin() : "";
}

Outcome manual_collection(const Job& j, const std::string& reason) {
    return {"awaiting_receipt", {},
            reason + " Open the existing Claude session and pipe its final JSON receipt to\n"
                     "stratopass collect " + j.id + " -"};
}

#ifndef _WIN32
// Preserve word boundaries when CLI help wraps descriptions to the terminal width.
std::string normalized_help(std::string_view text) {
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

// An attached session is observed only. Never type, confirm a trust dialog,
// send another prompt, teleport a checkout or interpret a launch as a result.
Outcome watch_claude(const Job& j, Proc p, const std::string& cli, const std::string& id) {
    using namespace std::chrono_literals;
    // Older clients interpret --cloud arguments as task descriptions.
    // Insist on the documented attach syntax, and only a canonical ID.
    static const std::regex canonical(R"((session|cse)_[A-Za-z0-9]{16,96})");
    if (!std::regex_match(id, canonical))
        return manual_collection(j, "Cannot safely attach using this Claude session ID.");
    // tmux parses options and command separators even with separate argv entries.
    if (cli.empty() || cli.starts_with('-') || cli.find(';') != std::string::npos)
        return manual_collection(j, "Cannot safely pass this Claude executable path to tmux.");
    p.args = {cli, "--help"};
    p.timeout = 5;
    p.limit = 256 * 1024;
    p.unset.insert(p.unset.end(), {"TMUX", "TMUX_PANE", "BASH_ENV", "ENV", "CLAUDECODE"});
    const auto help = execute(p);
    const auto text = normalized_help(help.out);
    const auto option = text.find("--cloud [description|session_id|url]");
    const auto cloud = option == std::string::npos ? std::string_view{} :
        std::string_view(text).substr(option, text.find(" -", option) - option);
    if (help.code || help.cancelled || help.truncated || help.timed_out ||
        cloud.find("or attach to an existing") == std::string_view::npos ||
        text.find("--ax-screen-reader ") == std::string::npos ||
        text.find("--safe-mode ") == std::string::npos)
        return manual_collection(j, "Could not confirm attachment support in the Claude CLI.");
    p.limit = 4 * 1024 * 1024;
    Terminal terminal(std::move(p));
    terminal.call({"new-session", "-d", "-x", "4096", "-y", "80", cli,
                   "--safe-mode", "--ax-screen-reader", "--cloud", id});
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(j.timeout) + 45s;
    auto delay = 200ms;
    while (std::chrono::steady_clock::now() < deadline && !fs::exists(j.dir / "cancel")) {
        auto screen = terminal.screen();
        if (screen.find(j.id) != std::string::npos) {
            if (auto receipt = find_receipt(screen, j.id, true))
                return import_receipt(j, *receipt);
        }
        auto notice = normalized_help(screen);
        for (auto& c : notice)
            if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
        for (const auto* marker : {"attaching to an existing cloud session is not", "do you trust",
                                   "trust this folder", "trust the files", "please run /login",
                                   "sign in to claude", "not enabled for your account"})
            if (notice.find(marker) != std::string::npos)
                return manual_collection(j, "Claude blocked automatic attachment or requires interaction.");
        std::this_thread::sleep_for(delay);
        delay = std::min(delay * 2, 2000ms);
    }
    return manual_collection(j, "Stopped waiting for a Claude receipt. The cloud job may still be running.");
}
#endif
} // namespace

Outcome run_claude(const Job& j, const Save& save) {
    const Outcome unknown{"unknown", {}, "Check Claude Code cloud sessions before retrying. Submission unconfirmed."};
    const Outcome cancelled{"cancelled", {}, "Cancelled before Claude submission."};
    bool submitting = false;
    try {
        if (j.provider != "claude")
            return {"blocked", {}, "Claude cloud requires an explicit Claude job."};
        if (fs::exists(j.dir / "cancel")) return cancelled;
        // --cloud may upload every branch, tracked edit and commit. Never run
        // it from the caller's repository or inherit that repository's Git env.
        const auto path = fs::absolute(j.dir / "claude-work");
        if (!fs::create_directory(path))
            return {"blocked", {}, "Claude requires a fresh Git workspace."};
        Workspace workspace{path};
        Proc p;
        p.cwd = path;
        configure_environment(p);
        p.args = {"git", "init", "-q", "--template=", "--initial-branch=main"};
        if (execute(p).code != 0)
            return {"blocked", {}, "Cannot initialize the isolated Claude workspace. Check Git."};
        // Keep potentially large payloads out of the CLI argument list. This
        // generated wrapper is the only file that will be bundled for upload.
        atomic_write(path / "stratopass_job.py", python_source(j));
        p.args = {"git", "add", "--force", "--", "stratopass_job.py"};
        if (execute(p).code != 0)
            return {"blocked", {}, "Cannot stage the Claude job wrapper."};
        p.args = {"git", "-c", "user.name=StratoPass", "-c", "user.email=job@localhost",
                  "commit", "-q", "-m", "Run StratoPass job"};
        if (execute(p).code != 0)
            return {"blocked", {}, "Cannot create the isolated Claude workspace commit."};

        fs::path cli = j.bin.empty() ? "claude" : j.bin;
        if (cli.has_parent_path()) cli = fs::absolute(cli);
        p.cancel_file = j.dir / "cancel";
        p.args = {cli.string(), "auth", "status", "--json"};
        const auto auth = execute(p);
        if (auth.cancelled) return cancelled;
        const auto login = json::parse(auth.out, nullptr, false);
        const auto method = login.is_object() ? login.value("authMethod", "") : "";
        if (auth.code != 0 || (method != "claude.ai" && method != "oauth_token") ||
            !login.value("loggedIn", false))
            return {"blocked", {}, "Claude cloud requires a signed-in Anthropic account. Check claude auth status."};

        p.args = {cli.string(), "--safe-mode", "--effort", "low", "--cloud", make_prompt(j)};
        p.timeout = 120;
        p.limit = 65536;
        if (fs::exists(p.cancel_file)) return cancelled;
        save({{"state", "submitting"}});
        submitting = true;
        const auto result = execute(p);
        if (result.code != 0 || result.timed_out || result.cancelled || result.truncated)
            return unknown;
        const auto id = session_id(result.out + "\n" + result.err);
        if (id.empty()) return unknown;

        const auto url = "https://claude.ai/code/" + id;
        save({{"remote_id", id}, {"url", url}, {"state", "running"}});
#ifndef _WIN32
        try {
            return watch_claude(j, p, cli.string(), id);
        } catch (const std::exception&) {
            return manual_collection(j, "Could not collect a verified Claude receipt through tmux.");
        }
#else
        return manual_collection(j, "Automatic Claude collection is unavailable on native Windows.");
#endif
    } catch (const std::exception&) {
        if (submitting) return unknown;
        return {"blocked", {}, "Unable to prepare the isolated Claude submission."};
    }
}
} // namespace sf
