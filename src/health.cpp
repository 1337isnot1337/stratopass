#include "sf.hpp"

#include <array>
#include <charconv>
#include <climits>
#include <chrono>
#include <iostream>
#include <iterator>
#include <set>
#include <utility>

namespace sf {
namespace {
const json &field(const json &job, const char *key) {
    static const json missing = nullptr;
    const auto it = job.find(key);
    return it == job.end() ? missing : *it;
}

// Match the providers accepted by collect. SSH, Codex SSH and local jobs have no receipt.
const std::set<std::string> receipt_providers{"codex-agent", "claude", "gemini", "colab",
                                              "colab-ssh",   "raft",   "dock"};

std::string provider_name(const json &value) {
    if (!value.is_string()) return "unknown";
    const auto &name = value.get_ref<const std::string &>();
    if (name == "codex" || name == "ssh" || name == "local" || receipt_providers.contains(name))
        return name;
    return "unknown";
}

// Match only fixed diagnostics from providers that support manual collection.
// A submission failure alone says nothing about the receipt.
bool unconfirmed_receipt(const std::string &provider, const json &message) {
    const auto *text = message.get_ptr<const std::string *>();
    if (!text) return false;
    if (provider == "codex-agent")
        return *text == "No unique verified Codex receipt" ||
               *text == "No unique verified Codex receipt (no JSON object)" ||
               *text == "No unique verified Codex receipt (missing closing brace)" ||
               *text == "No unique verified Codex receipt (expected job ID absent)";
    if (provider == "gemini")
        return *text == "Gemini disconnected without a verified receipt. "
                        "Check the remote session before retrying" ||
               *text == "Could not capture Gemini terminal output. "
                        "Check the remote session before retrying" ||
               *text == "Could not verify or save Gemini receipt. "
                        "Check the remote session before retrying";
    if (provider == "colab")
        return *text == "Colab interrupted without a receipt. Check colab sessions" ||
               *text == "No Colab receipt. Check colab sessions before retrying";
    if (provider == "colab-ssh")
        return *text == "No verified Colab SSH result. Inspect the session before retrying";
    return provider == "raft" && *text == "No verified Raft receipt. Check the box before retrying";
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
    const auto *value = state.get_ptr<const std::string *>();
    if (!value) return Unknown;
    if (*value == "done" && code == 0) return Success;
    if (*value == "failed" && code && *code != 0) return code == 124 ? PossibleTimeout : ProgramFailed;
    if (*value == "queued" || *value == "submitting" || *value == "running") return Active;
    if (*value == "cancelled") return Cancelled;
    if (*value == "blocked") return Blocked;
    if (*value == "awaiting_receipt") return AwaitingReceipt;
    return Unknown;
}

struct Summary {
    std::array<size_t, MetricCount> counts{};
    size_t slot_busy = 0; // Subset of blocked jobs for this account, separate from outcome totals.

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
        if (slot_busy) std::cout << " slot_busy=" << slot_busy;
        std::cout << '\n';
    }
};
} // namespace

int health(ScanJobs scan, const Args &args) {
    bool machine = false, brief = false, since = false;
    unsigned seconds = 86400;
    for (size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--json" && !machine && !brief) {
            machine = true;
        } else if (args[i] == "--brief" && !machine && !brief) {
            brief = true;
        } else if (args[i] == "--since" && !since && i + 1 < args.size()) {
            since = true;
            const auto &arg = args[++i];
            const auto [end, err] = std::from_chars(arg.data(), arg.data() + arg.size(), seconds);
            if (err != std::errc{} || end != arg.data() + arg.size() || !seconds)
                throw std::invalid_argument("--since requires a positive number of seconds");
        } else {
            throw std::invalid_argument("expected health [--since SECONDS] [--brief|--json]");
        }
    }

    using namespace std::chrono;
    const std::uint64_t now =
        duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
    Summary overall;
    std::map<std::string, Summary> providers, accounts;
    using Key = std::pair<std::uint64_t, std::string>;
    std::map<Key, json, std::greater<>> recent;
    std::set<std::string> collectible;
    size_t declined_count = 0, precondition_count = 0, unconfirmed_count = 0;
    bool limited = false, possible_launch_error = false;
    scan([&](const json &job) {
        const auto &created = field(job, "created_ms");
        if (!created.is_number_unsigned()) return;
        const auto time = created.get<std::uint64_t>();
        if (time > now || now - time > seconds * 1000ULL) return;

        const auto code = exit_code(field(job, "exit"));
        const auto &state = field(job, "state");
        const auto kind = classify(state, code);
        auto dropped = [&](const char *key) {
            const auto &value = field(job, key);
            return value.is_number_unsigned() && value != 0;
        };
        const bool truncated = dropped("stdout_dropped") || dropped("stderr_dropped");
        overall.add(kind, truncated);
        if (brief) return;

        const auto provider = provider_name(field(job, "provider"));
        const auto account = account_name(field(job, "account"));
        providers[provider].add(kind, truncated);
        const char *reason = nullptr;
        if (!account.empty()) {
            auto &summary = accounts[account];
            summary.add(kind, truncated);
            if (kind == Blocked && provider != "local" && provider != "unknown" &&
                field(job, "exit").is_null() && field(job, "message") == "account slot busy") {
                ++summary.slot_busy;
                reason = "account_slot_busy";
            }
        }
        if (kind == Success || kind == Active || kind == Cancelled) return;
        if ((state == "unknown" || state == "awaiting_receipt") && receipt_providers.contains(provider))
            collectible.insert(provider);
        if (kind == ProgramFailed && (code == 126 || code == 127)) possible_launch_error = true;

        if (state == "unknown") {
            const auto &message = field(job, "message");
            if (provider == "codex-agent" &&
                message == "Codex reported it declined execution; verify the original session") {
                reason = "provider_declined";
                ++declined_count;
            } else if (provider == "gemini" &&
                       message == "Gemini remote terminal failed a precondition. Check the original "
                                  "session and workspace before retrying") {
                reason = "remote_precondition_failed";
                ++precondition_count;
            } else if (unconfirmed_receipt(provider, message)) {
                reason = "receipt_unconfirmed";
                ++unconfirmed_count;
            }
        }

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
        if (reason) failure["reason"] = reason;
        if (kind == Unknown || kind == AwaitingReceipt) {
            const auto &remote = field(job, "remote_id");
            failure["has_remote_id"] =
                remote.is_string() && !remote.get_ref<const std::string &>().empty();
        }
        recent.emplace(std::move(key), std::move(failure));
    });

    if (brief) {
        overall.print("overall");
        return 0;
    }

    std::string hint;
    if (overall.counts[Unknown] || overall.counts[AwaitingReceipt])
        hint = "Unverified jobs may have run. Check stratopass status ID and the original workspace "
               "before retrying.";
    if (declined_count) hint += " Honor Codex refusals and do not retry automatically.";
    if (precondition_count) hint += " Check terminal readiness in the original Gemini session.";
    if (unconfirmed_count)
        hint += " Look for a single final JSON receipt with the same job ID in the original session.";
    if (!collectible.empty()) {
        hint += " For matching receipts from ";
        for (const auto &name : collectible) {
            if (name != *collectible.begin()) hint += ", ";
            hint += name;
        }
        hint += " only, use stratopass collect ID FILE.";
    }
    if (possible_launch_error) {
        if (!hint.empty()) hint += ' ';
        hint +=
            "Exit 126 or 127 can indicate a launch error. Check the executable and working directory.";
    }
    if (machine) {
        json report = {{"since_seconds", seconds},
                       {"overall", overall.report()},
                       {"reason_counts", {{"provider_declined", declined_count},
                                          {"remote_precondition_failed", precondition_count}}},
                       {"providers", json::object()},
                       {"accounts", json::object()},
                       {"recent_failures", json::array()},
                       {"recent_failures_truncated", limited},
                       {"hint", hint}};
        if (unconfirmed_count) report["reason_counts"]["receipt_unconfirmed"] = unconfirmed_count;
        for (const auto &[name, summary] : providers)
            report["providers"][name] = summary.report();
        size_t busy = 0;
        for (const auto &[name, summary] : accounts) {
            report["accounts"][name] = summary.report();
            if (summary.slot_busy) {
                report["account_slot_busy_counts"][name] = summary.slot_busy;
                busy += summary.slot_busy;
            }
        }
        if (busy) report["reason_counts"]["account_slot_busy"] = busy;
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
            std::cout << ' ' << row.at("kind").get<std::string>() << " exit=" << row.at("exit");
            if (row.contains("has_remote_id")) std::cout << " has_remote_id=" << row.at("has_remote_id");
            if (row.contains("reason")) std::cout << " reason=" << row.at("reason").get<std::string>();
            std::cout << '\n';
        }
        if (limited) std::cout << "Showing the 10 most recent failures.\n";
        if (!hint.empty()) std::cout << hint << '\n';
    }
    return 0;
}
} // namespace sf
