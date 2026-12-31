#pragma once
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "sf.hpp"

#include <windows.h>
#include <memory>

namespace sf {
// Uses only Kernel32.lib, linked by default on Windows.
inline bool launch_worker(const Job &j, HANDLE lock) {
    if (!lock || lock == INVALID_HANDLE_VALUE || j.id.size() != 16 ||
        j.id.find_first_not_of("0123456789abcdef") != std::string::npos)
        return false;

    std::wstring exe(32768, L'\0');
    const DWORD n = ::GetModuleFileNameW(nullptr, exe.data(), static_cast<DWORD>(exe.size()));
    if (!n || n >= exe.size()) return false;
    exe.resize(n);

    // Preserve the parent's handle flags. Only this duplicate crosses the handoff.
    HANDLE child_lock = nullptr;
    const HANDLE self = ::GetCurrentProcess();
    if (!::DuplicateHandle(self, lock, self, &child_lock, 0, TRUE, DUPLICATE_SAME_ACCESS))
        return false;
    const std::unique_ptr<void, decltype(&::CloseHandle)> close_lock(child_lock, &::CloseHandle);
    std::wstring command = L"\"" + exe + L"\" _worker " + std::wstring(j.id.begin(), j.id.end()) +
                           L" " + std::to_wstring(reinterpret_cast<std::uintptr_t>(child_lock));

    SIZE_T bytes = 0;
    ::InitializeProcThreadAttributeList(nullptr, 1, 0, &bytes);
    if (!bytes) return false;
    auto storage = std::make_unique<BYTE[]>(bytes);
    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.lpAttributeList = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(storage.get());
    if (!::InitializeProcThreadAttributeList(startup.lpAttributeList, 1, 0, &bytes)) return false;

    PROCESS_INFORMATION process{};
    const bool started =
        ::UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                    &child_lock, sizeof(child_lock), nullptr, nullptr) &&
        ::CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, TRUE,
                         EXTENDED_STARTUPINFO_PRESENT | DETACHED_PROCESS, nullptr, nullptr,
                         &startup.StartupInfo, &process);
    ::DeleteProcThreadAttributeList(startup.lpAttributeList);
    if (!started) return false;
    ::CloseHandle(process.hThread);
    ::CloseHandle(process.hProcess);
    return true;
}
} // namespace sf
#endif
