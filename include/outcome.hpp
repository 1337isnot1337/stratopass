#pragma once
#include "sf.hpp"

#include <climits>

namespace sf {
// Only these providers publish results through a verified receipt.
inline bool receipt_provider(std::string_view name) {
    return name == "codex-agent" || name == "claude" || name == "grok" || name == "gemini" || name == "colab" ||
           name == "colab-ssh" || name == "raft" || name == "dock";
}

inline bool known_provider(std::string_view name) {
    return name == "codex" || name == "ssh" || name == "local" || receipt_provider(name);
}

// Keep invalid or missing names out of account groups in health and stats.
inline std::string account_name(const json &value) {
    if (!value.is_string()) return {};
    const auto &name = value.get_ref<const std::string &>();
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (name.empty() || name.size() > 64 || name.find_first_of("_.-") == 0 ||
        name.find_first_not_of(allowed) != name.npos)
        return {};
    return name;
}

// Only match saved names. An account may have changed providers since the run.
inline bool matches_target(const json &job, std::string_view account, std::string_view provider) {
    const auto matches = [&](const char *key, std::string_view name) {
        if (name.empty()) return true;
        auto it = job.find(key);
        return it != job.end() && it->is_string() && it->get_ref<const std::string &>() == name;
    };
    return matches("provider", provider) && matches("account", account);
}

inline bool active_state(std::string_view state) {
    return state == "queued" || state == "submitting" || state == "running";
}

// A signal belongs to the local client. It cannot establish the remote exit
// status. A failed recovery launch leaves terminal_reopened absent.
inline unsigned gemini_client_signal(const json &m) {
    const auto signal = m.find("terminal_signal");
    if (signal == m.end() || !signal->is_number_integer() ||
        !m.contains("provider") || m.at("provider") != "gemini" ||
        !m.contains("terminal_loss") || m.at("terminal_loss") != "client_exit" ||
        m.contains("terminal_frame_recovered") || m.contains("terminal_resized") ||
        (m.contains("terminal_reopened") && m.at("terminal_reopened") != true))
        return 0;
    const auto n = signal->get<std::uint64_t>();
    return n < 128 ? static_cast<unsigned>(n) : 0;
}

// Count only recorded drops. A short replay or pruned file says nothing
// about how many bytes the original capture retained.
inline bool output_truncated(const json &job) {
    const auto dropped = [&](const char *key) {
        const auto value = job.find(key);
        return value != job.end() && value->is_number_unsigned() && *value != 0;
    };
    return dropped("stdout_dropped") || dropped("stderr_dropped");
}

inline bool valid_program_exit(const json &m) {
    const auto it = m.find("exit");
    if (it == m.end() || !it->is_number_integer()) return false;
    const auto &code = *it;
#ifdef _WIN32
    // Local Windows jobs save the full process status as a signed int.
    const auto provider = m.find("provider");
    if (provider == m.end()) return false;
    if (*provider == "local") {
        if (code.is_number_unsigned()) return code.get<std::uint64_t>() <= INT_MAX;
        const auto status = code.get<std::int64_t>();
        return status >= INT_MIN && status <= INT_MAX;
    }
#endif
    return code.get<std::uint64_t>() <= 255;
}

// Health also reads older records that omit a null exit. Never treat a
// malformed non-null exit as missing, even for an unconfirmed job.
inline bool valid_outcome(const json &m, bool allow_omitted_exit = false) {
    const auto it = m.find("state");
    if (it == m.end() || !it->is_string()) return false;
    const auto &state = it->get_ref<const std::string &>();
    const auto code = m.find("exit");
    if (state == "done" || state == "failed")
        return valid_program_exit(m) && (state == "done") == (*code == 0);
    const bool no_exit = code == m.end() ? allow_omitted_exit : code->is_null();
    if (state == "cancelled")
        return no_exit || (code != m.end() && code->is_number_integer() && *code == 130);
    return no_exit && (active_state(state) || state == "blocked" || state == "unknown" ||
                       state == "awaiting_receipt");
}
} // namespace sf
