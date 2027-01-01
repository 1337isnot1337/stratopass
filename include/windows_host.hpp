#pragma once
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "sf.hpp"

#include <windows.h>
#include <aclapi.h>
#include <io.h>
#include <algorithm>
#include <array>
#include <list>

#ifdef _MSC_VER
#pragma comment(lib, "Advapi32.lib")
#endif

namespace sf {
inline fs::path state_root() {
    std::wstring path(32768, L'\0');
    DWORD n = ::GetEnvironmentVariableW(L"STRATO_STATE", path.data(), static_cast<DWORD>(path.size()));
    if (n && n < path.size()) return fs::absolute(path.substr(0, n));
    if (n) throw std::runtime_error("STRATO_STATE is too long");
    n = ::GetEnvironmentVariableW(L"LOCALAPPDATA", path.data(), static_cast<DWORD>(path.size()));
    if (!n || n >= path.size()) throw std::runtime_error("set STRATO_STATE or LOCALAPPDATA");
    return fs::absolute(path.substr(0, n)) / L"StratoPass" / L"state";
}

namespace windows_host {
struct Handle {
    HANDLE handle = INVALID_HANDLE_VALUE;
    Handle() = default;
    Handle(const Handle &) = delete;
    Handle &operator=(const Handle &) = delete;
    ~Handle() {
        if (handle && handle != INVALID_HANDLE_VALUE) ::CloseHandle(handle);
    }
};

inline BY_HANDLE_FILE_INFORMATION inspect_handle(HANDLE h, bool directory = false) {
    BY_HANDLE_FILE_INFORMATION info{};
    if (h == INVALID_HANDLE_VALUE || ::GetFileType(h) != FILE_TYPE_DISK ||
        !::GetFileInformationByHandle(h, &info) ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
        bool(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != directory)
        throw std::runtime_error("missing or unsafe job path");
    return info;
}

// Never rewrite permissions on an existing directory selected by the caller.
inline bool private_access(HANDLE dir, PSID user, HANDLE token) {
    PSID owner = nullptr;
    PACL acl = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    if (::GetSecurityInfo(dir, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                          &owner, nullptr, &acl, nullptr, &descriptor) != ERROR_SUCCESS)
        return false;
    struct Release {
        PSECURITY_DESCRIPTOR value;
        ~Release() { ::LocalFree(value); }
    } release{descriptor};
    if (!owner || !acl) return false;
    const bool user_owned = ::EqualSid(owner, user) != FALSE;
    if (!user_owned) {
        // A job directory inherits the parent's ACL, but its default owner can be
        // Administrators on an elevated runner. Match that exact token default.
        alignas(TOKEN_OWNER) BYTE data[sizeof(TOKEN_OWNER) + SECURITY_MAX_SID_SIZE]{};
        DWORD size = 0;
        if (!::IsWellKnownSid(owner, WinBuiltinAdministratorsSid) ||
            !::GetTokenInformation(token, TokenOwner, data, sizeof(data), &size) ||
            !::EqualSid(owner, reinterpret_cast<TOKEN_OWNER *>(data)->Owner))
            return false;
    }
    bool user_grant = false;
    for (DWORD i = 0; i < acl->AceCount; ++i) {
        void *entry = nullptr;
        if (!::GetAce(acl, i, &entry)) return false;
        auto *ace = static_cast<ACCESS_ALLOWED_ACE *>(entry);
        if (ace->Header.AceType == ACCESS_DENIED_ACE_TYPE) continue;
        if (ace->Header.AceType != ACCESS_ALLOWED_ACE_TYPE) return false;
        PSID sid = &ace->SidStart;
        if (::EqualSid(sid, user)) {
            if (!(ace->Header.AceFlags & INHERIT_ONLY_ACE) &&
                (ace->Mask & FILE_ALL_ACCESS) == FILE_ALL_ACCESS)
                user_grant = true;
        } else if (!::IsWellKnownSid(sid, WinLocalSystemSid) &&
                   !::IsWellKnownSid(sid, WinBuiltinAdministratorsSid))
            return false;
    }
    return user_owned || user_grant;
}
} // namespace windows_host

inline void private_dir(const fs::path &dir, bool create = false) {
    if (dir.empty() || dir.native().find(L'\0') != std::wstring::npos)
        throw std::runtime_error("invalid state directory");
    auto full = fs::absolute(dir).lexically_normal();
    if (!full.has_filename()) full = full.parent_path();
    if (!full.has_relative_path()) throw std::runtime_error("state directory cannot be a volume root");

    windows_host::Handle token;
    alignas(TOKEN_USER) BYTE identity[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]{};
    DWORD bytes = 0;
    if (!::OpenProcessToken(::GetCurrentProcess(), TOKEN_QUERY, &token.handle) ||
        !::GetTokenInformation(token.handle, TokenUser, identity, sizeof(identity), &bytes))
        throw std::runtime_error("cannot identify the current Windows user");
    PSID user = reinterpret_cast<TOKEN_USER *>(identity)->User.Sid;

    // Install a protected, inheritable user-only DACL at creation, before any job files exist.
    alignas(DWORD) BYTE storage[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE]{};
    auto *acl = reinterpret_cast<PACL>(storage);
    SECURITY_DESCRIPTOR sd{};
    if (!::InitializeAcl(acl, sizeof(storage), ACL_REVISION) ||
        !::AddAccessAllowedAceEx(acl, ACL_REVISION, OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE,
                                 FILE_ALL_ACCESS, user) ||
        !::InitializeSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION) ||
        !::SetSecurityDescriptorOwner(&sd, user, FALSE) ||
        !::SetSecurityDescriptorDacl(&sd, TRUE, acl, FALSE) ||
        !::SetSecurityDescriptorControl(&sd, SE_DACL_PROTECTED, SE_DACL_PROTECTED))
        throw std::runtime_error("cannot prepare private state permissions");
    SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES), &sd, FALSE};

    // OPEN_REPARSE_POINT protects only the last component. Pin each parent while descending.
    std::list<windows_host::Handle> pinned;
    auto current = full.root_path();
    for (const auto &part : full.relative_path()) {
        current /= part;
        const DWORD access = FILE_READ_ATTRIBUTES | (current == full ? READ_CONTROL : 0);
        auto open_dir = [&] {
            constexpr DWORD flags = FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT;
            return ::CreateFileW(current.c_str(), access, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                                 OPEN_EXISTING, flags, nullptr);
        };
        auto &handle = pinned.emplace_back().handle;
        handle = open_dir();
        if (handle == INVALID_HANDLE_VALUE && create) {
            const DWORD error = ::GetLastError();
            if (error != ERROR_FILE_NOT_FOUND && error != ERROR_PATH_NOT_FOUND)
                throw std::runtime_error("cannot open state directory");
            if (!::CreateDirectoryW(current.c_str(), &attributes) &&
                ::GetLastError() != ERROR_ALREADY_EXISTS)
                throw std::runtime_error("cannot create state directory");
            handle = open_dir();
        }
        windows_host::inspect_handle(handle, true);
    }
    if (!windows_host::private_access(pinned.back().handle, user, token.handle))
        throw std::runtime_error("state directory must have a trusted owner and private permissions");
}

struct Lock : windows_host::Handle {
    bool held = false;
    explicit Lock(const fs::path &path, LockMode mode = LockMode::exclusive) {
        // launch_worker duplicates just this handle for its explicit inheritance list.
        const DWORD sharing = mode == LockMode::inventory ? FILE_SHARE_READ | FILE_SHARE_WRITE : 0;
        handle = ::CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, sharing, nullptr, OPEN_ALWAYS,
                               FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (handle == INVALID_HANDLE_VALUE) {
            if (::GetLastError() == ERROR_SHARING_VIOLATION) return;
            throw std::runtime_error("cannot acquire job lock");
        }
        windows_host::inspect_handle(handle);
        held = true;
    }
};

struct LogStream {
    windows_host::Handle file;
    HANDLE output = INVALID_HANDLE_VALUE;
    std::uint64_t left = 0;

    [[nodiscard]] bool open(const fs::path &path, int dest, int tail, bool strict) {
        file.handle = ::CreateFileW(path.c_str(), GENERIC_READ,
                                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                                    OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (file.handle == INVALID_HANDLE_VALUE) {
            const DWORD error = ::GetLastError();
            if (!strict && (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND)) return true;
            throw std::runtime_error("cannot open job log");
        }
        const auto info = windows_host::inspect_handle(file.handle);
        // WriteFile bypasses CRT text translation on stdout and stderr.
        output = reinterpret_cast<HANDLE>(::_get_osfhandle(dest));
        for (int fd : {2, 1}) {
            const auto sink = reinterpret_cast<HANDLE>(::_get_osfhandle(fd));
            if (::GetFileType(sink) != FILE_TYPE_DISK) continue;
            BY_HANDLE_FILE_INFORMATION target{};
            if (!::GetFileInformationByHandle(sink, &target))
                throw std::runtime_error("cannot identify output file");
            if (info.dwVolumeSerialNumber == target.dwVolumeSerialNumber &&
                info.nFileIndexHigh == target.nFileIndexHigh && info.nFileIndexLow == target.nFileIndexLow)
                return false;
        }
        const std::uint64_t size = (std::uint64_t(info.nFileSizeHigh) << 32) | info.nFileSizeLow;
        left = tail < 0 ? size : std::min(size, static_cast<std::uint64_t>(tail));
        if (!left) return true;
        if (left < size) {
            LARGE_INTEGER offset{};
            offset.QuadPart = static_cast<LONGLONG>(size - left);
            if (!::SetFilePointerEx(file.handle, offset, nullptr, FILE_BEGIN))
                throw std::runtime_error("cannot seek job log");
        }
        return true;
    }

    void send() {
        std::array<char, 65536> buffer{};
        while (left) {
            const DWORD count = static_cast<DWORD>(std::min<std::uint64_t>(left, buffer.size()));
            DWORD n = 0;
            if (!::ReadFile(file.handle, buffer.data(), count, &n, nullptr))
                throw std::runtime_error("cannot read job log");
            if (!n) throw std::runtime_error("job log shortened during replay");
            left -= n;
            for (DWORD offset = 0; offset < n;) {
                DWORD sent = 0;
                if (!::WriteFile(output, buffer.data() + offset, n - offset, &sent, nullptr) || !sent)
                    throw std::runtime_error("cannot write job output");
                offset += sent;
            }
        }
    }
};
} // namespace sf
#endif
