#include "accounts.hpp"
#include "directories.hpp"
#include "slot_ticket.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <map>
#include <thread>
#ifdef __linux__
#include <poll.h>
#include <sys/inotify.h>
#endif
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

#ifdef __linux__
// A close can wake a waiter early. It never grants the slot. A missed
// event or a holder using LOCK_UN still gets the usual timer.
class SlotRelease {
    int fd = ::inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
    bool early = false;

  public:
    explicit SlotRelease(const fs::path &file) {
        constexpr auto mask = IN_CLOSE_WRITE | IN_DELETE_SELF | IN_DONT_FOLLOW;
        if (fd >= 0 && ::inotify_add_watch(fd, file.c_str(), mask) < 0) {
            ::close(fd);
            fd = -1;
        }
    }
    SlotRelease(const SlotRelease &) = delete;
    SlotRelease &operator=(const SlotRelease &) = delete;
    ~SlotRelease() {
        if (fd >= 0) ::close(fd);
    }
    bool notified(std::chrono::steady_clock::time_point until, bool writable_probe) {
        using namespace std::chrono;
        // Inventory also closes this file. Take one normal backoff after
        // a false wake, so even a stream of readers cannot cause a spin.
        if (fd < 0 || early) {
            early = false;
            return false;
        }
        inotify_event event{};
        // Slot probes close a writable handle. Ticket probes are read-only,
        // so an existing close on that watch can belong to the predecessor.
        if (writable_probe && ::read(fd, &event, sizeof(event)) < 0 && errno != EAGAIN) return false;
        const auto ms = ceil<milliseconds>(until - steady_clock::now()).count();
        pollfd watch{fd, POLLIN, 0};
        if (ms <= 0 || ::poll(&watch, 1, static_cast<int>(ms)) != 1) return false;
        early = ::read(fd, &event, sizeof(event)) == sizeof(event) &&
                (event.mask & (IN_CLOSE_WRITE | IN_DELETE_SELF));
        return early;
    }
};
#endif

// Only contended jobs register. Each one remembers the waiters already
// present, so a later arrival cannot win a race between two lock probes.
// No timestamps, persistent counters or scans of the job store are needed.
class SlotQueue {
    fs::path dir;
    std::optional<SlotTicket> ticket;
    std::vector<fs::path> ahead;
#ifdef __linux__
    std::optional<SlotRelease> predecessor;
#endif

  public:
    SlotQueue(const fs::path &slots, const std::string &name) : dir(slots / (".wait-" + name)) {}

#ifdef __linux__
    bool notified(std::chrono::steady_clock::time_point until) {
        return predecessor && predecessor->notified(until, false);
    }
#endif

    // With no ID, just check for earlier waiters (inventory and immediate jobs).
    bool ready(const std::string &id = {}, size_t *waiters = nullptr) {
        if (!ticket) {
            if (!id.empty())
                create_private_directory(dir);
            else if (!fs::exists(fs::symlink_status(dir)))
                return true;
            check_directory(dir);
            const auto mode = id.empty() ? LockMode::inventory : LockMode::exclusive;
            Lock registration(dir / ".register", mode);
            if (!registration.held) return false;
            ahead.clear();
            for (const auto &entry : fs::directory_iterator(dir)) {
                if (entry.path().extension() != ".wait") continue;
                const auto key = entry.path().stem().string();
                if (key.size() == 64 && key.find_first_not_of("0123456789abcdef") == key.npos)
                    ahead.push_back(entry.path());
            }
            if (!id.empty()) {
                const auto marker = dir / (sha256(id) + ".wait");
                if (fs::exists(fs::symlink_status(marker))) throw Error("duplicate account waiter");
                ticket.emplace(marker);
            }
        }
        // Only inventory needs a count. Dispatch still stops at the first
        // live predecessor and retains its place for the next check.
        if (waiters) {
            *waiters = std::count_if(ahead.begin(), ahead.end(), SlotTicket::live);
            return *waiters == 0;
        }
        while (!ahead.empty()) {
            if (SlotTicket::live(ahead.back())) {
#ifdef __linux__
                if (ticket && !predecessor) {
                    predecessor.emplace(ahead.back());
                    continue; // Recheck after registration in case the owner already left.
                }
#endif
                return false;
            }
#ifdef __linux__
            predecessor.reset();
#endif
            ahead.pop_back();
        }
        return true;
    }
};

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
    const auto tools = provider_tools(provider, job.bin, path_tools);
    if (!tools.installed()) {
        info["state"] = "unavailable";
        if (!tools.supported) info["supported"] = false;
        else info["missing"] = tools.missing;
    }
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
        size_t waiters = 0;
        try {
            // Concurrent inventories must not report each other as running jobs.
            AccountSlot slot(config, name, slots, LockMode::inventory);
            busy |= !slot.held();
            if (!ready_only || !busy)
                busy |= !SlotQueue(slots, name).ready({}, ready_only ? nullptr : &waiters);
        } catch (const std::exception &) {
            row["state"] = "unavailable";
        }
        if (busy && row.at("state") == "ready") row["state"] = "busy";
        if (ready_only && row.at("state") != "ready") continue;
        row["busy"] = busy;
        if (waiters) row["slot_waiters"] = waiters;
        if (machine)
            rows[name] = std::move(row);
        else {
            std::cout << name << '\t' << job.provider << '\t' << row.at("state").get<std::string>();
            if (row.contains("remaining_pct"))
                for (const auto &[window, value] : row.at("remaining_pct").items())
                    std::cout << '\t' << window << '=' << value.get<double>() << '%';
            if (!row.at("quota_checked").get<bool>()) std::cout << "\tquota unchecked";
            if (waiters) std::cout << "\twaiting=" << waiters;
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

std::unique_ptr<AccountSlot> claim_account(const Job &job, std::uint64_t *wait_ms) {
    using namespace std::chrono;
    const auto path = accounts_path();
    const auto config = read_accounts(path);
    if (revision(config, job.account) != job.account_revision) throw Error("account changed");
    const auto slots = slot_directory(path);
    const auto until = steady_clock::now() + seconds(job.wait_slot);
    std::optional<steady_clock::time_point> waiting_since;
    auto delay = 25ms;
    std::unique_ptr<AccountSlot> slot;
    SlotQueue queue(slots, job.account);
#ifdef __linux__
    std::optional<SlotRelease> release;
#endif
    for (;;) {
        if (!waiting_since || queue.ready(job.id)) {
            slot = std::make_unique<AccountSlot>(config, job.account, slots);
            const bool available = slot->held() && (waiting_since || queue.ready());
            // Even a nonblocking lock can finish late after filesystem I/O.
            if (job.wait_slot && steady_clock::now() >= until) throw AccountBusy();
            if (available) break;
            if (!job.wait_slot) throw AccountBusy();
#ifdef __linux__
            if (waiting_since && !slot->local.held && !release)
                release.emplace(slots / (job.account + ".lock"));
#endif
            // Never hold one alias or identity lock while waiting for another.
            slot.reset();
        }
        if (!waiting_since) {
            waiting_since = steady_clock::now();
            queue.ready(job.id); // Register before the first backoff.
        }
        const auto now = steady_clock::now();
        // Leave time for another probe near expiry without spinning on tiny intervals.
        const auto half = duration_cast<milliseconds>((until - now) / 2);
        const auto pause = std::min(delay, std::max(10ms, half));
        const auto next = std::min(until, now + pause);
#ifdef __linux__
        const bool notified = release ? release->notified(next, true) : queue.notified(next);
        if (!notified)
#endif
            std::this_thread::sleep_until(next);
        // Include contention even on cancellation or expiry, excluding quota and provider startup.
        if (wait_ms)
            *wait_ms = duration_cast<milliseconds>(steady_clock::now() - *waiting_since).count();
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
            else if (action == "disable" || action == "enable") {
                // Rewriting an unchanged state would alter the revision held by queued jobs.
                if (rows[name].value("disabled", false) == (action == "disable")) return 0;
                rows[name]["disabled"] = (action == "disable");
            } else
                throw Error("unknown account command");
        }
    }
    auto data = config.dump(2) + "\n";
    if (data.size() > 1024 * 1024) throw Error("account configuration exceeds 1 MiB");
    atomic_write(path, data);
    return 0;
}
} // namespace sf
