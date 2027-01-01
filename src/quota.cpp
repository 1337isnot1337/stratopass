#include "sf.hpp"

#include <array>
#include <cstdlib>
#include <set>
#include <utility>

namespace sf {
bool fresh_quota_age(const json &age) {
    return age.is_number_integer() && age >= 0 && age <= 900;
}

namespace {
void require(bool valid) {
    if (!valid) throw std::invalid_argument("invalid quota snapshot");
}

json normalize(const json &row) {
    auto state = row.at("state").get<std::string>();
    require(state == "ready" || state == "unavailable" || state == "stale" ||
            state == "depleted/reserved" || state == "disabled" || state == "busy");
    const auto &busy = row.at("busy");
    const auto &age = row.at("age_s");
    const auto &windows = row.at("remaining_pct");
    require(busy.is_boolean() && (age.is_null() || age.is_number_integer()) && windows.is_object());

    json remaining = json::object();
    bool depleted = false;
    for (const auto *key : {"weekly", "five_hour"}) {
        const auto it = windows.find(key);
        if (it == windows.end()) continue;
        require(it->is_number() && *it >= 0 && *it <= 100);
        if (*it == 0) depleted = true;
        remaining[key] = *it;
    }
    if (state == "ready") {
        if (!fresh_quota_age(age))
            state = "stale";
        else if (remaining.empty())
            state = "unavailable";
        else if (depleted)
            state = "depleted/reserved";
        else if (busy.get<bool>())
            state = "busy";
    }

    // Whitelist fields instead of copying provider-specific account metadata.
    json result = {{"state", state}, {"age_s", age}, {"remaining_pct", std::move(remaining)}};
    if (const auto id = row.find("identity"); id != row.end() && !id->is_null()) {
        const auto &hex = id->get_ref<const std::string &>();
        require(hex.size() == 64 && hex.find_first_not_of("0123456789abcdefABCDEF") == hex.npos);
        auto lower = hex;
        for (auto &c : lower)
            if (c >= 'A' && c <= 'F') c += 'a' - 'A';
        result["identity"] = std::move(lower);
    }
    return result;
}

json parse_snapshot(const std::string &text) {
    require(text.find('\0') == text.npos);
    // Detect duplicate keys before the JSON parser collapses them. Bound nesting
    // even for ignored fields, which can contain arbitrary objects and arrays.
    std::array<std::set<std::string>, 32> keys;
    auto validate = [&](int depth, json::parse_event_t event, json &value) {
        using Event = json::parse_event_t;
        if (event == Event::object_start || event == Event::array_start)
            require(static_cast<size_t>(depth) < keys.size());
        if (event == Event::object_start) keys[depth].clear();
        if (event == Event::key)
            require(keys[depth - 1].insert(value.get_ref<const std::string &>()).second);
        return true;
    };
    const auto rows = json::parse(text, validate, false);
    require(rows.is_object());
    json snapshot = json::object();
    for (const auto &[alias, row] : rows.items()) {
        check_account_name(alias);
        snapshot[alias] = normalize(row);
    }
    return snapshot;
}
} // namespace

json quota_snapshot(const std::string &absolute_bin, const fs::path &cancel_file) {
    try {
        // An adapter may call back into accounts, including via a CLI alias.
        constexpr auto marker = "STRATO_QUOTA_ACTIVE";
        if (std::getenv(marker)) return json::object();
        Proc p;
        p.environment[marker] = "1";
        p.args = {absolute_bin, "accounts"};
        p.cancel_file = cancel_file;
        p.timeout = 5;
        p.limit = 1024 * 1024;
        const auto result = execute(p);
        if (result.code == 0 && !result.launch_failed && !result.cancelled && !result.timed_out &&
            !result.truncated)
            return parse_snapshot(result.out);
    } catch (const std::exception &) {
        // Never expose adapter output, paths or parser diagnostics.
    }
    // An enabled adapter with a failed snapshot vouches for no accounts.
    return json::object();
}
} // namespace sf
