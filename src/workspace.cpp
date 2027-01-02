#include "sf.hpp"

#include <cstdlib>
#include <fstream>
#include <sstream>

namespace sf {
namespace {
constexpr std::string_view trailer = "[stratopass-git:";
constexpr size_t commit_size = 12;
constexpr size_t vars_limit = 16 * 1024;

bool hex(std::string_view s) {
    return s.size() >= commit_size && s.find_first_not_of("0123456789abcdef") == s.npos;
}
} // namespace

// NAME copies the caller's value. NAME=VALUE sets one explicitly.
void add_variable(Job &job, const std::string &spec) {
    const auto eq = spec.find('=');
    const auto name = spec.substr(0, eq);
    constexpr auto letters = "_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    if (name.empty() || name.find_first_of(letters) != 0 ||
        name.find_first_not_of(std::string(letters) + "0123456789") != name.npos)
        throw std::runtime_error("expected --pass-env NAME or --pass-env NAME=VALUE");
    std::string value;
    if (eq != spec.npos) {
        value = spec.substr(eq + 1);
    } else if (const char *inherited = std::getenv(name.c_str())) {
        value = inherited;
    } else {
        throw std::runtime_error("--pass-env " + name + " is not set");
    }
    try {
        (void)json(value).dump();
    } catch (const json::type_error &) {
        throw std::runtime_error("--pass-env values must be valid UTF-8");
    }
    if (!job.vars.emplace(name, value).second) throw std::runtime_error("duplicate --pass-env name");
    size_t total = 0;
    for (const auto &[key, text] : job.vars) total += key.size() + text.size();
    if (total > vars_limit) throw std::runtime_error("--pass-env variables exceed 16 KiB");
}

void read_local_git(Job &job) {
    Proc p;
    p.args = {"git", "--no-optional-locks", "status", "--porcelain=v2", "--branch", "--no-ahead-behind",
              "--untracked-files=normal"};
    p.timeout = 15;
    p.limit = 16 * 1024 * 1024;
    p.stderr_limit = 0;
    const auto result = execute(p);
    if (result.code != 0 || result.timed_out || result.stdout_truncated || result.launch_failed)
        throw std::runtime_error("--check-git needs git and a readable repository in the current directory");
    std::istringstream lines(result.out);
    constexpr std::string_view oid = "# branch.oid ";
    for (std::string line; std::getline(lines, line);) {
        if (line.starts_with(oid)) {
            const std::string_view commit = std::string_view(line).substr(oid.size());
            if (hex(commit)) job.git_commit = commit.substr(0, commit_size);
        } else if (!line.empty() && line.front() != '#') {
            ++job.git_changes;
        }
    }
    if (job.git_commit.empty()) throw std::runtime_error("--check-git needs a local commit");
}

std::string take_git_commit(std::string &err) {
    if (err.size() < git_trailer_size) return {};
    const std::string_view record = std::string_view(err).substr(err.size() - git_trailer_size);
    if (!record.starts_with(trailer) || record.back() != ']') return {};
    std::string commit(record.substr(trailer.size(), commit_size));
    if (!hex(commit)) {
        if (commit != std::string(commit_size, '-')) return {};
        commit.clear();
    }
    err.resize(err.size() - git_trailer_size);
    return commit;
}

std::string take_git_commit(const fs::path &err_file) {
    std::error_code ec;
    const auto size = fs::file_size(err_file, ec);
    if (ec || size < git_trailer_size) return {};
    std::string record(git_trailer_size, '\0');
    {
        std::ifstream in(err_file, std::ios::binary);
        in.seekg(static_cast<std::streamoff>(size - git_trailer_size));
        if (!in.read(record.data(), git_trailer_size)) return {};
    }
    auto commit = take_git_commit(record);
    if (record.empty()) fs::resize_file(err_file, size - git_trailer_size);
    return commit;
}

std::string git_warning(const Job &job, const std::string &remote) {
    const auto changes = std::to_string(job.git_changes) +
                         (job.git_changes == 1 ? " uncommitted local change" : " uncommitted local changes");
    if (remote.empty())
        return "could not read the commit of the remote checkout (select it with --cwd)" +
               (job.git_changes ? "; " + changes + " stayed local" : "");
    if (remote != job.git_commit)
        return "remote checkout is on commit " + remote + " but the local checkout is on " + job.git_commit +
               (job.git_changes ? " with " + changes : "");
    if (job.git_changes)
        return "both checkouts are on commit " + remote + " but " + changes +
               " stayed local. Commit and sync them, or send files with --file";
    return {};
}
} // namespace sf
