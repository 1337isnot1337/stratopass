#include "sf.hpp"
#include "outcome.hpp"

#include <algorithm>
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
