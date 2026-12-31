#include "sf.hpp"

#include <algorithm>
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

json latest(ScanJobs scan, size_t limit, void (*project)(json &)) {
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
