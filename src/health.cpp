#include "sf.hpp"

#include <array>
#include <charconv>
#include <climits>
#include <chrono>
#include <iostream>
#include <iterator>
#include <utility>

namespace sf {
namespace {
const json &field(const json &job, const char *key) {
    static const json missing = nullptr;
    const auto it = job.find(key);
    return it == job.end() ? missing : *it;
}

std::string provider_name(const json &value) {
    for (const char *name : {"codex", "ssh", "dock", "raft", "colab", "colab-ssh", "gemini",
                             "codex-agent", "claude", "local"})
        if (value == name) return name;
    return "unknown";
}

std::string account_name(const json &value) {
    if (!value.is_string()) return {};
    const auto &name = value.get_ref<const std::string &>();
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (name.empty() || name.size() > 64 || name.find_first_of("_.-") == 0 ||
        name.find_first_not_of(allowed) != name.npos)
        return {};
    return name;
}

std::optional<int> exit_code(const json &value) {
    if (!value.is_number_integer()) return {};
    if (value.is_number_unsigned() && value.get<std::uint64_t>() > INT_MAX) return {};
    const auto code = value.get<std::int64_t>();
    if (code < INT_MIN || code > INT_MAX) return {};
    return static_cast<int>(code);
}

// Store just the counters per alias. Text omits zero counts, JSON always includes every key.
enum Metric {
    Jobs,
    Success,
    ProgramFailed,
    PossibleTimeout,
    Blocked,
    Unknown,
    AwaitingReceipt,
    Cancelled,
    Active,
    Truncated,
    MetricCount
};
constexpr std::array labels{"jobs",    "success",  "program_failed",   "possible_timeout",
                            "blocked", "unknown",  "awaiting_receipt", "cancelled",
                            "active",  "truncated"};
static_assert(labels.size() == MetricCount);

Metric classify(const json &state, std::optional<int> code) {
    if (state == "done" && code == 0) return Success;
    if (state == "failed" && code && *code != 0) return code == 124 ? PossibleTimeout : ProgramFailed;
    if (state == "queued" || state == "submitting" || state == "running") return Active;
    if (state == "cancelled") return Cancelled;
    if (state == "blocked") return Blocked;
    if (state == "awaiting_receipt") return AwaitingReceipt;
    return Unknown;
}

struct Summary {
    std::array<size_t, MetricCount> counts{};

    void add(Metric kind, bool truncated) {
        ++counts[Jobs];
        ++counts[kind];
        if (truncated) ++counts[Truncated];
    }

    json report() const {
        json result = json::object();
        for (size_t i = 0; i < labels.size(); ++i)
            result[labels[i]] = counts[i];
        return result;
    }

    void print(const std::string &name) const {
        std::cout << name;
        for (size_t i = 0; i < labels.size(); ++i)
            if (counts[i] || i == Jobs) std::cout << ' ' << labels[i] << '=' << counts[i];
        std::cout << '\n';
    }
};
} // namespace

int health(ScanJobs scan, const Args &args) {
    bool machine = false, since = false;
    unsigned seconds = 86400;
    for (size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--json" && !machine) {
            machine = true;
        } else if (args[i] == "--since" && !since && i + 1 < args.size()) {
            since = true;
            const auto &arg = args[++i];
            const auto [end, err] = std::from_chars(arg.data(), arg.data() + arg.size(), seconds);
            if (err != std::errc{} || end != arg.data() + arg.size() || !seconds)
                throw std::invalid_argument("--since requires a positive number of seconds");
        } else {
            throw std::invalid_argument("expected health [--since SECONDS] [--json]");
        }
    }

    using namespace std::chrono;
    const std::uint64_t now =
        duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
    Summary overall;
    std::map<std::string, Summary> providers, accounts;
    using Key = std::pair<std::uint64_t, std::string>;
    std::map<Key, json, std::greater<>> recent;
    bool limited = false, possible_launch_error = false;
    scan([&](const json &job) {
        const auto &created = field(job, "created_ms");
        if (!created.is_number_unsigned()) return;
        const auto time = created.get<std::uint64_t>();
        if (time > now || now - time > seconds * 1000ULL) return;

        const auto provider = provider_name(field(job, "provider"));
        const auto account = account_name(field(job, "account"));
        const auto code = exit_code(field(job, "exit"));
        const auto kind = classify(field(job, "state"), code);
        auto dropped = [&](const char *key) {
            const auto &value = field(job, key);
            return value.is_number_unsigned() && value != 0;
        };
        const bool truncated = dropped("stdout_dropped") || dropped("stderr_dropped");
        overall.add(kind, truncated);
        providers[provider].add(kind, truncated);
        if (!account.empty()) accounts[account].add(kind, truncated);
        if (kind == Success || kind == Active || kind == Cancelled) return;
        if (kind == ProgramFailed && (code == 126 || code == 127)) possible_launch_error = true;

        // scan_history verifies the job ID. Never copy arbitrary fields or free-form provider messages.
        const auto &id = job.at("id").get_ref<const std::string &>();
        Key key{time, id};
        if (recent.size() == 10) {
            limited = true;
            auto oldest = std::prev(recent.end());
            if (key <= oldest->first) return;
            recent.erase(oldest);
        }
        json failure = {{"id", id},
                        {"created_ms", time},
                        {"provider", provider},
                        {"kind", labels[kind]},
                        {"exit", code ? json(*code) : json(nullptr)}};
        if (!account.empty()) failure["account"] = account;
        recent.emplace(std::move(key), std::move(failure));
    });

    std::string hint;
    if (overall.counts[Unknown] || overall.counts[AwaitingReceipt])
        hint = "Unverified jobs may have run. Check the original workspace before retrying. "
               "Use stratopass status ID and, for a matching receipt, stratopass collect ID FILE.";
    if (possible_launch_error) {
        if (!hint.empty()) hint += ' ';
        hint +=
            "Exit 126 or 127 can indicate a launch error. Check the executable and working directory.";
    }
    if (machine) {
        json report = {{"since_seconds", seconds},
                       {"overall", overall.report()},
                       {"providers", json::object()},
                       {"accounts", json::object()},
                       {"recent_failures", json::array()},
                       {"recent_failures_truncated", limited},
                       {"hint", hint}};
        for (const auto &[name, summary] : providers)
            report["providers"][name] = summary.report();
        for (const auto &[name, summary] : accounts)
            report["accounts"][name] = summary.report();
        for (auto &[key, row] : recent)
            report["recent_failures"].push_back(std::move(row));
        std::cout << report << '\n';
    } else {
        std::cout << "Local jobs created in the last " << seconds << " seconds\n";
        overall.print("overall");
        for (const auto &[name, summary] : providers)
            summary.print("provider=" + name);
        for (const auto &[name, summary] : accounts)
            summary.print("account=" + name);
        for (const auto &[key, row] : recent) {
            std::cout << key.second << ' ' << row.at("provider").get<std::string>();
            if (row.contains("account"))
                std::cout << " account=" << row.at("account").get<std::string>();
            std::cout << ' ' << row.at("kind").get<std::string>() << " exit=" << row.at("exit") << '\n';
        }
        if (limited) std::cout << "Showing the 10 most recent failures.\n";
        if (!hint.empty()) std::cout << hint << '\n';
    }
    return 0;
}
} // namespace sf
