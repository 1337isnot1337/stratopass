#include "metrics.hpp"

#include <cstdlib>
#include <optional>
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
bool thread_uuid(std::string_view id) {
    if (id.size() != 36) return false;
    constexpr std::string_view hex = "0123456789abcdefABCDEF";
    for (size_t i = 0; i < id.size(); ++i) {
        const bool dash = i == 8 || i == 13 || i == 18 || i == 23;
        if (dash ? id[i] != '-' : hex.find(id[i]) == hex.npos) return false;
    }
    return true;
}

// A duplicate field can hide a failed turn or a previous answer. Compare
// decoded key counts with each finished object before using any of its data.
json parse_event(std::string_view line) {
    if (line.find('\0') != line.npos) return nullptr;
    struct Invalid {};
    size_t keys[32]{};
    auto validate = [&](int depth, json::parse_event_t kind, json& value) {
        using Event = json::parse_event_t;
        if ((kind == Event::object_start || kind == Event::array_start) && depth >= 32)
            throw Invalid{};
        if (kind == Event::object_start) keys[depth] = 0;
        if (kind == Event::key) ++keys[depth - 1];
        if (kind == Event::object_end && keys[depth] != value.size()) throw Invalid{};
        return true;
    };
    try {
        return json::parse(line.begin(), line.end(), validate, false);
    } catch (const Invalid&) {
        return nullptr;
    }
}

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
        p.stdout_limit = 8 * 1024 * 1024;
        // Only stdout carries events. Job stderr comes from the verified receipt.
        p.stderr_limit = 0;

        save({{"state", "submitting"}});
        submitted = true;
        auto result = execute(p);
        if (result.launch_failed) return {"blocked", {}, "Could not start the Codex CLI"};
        // Preserve a valid thread ID from the captured prefix. An interrupted or
        // clipped final line is not evidence that the CLI emitted malformed JSON.
        const char* delivery_error = nullptr;
        if (result.cancelled) delivery_error = "Codex CLI wait was cancelled";
        else if (result.timed_out) delivery_error = "Codex CLI wait timed out";
        else if (result.stdout_truncated) delivery_error = "Codex CLI event output was truncated";
        else if (result.code != 0) delivery_error = "Codex CLI exited unsuccessfully";
        std::string_view events = result.out;
        std::optional<std::string> answer;
        bool have_thread = false, complete = false;
        bool saw_start = false, single_turn = false;
        json pending_usage;
        while (!events.empty()) {
            // A single event can contain both Base64 tails. Parse directly from the capture.
            const auto nl = events.find('\n');
            if (result.stdout_truncated && nl == events.npos) break;
            const auto line = events.substr(0, nl);
            events.remove_prefix(nl == events.npos ? events.size() : nl + 1);
            if (line.find_first_not_of(" \t\r") == line.npos) continue;
            auto event = parse_event(line);
            const auto kind = event.find("type");
            if (kind == event.end() || !kind->is_string())
                return {"unknown", {}, delivery_error ? delivery_error : "Codex CLI returned an invalid event"};
            const auto& type = kind->get_ref<const std::string&>();
            // Tool-only turns can precede the answer. A later turn must never
            // erase an earlier final answer, including a decline or empty text.
            if (type == "turn.started") {
                if (answer)
                    return {"unknown", {}, "Codex started another turn after a final answer"};
                // A later turn can still supply a receipt. Its counters alone
                // cannot establish the total across several turns.
                single_turn = have_thread && !saw_start && !complete;
                saw_start = true;
                complete = false;
                continue;
            }
            if (type == "error" || type == "turn.failed" || complete)
                return {"unknown", {}, "Codex returned a failed or ambiguous turn"};
            if (type == "thread.started") {
                const auto& id = event.at("thread_id").get_ref<const std::string&>();
                if (have_thread || !thread_uuid(id))
                    return {"unknown", {}, "Codex returned an invalid thread identifier"};
                have_thread = true;
                save({{"remote_id", id}});
            } else if (type == "item.completed") {
                auto& item = event.at("item");
                if (item.at("type") != "agent_message") continue;
                // Older models omit phase. A completed commentary or partial
                // answer is still an intermediate message, even after backfill.
                const auto phase = item.find("phase");
                if (phase != item.end() && !phase->is_null() && *phase != "final_answer") continue;
                if (!have_thread)
                    return {"unknown", {}, "Codex returned an answer before identifying the thread"};
                if (answer)
                    return {"unknown", {}, "Multiple Codex answers; verify the original session"};
                answer = std::move(item.at("text").get_ref<std::string&>());
            } else if (type == "turn.completed") {
                complete = true;
                if (!answer || !single_turn) continue;
                json counts = json::object();
                bool measured = false;
                if (event.contains("usage")) {
                    const auto& usage = event.at("usage");
                    for (auto key : metrics::codex_fields) {
                        auto value = usage.find(key);
                        if (value == usage.end() || !value->is_number_unsigned()) continue;
                        counts[key] = *value;
                        measured |= *value != 0;
                    }
                }
                // Some Cloud CLI versions emit all zeros without a usage event.
                // A completed agent response necessarily used model tokens.
                if (measured) pending_usage = std::move(counts);
            }
        }
        if (delivery_error) return {"unknown", {}, delivery_error};
        if (!complete) {
            if (result.out.find_first_not_of(" \t\r\n") == std::string::npos)
                return {"unknown", {}, "Codex CLI returned no events"};
            return {"unknown", {}, "Codex CLI stream ended before turn completion"};
        }
        if (!answer || answer->empty())
            return {"unknown", {}, "Codex CLI reported turn completion without a final answer"};
        // Only a clean event stream identifies a single completed attempt.
        // Its model usage is independent of whether the program receipt verifies.
        if (!pending_usage.is_null()) save({{"usage", pending_usage}});
        // The answer owns its text. Release the JSONL capture before decoding tails.
        std::string{}.swap(result.out);
        const auto& message = *answer;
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
