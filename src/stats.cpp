#include "sf.hpp"

namespace sf {
namespace {

const json& field(const json& object, const char* key) {
    static const json missing = nullptr;
    const auto it = object.find(key);
    return it == object.end() ? missing : *it;
}

std::string label(const json& value) {
    if (!value.is_string() || value.get_ref<const std::string&>().empty()) return "unknown";
    return value.get<std::string>();
}

using Reading = std::optional<std::uint64_t>;

Reading number(const json& value) {
    if (!value.is_number_integer()) return std::nullopt;
    if (!value.is_number_unsigned() && value < 0) return std::nullopt;
    return value.get<std::uint64_t>();
}

Reading elapsed(Reading start, Reading end) {
    if (!start || !end || *end < *start) return std::nullopt;
    return *end - *start;
}

struct Metric {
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

struct Summary {
    size_t jobs = 0, unknown_exit = 0;
    std::map<std::string, size_t> states;
    Metric delay, wall, success, error, input, output;

    void add(const json& job) {
        ++jobs;
        const auto state = label(field(job, "state"));
        ++states[state];
        if (!field(job, "exit").is_number_integer()) ++unknown_exit;

        const auto start = number(field(job, "started_ms"));
        delay.add(elapsed(number(field(job, "created_ms")), start));
        const auto duration = elapsed(start, number(field(job, "finished_ms")));
        wall.add(duration);
        // A nonzero exit can also mean cancellation.
        if (state == "done") success.add(duration);
        if (state == "failed") error.add(duration);

        const auto& usage = field(job, "usage");
        input.add(number(field(usage, "input_tokens")));
        output.add(number(field(usage, "output_tokens")));
    }

    json report() const {
        return {{"jobs", jobs}, {"states", states}, {"unknown_exit", unknown_exit},
                {"start_delay_ms", delay.report()}, {"wall_ms", wall.report()},
                {"success_wall_ms", success.report()}, {"error_wall_ms", error.report()},
                {"input_tokens", input.report()}, {"output_tokens", output.report()}};
    }

    void print(const std::string& name) const {
        std::printf("%s jobs=%zu", name.c_str(), jobs);
        for (const auto& [state, count] : states)
            std::printf(" %s=%zu", state.c_str(), count);
        std::printf(" unknown_exit=%zu start_delay_ms=%s wall_ms=%s success_wall_ms=%s"
                    " error_wall_ms=%s input_tokens=%s output_tokens=%s\n",
                    unknown_exit, delay.text().c_str(), wall.text().c_str(),
                    success.text().c_str(), error.text().c_str(),
                    input.text().c_str(), output.text().c_str());
    }
};

} // namespace

int stats(const json& jobs, bool as_json) {
    Summary overall;
    std::map<std::string, Summary> providers;
    for (const auto& job : jobs) {
        overall.add(job);
        providers[label(field(job, "provider"))].add(job);
    }
    if (as_json) {
        json report = {{"overall", overall.report()}, {"providers", json::object()}};
        for (const auto& [name, summary] : providers)
            report["providers"][name] = summary.report();
        std::puts(report.dump().c_str());
    } else {
        for (const auto& [name, summary] : providers) summary.print(name);
        overall.print("overall");
    }
    return 0;
}

} // namespace sf
