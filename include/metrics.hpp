#pragma once
#include "sf.hpp"

#include <array>

namespace sf::metrics {
// Only these provider counters may be stored or included in account reports.
inline constexpr std::array codex_fields{
    "input_tokens",  "cached_input_tokens",     "cache_write_input_tokens",
    "output_tokens", "reasoning_output_tokens", "total_tokens"};

using Reading = std::optional<std::uint64_t>;

inline Reading number(const json& value) {
    if (!value.is_number_integer()) return std::nullopt;
    if (!value.is_number_unsigned() && value < 0) return std::nullopt;
    return value.get<std::uint64_t>();
}

inline bool timed_wait(const json& budget, std::string_view state, std::string_view provider) {
    const auto seconds = number(budget);
    return seconds && *seconds > 0 && *seconds <= 86400 && !state.empty() &&
           state != "queued" && provider != "local" && provider != "unknown";
}

struct Counter {
    std::uint64_t total = 0;
    size_t known = 0, unknown = 0;
    bool overflow = false;

    void add(Reading value) {
        if (!value) {
            ++unknown;
            return;
        }
        ++known;
        if (overflow) return;
        if (*value > UINT64_MAX - total) {
            overflow = true;
            return;
        }
        total += *value;
    }

    json report() const {
        if (overflow)
            return {{"known", known}, {"unknown", unknown}, {"total", nullptr},
                    {"mean", nullptr}, {"overflow", true}};
        const auto mean = known ? json(static_cast<double>(total) / static_cast<double>(known))
                                : json(nullptr);
        return {{"known", known}, {"unknown", unknown},
                {"total", known ? json(total) : json(nullptr)}, {"mean", mean}};
    }

    std::string text() const {
        if (overflow) return unknown ? "overflow+?" : "overflow";
        if (!known) return unknown ? "?" : "-";
        return std::to_string(total) + (unknown ? "+?" : "");
    }
};

} // namespace sf::metrics
