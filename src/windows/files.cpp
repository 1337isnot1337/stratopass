#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "sf.hpp"

#include <windows.h>
#include <algorithm>
#include <cstring>
#include <memory>
#include <random>
#include <string_view>
#include <system_error>

namespace sf {
namespace {
struct File {
    HANDLE handle = INVALID_HANDLE_VALUE;
    File() = default;
    File(const File &) = delete;
    File &operator=(const File &) = delete;
    ~File() {
        if (handle != INVALID_HANDLE_VALUE) ::CloseHandle(handle);
    }
};

[[noreturn]] void fail(const char *operation, const fs::path &path, DWORD error = ::GetLastError()) {
    throw fs::filesystem_error(operation, path, std::error_code(static_cast<int>(error),
                                                               std::system_category()));
}

fs::path checked_path(const fs::path &path) {
    const auto name = path.filename();
    if (path.native().find(L'\0') != std::wstring::npos || name.empty() || name == L"." ||
        name == L".." || name.native().find(L':') != std::wstring::npos)
        fail("invalid file path", path, ERROR_INVALID_NAME);
    auto full = fs::absolute(path);
    full.make_preferred();
    if (full.native().size() > 32767) fail("file path too long", path, ERROR_FILENAME_EXCED_RANGE);
    return full;
}

// Rename the open file itself. No other process can swap the temporary file
// between closing it and publishing it, and the destination check is atomic.
void publish(HANDLE file, const fs::path &path, bool replace) {
    const auto bytes = path.native().size() * sizeof(wchar_t);
    const auto size = static_cast<DWORD>(sizeof(FILE_RENAME_INFO) + bytes);
    auto storage = std::make_unique<unsigned char[]>(size);
    auto *info = reinterpret_cast<FILE_RENAME_INFO *>(storage.get());
    info->ReplaceIfExists = replace ? TRUE : FALSE;
    info->RootDirectory = nullptr;
    info->FileNameLength = static_cast<DWORD>(bytes);
    std::memcpy(info->FileName, path.c_str(), bytes + sizeof(wchar_t));
    // A waiter or scanner can hold the previous metadata file open during
    // replacement. Retry only the rename on the original, already flushed
    // handle. A transfer creating a new destination must never retry a race.
    for (DWORD delay = 1;; delay *= 2) {
        if (::SetFileInformationByHandle(file, FileRenameInfo, info, size)) return;
        const auto error = ::GetLastError();
        if (!replace || delay > 128 ||
            (error != ERROR_SHARING_VIOLATION && error != ERROR_ACCESS_DENIED))
            fail("publish file", path, error);
        ::Sleep(delay);
    }
}

void write_file(const fs::path &path, std::string_view data, bool replace) {
    // The largest supported payload is a 16 MiB SSH transfer.
    if (data.size() > 16 * 1024 * 1024) fail("write limit exceeded", path, ERROR_FILE_TOO_LARGE);
    const auto full = checked_path(path);
    const auto parent = full.parent_path();
    std::random_device entropy;
    File file;
    for (int attempt = 0; attempt < 128; ++attempt) {
        const auto name = L".sf-" + std::to_wstring(entropy()) + L"-" + std::to_wstring(entropy());
        if (::CompareStringOrdinal(name.c_str(), -1, full.filename().c_str(), -1, TRUE) == CSTR_EQUAL)
            continue;
        const auto temp = parent / name;
        file.handle = ::CreateFileW(temp.c_str(), GENERIC_WRITE | DELETE, 0, nullptr, CREATE_NEW,
                                    FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (file.handle != INVALID_HANDLE_VALUE) break;
        const auto error = ::GetLastError();
        if (error != ERROR_FILE_EXISTS && error != ERROR_ALREADY_EXISTS)
            fail("create temporary file", full, error);
    }
    if (file.handle == INVALID_HANDLE_VALUE) fail("create temporary file", full, ERROR_FILE_EXISTS);

    try {
        for (size_t offset = 0; offset < data.size();) {
            const auto count = static_cast<DWORD>(std::min<size_t>(data.size() - offset, 1024 * 1024));
            DWORD written = 0;
            if (!::WriteFile(file.handle, data.data() + offset, count, &written, nullptr))
                fail("write", full);
            if (!written) fail("short write", full, ERROR_WRITE_FAULT);
            offset += written;
        }
        if (!::FlushFileBuffers(file.handle)) fail("flush", full);
        publish(file.handle, full, replace);
    } catch (...) {
        FILE_DISPOSITION_INFO discard{TRUE};
        ::SetFileInformationByHandle(file.handle, FileDispositionInfo, &discard, sizeof(discard));
        throw;
    }
}
} // namespace

std::string read_relative_file(const fs::path &path, size_t limit) {
    if (path.has_root_path()) fail("invalid relative file", path, ERROR_INVALID_NAME);
    fs::path parent;
    for (const auto &part : path.parent_path()) {
        if (part == L"..") fail("invalid parent", path, ERROR_INVALID_NAME);
        parent /= part;
        const auto attr = ::GetFileAttributesW(parent.c_str());
        if (attr == INVALID_FILE_ATTRIBUTES || !(attr & FILE_ATTRIBUTE_DIRECTORY) ||
            (attr & FILE_ATTRIBUTE_REPARSE_POINT))
            fail("invalid directory", path, ERROR_INVALID_NAME);
    }
    return read_file(path, limit);
}

std::string read_file(const fs::path &path, size_t limit, std::string result) {
    const auto full = checked_path(path);
    File file;
    // A freshly renamed metadata file can still be held by the writer
    // for the few instructions before its exclusive handle closes.
    for (int attempt=0;;++attempt) {
        file.handle = ::CreateFileW(full.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                                    nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (file.handle != INVALID_HANDLE_VALUE || ::GetLastError() != ERROR_SHARING_VIOLATION ||
            attempt == 4) break;
        ::Sleep(1u << attempt);
    }
    if (file.handle == INVALID_HANDLE_VALUE) fail("open", full);
    BY_HANDLE_FILE_INFORMATION info{};
    if (!::GetFileInformationByHandle(file.handle, &info)) fail("file information", full);
    if (::GetFileType(file.handle) != FILE_TYPE_DISK ||
        (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
        fail("not a regular file", full, ERROR_INVALID_DATA);
    const auto size = (static_cast<std::uint64_t>(info.nFileSizeHigh) << 32) | info.nFileSizeLow;
    // Only file bytes count toward the limit, including any growth after the size check.
    size_t left = std::min(limit, result.max_size() - result.size());
    if (size > left) fail("read limit exceeded", full, ERROR_FILE_TOO_LARGE);
    const size_t expected = result.size() + static_cast<size_t>(size);

    char buffer[16384];
    if (size > sizeof buffer) result.reserve(expected);
    for (;;) {
        // Probe one byte past the limit, even when the reported size is zero.
        const auto count = static_cast<DWORD>(left < sizeof buffer ? left + 1 : sizeof buffer);
        DWORD received = 0;
        if (!::ReadFile(file.handle, buffer, count, &received, nullptr)) fail("read", full);
        if (received > left) fail("read limit exceeded", full, ERROR_FILE_TOO_LARGE);
        if (!received) {
            if (result.size() < expected) fail("short read", full, ERROR_HANDLE_EOF);
            return result;
        }
        result.append(buffer, received);
        left -= received;
    }
}

void atomic_write(const fs::path &path, const std::string &data) {
    write_file(path, data, true);
}

void write_new_file(const fs::path &path, std::string_view data) {
    write_file(path, data, false);
}
} // namespace sf
