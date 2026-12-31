#include "sf.hpp"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <iostream>
#include <limits>
#include <map>
#include <thread>
#include <utility>
#ifdef _WIN32
#include "windows_host.hpp"
#include <random>
#else
#include <cstdlib>
#endif

namespace sf {
namespace {
struct Result {
    int code;
    json job;
};

Result invoke_run(const BatchRun &run, const Args &args, bool dry) {
    Result result{};
    result.code = run(args, dry, result.job);
    return result;
}

Result unknown(const char *message) {
    return {125, {{"state", "unknown"}, {"exit", nullptr}, {"message", message}}};
}

// BatchRun parses its arguments twice. Give both passes the same script even
// if an earlier job rewrites or deletes the original before this row starts.
struct Scripts {
    fs::path dir;
    std::map<std::string, fs::path> copies;

    void snapshot(std::string &source) {
        auto [entry, first] = copies.try_emplace(source);
        if (first) {
            const auto body = read_file(source, 1024 * 1024);
            if (dir.empty()) {
#ifdef _WIN32
                const auto root = state_root();
                private_dir(root, true);
                std::random_device random;
                const auto path = root / (L".batch-" + std::to_wstring(random()) +
                                          L"-" + std::to_wstring(random()));
                if (!fs::create_directory(path)) throw std::runtime_error("cannot stage batch scripts");
                dir = path;
                private_dir(dir);
#else
                auto path = (fs::temp_directory_path() / "stratopass-batch-XXXXXX").string();
                if (!::mkdtemp(path.data())) throw std::runtime_error("cannot stage batch scripts");
                dir = path;
#endif
            }
            entry->second = dir / std::to_string(copies.size());
            atomic_write(entry->second, body);
        }
        source = entry->second.string();
    }

    ~Scripts() {
        if (dir.empty()) return;
        std::error_code ignored;
        for (const auto &entry : copies)
            if (!entry.second.empty()) fs::remove(entry.second, ignored);
        fs::remove(dir, ignored);
    }
};

struct Workers {
    std::vector<std::thread> slots;
    ~Workers() {
        for (auto &t : slots)
            if (t.joinable()) t.join();
    }
};

std::vector<Result> run_rows(const json &manifest, const BatchRun &run, bool dry, size_t jobs);
} // namespace

int batch(const Args &args, const BatchRun &run) {
    if (args.empty()) throw std::invalid_argument("batch requires a JSON file");
    size_t jobs = 2;
    bool dry = false, as_json = false, have_jobs = false;
    for (size_t i = 1; i < args.size(); ++i) {
        if (args[i] == "--dry-run")
            dry = true;
        else if (args[i] == "--json")
            as_json = true;
        else if (args[i] == "--jobs" && !have_jobs && i + 1 < args.size()) {
            have_jobs = true;
            const auto &n = args[++i];
            const auto end = n.data() + n.size();
            const auto [ptr, ec] = std::from_chars(n.data(), end, jobs);
            if (ec != std::errc{} || ptr != end || jobs < 1 || jobs > 10)
                throw std::invalid_argument("--jobs must be an integer from 1 to 10");
        } else
            throw std::invalid_argument("invalid batch option: " + args[i]);
    }

    const auto data = read_file(args.front(), 1024 * 1024);
    const json manifest = json::parse(data, nullptr, false);
    if (data.find('\0') != std::string::npos || !manifest.is_array() || manifest.empty())
        throw std::invalid_argument("expected a nonempty JSON array of run argument arrays");
    if (manifest.size() > 256) throw std::invalid_argument("batch accepts at most 256 jobs");

    // Finish the workers and remove staged scripts before writing to a possibly closed pipe.
    auto results = run_rows(manifest, run, dry, jobs);
    int code = 0;
    json report = json::array();
    for (auto &result : results) {
        if (!code) code = result.code;
        report.push_back(std::move(result.job));
    }
    std::cout << report.dump(as_json ? -1 : 2, ' ', false, json::error_handler_t::replace) << '\n';
    return code;
}

namespace {
std::vector<Result> run_rows(const json &manifest, const BatchRun &run, bool dry, size_t jobs) {
    Scripts scripts;
    std::vector<Args> commands;
    std::vector<Result> results;
    for (const auto &row : manifest) {
        const auto label = "batch entry " + std::to_string(commands.size() + 1) + ": ";
        if (!row.is_array() || row.empty())
            throw std::invalid_argument(label + "expected a nonempty array");
        auto &command = commands.emplace_back();
        for (const auto &arg : row) {
            if (!arg.is_string() || arg.get_ref<const std::string &>().find('\0') != std::string::npos)
                throw std::invalid_argument(label + "expected strings without NUL");
            command.push_back(arg.get<std::string>());
        }
        try {
            // All allowed per-row options take a value. Leave missing values
            // to the run parser and never rewrite the program's own arguments.
            std::string *script = nullptr;
            for (size_t i = 0; i < command.size() && command[i] != "--"; i += 2) {
                if (command[i] == "--dry-run" || command[i] == "--json")
                    throw std::invalid_argument("use --dry-run and --json on batch only");
                if (i + 1 == command.size() || command[i + 1] == "--" || command[i + 1].empty()) break;
                if (command[i] == "--script") script = &command[i + 1];
            }
            results.emplace_back(invoke_run(run, command, true));
            if (!dry && script) scripts.snapshot(*script);
        } catch (const std::exception &e) {
            throw std::invalid_argument(label + e.what());
        } catch (...) {
            throw std::invalid_argument(label + "preflight failed");
        }
    }

    if (!dry) {
        std::atomic_size_t next{0};
        Workers workers;
        const auto count = std::min(jobs, commands.size());
        workers.slots.reserve(count);
        // Each worker claims a distinct result slot. Neither vector resizes here.
        auto worker = [&next, &commands, &results, &run] {
            for (;;) {
                const size_t i = next.fetch_add(1);
                if (i >= commands.size()) return;
                try {
                    results[i] = invoke_run(run, commands[i], false);
                } catch (const std::exception &e) {
                    results[i] = unknown(e.what());
                } catch (...) {
                    results[i] = unknown("batch execution failed");
                }
            }
        };
        try {
            for (size_t n = 0; n < count; ++n)
                workers.slots.emplace_back(worker);
        } catch (const std::exception &) {
            // Once any row may have started, let existing workers drain the
            // queue and report every result instead of losing the batch.
            if (workers.slots.empty()) throw;
        }
    } // Join before returning results or removing the scripts they reference.
    return results;
}
} // namespace
} // namespace sf
