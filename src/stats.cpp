#include "metrics.hpp"
#include "outcome.hpp"

#include <algorithm>
#include <utility>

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

using metrics::number;
using metrics::Reading;

Reading elapsed(Reading start, Reading end) {
    if (!start || !end || *end < *start) return std::nullopt;
    return *end - *start;
}

std::pair<Reading, Reading> job_times(const json& job) {
    const auto start = number(field(job, "started_ms"));
    // A manual collection finishes whenever the user imports the receipt.
    const auto end = field(job, "manual") == true ? Reading{} : number(field(job, "finished_ms"));
    return {elapsed(number(field(job, "created_ms")), start), elapsed(start, end)};
}

struct Summary {
    size_t jobs = 0, unknown_exit = 0;
    std::map<std::string, size_t> states;
    metrics::Counter delay, wall, success, error, input, output;

    void add(const json& job) {
        ++jobs;
        const auto state = label(field(job, "state"));
        ++states[state];
        if (!field(job, "exit").is_number_integer()) ++unknown_exit;

        const auto [wait, duration] = job_times(job);
        delay.add(wait);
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

// Keep samples only for --timings. Each duration uses its own known values.
struct Durations {
    std::vector<std::uint64_t> values;

    void add(Reading value) {
        if (value) values.push_back(*value);
    }

    // Nearest ranks ceil(n/2) and ceil(19*n/20), indexed from zero.
    // Partition at p95 first so the second selection leaves it undisturbed.
    std::pair<std::uint64_t, std::uint64_t> ranks() {
        const auto n = values.size();
        auto high = values.begin() + (n - 1 - n / 20);
        auto middle = values.begin() + (n - 1) / 2;
        std::nth_element(values.begin(), high, values.end());
        if (middle != high) std::nth_element(values.begin(), middle, high);
        return {*middle, *high};
    }

    json report() {
        if (values.empty()) return {{"known", 0}, {"p50", nullptr}, {"p95", nullptr}};
        const auto [middle, high] = ranks();
        return {{"known", values.size()}, {"p50", middle}, {"p95", high}};
    }

    void print(const char* name) {
        std::string middle = "-", high = "-";
        if (!values.empty()) {
            const auto [p50, p95] = ranks();
            middle = std::to_string(p50);
            high = std::to_string(p95);
        }
        std::printf(" %s_n=%zu %s_p50_ms=%s %s_p95_ms=%s", name, values.size(),
                    name, middle.c_str(), name, high.c_str());
    }
};

struct Timings {
    size_t jobs = 0;
    Durations delay, wall, slot;

    void add(const json& job) {
        ++jobs;
        const auto [wait, duration] = job_times(job);
        delay.add(wait);
        wall.add(duration);

        const auto value = number(field(job, "slot_wait_ms"));
        if (!value || !valid_outcome(job, /*allow_omitted_exit=*/true) ||
            account_name(field(job, "account")).empty()) return;
        const auto provider = label(field(job, "provider"));
        if (known_provider(provider) &&
            metrics::timed_wait(field(job, "wait_slot"), job.at("state").get_ref<const std::string&>(), provider))
            slot.add(value);
    }

    json report() {
        return {{"jobs", jobs}, {"start_delay_ms", delay.report()}, {"wall_ms", wall.report()},
                {"slot_wait_ms", slot.report()}};
    }

    void print(const std::string& name) {
        std::printf("%s jobs=%zu", name.c_str(), jobs);
        delay.print("start");
        wall.print("wall");
        slot.print("slot");
        std::putchar('\n');
    }
};

template<class Report>
int summarize(ScanMatchingJobs scan, const ReportOptions& options) {
    Report overall, unassigned;
    std::map<std::string, Report> groups;
    scan(options, [&](const json& job) {
        overall.add(job);
        const auto name = options.by_account ? account_name(field(job, "account"))
                                             : label(field(job, "provider"));
        if (name.empty()) unassigned.add(job);
        else groups[name].add(job);
    });
    if (options.machine) {
        const char* key = options.by_account ? "accounts" : "providers";
        json report = {{"overall", overall.report()}, {key, json::object()}};
        for (auto& [name, summary] : groups) report[key][name] = summary.report();
        if (unassigned.jobs) report["unassigned"] = unassigned.report();
        std::puts(report.dump().c_str());
    } else {
        for (auto& [name, summary] : groups)
            summary.print(options.by_account ? "account " + name : name);
        if (unassigned.jobs) unassigned.print("unassigned");
        overall.print("overall");
    }
    return 0;
}

} // namespace

int stats(ScanMatchingJobs scan, const Args& args) {
    const ReportOptions options(args, ReportOptions::View::stats);
    return options.timings ? summarize<Timings>(scan, options) : summarize<Summary>(scan, options);
}

} // namespace sf
