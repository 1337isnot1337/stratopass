#include "sf.hpp"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <iostream>
#include <map>
#include <system_error>
#include <thread>
#include <utility>
#ifdef _WIN32
#include "windows_host.hpp"
#include <random>
#else
#include <csignal>
#include <cstdlib>
#include <unistd.h>
#endif

namespace sf {
namespace {
// A bare preview flag must never become a live manifest or an option value.
bool preview_option(const std::string &arg) {
    return arg == "--dry-run" || arg == "--check";
}

json read_manifest(const std::string &path) {
    const auto data = read_file(path, 1024 * 1024);
    auto manifest = json::parse(data, nullptr, false);
    if (data.find('\0') != std::string::npos || !manifest.is_array() || manifest.empty())
        throw std::invalid_argument("expected a nonempty JSON array of run argument arrays");
    if (manifest.size() > 256) throw std::invalid_argument("batch accepts at most 256 jobs");
    return manifest;
}

json unknown(const char *message) {
    return {{"state", "unknown"}, {"exit", nullptr}, {"message", message}};
}

// BatchRun parses its arguments twice. Give both passes the same script even
// if an earlier job rewrites or deletes the original before this row starts.
struct Scripts {
    fs::path dir;
    std::map<std::string, fs::path> copies;
    std::map<std::string, Script> cache;
    size_t remaining = 4 * 1024 * 1024;

    Script snapshot(std::string &source, bool dry) {
        if (auto it = cache.find(source); it != cache.end()) return it->second;
        if (auto it = copies.find(source); it != copies.end()) {
            source = it->second.string();
            return {};
        }
        auto body = read_file(source, 1024 * 1024);
        if (body.find('\0') != body.npos) throw std::invalid_argument("NUL in script");
        if (body.size() <= remaining) {
            remaining -= body.size();
            // A file truncated after stat can leave a large reservation.
            if (body.capacity() > body.size() + 64) body.shrink_to_fit();
            return cache.emplace(source, std::make_shared<const std::string>(std::move(body))).first->second;
        }
        if (dry) return std::make_shared<const std::string>(std::move(body));

        auto &copy = copies[source];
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
        copy = dir / std::to_string(copies.size());
        atomic_write(copy, body);
        source = copy.string();
        return {};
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

int run_rows(json::array_t &rows, const BatchRun &run, BatchPass mode, size_t jobs);
} // namespace

int batch(const Args &args, const BatchRun &run) {
    if (args.empty() || preview_option(args.front()))
        throw std::invalid_argument("batch requires a JSON file");
    size_t jobs = 2;
    bool dry = false, check = false, as_json = false, have_jobs = false;
    for (size_t i = 1; i < args.size(); ++i) {
        if (args[i] == "--dry-run")
            dry = true;
        else if (args[i] == "--check" && !check)
            check = true;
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
            throw std::invalid_argument("invalid batch option");
    }

    if (check && (dry || as_json))
        throw std::invalid_argument("use --check separately from --dry-run and --json");

    // Finish the workers and remove staged scripts before writing to a possibly closed pipe.
    auto report = read_manifest(args.front());
    const auto mode = check ? BatchPass::validate : dry ? BatchPass::plan : BatchPass::execute;
    const int code = run_rows(report.get_ref<json::array_t &>(), run, mode, jobs);
#ifndef _WIN32
    // Change SIGPIPE only after all workers have joined.
    std::signal(SIGPIPE, SIG_IGN);
#endif
    if (check) {
        if (!code) std::cout << "planned\t" << report.size() << '\n';
    } else {
        std::cout << report.dump(as_json ? -1 : 2, ' ', false, json::error_handler_t::replace) << '\n';
    }
    if (std::cout.flush()) return code;
    if (mode != BatchPass::execute) throw std::runtime_error("cannot write batch preview");

    // A partial ID list would misalign the status rows with the manifest.
    std::string lookup = "list --json";
    if (std::all_of(report.begin(), report.end(), [](const json &row) { return row.contains("id"); })) {
        lookup = "status";
        for (const auto &row : report) lookup += " " + row.at("id").get<std::string>();
        lookup += " --brief";
    }
    throw std::runtime_error("cannot write batch report. Do not resubmit. Check stratopass " + lookup);
}

namespace {
int run_rows(json::array_t &rows, const BatchRun &run, BatchPass mode, size_t jobs) {
    const bool dry = mode != BatchPass::execute;
    const auto preflight = dry ? mode : BatchPass::validate;
    Scripts scripts;
    std::vector<int> codes(rows.size());
    std::vector<Args> commands(dry ? 0 : rows.size());
    std::vector<std::string> revisions(commands.size());
    std::string scratch_revision;
    std::vector<Script> bodies(commands.size());
    Args scratch;
    for (size_t index = 0; index < rows.size(); ++index) {
        try {
            // Only --dry-run needs a plan. Keep commands and revisions only for live rows.
            auto &row = rows[index];
            if (!row.is_array() || row.empty())
                throw std::invalid_argument("expected a nonempty array");
            auto &command = dry ? scratch : commands[index];
            command.clear();
            command.reserve(row.size());
            for (auto &arg : row) {
                auto *value = arg.get_ptr<std::string *>();
                if (!value || value->find('\0') != std::string::npos)
                    throw std::invalid_argument("expected strings without NUL");
                command.push_back(std::move(*value));
            }
            row = nullptr;

            // --account, --env and --capture each consume one value. Leave
            // provider and numeric checks to the same parser as a direct run.
            std::string *script = nullptr;
            for (size_t i = 0; i < command.size() && command[i] != "--"; i += 2) {
                // Staging can replace a script path before the run parser sees it.
                if (preview_option(command[i]) || command[i] == "--json" ||
                    (i + 1 < command.size() && preview_option(command[i + 1])))
                    throw std::invalid_argument("use --check, --dry-run and --json on batch only");
                const bool script_option = command[i] == "--script" || command[i] == "--python";
                if (script_option && script)
                    throw std::invalid_argument("use only one --script or --python option");
                if (i + 1 == command.size() || command[i + 1] == "--") break;
                if (script_option) {
                    if (command[i + 1] == "-")
                        throw std::invalid_argument("batch requires a script file (use ./- for a file named -)");
                    script = &command[i + 1];
                }
            }
            // Validate the exact copy used at execution, even if the original
            // changes during preflight. Dry runs never create staging files.
            Script body;
            if (script && !script->empty()) body = scripts.snapshot(*script, dry);
            auto &revision = dry ? scratch_revision : revisions[index];
            codes[index] = run(command, preflight, row, revision, body);
            if (!dry) {
                if (codes[index] != 0) throw std::invalid_argument("preflight failed");
                bodies[index] = std::move(body);
            }
        } catch (const fs::filesystem_error &) {
            throw std::invalid_argument("batch entry " + std::to_string(index + 1) + ": file access failed");
        } catch (const std::exception &e) {
            throw std::invalid_argument("batch entry " + std::to_string(index + 1) + ": " + e.what());
        } catch (...) {
            throw std::invalid_argument("batch entry " + std::to_string(index + 1) + ": preflight failed");
        }
    }

    scripts.cache.clear();
    const auto execute_row = [&](size_t i) {
        try {
            // Release finished commands without waiting for the slowest row.
            const auto command = std::move(commands[i]);
            codes[i] = run(command, BatchPass::execute, rows[i], revisions[i], std::move(bodies[i]));
        } catch (const fs::filesystem_error &) {
            codes[i] = 125;
            rows[i] = unknown("file access failed");
        } catch (const std::exception &e) {
            codes[i] = 125;
            rows[i] = unknown(e.what());
        } catch (...) {
            codes[i] = 125;
            rows[i] = unknown("batch execution failed");
        }
    };
    const auto count = std::min(jobs, commands.size());
    if (count == 1) {
        for (size_t i = 0; i < commands.size(); ++i) execute_row(i);
    } else if (count > 1) {
        std::atomic_size_t next{0};
        Workers workers;
        workers.slots.reserve(count - 1);
        // The counter only assigns distinct slots. Joining publishes the results.
        auto worker = [&] {
            for (;;) {
                const size_t i = next.fetch_add(1, std::memory_order_relaxed);
                if (i >= commands.size()) return;
                execute_row(i);
            }
        };
        try {
            for (size_t n = 1; n < count; ++n) {
                if (next.load(std::memory_order_relaxed) >= commands.size() - 1) break;
                workers.slots.emplace_back(worker);
            }
        } catch (const std::system_error &) {
            // Thread creation failed. The caller can still drain the queue.
        }
        worker();
    } // Join before returning results or removing the scripts they reference.
    for (int code : codes)
        if (code) return code;
    return 0;
}
} // namespace
} // namespace sf
