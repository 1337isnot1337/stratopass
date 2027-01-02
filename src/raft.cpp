#include "sf.hpp"

#include <climits>
#include <string_view>

namespace sf {
namespace {

bool cloudssh_handle(std::string_view box) {
    constexpr std::string_view allowed =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-";
    const auto colon = box.find(':');
    if (colon == box.npos || colon == 0 || box.front() == '-' || box.front() == '_')
        return false;
    const auto id = box.substr(colon + 1);
    return box.find_first_not_of(allowed) == colon && id.size() == 32 &&
           id.find_first_not_of("0123456789abcdef") == id.npos;
}

} // namespace

Outcome run_raft(const Job& j, const Save& save) {
    if (!cloudssh_handle(j.workspace))
        return {"blocked", {}, "Raft requires an existing CloudSSH LOCATION:BOX with a 32-digit lowercase hex ID"};

    Proc p;
    try {
        const auto& command = j.prepared_command;
        if (command.empty()) return {"blocked", {}, "Missing Raft command"};
        const auto bin = j.bin.empty() ? "raft" : j.bin;
        p.cancel_file = j.dir / "cancel";
        // Raft forwards cancellation to its plugin only on SIGTERM and allows it six seconds.
        p.grace = 8;
        if (fs::exists(p.cancel_file))
            return {"unknown", {}, "Raft cancelled before submission"};

        // Location names are configurable. Verify the provider before sending the command.
        p.args = {bin, "info", j.workspace};
        const auto info = execute(p);
        if (info.cancelled || fs::exists(p.cancel_file))
            return {"unknown", {}, "Raft cancelled during preflight"};
        if (info.code != 0 || info.timed_out || info.truncated)
            return {"blocked", {}, "Could not inspect the existing Raft box"};
        const auto box = json::parse(info.out);
        if (box.at("box") != j.workspace || box.at("provider") != "cloudssh" ||
            box.at("phase") != "ready" || box.at("health").at("status") != "reachable")
            return {"blocked", {}, "Raft requires a ready, reachable CloudSSH box"};

        p.args = {bin, "exec", j.workspace, "--", "sh", "-c", command};
        p.timeout = j.timeout > INT_MAX - 30 ? INT_MAX : j.timeout + 30;
        p.limit = 4 * 1024 * 1024; // Maximum response accepted by find_receipt.
        save({{"state", "submitting"}});
    } catch (const std::exception&) {
        return {"blocked", {}, "Could not prepare Raft submission. Check the command and raft info"};
    }

    try {
        const auto result = execute(p);
        // Raft reports the wrapper status. Only the receipt identifies the payload's exit code.
        if (result.code != 0 || result.cancelled || result.timed_out || result.truncated)
            return {"unknown", {}, "Raft transport interrupted. Check the box before retrying"};
        if (auto receipt = find_receipt(result.out, j.id))
            return import_receipt(j, *receipt);
#ifdef _WIN32
    } catch (const std::invalid_argument&) {
        return {"blocked", {}, windows_size_error};
#endif
    } catch (const std::exception&) {
        // Transport and parser diagnostics may contain command or output data.
    }
    return {"unknown", {}, "No verified Raft receipt. Check the box before retrying"};
}

} // namespace sf
