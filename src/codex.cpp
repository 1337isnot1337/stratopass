#include "sf.hpp"

#include <cstdlib>
#include <sstream>
#include <string_view>
#include <unistd.h>
#include <utility>

namespace sf {
namespace {
bool thread_uuid(std::string_view id) {
    if (id.size() != 36) return false;
    constexpr std::string_view hex = "0123456789abcdefABCDEF";
    for (size_t i = 0; i < id.size(); ++i) {
        const bool dash = i == 8 || i == 13 || i == 18 || i == 23;
        if (dash ? id[i] != '-' : hex.find(id[i]) == hex.npos) return false;
    }
    return true;
}

struct Workspace {
    std::string path = "/tmp/stratopass-codex-XXXXXX";
    Workspace() {
        if (!::mkdtemp(path.data())) throw std::runtime_error("cannot create Codex workspace");
    }
    ~Workspace() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};
} // namespace

Outcome run_codex(const Job& j, const Save& save) {
    if (j.provider != "codex-agent")
        return {"blocked", {}, "Codex agent execution requires explicit provider selection"};
    bool submitted = false;
    try {
        Proc p;
        p.cancel_file = j.dir / "cancel";
        if (fs::exists(p.cancel_file))
            return {"cancelled", {}, "Cancelled before Codex submission"};
        const fs::path bin(j.bin);
        if (bin.empty() || (bin.has_parent_path() && ::access(bin.c_str(), X_OK) != 0))
            return {"blocked", {}, "Codex CLI unavailable"};

        // Start outside the caller's checkout, including when invoked by a Git hook.
        Workspace workspace;
        p.cwd = workspace.path;
        p.environment = {{"PWD", workspace.path}, {"GIT_CEILING_DIRECTORIES", "/tmp"}};
        p.unset = {"OLDPWD", "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_THREAD_ID"};
        for (auto entry = environ; *entry; ++entry) {
            std::string_view var(*entry);
            if (var.starts_with("GIT_") && !var.starts_with("GIT_CEILING_DIRECTORIES="))
                p.unset.emplace_back(var.substr(0, var.find('=')));
        }
        p.args = {bin.has_parent_path() ? fs::absolute(bin).string() : j.bin, "exec", "--cloud",
                  "--json", "--effort", "low", "--skip-git-repo-check", "-"};
        p.input = make_prompt(j);
        // Cloud limits the encoded text request to 64 MiB. Reject prompts that
        // cannot fit even before framing, before the CLI creates a thread.
        if (p.input.size() >= 64 * 1024 * 1024)
            return {"blocked", {}, "Prompt exceeds the Codex Cloud request limit"};
        p.timeout = j.timeout;
        p.limit = 8 * 1024 * 1024;

        save({{"state", "submitting"}});
        submitted = true;
        Capture result = execute(p);
        // Even a failed transport may have returned a usable thread identifier.
        std::istringstream events(std::move(result.out));
        std::string line, message;
        bool have_thread = false, complete = false;
        while (std::getline(events, line)) {
            if (line.find_first_not_of(" \t\r") == line.npos) continue;
            const auto event = json::parse(line);
            const auto type = event.at("type").get<std::string>();
            if (type == "error" || type == "turn.failed" || complete)
                return {"unknown", {}, "Codex returned a failed or ambiguous turn"};
            if (type == "thread.started") {
                const auto id = event.at("thread_id").get<std::string>();
                if (have_thread || !thread_uuid(id))
                    return {"unknown", {}, "Codex returned an invalid thread identifier"};
                have_thread = true;
                save({{"remote_id", id}});
            } else if (type == "turn.started") {
                message.clear();
            } else if (type == "item.completed") {
                const auto& item = event.at("item");
                if (!have_thread || item.at("type") != "agent_message") continue;
                // Older models omit phase. A completed commentary or partial
                // answer is still an intermediate message, even after backfill.
                const auto phase = item.find("phase");
                if (phase != item.end() && !phase->is_null() && *phase != "final_answer") continue;
                message = item.at("text").get<std::string>();
            } else if (type == "turn.completed") {
                complete = true;
                json counts = json::object();
                if (event.contains("usage")) {
                    const auto& usage = event.at("usage");
                    for (auto key : {"input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                                     "output_tokens", "reasoning_output_tokens", "total_tokens"}) {
                        if (usage.contains(key) && usage.at(key).is_number_unsigned())
                            counts[key] = usage.at(key);
                    }
                }
                // Some Cloud CLI versions emit all zeros without a usage event.
                // A completed agent response necessarily used model tokens.
                bool measured=false;
                for (const auto& v : counts) measured |= v != 0;
                if (measured) save({{"usage", counts}});
            }
        }
        if (result.code != 0 || result.timed_out || result.cancelled || result.truncated ||
            !complete || message.empty())
            return {"unknown", {}, "Codex completion could not be confirmed"};
        return import_receipt(j, message);
    } catch (const std::exception&) {
        // Parser and transport exceptions can contain prompt or event data.
        if (!submitted) return {"blocked", {}, "Could not prepare Codex submission"};
        return {"unknown", {}, "Could not verify Codex response"};
    }
}

} // namespace sf
