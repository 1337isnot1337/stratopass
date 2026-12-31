#ifdef _WIN32
#include "windows_host.hpp"
#include "transfer_stream.hpp"

#include <algorithm>
#include <cstring>
#include <random>
#include <system_error>
#include <utility>

namespace sf {
namespace {
[[noreturn]] void fail(const char* operation, DWORD error = ::GetLastError()) {
    throw std::system_error(static_cast<int>(error), std::system_category(), operation);
}
} // namespace

struct Download::Impl {
    fs::path destination;
    windows_host::Handle file;
    bool published = false;

    ~Impl() {
        if (published || file.handle == INVALID_HANDLE_VALUE) return;
        // Discard the exact file we opened, even if the directory was renamed.
        FILE_DISPOSITION_INFO discard{TRUE};
        ::SetFileInformationByHandle(file.handle, FileDispositionInfo, &discard, sizeof(discard));
    }
};

Download::Download(const fs::path& path) : impl(std::make_unique<Impl>()) {
    const auto name = path.filename();
    if (path.native().find(L'\0') != std::wstring::npos || name.empty() || name == L"." ||
        name == L".." || name.native().find(L':') != std::wstring::npos)
        throw std::invalid_argument("invalid download destination");
    impl->destination = fs::absolute(path);
    impl->destination.make_preferred();
    if (impl->destination.native().size() > 32767)
        fail("download path too long", ERROR_FILENAME_EXCED_RANGE);

    // The destination directory can be shared. Protect only the new file,
    // from creation onward, without changing or inheriting the parent's ACL.
    windows_host::Handle token;
    alignas(TOKEN_USER) BYTE identity[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]{};
    DWORD bytes = 0;
    if (!::OpenProcessToken(::GetCurrentProcess(), TOKEN_QUERY, &token.handle) ||
        !::GetTokenInformation(token.handle, TokenUser, identity, sizeof(identity), &bytes))
        fail("identify download owner");
    const auto user = reinterpret_cast<TOKEN_USER*>(identity)->User.Sid;
    alignas(DWORD) BYTE storage[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE]{};
    auto* acl = reinterpret_cast<PACL>(storage);
    SECURITY_DESCRIPTOR sd{};
    if (!::InitializeAcl(acl, sizeof(storage), ACL_REVISION) ||
        !::AddAccessAllowedAce(acl, ACL_REVISION, FILE_ALL_ACCESS, user) ||
        !::InitializeSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION) ||
        !::SetSecurityDescriptorOwner(&sd, user, FALSE) ||
        !::SetSecurityDescriptorDacl(&sd, TRUE, acl, FALSE) ||
        !::SetSecurityDescriptorControl(&sd, SE_DACL_PROTECTED, SE_DACL_PROTECTED))
        fail("prepare private download permissions");
    SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES), &sd, FALSE};

    const auto parent = impl->destination.parent_path();
    std::random_device entropy;
    for (int attempt = 0; attempt < 128; ++attempt) {
        const auto temp = L".sf-" + std::to_wstring(entropy()) + L"-" + std::to_wstring(entropy());
        if (::CompareStringOrdinal(temp.c_str(), -1, name.c_str(), -1, TRUE) == CSTR_EQUAL)
            continue;
        const auto staging = parent / temp;
        impl->file.handle = ::CreateFileW(staging.c_str(), GENERIC_WRITE | DELETE, 0, &attributes,
                                          CREATE_NEW, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (impl->file.handle != INVALID_HANDLE_VALUE) {
            if (!windows_host::private_access(impl->file.handle, user, token.handle))
                throw std::runtime_error("cannot verify private download permissions");
            return;
        }
        const auto error = ::GetLastError();
        if (error != ERROR_FILE_EXISTS && error != ERROR_ALREADY_EXISTS)
            fail("create download file", error);
    }
    fail("create download file", ERROR_FILE_EXISTS);
}

Download::~Download() = default;

void Download::write(std::string_view data) {
    if (!impl) throw std::logic_error("download is closed");
    while (!data.empty()) {
        const auto count = static_cast<DWORD>(std::min<size_t>(data.size(), 1024 * 1024));
        DWORD written = 0;
        const auto ok = ::WriteFile(impl->file.handle, data.data(), count, &written, nullptr);
        if (!ok || !written) {
            const auto error = ok ? ERROR_WRITE_FAULT : ::GetLastError();
            impl.reset();
            fail("write download", error);
        }
        data.remove_prefix(written);
    }
}

void Download::publish() {
    if (!impl) throw std::logic_error("download is closed");
    auto state = std::move(impl);
    const auto file = state->file.handle;
    if (!::FlushFileBuffers(file)) fail("flush download");

    // Rename the still-exclusive handle once. A concurrent creator wins.
    const auto& path = state->destination.native();
    const auto bytes = static_cast<DWORD>(path.size() * sizeof(wchar_t));
    const auto size = static_cast<DWORD>(sizeof(FILE_RENAME_INFO) + bytes);
    auto storage = std::make_unique<unsigned char[]>(size);
    auto* info = reinterpret_cast<FILE_RENAME_INFO*>(storage.get());
    info->ReplaceIfExists = FALSE;
    info->RootDirectory = nullptr;
    info->FileNameLength = bytes;
    std::memcpy(info->FileName, path.c_str(), bytes + sizeof(wchar_t));
    if (!::SetFileInformationByHandle(file, FileRenameInfo, info, size))
        fail("publish download");
    state->published = true;
}
} // namespace sf
#endif
