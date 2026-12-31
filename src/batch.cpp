#include "sf.hpp"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <iostream>
#include <limits>
#include <thread>
#include <utility>

namespace sf {
namespace {
struct Result {
    int code;
    json job;
};

Result invoke_run(const std::string& self, const Args& args, bool dry) {
    Proc proc;
    proc.args = {self, "run"};
    if (dry) proc.args.push_back("--dry-run");
    proc.args.push_back("--json");
    proc.args.insert(proc.args.end(), args.begin(), args.end());
    // The run process owns the provider timeout, cancellation and final state write.
    if (!dry) proc.timeout = std::numeric_limits<int>::max();
    proc.limit = 4 * 1024 * 1024;
    const Capture child = execute(proc);
    json job = json::parse(child.out, nullptr, false);
    if (!job.is_object() || child.truncated || child.timed_out || child.cancelled) {
        const auto reason = child.err.empty() ? "run did not return a complete job" : child.err;
        return {child.code ? child.code : 1, {{"state", "unknown"}, {"message", reason}}};
    }
    return {child.code, std::move(job)};
}
} // namespace

int batch(const Args& args, const std::string& self) {
    if (args.empty()) throw std::invalid_argument("batch requires a JSON file");
    size_t jobs = 2;
    bool dry = false, as_json = false, have_jobs = false;
    for (size_t i = 1; i < args.size(); ++i) {
        if (args[i] == "--dry-run") dry = true;
        else if (args[i] == "--json") as_json = true;
        else if (args[i] == "--jobs" && !have_jobs && i + 1 < args.size()) {
            have_jobs = true;
            const auto& n = args[++i];
            const auto end = n.data() + n.size();
            const auto [ptr, ec] = std::from_chars(n.data(), end, jobs);
            if (ec != std::errc{} || ptr != end || jobs < 1 || jobs > 10)
                throw std::invalid_argument("--jobs must be an integer from 1 to 10");
        } else throw std::invalid_argument("invalid batch option: " + args[i]);
    }

    const auto data = read_file(args.front(), 1024 * 1024);
    const json manifest = json::parse(data, nullptr, false);
    if (data.find('\0') != std::string::npos || !manifest.is_array() || manifest.empty())
        throw std::invalid_argument("expected a nonempty JSON array of run argument arrays");
    if (manifest.size() > 256)
        throw std::invalid_argument("batch accepts at most 256 jobs");

    std::vector<Args> commands;
    std::vector<Result> results;
    for (const auto& row : manifest) {
        const auto label = "batch entry " + std::to_string(commands.size() + 1) + ": ";
        if (!row.is_array() || row.empty())
            throw std::invalid_argument(label + "expected a nonempty array");
        auto& command = commands.emplace_back();
        bool options = true;
        for (const auto& arg : row) {
            if (!arg.is_string() || arg.get_ref<const std::string&>().find('\0') != std::string::npos)
                throw std::invalid_argument(label + "expected strings without NUL");
            if (arg == "--") options = false;
            if (options && (arg == "--dry-run" || arg == "--json"))
                throw std::invalid_argument(label + "use --dry-run and --json on batch only");
            command.push_back(arg.get<std::string>());
        }
        auto& plan = results.emplace_back(invoke_run(self, command, true));
        if (plan.code != 0)
            throw std::invalid_argument(label + plan.job.value("message", "run validation failed"));
    }

    if (!dry) {
        std::atomic_size_t next{0};
        std::vector<std::jthread> workers;
        for (size_t n = 0; n < std::min(jobs, commands.size()); ++n) {
            // Each worker claims a distinct result slot. Neither vector resizes here.
            workers.emplace_back([&next, &commands, &results, &self] {
                for (;;) {
                    const size_t i = next.fetch_add(1);
                    if (i >= commands.size()) return;
                    try {
                        results[i] = invoke_run(self, commands[i], false);
                    } catch (const std::exception& e) {
                        results[i] = {1, {{"state", "unknown"}, {"message", e.what()}}};
                    }
                }
            });
        }
    } // All workers join before reporting in input order.

    int code = 0;
    json report = json::array();
    for (auto& result : results) {
        if (!code) code = result.code;
        report.push_back(std::move(result.job));
    }
    std::cout << report.dump(as_json ? -1 : 2, ' ', false, json::error_handler_t::replace) << '\n';
    return code;
}
} // namespace sf
