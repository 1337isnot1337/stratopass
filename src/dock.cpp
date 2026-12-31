#include "sf.hpp"

#include <algorithm>
#include <chrono>
#include <string_view>
#include <thread>
#include <utility>

namespace sf {
namespace {
using namespace std::chrono_literals;

bool valid_name(const std::string &name) {
    constexpr auto allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-";
    return !name.empty() && name.size() <= 63 && name.find_first_of("._-") != 0 &&
           name.find_first_not_of(allowed) == std::string::npos;
}

json reply(const Capture &c) {
    if (c.code != 0 || c.truncated || c.timed_out || c.cancelled) return nullptr;
    return json::parse(c.out, nullptr, false);
}

bool portal(const json &list, const std::string &name) {
    if (!list.is_array()) return false;
    // Dock also marks manually registered SSH aliases as provider "codex".
    for (const auto &w : list) {
        if (!w.is_object() || !w.contains("name") || w["name"] != name) continue;
        return w.contains("provider") && w["provider"] == "codex" && w.contains("transport") &&
               w["transport"] == "portal" && w.contains("environment") && w["environment"].is_string() &&
               w["environment"] != "";
    }
    return false;
}

} // namespace

Outcome run_dock(const Job &j, const Save &save) {
    if (!valid_name(j.workspace) || j.timeout <= 0 ||
        (j.script.empty() && (j.argv.empty() || j.argv.front().empty())))
        return {"blocked", {}, "Dock requires a valid workspace, a positive timeout and a command"};

    auto dock = [&](Args args, int timeout = 30, size_t limit = 1024 * 1024) {
        Proc p;
        args.insert(args.begin(), j.bin.empty() ? "dock" : j.bin);
        p.args = std::move(args);
        p.timeout = timeout;
        p.limit = limit;
        try {
            return execute(p);
        } catch (const std::exception &) {
            // Transport errors after launch cannot establish whether the command ran.
            return Capture{};
        }
    };
    const auto cancel = j.dir / "cancel";
    if (fs::exists(cancel)) return {"cancelled", 130, "Cancelled before submission"};
    // Dock merges the command's file descriptors. The wrapper preserves both
    // byte streams and records the program's exit independently of the SSH job.
    std::string source;
    try {
        source = python_source(j);
    } catch (const std::exception &) {
        return {"blocked", {}, "Could not prepare Dock command or script"};
    }
    // Dock puts its supervisor, quoting and workspace checks into the same
    // SSH argument. Reserve 16 KiB under Linux's 128 KiB argument limit.
    if (source.size() >= 112 * 1024)
        return {"blocked", {}, "Encoded Dock command too large (112 KiB limit). Stage files separately"};
    if (!portal(reply(dock({"ls", "--json"})), j.workspace))
        return {"blocked", {}, "Check dock ls --json for a registered Codex portal workspace"};
    // -w prevents implicit provisioning and worktree uploads. Let the wrapper
    // finish its timeout cleanup and flush the receipt before Dock kills it.
    Args args{
        "run", "-w",      j.workspace, "-d", "--json", "--for", std::to_string(j.timeout + 15LL) + "s",
        "--",  "python3", "-I",        "-c"};
    args.push_back(std::move(source));
    if (fs::exists(cancel)) return {"cancelled", 130, "Cancelled before submission"};
    save({{"state", "submitting"}});
    const auto ack = reply(dock(std::move(args), 90));
    const std::string prefix = j.workspace + ":";
    const auto id = ack.is_object() && ack.contains("job") && ack["job"].is_string()
                        ? ack["job"].get<std::string>()
                        : std::string{};
    if (!ack.contains("workspace") || ack["workspace"] != j.workspace || !id.starts_with(prefix) ||
        id.size() != prefix.size() + 32 ||
        id.find_first_not_of("0123456789abcdefABCDEF", prefix.size()) != std::string::npos)
        return {"unknown",
                {},
                "Unconfirmed submission. Check dock jobs -w " + j.workspace + " --json before retrying"};
    save({{"state", "running"}, {"remote_id", id}});

    using Clock = std::chrono::steady_clock;
    auto deadline = Clock::now() + std::chrono::seconds(j.timeout) + 45s;
    auto delay = 100ms;
    bool cancel_sent = false;
    int failures = 0;
    while (Clock::now() < deadline) {
        if (!cancel_sent && fs::exists(cancel)) {
            dock({"cancel", id});
            cancel_sent = true; // Only status can confirm cancellation.
            deadline = Clock::now() + 30s;
            delay = 100ms;
        }
        const auto started = Clock::now();
        auto status = reply(dock({"status", id, "--json"}));
        if (status.is_null()) {
            if (++failures == 3) break;
        } else {
            failures = 0;
            if (!status.is_object() || status["job"] != id || !status.contains("exitCode")) break;
            const auto &state = status["state"];
            const auto &code = status["exitCode"];
            if (state != "running") {
                if (!code.is_number_integer() || code < 0 || code > 255) break;
                const int rc = code.get<int>();
                if (state == "cancelled" && rc == 130)
                    return {"cancelled", 130, "Dock cancelled the job"};
                const Outcome missing{
                    "unknown", {}, "No verified receipt. Recover with dock logs " + id};
                if (state == "failed" || state == "timed-out") return missing;
                if (state != "completed" || rc != 0) break;
                const auto logs = dock({"logs", id}, 90, 4 * 1024 * 1024);
                if (logs.code != 0 || logs.timed_out || logs.cancelled || logs.truncated) return missing;
                try {
                    // The direct wrapper emits one record. Never silently drop
                    // damaged bytes before or after an otherwise valid receipt.
                    std::string_view record(logs.out);
                    if (record.ends_with('\n')) record.remove_suffix(1);
                    if (record.ends_with('\r')) record.remove_suffix(1);
                    auto receipt = find_receipt(logs.out, j.id);
                    if (receipt && record == *receipt) return import_receipt(j, *receipt);
                } catch (const std::exception &) {
                    return missing;
                }
                return missing;
            }
            if (!code.is_null()) break;
        }
        // Back off faster for costly CLI calls. Keep the original one-second
        // spacing on transport failures so retries aren't exhausted in a burst.
        const auto now = Clock::now();
        const auto cost = std::chrono::ceil<std::chrono::milliseconds>(now - started);
        delay = failures ? 1000ms : std::clamp(cost, delay, 1000ms);
        std::this_thread::sleep_until(std::min(deadline, now + delay));
        delay = std::min(delay * 2, 1000ms);
    }
    return {"unknown", {}, "Unconfirmed result. Check dock status " + id + " --json"};
}
} // namespace sf
