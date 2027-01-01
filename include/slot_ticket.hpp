#pragma once
#include "accounts.hpp"

namespace sf {
// A ticket is an empty, private file locked for the lifetime of a waiter.
// A probe must never create a new file after its owner has gone away.
class SlotTicket {
#ifdef _WIN32
    windows_host::Handle owner;

  public:
    explicit SlotTicket(const fs::path &path) {
        // Closing and deleting separately leaves a window for another reader
        // to prevent removal. Let the kernel remove it even on process exit.
        owner.handle = ::CreateFileW(path.c_str(), GENERIC_READ | DELETE, 0, nullptr, CREATE_NEW,
                                     FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_DELETE_ON_CLOSE, nullptr);
        windows_host::inspect_handle(owner.handle);
    }

    static bool live(const fs::path &path) {
        windows_host::Handle probe;
        probe.handle = ::CreateFileW(path.c_str(), GENERIC_READ,
                                     FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                                     OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (probe.handle == INVALID_HANDLE_VALUE) {
            const auto error = ::GetLastError();
            if (error == ERROR_FILE_NOT_FOUND) return false;
            // A file pending deletion can deny access until the last handle closes.
            if (error == ERROR_SHARING_VIOLATION || error == ERROR_ACCESS_DENIED) return true;
            throw std::runtime_error("cannot check account waiter");
        }
        const auto info = windows_host::inspect_handle(probe.handle);
        if (info.nFileSizeHigh == 0 && info.nFileSizeLow == 0) ::DeleteFileW(path.c_str());
        return false;
    }
#else
    fs::path path;
    Lock owner;

  public:
    explicit SlotTicket(const fs::path &file) : path(file), owner(file) {
        if (!owner.held) throw std::runtime_error("cannot register account waiter");
    }
    ~SlotTicket() { ::unlink(path.c_str()); }

    static bool live(const fs::path &file) {
        const auto status = fs::symlink_status(file);
        if (!fs::exists(status)) return false;
        if (!fs::is_regular_file(status)) throw std::runtime_error("unsafe account waiter");
        const int fd = ::open(file.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
        if (fd == -1) {
            if (errno == ENOENT) return false;
            throw std::runtime_error("cannot open account waiter");
        }
        // A crash releases the lock even if the empty marker survives.
        const int result = ::flock(fd, LOCK_SH | LOCK_NB);
        const int error = errno;
        ::close(fd);
        if (result != 0) {
            if (error == EWOULDBLOCK) return true;
            throw std::runtime_error("cannot check account waiter");
        }
        std::error_code ec;
        if (fs::file_size(file, ec) == 0) fs::remove(file, ec);
        return false;
    }
#endif
};
} // namespace sf
