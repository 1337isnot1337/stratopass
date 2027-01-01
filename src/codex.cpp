#include "codex_events.hpp"

#include <cstdlib>
#include <string_view>
#include <utility>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <cwchar>
#include <memory>
#include <random>
#else
#include <unistd.h>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#endif

namespace sf {
namespace {
// Accept only a whole JSON answer, optionally inside one exact Markdown fence.
// Leave the contents untouched for duplicate-key and receipt verification.
std::string_view answer_json(std::string_view text) {
    if (text.starts_with("```json\n") || text.starts_with("```json\r\n")) {
        text.remove_prefix(text.find('\n') + 1);
        if (text.ends_with("\r\n")) text.remove_suffix(2);
        else if (text.ends_with('\n')) text.remove_suffix(1);
        if (!text.ends_with("\n```")) return {};
        text.remove_suffix(4);
    }
    constexpr auto space = " \t\r\n";
    const auto first = text.find_first_not_of(space);
    if (first == text.npos || text[first] != '{') return {};
    return text.substr(first, text.find_last_not_of(space) - first + 1);
}

bool reported_decline(const std::string& message) {
    if (message.size() > 65536 || message.find('\0') != std::string::npos) return false;
    const auto body = answer_json(message);
    if (body.empty()) return false;
    struct Invalid {};
    size_t keys = 0;
    using Event = json::parse_event_t;
    auto flat = [&](int depth, Event event, json&) {
        if (event == Event::array_start || (event == Event::object_start && depth) ||
            (event == Event::key && ++keys > 2)) throw Invalid{};
        return true;
    };
    json answer;
    try {
        answer = json::parse(body.begin(), body.end(), flat, false);
    } catch (const Invalid&) {
        return false;
    }
    if (!answer.is_object() || answer.size() != 2) return false;
    const auto error = answer.find("error");
    const auto executed = answer.find("executed");
    return error != answer.end() && error->is_string() &&
           !error->get_ref<const std::string&>().empty() &&
           executed != answer.end() && executed->is_boolean() && !executed->get<bool>();
}

#ifdef _WIN32
std::string utf8(std::wstring_view text) {
    const int length = static_cast<int>(text.size());
    const int bytes = ::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), length,
                                             nullptr, 0, nullptr, nullptr);
    if (!bytes) throw std::runtime_error("invalid Windows text");
    std::string result(static_cast<size_t>(bytes), '\0');
    if (!::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), length,
                               result.data(), bytes, nullptr, nullptr))
        throw std::runtime_error("cannot encode Windows text");
    return result;
}
#endif

void strip_git_environment(Proc& p) {
#ifdef _WIN32
    std::unique_ptr<wchar_t, decltype(&::FreeEnvironmentStringsW)> block(
        ::GetEnvironmentStringsW(), ::FreeEnvironmentStringsW);
    if (!block) throw std::runtime_error("cannot read Windows environment");
    for (auto entry = block.get(); *entry; entry += std::wcslen(entry) + 1) {
        const std::wstring_view var(entry);
        const auto eq = var.find(L'=');
        if (eq != var.npos && eq >= 4 &&
            ::CompareStringOrdinal(entry, 4, L"GIT_", 4, TRUE) == CSTR_EQUAL)
            p.unset.push_back(utf8(var.substr(0, eq)));
    }
#else
#ifdef __APPLE__
    auto entry = *::_NSGetEnviron();
#else
    auto entry = ::environ;
#endif
    for (; entry && *entry; ++entry) {
        std::string_view var(*entry);
        if (var.starts_with("GIT_")) p.unset.emplace_back(var.substr(0, var.find('=')));
    }
#endif
}

struct Workspace {
    fs::path path;
#ifdef _WIN32
    explicit Workspace(const fs::path& job_dir) {
        // Only a newly created directory inheriting the private job ACL is safe to remove.
        if (job_dir.empty()) throw std::runtime_error("missing Codex job directory");
        std::random_device random;
        path = fs::absolute(job_dir) / (L".codex-" + std::to_wstring(random()) +
                                        L"-" + std::to_wstring(random()));
        if (!fs::create_directory(path)) throw std::runtime_error("cannot create Codex workspace");
    }
#else
    Workspace() {
        std::string temp = "/tmp/stratopass-codex-XXXXXX";
        if (!::mkdtemp(temp.data())) throw std::runtime_error("cannot create Codex workspace");
        path = temp;
    }
#endif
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
        constexpr auto id_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-";
        if (j.env.size() > 255 || j.env.find_first_of("._-") == 0 ||
            j.env.find_first_not_of(id_chars) != std::string::npos)
            return {"blocked", {}, "Invalid Codex Cloud environment ID"};
        if (j.bin.empty() || j.bin.find('\0') != std::string::npos)
            return {"blocked", {}, "Codex CLI unavailable"};
        std::string program = j.bin;
#ifdef _WIN32
        fs::path bin(std::u8string(j.bin.begin(), j.bin.end()));
        if (!bin.has_extension()) bin += L".exe";
        const auto ext = bin.extension().native();
        if (::CompareStringOrdinal(ext.c_str(), -1, L".exe", -1, TRUE) != CSTR_EQUAL &&
            ::CompareStringOrdinal(ext.c_str(), -1, L".com", -1, TRUE) != CSTR_EQUAL)
            return {"blocked", {}, "Codex CLI unavailable"};
        if (bin.has_parent_path()) {
            if (!fs::is_regular_file(bin)) return {"blocked", {}, "Codex CLI unavailable"};
            program = utf8(fs::absolute(bin).native());
        }
        Workspace workspace(j.dir);
        p.cwd = workspace.path;
        p.environment = {{"PWD", utf8(p.cwd.native())},
                         {"GIT_CEILING_DIRECTORIES", utf8(p.cwd.parent_path().native())}};
#else
        const fs::path bin(j.bin);
        if (bin.has_parent_path()) {
            if (!fs::is_regular_file(bin) || ::access(bin.c_str(), X_OK) != 0)
                return {"blocked", {}, "Codex CLI unavailable"};
            program = fs::absolute(bin).string();
        }
        Workspace workspace;
        p.cwd = fs::canonical(workspace.path);
        p.environment = {{"PWD", p.cwd.string()}, {"GIT_CEILING_DIRECTORIES", p.cwd.parent_path().string()}};
#endif
        // execute() applies our directory and Git ceiling after removing inherited variables.
        p.unset = {"OLDPWD", "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_THREAD_ID"};
        strip_git_environment(p);
        p.args = {program, "exec", "--cloud",
                  "--json", "--effort", "low", "--skip-git-repo-check", "-"};
        if (!j.env.empty()) p.args.insert(p.args.end() - 1, {"--env", j.env});
        p.input = make_prompt(j);
        // Cloud limits the encoded text request to 64 MiB. Reject prompts that
        // cannot fit even before framing, before the CLI creates a thread.
        if (p.input.size() >= 64 * 1024 * 1024)
            return {"blocked", {}, "Prompt exceeds the Codex Cloud request limit"};
        // The VM enforces the program deadline. Allow setup and delivery
        // of the final receipt even for a one-second program budget.
        p.timeout = j.timeout + 120;
        CodexEvents events(save);
        p.stdout_limit = CodexEvents::wire_limit;
        p.stdout_sink = [&](std::string_view bytes) { events.append(bytes); };
        // Only stdout carries events. Job stderr comes from the verified receipt.
        p.stderr_limit = 0;

        save({{"state", "submitting"}});
        submitted = true;
        const auto result = execute(p);
        if (result.launch_failed) return {"blocked", {}, "Could not start the Codex CLI"};
        if (const auto* error = events.finish(result)) return {"unknown", {}, error};
        // Publish single-turn usage only after a complete stream and a clean exit.
        if (!events.usage().is_null()) save({{"usage", events.usage()}});
        const auto& message = events.answer();
        // Strict parsing of the whole message rules out a second object.
        // Avoid a discovery parse and a receipt-sized copy on a direct match.
        const auto first = message.find_first_not_of(" \t\r\n");
        if (first != message.npos && message[first] == '{' &&
            (message.find(j.id) != message.npos || message.find('\\') != message.npos)) {
            if (auto outcome = try_import_receipt(j, message)) return std::move(*outcome);
        }
        // Only the completed final answer is eligible. A provider may add
        // Markdown fences, but conflicting receipts must still fail closed.
        if (auto receipt = find_receipt(message, j.id)) {
            // Reject any other object, including a conflicting decline
            // whose JSON keys have been escaped.
            const auto start = message.find('{');
            if (start != message.npos && message.compare(start, receipt->size(), *receipt) == 0 &&
                message.rfind('}') == start + receipt->size() - 1)
                return import_receipt(j, *receipt);
            return {"unknown", {}, "Conflicting Codex response; verify the original session"};
        }
        if (reported_decline(message))
            return {"unknown", {}, "Codex reported it declined execution; verify the original session"};
        // Explain only facts about the final answer. An escape can hide a matching ID.
        std::string reason = "No unique verified Codex receipt";
        const auto open = message.find('{');
        if (open == message.npos)
            reason += " (no JSON object)";
        else if (message.find('}', open) == message.npos)
            reason += " (missing closing brace)";
        else if (message.find(j.id) == message.npos && message.find_first_of("\\\x1b") == message.npos)
            reason += " (expected job ID absent)";
        return {"unknown", {}, std::move(reason)};
    } catch (const std::exception&) {
        // Parser and transport exceptions can contain prompt or event data.
        if (!submitted) return {"blocked", {}, "Could not prepare Codex submission"};
        return {"unknown", {}, "Could not verify Codex response"};
    }
}

} // namespace sf
