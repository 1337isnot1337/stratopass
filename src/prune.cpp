#include "sf.hpp"
#include <charconv>
#include <chrono>
#include <iostream>
#ifdef _WIN32
#include <windows.h>
#endif

namespace sf {
namespace {
bool eligible(const json &job, std::uint64_t cutoff) {
    const auto state = job.find("state"), code = job.find("exit"), end = job.find("finished_ms");
    if (state == job.end() || *state != "done" || code == job.end() || !code->is_number_integer() ||
        *code != 0 || end == job.end() || !end->is_number_unsigned())
        return false;
    const auto finish = end->get<std::uint64_t>();
    return finish > 0 && finish < cutoff;
}
} // namespace

int prune(const Args &args, ScanLockedJobs scan, bool as_json) {
    int age = 0;
    bool apply = false;
    for (size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--apply" && !apply) {
            apply = true;
        } else if (args[i] == "--older-than" && !age && i + 1 < args.size()) {
            const auto &s = args[++i];
            auto [end, ec] = std::from_chars(s.data(), s.data() + s.size(), age);
            if (ec != std::errc{} || end != s.data() + s.size() || age <= 0)
                throw std::runtime_error("expected --older-than in seconds (1..2147483647)");
        } else {
            throw std::runtime_error("expected prune --older-than SECONDS [--apply] [--json]");
        }
    }
    if (!age) throw std::runtime_error("prune requires --older-than SECONDS");

    using namespace std::chrono;
    const auto now = duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
    const auto cutoff = now - 1000LL * age;
    size_t jobs = 0, files = 0;
    std::uintmax_t bytes = 0;
    scan([&](const fs::path &dir, json job) {
        if (cutoff <= 0 || !eligible(job, cutoff)) return;
        const auto marker = job.find("logs_pruned");
        if (marker != job.end() && !marker->is_boolean()) return;
        const bool marked = marker != job.end() && *marker == true;

        // Check both streams under the worker lock before touching either one.
        std::vector<fs::path> logs;
        std::uintmax_t size = 0;
        for (const auto *name : {"stdout", "stderr"}) {
            const auto path = dir / name;
            std::error_code ec;
            const auto status = fs::symlink_status(path, ec);
            if (status.type() == fs::file_type::not_found) continue;
            if (ec || !fs::is_regular_file(status)) return;
#ifdef _WIN32
            const auto attrs = ::GetFileAttributesW(path.c_str());
            if (attrs == INVALID_FILE_ATTRIBUTES ||
                (attrs & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_READONLY)))
                return;
#endif
            if (fs::hard_link_count(path, ec) != 1) return;
            const auto length = fs::file_size(path, ec);
            if (ec) return;
            size += length;
            logs.push_back(path);
        }
        // An empty result remains fully replayable. Only finish an interrupted cleanup.
        if (logs.empty() || (!size && !marked)) return;

        // Publish the marker first. Interrupted cleanup can then be retried without
        // letting a partial replay look like a complete successful result.
        if (!marked) {
            // The visitor owns this row. Preview and apply use the same size check.
            job.erase("logs_sha256");
            job["logs_pruned"] = true;
            const auto record = job.dump() + "\n";
            if (record.size() > 65536) return; // Preserve the metadata reader's size limit.
            if (apply) atomic_write(dir / "meta.json", record);
        }
        if (apply) {
            for (const auto &path : logs)
                fs::remove(path);
        }
        ++jobs;
        files += logs.size();
        bytes += size;
    });

    if (as_json) {
        json report = {{"dry_run", !apply},
                       {"older_than", age},
                       {"jobs", jobs},
                       {"files", files},
                       {"bytes", bytes}};
        std::cout << report.dump() << '\n';
    } else {
        std::cout << (apply ? "Pruned" : "Would prune") << " job logs  jobs=" << jobs
                  << " files=" << files << " bytes=" << bytes << '\n';
        if (!apply) std::cout << "Run again with --apply to remove these logs.\n";
    }
    return 0;
}
} // namespace sf
