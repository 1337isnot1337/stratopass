#include "sf.hpp"
#include "outcome.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <ostream>
#include <utility>

namespace sf {
namespace {
std::uint64_t created(const json &job) {
    const auto it = job.find("created_ms");
    if (it == job.end() || !it->is_number_integer()) return 0;
    if (!it->is_number_unsigned() && it->get<std::int64_t>() < 0) return 0;
    return it->get<std::uint64_t>();
}

bool newer(const json &a, const json &b) {
    const auto left = created(a), right = created(b);
    return left != right ? left > right : a.at("id") > b.at("id");
}
} // namespace

ReportOptions::ReportOptions(const Args &args, View view) {
    bool since = false;
    if (view == View::health) seconds = 86400;
    for (size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--json" && !machine && !brief) {
            machine = true;
        } else if (view == View::health && args[i] == "--brief" && !machine && !brief) {
            brief = true;
        } else if (view == View::stats && args[i] == "--by-account" && !by_account) {
            by_account = true;
        } else if (view == View::stats && args[i] == "--timings" && !timings) {
            timings = true;
        } else if (args[i] == "--account" && account.empty() && i + 1 < args.size()) {
            check_account_name(args[++i]);
            account = args[i];
        } else if (args[i] == "--provider" && provider.empty() && i + 1 < args.size()) {
            provider = args[++i];
            if (!known_provider(provider)) throw std::invalid_argument("unknown provider");
        } else if (args[i] == "--since" && !since && i + 1 < args.size()) {
            since = true;
            const auto &arg = args[++i];
            const auto [end, err] = std::from_chars(arg.data(), arg.data() + arg.size(), seconds);
            if (err != std::errc{} || end != arg.data() + arg.size() || !seconds)
                throw std::invalid_argument("--since requires a positive number of seconds");
        } else {
            if (view == View::stats)
                throw std::invalid_argument(
                    "expected stats [--by-account] [--timings] [--since SECONDS] [--provider NAME] [--account NAME] [--json]");
            throw std::invalid_argument(
                "expected health [--since SECONDS] [--provider NAME] [--account NAME] [--brief|--json]");
        }
    }

    using namespace std::chrono;
    now = duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

bool ReportOptions::operator()(const json &job) const {
    if (!matches_target(job, account, provider)) return false;
    if (!seconds) return true;
    const auto it = job.find("created_ms");
    if (it == job.end() || !it->is_number_unsigned()) return false;
    const auto time = it->get<std::uint64_t>();
    return time <= now && now - time <= seconds * 1000ULL;
}

void write_brief(std::ostream &stream, const json &m, bool allow_omitted_exit) {
    if (!valid_outcome(m, allow_omitted_exit)) throw std::runtime_error("invalid job metadata");
    const auto bytes = [&](const char *key) {
        const auto value = m.find(key);
        if (value == m.end()) return std::uint64_t{0};
        if (!value->is_number_unsigned()) throw std::runtime_error("invalid job metadata");
        return value->get<std::uint64_t>();
    };
    const auto out = bytes("stdout_dropped"), err = bytes("stderr_dropped");
    const auto code = m.find("exit");
    stream << m.at("state").get_ref<const std::string &>() << '\t';
    if (code == m.end() || code->is_null()) stream << '-';
    else stream << *code;
    if (out || err) stream << '\t' << out << '\t' << err;
    stream << '\n';
}

std::string job_summary(const json &row) {
    auto line = row.at("id").get<std::string>();
    line += '\t';
    line += row.at("provider").get_ref<const std::string &>();
    line += '\t';
    line += row.at("state").get_ref<const std::string &>();
    line += '\t';
    line += row.value("exit", json(nullptr)).dump();
    if (const auto remote = row.find("remote_id"); remote != row.end()) {
        line += '\t';
        line += remote->get_ref<const std::string &>();
    }
    line += '\n';
    return line;
}

void write_history(const ScanJobs &scan, bool as_json, std::ostream &out, HistoryText render) {
    struct Line {
        std::uint64_t time;
        std::string id, text;
    };
    // Format each inspected snapshot once. Sorting parsed JSON keeps every
    // field allocation alive, and rereading by ID could pick up newer data.
    std::vector<Line> lines;
    scan([&](json row) {
        auto text = as_json ? row.dump() : render(row);
        text.shrink_to_fit();
        lines.push_back({created(row), std::move(row.at("id").get_ref<std::string &>()), std::move(text)});
    });
    std::sort(lines.begin(), lines.end(), [](const Line &a, const Line &b) {
        return a.time != b.time ? a.time > b.time : a.id > b.id;
    });
    if (as_json) out.put('[');
    bool first = true;
    for (const auto &line : lines) {
        if (as_json && !first) out.put(',');
        out << line.text;
        first = false;
    }
    if (as_json) out << "]\n";
}

json latest(const ScanJobs &scan, size_t limit, void (*project)(json &)) {
    json rows = json::array();
    if (!limit) return rows;
    auto &heap = rows.get_ref<json::array_t &>();
    // The oldest retained job is at the root, including the lowest ID on a tie.
    scan([&](json row) {
        if (heap.size() == limit && !newer(row, heap.front())) return;
        if (project) project(row);
        if (heap.size() < limit) {
            heap.push_back(std::move(row));
        } else {
            std::pop_heap(heap.begin(), heap.end(), newer);
            heap.back() = std::move(row);
        }
        std::push_heap(heap.begin(), heap.end(), newer);
    });
    std::sort_heap(heap.begin(), heap.end(), newer);
    return rows;
}
} // namespace sf
