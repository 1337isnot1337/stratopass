#include "metrics.hpp"
#include "outcome.hpp"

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

struct Summary {
    size_t jobs = 0, unknown_exit = 0;
    std::map<std::string, size_t> states;
    metrics::Counter delay, wall, success, error, input, output;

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

int stats(ScanMatchingJobs scan, const Args& args) {
    const ReportOptions options(args, ReportOptions::View::stats);
    Summary overall, unassigned;
    std::map<std::string, Summary> groups;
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
        for (const auto& [name, summary] : groups) report[key][name] = summary.report();
        if (unassigned.jobs) report["unassigned"] = unassigned.report();
        std::puts(report.dump().c_str());
    } else {
        for (const auto& [name, summary] : groups)
            summary.print(options.by_account ? "account " + name : name);
        if (unassigned.jobs) unassigned.print("unassigned");
        overall.print("overall");
    }
    return 0;
}

} // namespace sf
