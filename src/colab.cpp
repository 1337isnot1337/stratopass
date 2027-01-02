#include "sf.hpp"

#include <climits>
#include <cstdlib>
#include <sstream>
#include <string_view>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <random>
#else
#include <unistd.h>
#endif

namespace sf {
namespace {
std::string argument(const fs::path& path) {
    const auto bytes = path.u8string();
    return {bytes.begin(), bytes.end()};
}

// A CLI exit code alone cannot tell us whether submission took place.
std::string colab_binary(const std::string& bin) {
    if (bin.empty() || bin.find('\0') != std::string::npos) return {};
#ifdef _WIN32
    fs::path name(std::u8string(bin.begin(), bin.end()));
    add_exe_extension(name);
    const auto ext = name.extension().native();
    if (::CompareStringOrdinal(ext.c_str(), -1, L".exe", -1, TRUE) != CSTR_EQUAL &&
        ::CompareStringOrdinal(ext.c_str(), -1, L".com", -1, TRUE) != CSTR_EQUAL)
        return {};
    auto executable = [](const fs::path& path) {
        std::error_code ec;
        return fs::is_regular_file(path, ec) ? argument(fs::absolute(path)) : std::string{};
    };
    if (name.has_parent_path()) return executable(name);
    std::wstring path(32768, L'\0');
    const auto n = ::GetEnvironmentVariableW(L"PATH", path.data(), static_cast<DWORD>(path.size()));
    if (!n || n >= path.size()) return {};
    path.resize(n);
    std::wistringstream dirs(path);
    for (std::wstring dir; std::getline(dirs, dir, L';');) {
        unquote_windows_path_entry(dir);
        if (dir.empty()) continue;
        auto found = executable(fs::path(dir) / name);
        if (!found.empty()) return found;
    }
#else
    auto executable = [](const fs::path& path) {
        std::error_code ec;
        return fs::is_regular_file(path, ec) && ::access(path.c_str(), X_OK) == 0;
    };
    if (bin.find('/') != std::string::npos) return executable(bin) ? bin : std::string{};
    const char* path = std::getenv("PATH");
    std::istringstream dirs(std::string(path ? path : "/bin:/usr/bin") + ':');
    for (std::string dir; std::getline(dirs, dir, ':');)
        if (executable(fs::path(dir) / bin)) return bin;
#endif
    return {};
}
// Killing colab run skips its own teardown. It announces the generated
// session name before the script can print anything.
void release_session(const std::string& bin, std::string_view err) {
    constexpr std::string_view marker = "[colab] Creating session '";
    const auto at = err.find(marker);
    if (at == err.npos) return;
    const auto name = err.substr(at + marker.size(), 11);
    if (name.size() != 11 || !name.starts_with("run-") || name.back() != '\'' ||
        name.substr(4, 6).find_first_not_of("0123456789abcdef") != name.npos)
        return;
    Proc stop;
    stop.args = {bin, "stop", "-s", std::string(name.substr(0, 10))};
    stop.timeout = 30;
    stop.limit = 0;
    try {
        execute(stop);
    } catch (const std::exception&) {
        // The caller still reports that cleanup is unconfirmed.
    }
}
} // namespace

Outcome run_colab(const Job& j, const Save& save) {
    bool submitting = false;
    try {
        Proc p;
        p.cancel_file = j.dir / "cancel";
        if (fs::exists(p.cancel_file))
            return {"cancelled", 130, "Cancelled before Colab submission"};
        const auto bin = colab_binary(j.bin);
        if (bin.empty()) return {"blocked", {}, "Colab CLI unavailable"};

#ifdef _WIN32
        // Inherit the private job directory's ACL and never reuse an existing directory.
        if (j.dir.empty()) return {"blocked", {}, "Missing Colab job directory"};
        std::random_device random;
        const auto dir = fs::absolute(j.dir) / (L".colab-" + std::to_wstring(random()) +
                                               L"-" + std::to_wstring(random()));
        if (!fs::create_directory(dir))
#else
        auto dir = fs::absolute(j.dir / ".colab-XXXXXX").string();
        if (!::mkdtemp(dir.data()))
#endif
            return {"blocked", {}, "Cannot create private Colab directory"};
        struct Cleanup {
            fs::path dir;
            fs::path script;
            ~Cleanup() {
                std::error_code ignored;
                fs::remove(script, ignored);
                fs::remove(dir, ignored);
            }
        } temp{dir, {}};
        temp.script = temp.dir / "job.py";
        atomic_write(temp.script, python_source(j));

        // CPU is the CLI default. The wrapper times the command, so allow VM startup too.
        p.args = {bin, "run", "--timeout", "0", argument(temp.script)};
        p.timeout = j.timeout > INT_MAX - 120 ? INT_MAX : j.timeout + 120;
        p.limit = 4 * 1024 * 1024; // find_receipt input limit
        save({{"state", "submitting"}});
        submitting = true;
        const auto result = execute(p);
        if (result.cancelled || result.timed_out) release_session(bin, result.err);
        if (result.truncated)
            return {"unknown", {}, "Colab output truncated. Check colab sessions before retrying"};
        if (auto receipt = find_receipt(result.out, j.id)) {
            auto outcome = import_receipt(j, *receipt);
            // Colab can report a failed VM release on stderr and still exit zero.
            if (result.cancelled || result.timed_out || result.code != 0 ||
                result.err.find("[colab] Failed to stop session") != std::string::npos)
                outcome.message = "Colab session cleanup unconfirmed. Check colab sessions";
            return outcome;
        }
        if (result.cancelled || result.timed_out)
            return {"unknown", {}, "Colab interrupted without a receipt. Check colab sessions"};
        return {"unknown", {}, "No Colab receipt. Check colab sessions before retrying"};
    } catch (const std::exception&) {
        if (!submitting)
            return {"blocked", {}, "Could not prepare Colab submission"};
        return {"unknown", {}, "Could not confirm Colab result. Check colab sessions before retrying"};
    }
}

} // namespace sf
