#include "sf.hpp"

#include <cstdlib>
#include <set>
#include <system_error>
#include <utility>

#ifdef _WIN32
#include <cwchar>
#include <memory>
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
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

fs::path config_path(bool required = true) {
    if (auto path = env_path(L"STRATO_CONFIG"); !path.empty()) return path;
    if (auto xdg = env_path(L"XDG_CONFIG_HOME"); xdg.is_absolute())
        return xdg / "stratopass/config.json";
    for (auto key : {L"HOME", L"USERPROFILE"}) {
        if (auto home = env_path(key); home.is_absolute())
            return home / ".config/stratopass/config.json";
    }
    if (!required) return {};
    throw std::runtime_error("set STRATO_CONFIG, XDG_CONFIG_HOME, HOME or USERPROFILE to locate profiles");
}

std::string read_config(const fs::path& path) {
    return read_file(path, config_limit);
}
#else
fs::path config_path(bool required = true) {
    if (const char* path = std::getenv("STRATO_CONFIG"); path && *path) return path;
    if (const char* xdg = std::getenv("XDG_CONFIG_HOME"); xdg && *xdg == '/')
        return fs::path(xdg) / "stratopass/config.json";
    if (const char* home = std::getenv("HOME"); home && *home)
        return fs::path(home) / ".config/stratopass/config.json";
    if (!required) return {};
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
            throw std::invalid_argument("invalid config structure");
        if (event == Event::object_start) keys[depth].clear();
        if (event == Event::key && !keys[depth - 1].insert(value.get<std::string>()).second)
            throw std::invalid_argument("duplicate key in config");
        return true;
    };
    auto config = json::parse(text, validate, false);
    if (text.find('\0') != std::string::npos || !config.is_object())
        throw std::invalid_argument("expected a JSON config object");
    return config;
}

const std::string& absolute_path(const json& value) {
    if (!value.is_string()) throw std::invalid_argument("expected an absolute path string");
    const auto& text = value.get_ref<const std::string&>();
    if (text.find_first_of("\0\r\n", 0, 3) != std::string::npos)
        throw std::invalid_argument("invalid character in account path");
    fs::path path(std::u8string(text.begin(), text.end()));
    if (!path.is_absolute()) throw std::invalid_argument("account paths must be absolute");
    return text;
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
    static const std::set<std::string> providers{"dock", "raft", "ssh", "colab", "colab-ssh", "codex", "codex-agent", "claude", "grok", "gemini"};
    if (!providers.contains(job.provider))
        throw std::invalid_argument("profile requires a supported remote provider");
    if ((job.provider=="codex-agent" || job.provider=="claude" || job.provider=="grok") && !fields.contains("tail")) job.tail=512;
    if (job.provider=="raft" && !fields.contains("timeout")) job.timeout=raft_timeout;
    return job;
}
} // namespace

Job load_profile(const std::string& name) {
    check_name(name);
    const auto config = parse_config(read_config(config_path()));
    if (config.size() != 1 || !config.contains("profiles") || !config.at("profiles").is_object())
        throw std::invalid_argument("expected a JSON object containing only a profiles object");
    std::optional<Job> selected;
    for (const auto& [key, fields] : config.at("profiles").items()) {
        auto job = profile_job(key, fields);
        if (key == name) selected = std::move(job);
    }
    if (!selected) throw std::invalid_argument("profile not found: " + name);
    return std::move(*selected);
}

void check_account_name(const std::string& name) {
    check_name(name);
}

fs::path accounts_path() {
#ifdef _WIN32
    auto path = env_path(L"STRATO_ACCOUNTS");
#else
    fs::path path;
    if (const char* value = std::getenv("STRATO_ACCOUNTS")) path = value;
#endif
    const auto profile = config_path(path.empty());
    if (path.empty()) path = profile.parent_path() / "accounts.json";
    if (!path.is_absolute() || !path.has_filename() || path.filename() == "." || path.filename() == "..")
        throw std::invalid_argument("expected an absolute accounts file path");

    // Compare aliases even before either file exists, and hard links once both do.
    if (!profile.empty()) {
        const auto a = fs::weakly_canonical(path);
        const auto b = fs::weakly_canonical(fs::absolute(profile));
#ifdef _WIN32
        const bool same = ::_wcsicmp(a.c_str(), b.c_str()) == 0;
#else
        const bool same = a == b;
#endif
        std::error_code ec;
        if (same || fs::equivalent(path, profile, ec))
            throw std::invalid_argument("accounts and profile config must be separate files");
    }
    return path;
}

fs::path grok_key_path() {
    const auto config = config_path(false);
    return config.empty() ? config : fs::absolute(config).parent_path() / "grok-api-key";
}

void check_environment(const Job &job) {
    if (job.provider == "grok") {
        // An https URL selects a repository. Anything else names a saved environment.
        const std::string_view env = job.env;
        constexpr auto url_chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.~%/-";
        bool valid = !env.empty() && env.size() <= 255 && env.front() != '-' && env.front() != ' ' &&
                     env.back() != ' ';
        for (unsigned char c : env) valid = valid && c >= 32 && c != 127;
        if (env.find("://") != env.npos) {
            const auto slash = env.find('/', 8);
            valid = valid && env.starts_with("https://") && slash != env.npos && slash > 8 &&
                    slash + 1 < env.size() && env.find_first_not_of(url_chars, 8) == env.npos;
        }
        try {
            (void)json(job.env).dump();
        } catch (const json::type_error&) {
            valid = false;
        }
        if (!valid) throw std::invalid_argument("expected a saved environment name or https repository URL for grok --env");
        return;
    }
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~";
    if (job.provider!="codex-agent" || job.env.empty() || job.env.size()>255 ||
        job.env.find_first_of("_.-~")==0 || job.env.find_first_not_of(allowed)!=std::string::npos)
        throw std::invalid_argument("expected a valid --env ID for codex-agent");
}

Job account_job(const std::string& name, const json& record) {
    if (!record.is_object()) throw std::invalid_argument("expected an account object");
    json fields = json::object();
    std::string launcher_dir;
    for (const auto& [key, value] : record.items()) {
        if (key == "provider" || key == "workspace" || key == "bin") {
            fields[key] = value;
        } else if (key == "env") {
            if (!value.is_string()) throw std::invalid_argument("expected environment ID");
        } else if (key == "launcher_dir") {
            launcher_dir = absolute_path(value);
        } else if (key == "disabled") {
            if (!value.is_boolean()) throw std::invalid_argument("expected a boolean disabled flag");
        } else if (key == "identity") {
            if (!value.is_string() || value.get_ref<const std::string&>().size() != 64 ||
                value.get_ref<const std::string&>().find_first_not_of("0123456789abcdef") != std::string::npos)
                throw std::invalid_argument("invalid account identity");
        } else {
            throw std::invalid_argument("unknown account field");
        }
    }
    Job job = profile_job(name, fields);
    if (record.contains("bin")) absolute_path(record.at("bin"));
    if (!launcher_dir.empty() && job.provider != "gemini")
        throw std::invalid_argument("launcher_dir requires a Gemini account");
    job.launcher_dir = std::move(launcher_dir);
    if (record.contains("env")) {
        job.env = record.at("env").get<std::string>();
        check_environment(job);
    }
    if (job.provider == "codex-agent" || job.provider == "claude" || job.provider == "grok" ||
        job.provider == "colab") {
        if (record.contains("workspace"))
            throw std::invalid_argument("account provider does not take a workspace");
    } else {
        constexpr auto allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-:";
        if (job.workspace.empty() || job.workspace.size() > 255 ||
            job.workspace.find_first_of("._-:") == 0 ||
            job.workspace.find_first_not_of(allowed) != std::string::npos)
            throw std::invalid_argument("invalid or missing account workspace");
    }
    job.profile.clear();
    job.account = name;
    return job;
}

json read_accounts(const fs::path& path) {
    std::string text;
    try {
        text = read_config(path);
    } catch (const fs::filesystem_error& e) {
#ifdef _WIN32
        // read_file reports native CreateFileW errors in the system category.
        if (e.code().category() != std::system_category() ||
            (e.code().value() != ERROR_FILE_NOT_FOUND && e.code().value() != ERROR_PATH_NOT_FOUND))
            throw;
#else
        if (e.code() != std::errc::no_such_file_or_directory) throw;
#endif
        return {{"accounts", json::object()}};
    }
    auto config = parse_config(text);
    if (!config.contains("accounts") || !config.at("accounts").is_object())
        throw std::invalid_argument("expected an accounts object");
    for (const auto& [key, value] : config.items()) {
        if (key == "accounts") continue;
        if (key != "quota_command" && key != "quota_lock_dir")
            throw std::invalid_argument("unknown accounts config field");
        // A removed adapter or lock directory must not prevent "accounts quota off".
        absolute_path(value);
    }
    for (const auto& [name, record] : config.at("accounts").items()) account_job(name, record);
    return config;
}
} // namespace sf
