#pragma once
#include "sf.hpp"
#include <memory>
#ifdef _WIN32
#include "windows_host.hpp"
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif
namespace sf {
#ifndef _WIN32
struct Lock {
    int fd = -1;
    bool held = false;
    explicit Lock(const fs::path &path, LockMode mode = LockMode::exclusive) {
        fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd < 0) throw std::runtime_error("cannot open job lock");
        const int access = mode == LockMode::inventory ? LOCK_SH : LOCK_EX;
        held = ::flock(fd, access | LOCK_NB) == 0;
        if (!held && errno != EWOULDBLOCK) {
            ::close(fd);
            throw std::runtime_error("cannot acquire job lock");
        }
    }
    void wait() {
        while (!held) {
            if (::flock(fd, LOCK_EX) == 0) held = true;
            else if (errno != EINTR) throw std::runtime_error("cannot wait for job lock");
        }
    }
    Lock(const Lock &) = delete;
    ~Lock() { ::close(fd); }
};

#endif

bool executable(const std::string &name, std::string_view provider = {});
struct ProviderTools {
    bool supported = true;
    Args missing;
    bool installed() const { return supported && missing.empty(); }
};
ProviderTools provider_tools(const std::string &provider, const std::string &bin = {},
                             std::map<std::string, bool> *cache = nullptr);
int accounts(const Args &args);
Job load_account(const std::string &name, json *preflight);
struct AccountBusy : std::runtime_error {
    AccountBusy() : std::runtime_error("account slot busy") {}
};
struct AccountSlot {
    Lock local;
    std::optional<Lock> shared, pinned, shared_pin;
    AccountSlot(const json &config, const std::string &name);
    AccountSlot(const json &config, const std::string &name, const fs::path &slots,
                LockMode mode = LockMode::exclusive);
    bool held() const {
        return local.held && (!shared || shared->held) && (!pinned || pinned->held) &&
               (!shared_pin || shared_pin->held);
    }
};
std::unique_ptr<AccountSlot> claim_account(const Job &job, std::uint64_t *wait_ms = nullptr);
} // namespace sf
