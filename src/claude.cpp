#include "sf.hpp"

#include <regex>
#include <set>
#include <string_view>
#include <unistd.h>

namespace sf {
namespace {
struct Workspace {
    fs::path path;
    ~Workspace() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};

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
        p.environment = {{"GIT_CONFIG_NOSYSTEM", "1"}, {"GIT_CONFIG_GLOBAL", "/dev/null"},
                         {"GIT_CEILING_DIRECTORIES", path.parent_path().string()},
                         {"NO_COLOR", "1"}, {"PWD", path.string()}};
        p.unset = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                   "CLAUDE_CODE_REMOTE", "OLDPWD"};
        for (auto entry = environ; *entry; ++entry) {
            std::string_view var(*entry);
            if (var.starts_with("GIT_")) {
                std::string key(var.substr(0, var.find('=')));
                if (!p.environment.contains(key)) p.unset.push_back(key);
            }
        }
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
        save({{"remote_id", id}, {"url", url}, {"state", "awaiting_receipt"}});
        return {"awaiting_receipt", {}, "Collect the final JSON receipt from " + url};
    } catch (const std::exception&) {
        if (submitting) return unknown;
        return {"blocked", {}, "Unable to prepare the isolated Claude submission."};
    }
}
} // namespace sf
