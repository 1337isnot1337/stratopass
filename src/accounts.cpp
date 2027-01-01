#include "accounts.hpp"
#include "directories.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <map>
#include <thread>
#ifndef _WIN32
#include <sys/stat.h>
#endif

namespace sf {
namespace {
using Error = std::runtime_error;

void check_directory(const fs::path &dir) {
    if (!fs::is_directory(fs::symlink_status(dir))) throw Error("unsafe accounts directory");
#ifndef _WIN32
    struct stat st{};
    if (::lstat(dir.c_str(), &st) || st.st_uid != ::geteuid() || (st.st_mode & 0022))
        throw Error("accounts directory must belong to you and be writable only by you");
#endif
}

fs::path slot_directory(const fs::path &registry) {
    return registry.parent_path() / ".slots";
}

fs::path slot_path(const fs::path &root, const std::string &name) {
    create_private_directory(root);
    check_directory(root);
    return root / (name + ".lock");
}

// Inventory and pinning depend on the whole registry. A single dispatch
// instead rechecks only the selected account and its quota policy.
json registry_quota(const json &config, const std::string &command) {
    auto quota = quota_snapshot(command);
    if (read_accounts(accounts_path()) != config)
        throw Error("account registry changed during quota check");
    return quota;
}

json snapshot(const json &config, const Job *job = nullptr) {
    const auto it = config.find("quota_command");
    if (it == config.end() || config.at("accounts").empty()) return json::object();
    const auto &command = it->get_ref<const std::string &>();
    if (!executable(command)) return json::object();
    if (!job) return registry_quota(config, command);
    return job->dir.empty() ? quota_snapshot(command) : quota_snapshot(command, job->dir / "cancel");
}

json describe(const Job &job, const json &config, const json &quota,
              std::map<std::string, bool> *path_tools = nullptr) {
    const auto &record = config.at("accounts").at(job.account);
    const auto &provider = job.provider;
    bool checked = config.contains("quota_command");
    json info = {{"provider", provider}, {"quota_checked", checked}, {"state", "ready"}};
    if (checked) {
        auto it = quota.find(job.account);
        if (it == quota.end())
            info["state"] = "unavailable";
        else if (record.contains("identity") && record.at("identity") != it->value("identity", ""))
            info["state"] = "identity-changed";
        else
            for (auto key : {"age_s", "remaining_pct", "state"})
                info[key] = it->at(key);
    } else if (record.contains("identity"))
        info["state"] = "unavailable";
    auto on_path = [path_tools, &provider](const std::string &name) {
        if (!path_tools) return executable(name, provider);
        auto [it, inserted] = path_tools->try_emplace(name);
        if (inserted) it->second = executable(name, provider);
        return it->second;
    };
    const bool installed =
        job.bin.empty() ? on_path(provider_bin(provider)) : executable(job.bin, provider);
    if (!installed || (provider == "claude" && !on_path("git")))
        info["state"] = "unavailable";
#ifdef _WIN32
    if (provider == "gemini") info["state"] = "unavailable";
#else
    if (provider == "gemini" && (!on_path("tmux") || !on_path("python3")))
        info["state"] = "unavailable";
#endif
    if (record.value("disabled", false)) info["state"] = "disabled";
    return info;
}

void inventory(const fs::path &path, std::string_view format) {
    const bool machine = format == "--json", ready_only = format == "--ready";
    const auto config = read_accounts(path);
    const auto slots = slot_directory(path);
    const auto quota = snapshot(config);
    // Share only built-in tool lookups within this listing. Explicit launchers
    // and dispatch always get fresh checks.
    std::map<std::string, bool> path_tools;
    json rows = json::object();
    for (const auto &[name, fields] : config.at("accounts").items()) {
        const auto job = account_job(name, fields);
        auto row = describe(job, config, quota, &path_tools);
        // A free slot cannot make a disabled, unverified or depleted row ready.
        if (ready_only && row.at("state") != "ready") continue;
        bool busy = row.at("state") == "busy";
        try {
            // Concurrent inventories must not report each other as running jobs.
            AccountSlot slot(config, name, slots, LockMode::inventory);
            busy |= !slot.held();
        } catch (const std::exception &) {
            row["state"] = "unavailable";
        }
        if (busy && row.at("state") == "ready") row["state"] = "busy";
        if (ready_only && row.at("state") != "ready") continue;
        row["busy"] = busy;
        if (machine)
            rows[name] = std::move(row);
        else {
            std::cout << name << '\t' << job.provider << '\t' << row.at("state").get<std::string>();
            if (row.contains("remaining_pct"))
                for (const auto &[window, value] : row.at("remaining_pct").items())
                    std::cout << '\t' << window << '=' << value.get<double>() << '%';
            if (!row.at("quota_checked").get<bool>()) std::cout << "\tquota unchecked";
            std::cout << '\n';
        }
    }
    if (machine)
        std::cout << rows.dump() << '\n';
    else if (format.empty())
        std::cout << "Check authorization and capacity before use. No sign-in or VM probe.\n";
}

void configure_quota(json &config, const Args &args) {
    auto &rows = config.at("accounts");
    if (args.size() == 2 && args[1] == "off") {
        config.erase("quota_command");
        config.erase("quota_lock_dir");
        for (auto &record : rows)
            record.erase("identity");
        return;
    }
    if (rows.empty()) throw Error("add an account first");
    // Reject paths that read_accounts would refuse before running an adapter.
    for (const auto &arg : args)
        if (arg.find_first_of("\r\n") != std::string::npos) throw Error("invalid character in quota path");
    if (args.size() < 2 || !fs::path(args[1]).is_absolute() || !executable(args[1]))
        throw Error("expected an absolute quota executable path or off");
#ifdef _WIN32
    if (!fs::path(args[1]).has_extension()) throw Error("include the quota executable extension");
#endif
    bool pin = false;
    std::string locks;
    for (size_t i = 2; i < args.size(); ++i) {
        if (args[i] == "--pin" && !pin)
            pin = true;
        else if (args[i] == "--lock-dir" && locks.empty() && i + 1 < args.size()) {
            locks = args[++i];
            if (!fs::path(locks).is_absolute()) throw Error("expected an absolute lock directory");
            check_directory(locks);
        } else
            throw Error("unexpected quota option");
    }
    if (pin) {
        const auto quota = registry_quota(config, args[1]);
        for (auto &[name, row] : rows.items()) {
            if (!quota.contains(name) || !quota.at(name).contains("identity"))
                throw Error("cannot pin every configured account");
            const auto &entry = quota.at(name);
            if (entry.at("state") == "stale" || !fresh_quota_age(entry.at("age_s")))
                throw Error("cannot pin a stale account");
            if (row.contains("identity") && row.at("identity") != entry.at("identity"))
                throw Error("account identity changed, verify it before removing and re-adding the alias");
            row["identity"] = entry.at("identity");
            account_job(name, row);
        }
    }
    config["quota_command"] = args[1];
    if (!locks.empty()) config["quota_lock_dir"] = locks;
}

// A worker must use the same alias, launcher, workspace and quota policy as the caller.
std::string revision(const json &config, const std::string &name) {
    return sha256(json::array({config.at("accounts").at(name), config.value("quota_command", ""),
                               config.value("quota_lock_dir", "")})
                      .dump());
}
} // namespace

Job load_account(const std::string &name, json *preflight) {
    check_account_name(name);
    json current;
    if (!preflight) preflight = &current;
    if (preflight->is_null()) *preflight = read_accounts(accounts_path());
    const auto &config = *preflight;
    const auto &rows = config.at("accounts");
    if (!rows.contains(name) || rows.at(name).value("disabled", false))
        throw Error("unknown or disabled account");
    Job j = account_job(name, rows.at(name));
    j.account_revision = revision(config, name);
    return j;
}

AccountSlot::AccountSlot(const json &config, const std::string &name)
    : AccountSlot(config, name, slot_directory(accounts_path())) {}

// Changing the external quota directory must not release an active alias.
AccountSlot::AccountSlot(const json &config, const std::string &name, const fs::path &slots,
                         LockMode mode)
    : local(slot_path(slots, name), mode) {
    const auto &record = config.at("accounts").at(name);
    if (!local.held || (!config.contains("quota_lock_dir") && !record.contains("identity"))) return;
    fs::path root;
    if (config.contains("quota_lock_dir")) {
        root = config.at("quota_lock_dir").get<std::string>();
        check_directory(root);
        if (!fs::equivalent(root, slots)) shared.emplace(root / (name + ".lock"), mode);
    }
    if (held() && record.contains("identity")) {
        // Aliases for different workspaces can use one subscription. Keep the
        // adapter's identifier out of filenames and outside the alias namespace.
        const auto key = ".pin-" + sha256("stratopass-slot-v1:" +
                                          record.at("identity").get<std::string>()) + ".lock";
        pinned.emplace(slots / key, mode);
        if (pinned->held && shared) shared_pin.emplace(root / key, mode);
    }
}

std::unique_ptr<AccountSlot> claim_account(const Job &job) {
    using namespace std::chrono;
    const auto path = accounts_path();
    const auto config = read_accounts(path);
    if (revision(config, job.account) != job.account_revision) throw Error("account changed");
    const auto slots = slot_directory(path);
    const auto until = steady_clock::now() + seconds(job.wait_slot);
    auto delay = 25ms;
    std::unique_ptr<AccountSlot> slot;
    for (;;) {
        slot = std::make_unique<AccountSlot>(config, job.account, slots);
        // Even a nonblocking lock can finish late after filesystem I/O.
        if (job.wait_slot && steady_clock::now() >= until) throw AccountBusy();
        if (slot->held()) break;
        if (!job.wait_slot) throw AccountBusy();

        // Never hold one alias or identity lock while waiting for another.
        slot.reset();
        const auto now = steady_clock::now();
        // Leave time for another probe near expiry without spinning on tiny intervals.
        const auto half = duration_cast<milliseconds>((until - now) / 2);
        const auto pause = std::min(delay, std::max(10ms, half));
        std::this_thread::sleep_until(std::min(until, now + pause));
        if (fs::exists(job.dir / "cancel")) throw Error("cancelled");
        if (steady_clock::now() >= until) throw AccountBusy();
        delay = std::min(250ms, delay * 2);
    }
    // Even the first lock attempt can overlap revocation of the quota adapter.
    if (job.wait_slot && revision(read_accounts(accounts_path()), job.account) != job.account_revision)
        throw Error("account changed while waiting");
    if (describe(job, config, snapshot(config, &job)).at("state") != "ready")
        throw Error("account unavailable");
    // A slow adapter may have overlapped a disable, rebind or quota change.
    if (revision(read_accounts(accounts_path()), job.account) != job.account_revision)
        throw Error("account changed during preflight");
    return slot;
}

int accounts(const Args &args) {
    auto path = accounts_path();
    if (args.empty() || args.front().starts_with('-')) {
        if (args.size() > 1 || (!args.empty() && args[0] != "--brief" && args[0] != "--json" &&
                                args[0] != "--ready"))
            throw Error("expected accounts [--brief|--ready|--json]");
        inventory(path, args.empty() ? "" : args[0]);
        return 0;
    }
    if (args.size() < 2) throw Error("expected accounts add, enable, disable, remove or quota");
    const auto &action = args[0], &name = args[1];
    create_private_directory(path.parent_path(), true);
    check_directory(path.parent_path());
    auto guard_path = path;
    guard_path += ".lock";
    Lock guard(guard_path);
    if (!guard.held) throw Error("another process is updating accounts");
    auto config = read_accounts(path);
    auto &rows = config.at("accounts");
    if (action == "quota")
        configure_quota(config, args);
    else {
        check_account_name(name);
        if (action == "add") {
            json record = json::object();
            for (size_t i = 2; i < args.size(); i += 2) {
                const auto &arg = args[i];
                const std::string key = arg == "-w" || arg == "--workspace" ? "workspace"
                                        : arg == "--env"                    ? "env"
                                        : arg == "--launcher-dir"           ? "launcher_dir"
                                        : arg == "--provider"               ? "provider"
                                        : arg == "--bin"                    ? "bin"
                                                                            : "";
                if (key.empty() || record.contains(key) || i + 1 == args.size() || args[i + 1].empty())
                    throw Error("invalid, missing or duplicate account option");
                record[key] = args[i + 1];
            }
            account_job(name, record);
            if (auto it = rows.find(name); it != rows.end()) {
                // Enablement and quota pins are managed separately from the target.
                auto target = *it;
                target.erase("disabled");
                target.erase("identity");
                if (target == record) return 0;
                throw Error("account already exists with different settings");
            }
            rows[name] = std::move(record);
        } else {
            if (args.size() != 2 || !rows.contains(name)) throw Error("expected one existing account");
            if (action == "remove")
                rows.erase(name);
            else if (action == "disable" || action == "enable")
                rows[name]["disabled"] = (action == "disable");
            else
                throw Error("unknown account command");
        }
    }
    auto data = config.dump(2) + "\n";
    if (data.size() > 1024 * 1024) throw Error("account configuration exceeds 1 MiB");
    atomic_write(path, data);
    return 0;
}
} // namespace sf
