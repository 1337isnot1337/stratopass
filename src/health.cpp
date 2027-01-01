#include "metrics.hpp"
#include "outcome.hpp"

#include <algorithm>
#include <array>
#include <charconv>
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

std::string provider_name(const json &value) {
    if (!value.is_string()) return "unknown";
    const auto &name = value.get_ref<const std::string &>();
    if (name == "codex" || name == "ssh" || name == "local" || receipt_provider(name))
        return name;
    return "unknown";
}

// Local CLI observations never establish the remote program's exit status.
const char *cli_reason(const std::string &provider, std::string_view state, const json &message) {
    const auto *text = message.get_ptr<const std::string *>();
    if (!text) return nullptr;
    if (state == "blocked" && (provider == "gemini" || provider == "raft")) {
        // Include the provider-specific messages stored by earlier releases.
        if (*text == terminal_size_error ||
            (provider == "gemini" && *text == "Gemini command too large. Use a smaller script") ||
            (provider == "raft" && *text == "Encoded Raft command must be under 128 KiB"))
            return "command_too_large";
    }
    if (provider == "gemini" && state == "unknown") {
        if (*text == "Gemini terminal input was not confirmed. Check the remote session before retrying")
            return "terminal_input_unconfirmed";
        if (*text == "Gemini terminal capture failed. Check the remote session before retrying")
            return "terminal_capture_failed";
        if (*text == "Gemini session changed or was busy during result recovery. "
                     "Check the remote session before retrying")
            return "session_unverified";
        if (*text == "Conflicting Gemini receipts. Check the remote session before retrying")
            return "receipt_conflict";
    }
    // These messages span multiple failure points in older job records.
    // Neither establishes which step failed or whether a program started.
    if (provider == "gemini" && state == "unknown" &&
        *text == "Gemini submission unconfirmed. Check the remote session before retrying")
        return "submission_unconfirmed";
    if (provider != "codex-agent") return nullptr;
    if (state == "blocked" && *text == "Could not start the Codex CLI") return "cli_launch_failed";
    if (state != "unknown") return nullptr;
    if (*text == "Codex completion could not be confirmed") return "completion_unconfirmed";
    if (*text == "Codex CLI returned no events") return "cli_no_events";
    if (*text == "Codex CLI returned an invalid event") return "cli_invalid_event";
    if (*text == "Codex CLI stream ended before turn completion") return "cli_incomplete_turn";
    if (*text == "Codex CLI wait was cancelled" || *text == "Codex CLI wait timed out")
        return "cli_interrupted";
    if (*text == "Codex CLI event output was truncated") return "cli_output_truncated";
    if (*text == "Codex CLI exited unsuccessfully") return "cli_exit_error";
    return nullptr;
}

// Match only fixed diagnostics from providers that support manual collection.
// A submission failure alone says nothing about the receipt.
bool unconfirmed_receipt(const std::string &provider, const json &message) {
    const auto *text = message.get_ptr<const std::string *>();
    if (!text) return false;
    if (provider == "codex-agent")
        return *text == "Codex CLI reported turn completion without a final answer" ||
               *text == "No unique verified Codex receipt" ||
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

Metric classify(std::string_view state, const json &code) {
    if (state == "done") return Success;
    if (state == "failed") return code == 124 ? PossibleTimeout : ProgramFailed;
    if (active_state(state)) return Active;
    if (state == "cancelled") return Cancelled;
    if (state == "blocked") return Blocked;
    if (state == "awaiting_receipt") return AwaitingReceipt;
    return Unknown;
}

using TokenReadings = std::array<metrics::Reading, metrics::codex_fields.size()>;
using TokenCounters = std::array<metrics::Counter, metrics::codex_fields.size()>;

// History can be incomplete or edited. A malformed sample or an all-zero
// placeholder contributes only to the unknown counts.
TokenReadings token_readings(const json &usage) {
    if (!usage.is_object()) return {};
    TokenReadings readings{};
    bool measured = false;
    for (size_t i = 0; i < readings.size(); ++i) {
        const auto it = usage.find(metrics::codex_fields[i]);
        if (it == usage.end()) continue;
        readings[i] = metrics::number(*it);
        if (!readings[i]) return {};
        measured |= *readings[i] != 0;
    }
    auto exceeds = [&](const char *part, const char *whole) {
        return usage.contains(part) && usage.contains(whole) && usage.at(part) > usage.at(whole);
    };
    if (!measured || exceeds("cached_input_tokens", "input_tokens") ||
        exceeds("reasoning_output_tokens", "output_tokens"))
        return {};
    return readings;
}

struct Summary {
    std::array<size_t, MetricCount> counts{};
    size_t slot_busy = 0; // Subset of blocked jobs for this account, separate from outcome totals.
    metrics::Counter slot_wait_ms;
    size_t queued = 0;
    std::uint64_t oldest_queued_ms = 0;
    size_t in_flight = 0;
    metrics::Reading oldest_in_flight_ms = 0;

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
        if (slot_wait_ms.known) std::cout << " slot_wait_ms=" << slot_wait_ms.text();
        if (queued) std::cout << " queued=" << queued << " oldest_queued_ms=" << oldest_queued_ms;
        if (in_flight) {
            std::cout << " in_flight=" << in_flight;
            if (oldest_in_flight_ms) std::cout << " oldest_in_flight_ms=" << *oldest_in_flight_ms;
        }
        std::cout << '\n';
    }
};
} // namespace

int health(ScanMatchingJobs scan, const Args &args) {
    std::string_view filter;
    bool machine = false, brief = false, since = false;
    unsigned seconds = 86400;
    for (size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--json" && !machine && !brief) {
            machine = true;
        } else if (args[i] == "--brief" && !machine && !brief) {
            brief = true;
        } else if (args[i] == "--account" && filter.empty() && i + 1 < args.size()) {
            check_account_name(args[++i]);
            filter = args[i];
        } else if (args[i] == "--since" && !since && i + 1 < args.size()) {
            since = true;
            const auto &arg = args[++i];
            const auto [end, err] = std::from_chars(arg.data(), arg.data() + arg.size(), seconds);
            if (err != std::errc{} || end != arg.data() + arg.size() || !seconds)
                throw std::invalid_argument("--since requires a positive number of seconds");
        } else {
            throw std::invalid_argument("expected health [--since SECONDS] [--account NAME] [--brief|--json]");
        }
    }

    using namespace std::chrono;
    const std::uint64_t now =
        duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
    Summary overall;
    size_t invalid_count = 0;
    std::map<std::string, Summary> providers, accounts;
    std::map<std::string, TokenCounters> usage_by_account;
    using Key = std::pair<std::uint64_t, std::string>;
    std::map<Key, json, std::greater<>> recent;
    std::set<std::string> collectible;
    size_t declined_count = 0, precondition_count = 0, unconfirmed_count = 0;
    size_t last_screen = 0, reopened = 0, verified_after_reopen = 0;
    size_t resized = 0, verified_after_resize = 0;
    std::map<std::string, size_t> client_signals;
    std::map<std::string, size_t> cli_counts;
    bool limited = false, possible_launch_error = false;
    const auto include = [&](const json &job) {
        const auto *created = field(job, "created_ms").get_ptr<const json::number_unsigned_t *>();
        if (!created || *created > now || now - *created > seconds * 1000ULL) return false;
        if (filter.empty()) return true;
        const auto *account = field(job, "account").get_ptr<const std::string *>();
        return account && *account == filter;
    };
    scan(include, [&](const json &job) {
        const auto time = job.at("created_ms").get<std::uint64_t>();
        // Only validated states may contribute a diagnostic or suggest collection.
        const auto &code = field(job, "exit");
        std::string_view state;
        if (valid_outcome(job, /*allow_omitted_exit=*/true))
            state = job.at("state").get_ref<const std::string &>();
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
        if (machine && provider == "gemini" &&
            (state == "done" || state == "failed" || state == "unknown")) {
            // A later manual collection can change an unconfirmed job to done.
            const bool verified = state != "unknown" && !job.contains("manual");
            if (field(job, "terminal_resized") == true && !job.contains("terminal_reopened")) {
                ++resized;
                if (verified) ++verified_after_resize;
            }
            if (field(job, "terminal_reopened") == true && !job.contains("terminal_frame_recovered") &&
                !job.contains("terminal_resized")) {
                ++reopened;
                if (verified) ++verified_after_reopen;
            } else if (verified && !job.contains("terminal_reopened") &&
                       field(job, "terminal_frame_recovered") == true) {
                ++last_screen;
            }
            if (const auto signal = gemini_client_signal(job))
                ++client_signals[std::to_string(signal)];
        }
        const char *reason = nullptr;
        if (state.empty()) {
            reason = "invalid_metadata";
            ++invalid_count;
        }
        if (!account.empty()) {
            auto &summary = accounts[account];
            summary.add(kind, truncated);
            // A queued job may be doing preflight. Measure its age, never
            // count it as a completed slot wait or infer remote CPU load.
            if (state == "queued" && provider != "local" && provider != "unknown") {
                ++summary.queued;
                summary.oldest_queued_ms = std::max(summary.oldest_queued_ms, now - time);
            }
            if ((state == "submitting" || state == "running") &&
                provider != "local" && provider != "unknown") {
                ++summary.in_flight;
                const auto started = metrics::number(field(job, "started_ms"));
                // A missing start could belong to the oldest job. Do not
                // substitute its creation time, which includes the slot wait.
                auto &age = summary.oldest_in_flight_ms;
                if (!started || *started < time || *started > now)
                    age.reset();
                else if (age)
                    *age = std::max(*age, now - *started);
            }
            const auto budget = metrics::number(field(job, "wait_slot"));
            if (budget && *budget > 0 && *budget <= 86400 && !state.empty() &&
                state != "queued" && provider != "local" && provider != "unknown")
                summary.slot_wait_ms.add(metrics::number(field(job, "slot_wait_ms")));
            if (machine && provider == "codex-agent" && field(job, "mode") == "agent" &&
                (kind == Success || kind == ProgramFailed || kind == PossibleTimeout ||
                 state == "unknown")) {
                const auto values = token_readings(field(job, "usage"));
                auto &counters = usage_by_account[account];
                for (size_t i = 0; i < counters.size(); ++i)
                    counters[i].add(values[i]);
            }
            if (kind == Blocked && provider != "local" && provider != "unknown" &&
                field(job, "exit").is_null() && field(job, "message") == "account slot busy") {
                ++summary.slot_busy;
                reason = "account_slot_busy";
            }
        }
        if (kind == Success || kind == Active || kind == Cancelled) return;
        if ((state == "unknown" || state == "awaiting_receipt") && receipt_provider(provider))
            collectible.insert(provider);
        if (kind == ProgramFailed && (code == 126 || code == 127)) possible_launch_error = true;

        const auto &message = field(job, "message");
        if (const auto *cause = cli_reason(provider, state, message)) {
            reason = cause;
            ++cli_counts[cause];
        } else if (state == "unknown") {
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

        // The scan verifies the job ID. Never copy arbitrary fields or free-form provider messages.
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
                        {"exit", valid_program_exit(job) ? code : json(nullptr)}};
        if (!account.empty()) failure["account"] = account;
        if (reason) failure["reason"] = reason;
        if (state == "unknown") {
            if (const auto signal = gemini_client_signal(job)) failure["terminal_signal"] = signal;
        }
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
    if (cli_counts.contains("command_too_large")) {
        if (!hint.empty()) hint += ' ';
        hint += terminal_size_error;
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
        for (const auto &[cause, count] : cli_counts) report["reason_counts"][cause] = count;
        if (invalid_count) report["reason_counts"]["invalid_metadata"] = invalid_count;
        if (unconfirmed_count) report["reason_counts"]["receipt_unconfirmed"] = unconfirmed_count;
        for (const auto &[name, summary] : providers)
            report["providers"][name] = summary.report();
        size_t busy = 0;
        for (const auto &[name, summary] : accounts) {
            report["accounts"][name] = summary.report();
            if (summary.queued)
                report["account_queue"][name] = {{"jobs", summary.queued},
                                                  {"oldest_ms", summary.oldest_queued_ms}};
            if (summary.in_flight) {
                auto &busy_jobs = report["account_in_flight"][name];
                busy_jobs["jobs"] = summary.in_flight;
                if (summary.oldest_in_flight_ms) busy_jobs["oldest_ms"] = *summary.oldest_in_flight_ms;
            }
            if (summary.slot_wait_ms.known)
                report["account_slot_wait_ms"][name] = summary.slot_wait_ms.report();
            if (summary.slot_busy) {
                report["account_slot_busy_counts"][name] = summary.slot_busy;
                busy += summary.slot_busy;
            }
        }
        if (busy) report["reason_counts"]["account_slot_busy"] = busy;
        if (last_screen || reopened || resized || !client_signals.empty())
            report["gemini_recovery"] = {{"last_screen_verified", last_screen},
                                         {"reopened", reopened},
                                         {"verified_after_reopen", verified_after_reopen},
                                         {"resized", resized},
                                         {"verified_after_resize", verified_after_resize}};
        if (!client_signals.empty()) report["gemini_recovery"]["client_signals"] = client_signals;
        for (const auto &[name, counters] : usage_by_account) {
            for (size_t i = 0; i < counters.size(); ++i) {
                if (!counters[i].known) continue;
                report["account_codex_usage"][name][metrics::codex_fields[i]] = counters[i].report();
            }
        }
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
            if (row.contains("terminal_signal"))
                std::cout << " local_client_signal=" << row.at("terminal_signal");
            std::cout << '\n';
        }
        if (limited) std::cout << "Showing the 10 most recent failures.\n";
        if (!hint.empty()) std::cout << hint << '\n';
    }
    return 0;
}
} // namespace sf
