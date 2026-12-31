#include "sf.hpp"

#include <cstdlib>
#include <set>
#include <utility>

#ifdef _WIN32
#include <memory>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>
#endif

namespace sf {
namespace {
constexpr std::size_t config_limit = 1024 * 1024;

#ifdef _WIN32
fs::path env_path(const wchar_t* key) {
    wchar_t* value = nullptr;
    if (::_wdupenv_s(&value, nullptr, key) != 0)
        throw std::runtime_error("cannot read profile environment");
    std::unique_ptr<wchar_t, decltype(&std::free)> owner(value, &std::free);
    return owner ? owner.get() : L"";
}

fs::path config_path() {
    if (auto path = env_path(L"STRATO_CONFIG"); !path.empty()) return path;
    if (auto xdg = env_path(L"XDG_CONFIG_HOME"); xdg.is_absolute())
        return xdg / "stratopass/config.json";
    for (auto key : {L"HOME", L"USERPROFILE"}) {
        if (auto home = env_path(key); home.is_absolute())
            return home / ".config/stratopass/config.json";
    }
    throw std::runtime_error("set STRATO_CONFIG, XDG_CONFIG_HOME, HOME or USERPROFILE to locate profiles");
}

std::string read_config(const fs::path& path) {
    return read_file(path, config_limit);
}
#else
fs::path config_path() {
    if (const char* path = std::getenv("STRATO_CONFIG"); path && *path) return path;
    if (const char* xdg = std::getenv("XDG_CONFIG_HOME"); xdg && *xdg == '/')
        return fs::path(xdg) / "stratopass/config.json";
    if (const char* home = std::getenv("HOME"); home && *home)
        return fs::path(home) / ".config/stratopass/config.json";
    throw std::runtime_error("set STRATO_CONFIG, XDG_CONFIG_HOME or HOME to locate profiles");
}

std::string read_config(const fs::path& path) {
    // Profiles can select an executable. Check and read the same open file.
    struct File {
        int fd;
        ~File() { if (fd >= 0) ::close(fd); }
    } file{::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY)};
    struct stat info{};
    if (file.fd < 0 || ::fstat(file.fd, &info) < 0)
        throw fs::filesystem_error("open profile config", path, {errno, std::generic_category()});
    if (!S_ISREG(info.st_mode) || info.st_uid != ::geteuid() || (info.st_mode & (S_IWGRP | S_IWOTH)))
        throw std::runtime_error("profile config must be a regular file owned by you and writable only by you");

    std::string text;
    char buffer[8192];
    for (;;) {
        const ssize_t n = ::read(file.fd, buffer, sizeof buffer);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0)
            throw fs::filesystem_error("read profile config", path, {errno, std::generic_category()});
        if (n == 0) return text;
        text.append(buffer, static_cast<size_t>(n));
        if (text.size() > config_limit) throw std::runtime_error("profile config exceeds 1 MiB");
    }
}
#endif

json parse_config(const std::string& text) {
    // Reject duplicate keys instead of silently taking the last provider or bin.
    std::set<std::string> keys[3];
    auto validate = [&](int depth, json::parse_event_t event, json& value) {
        using Event = json::parse_event_t;
        if (event == Event::array_start || (event == Event::object_start && depth >= 3))
            throw std::invalid_argument("invalid profile config structure");
        if (event == Event::object_start) keys[depth].clear();
        if (event == Event::key && !keys[depth - 1].insert(value.get<std::string>()).second)
            throw std::invalid_argument("duplicate key in profile config");
        return true;
    };
    auto config = json::parse(text, validate, false);
    if (text.find('\0') != std::string::npos || !config.is_object() || config.size() != 1 ||
        !config.contains("profiles") || !config.at("profiles").is_object())
        throw std::invalid_argument("expected a JSON object containing only a profiles object");
    return config;
}

void check_name(const std::string& name) {
    constexpr auto allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-";
    if (name.empty() || name.size() > 64 || name.find_first_of("._-") == 0 ||
        name.find_first_not_of(allowed) != std::string::npos)
        throw std::invalid_argument("invalid profile name");
}

int integer(const json& value, const char* field, int low, int high) {
    if (!value.is_number_integer() || value < low || value > high)
        throw std::invalid_argument(std::string("profile ") + field + " must be an integer in " +
                                    std::to_string(low) + ".." + std::to_string(high));
    return value.get<int>();
}

Job profile_job(const std::string& name, const json& fields) {
    check_name(name);
    if (!fields.is_object()) throw std::invalid_argument("expected a profile object");
    Job job;
    job.profile = name;
    for (const auto& [key, value] : fields.items()) {
        if (key == "timeout") job.timeout = integer(value, "timeout", 1, 86400);
        else if (key == "tail") job.tail = integer(value, "tail", 0, 1048576);
        else {
            if (!value.is_string()) throw std::invalid_argument("expected a profile string");
            const auto& text = value.get_ref<const std::string&>();
            if (text.find('\0') != std::string::npos)
                throw std::invalid_argument("expected a profile string without NUL");
            if (key == "provider") job.provider = text;
            else if (key == "workspace") job.workspace = text;
            else if (key == "bin") job.bin = text;
            else if (key == "cwd") job.cwd = text;
            else throw std::invalid_argument("unknown profile field");
        }
    }
    static const std::set<std::string> providers{"dock", "raft", "ssh", "colab", "colab-ssh", "codex", "codex-agent", "claude", "gemini"};
    if (!providers.contains(job.provider))
        throw std::invalid_argument("profile requires a supported remote provider");
    if ((job.provider=="codex-agent" || job.provider=="claude") && !fields.contains("tail")) job.tail=512;
    return job;
}
} // namespace

Job load_profile(const std::string& name) {
    check_name(name);
    const auto config = parse_config(read_config(config_path()));
    std::optional<Job> selected;
    for (const auto& [key, fields] : config.at("profiles").items()) {
        auto job = profile_job(key, fields);
        if (key == name) selected = std::move(job);
    }
    if (!selected) throw std::invalid_argument("profile not found: " + name);
    return std::move(*selected);
}
} // namespace sf
