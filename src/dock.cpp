#include "sf.hpp"

#include <chrono>
#include <thread>
#include <utility>

namespace sf {
namespace {
using namespace std::chrono_literals;

bool valid_name(const std::string& name) {
    constexpr auto allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-";
    return !name.empty() && name.size() <= 63 &&
           name.find_first_of("._-") != 0 && name.find_first_not_of(allowed) == std::string::npos;
}

json reply(const Capture& c) {
    if (c.code != 0 || c.truncated || c.timed_out || c.cancelled) return nullptr;
    return json::parse(c.out, nullptr, false);
}

bool portal(const json& list, const std::string& name) {
    if (!list.is_array()) return false;
    // Dock also marks manually registered SSH aliases as provider "codex".
    for (const auto& w : list) {
        if (!w.is_object() || !w.contains("name") || w["name"] != name) continue;
        return w.contains("provider") && w["provider"] == "codex" &&
               w.contains("transport") && w["transport"] == "portal" &&
               w.contains("environment") && w["environment"].is_string() &&
               w["environment"] != "";
    }
    return false;
}

Args submission(const Job& j) {
    // An explicit workspace prevents automatic provisioning and worktree upload.
    Args args{"run", "-w", j.workspace, "-d", "--json", "--for", std::to_string(j.timeout) + "s", "--"};
    if (!j.cwd.empty()) {
        args.insert(args.end(), {"/bin/sh", "-c", R"(CDPATH=; cd -- "$1" || exit 1; shift; exec "$@")",
                                 "stratopass", j.cwd});
    }
    if (!j.script.empty()) {
        auto script = read_file(j.script, 96 * 1024);
        if (script.find('\0') != std::string::npos) throw std::invalid_argument("NUL in script");
        args.insert(args.end(), {"/bin/sh", "-c", "--", script, "stratopass"});
    }
    args.insert(args.end(), j.argv.begin(), j.argv.end());
    return args;
}
} // namespace

Outcome run_dock(const Job& j, const Save& save) {
    if (!valid_name(j.workspace) || j.timeout <= 0 ||
        (j.script.empty() && (j.argv.empty() || j.argv.front().empty())))
        return {"blocked", {}, "Dock requires a valid workspace, a positive timeout and a command"};

    auto dock = [&](Args args, int timeout = 30, fs::path output = {}) {
        Proc p;
        args.insert(args.begin(), j.bin.empty() ? "dock" : j.bin);
        p.args = std::move(args);
        p.timeout = timeout;
        if (!output.empty()) p.limit = 0;
        p.out_file = std::move(output);
        try {
            return execute(p);
        } catch (const std::exception&) {
            // Transport errors after launch cannot establish whether the command ran.
            return Capture{};
        }
    };
    const auto cancel = j.dir / "cancel";
    if (fs::exists(cancel)) return {"cancelled", 130, "Cancelled before submission"};
    if (!portal(reply(dock({"ls", "--json"})), j.workspace))
        return {"blocked", {}, "Check dock ls --json for a registered Codex portal workspace"};
    Args args;
    try {
        args = submission(j);
    } catch (const std::exception&) {
        return {"blocked", {}, "Dock requires a readable text script of at most 96 KiB"};
    }
    if (fs::exists(cancel)) return {"cancelled", 130, "Cancelled before submission"};
    save({{"state", "submitting"}});
    const auto ack = reply(dock(std::move(args), 90));
    const std::string prefix = j.workspace + ":";
    const auto id = ack.is_object() && ack.contains("job") && ack["job"].is_string()
                    ? ack["job"].get<std::string>() : std::string{};
    if (!ack.contains("workspace") || ack["workspace"] != j.workspace ||
        !id.starts_with(prefix) || id.size() != prefix.size() + 32 ||
        id.find_first_not_of("0123456789abcdefABCDEF", prefix.size()) != std::string::npos)
        return {"unknown", {}, "Unconfirmed submission. Check dock jobs -w " + j.workspace + " --json before retrying"};
    save({{"state", "running"}, {"remote_id", id}});

    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(j.timeout) + 30s;
    bool cancel_sent = false;
    int failures = 0;
    while (std::chrono::steady_clock::now() < deadline) {
        if (!cancel_sent && fs::exists(cancel)) {
            dock({"cancel", id});
            cancel_sent = true; // Only status can confirm cancellation.
            deadline = std::chrono::steady_clock::now() + 30s;
        }
        auto status = reply(dock({"status", id, "--json"}));
        if (status.is_null()) {
            if (++failures == 3) break;
        } else {
            failures = 0;
            if (!status.is_object() || status["job"] != id || !status.contains("exitCode")) break;
            const auto& state = status["state"];
            const auto& code = status["exitCode"];
            if (state != "running") {
                if (!code.is_number_integer() || code < 0 || code > 255) break;
                const int rc = code.get<int>();
                Outcome result{"failed", rc, ""};
                if (state == "completed" && rc == 0) result.state = "done";
                else if (state == "cancelled" && rc == 130) result.state = "cancelled";
                else if (state == "timed-out" && rc == 124) result.message = "Dock job timed out";
                else if (state != "failed" || rc == 0) break;
                auto logs = dock({"logs", id}, 90, j.dir / "stdout");
                if (logs.code != 0 || logs.timed_out) {
                    if (!result.message.empty()) result.message += ". ";
                    result.message += "Output incomplete. Recover with dock logs " + id;
                }
                return result;
            }
            if (!code.is_null()) break;
        }
        std::this_thread::sleep_for(1s);
    }
    return {"unknown", {}, "Unconfirmed result. Check dock status " + id + " --json"};
}
} // namespace sf
