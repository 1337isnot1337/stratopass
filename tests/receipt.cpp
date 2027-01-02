#include "sf.hpp"

#include <cstdlib>
#include <random>
#include <iostream>
#include <limits>
#include <system_error>
#include <zlib.h>

namespace {
using sf::json;
using namespace std::string_literals;
namespace fs = std::filesystem;

void check(bool ok, const std::string& reason) {
    if (!ok) throw std::runtime_error(reason);
}

struct TempDir {
    fs::path path;
    TempDir() {
        auto name = "sf-receipt-" + std::to_string(std::random_device{}());
        path = fs::temp_directory_path() / name;
        check(fs::create_directory(path), "create temp directory");
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void expect_rejection(const sf::Job& job, const std::string& input, const std::string& label) {
    try {
        sf::import_receipt(job, input);
    } catch (const std::runtime_error&) {
        return;
    }
    throw std::runtime_error("accepted " + label);
}

void test_receipts() {
    TempDir temp;
    sf::Job job;
    job.dir = temp.path;
    job.id = "job-1";
    job.tail = 4;
    const auto max_count = std::numeric_limits<std::uint64_t>::max();
    const auto out = "\0\xff\n\0"s;
    const auto err = "\xfb\xff"s;
    const json valid = {{"job", job.id}, {"exit", 0}, {"stdout", "AP8KAA=="}, {"stderr", "+/8="},
                        {"stdout_sha256", sf::sha256(out)}, {"stderr_sha256", sf::sha256(err)},
                        {"stdout_dropped", max_count}, {"stderr_dropped", 0}};
    const auto raw = valid.dump();
    auto changed = [&](const json& fields) {
        auto copy = valid;
        copy.update(fields);
        return copy.dump();
    };
    auto reject = [&](const std::string& input, const std::string& label) {
        expect_rejection(job, input, label);
        check(fs::is_empty(job.dir), "files created for " + label);
    };
    auto malformed = [&](const std::string& input, const std::string& label) {
        reject(input, label);
        check(!sf::find_receipt(input, job.id), "found " + label);
    };
    auto malformed_match = [&](const std::string& input, const std::string& label) {
        malformed(input, label);
        for (bool echo : {false, true}) {
            const auto detail = label + (echo ? " in echo mode" : " in strict mode");
            check(!sf::find_receipt(input + "\n" + raw, job.id, echo), "ignored leading " + detail);
            check(!sf::find_receipt(raw + "\n" + input, job.id, echo), "ignored trailing " + detail);
        }
        check(!sf::find_receipt(raw + "\n" + input + "\n" + raw, job.id, true),
              "ignored " + label + " between identical receipts");
    };

    const auto other = changed({{"job", "job-10"}});
    malformed(other, "different job");
    auto escaped = raw;
    escaped.replace(escaped.find(job.id), job.id.size(), R"(job-\u0031)");
    check(sf::find_receipt(escaped, job.id) == escaped, "skipped escaped job ID");
    check(!sf::find_receipt(raw + "\n" + escaped, job.id, true), "normalized a nonidentical echo");
    malformed_match(R"({"exit":1e999,"job":"job-1"})", "overflow before ID");
    malformed_match(R"({"exit":1e999,"\u006aob":"job-\u0031"})", "overflow before escaped job key and ID");
    const auto other_overflow = R"({"exit":1e999,"job":"job-10"})"s;
    check(sf::find_receipt(other_overflow + "\n" + raw, job.id) == raw,
          "overflow for job-10 shadowed job-1");
    check(sf::find_receipt(raw + "\n" + other_overflow + "\n" + raw, job.id, true) == raw,
          "overflow for job-10 shadowed a job-1 echo");
    malformed_match(std::string(80, '[') + raw + std::string(80, ']'), "excessive nesting");
    malformed(raw.substr(0, raw.size() - 1), "truncated JSON");
    malformed("[" + raw + "]", "receipt inside an array");
    malformed(R"({"nested":)" + raw + "}", "receipt inside an object");
    malformed_match(R"({"\u006aob":"other",)" + raw.substr(1), "duplicate escaped key");
    malformed_match(raw.substr(0, raw.size() - 1) + R"(,"job":"other"})", "overwritten job");
    malformed_match(other.substr(0, other.size() - 1) + R"(,"job":"job-1"})", "late job");
    malformed_match(R"({"job":"job-1"})", "job without receipt fields");
    malformed_match(R"({"extra":[{}],"\u006aob":"job-\u0031"})", "job after nested data");
    malformed_match(raw.substr(0, raw.size() - 1) + R"(,"exit":1})", "duplicate exit at end");
    malformed_match(changed({{"extra", 0}}), "unknown field");
    auto missing = valid;
    missing.erase("stderr_sha256");
    malformed_match(missing.dump(), "missing digest");
    malformed_match(changed({{"stdout", json::array()}}), "array stream");
    malformed_match(changed({{"stderr_sha256", nullptr}}), "null digest");
    for (const auto& value : json::array({-1, 256, 4294967296ULL, 0.0, true, "0"}))
        malformed_match(changed({{"exit", value}}), "exit " + value.dump());
    malformed_match(changed({{"stderr_dropped", -1}}), "negative dropped count");
    malformed_match(changed({{"stdout_dropped", 1.5}}), "fractional dropped count");
    auto overflow = raw;
    overflow.replace(raw.find(std::to_string(max_count)), 20, "18446744073709551616");
    malformed_match(overflow, "dropped count above UINT64_MAX");
    malformed(raw + raw, "two matching receipts");
    const auto unrelated = R"({"job":"job-10","nested":{"job":"job-1"},"exit":256})"s;
    check(sf::find_receipt(unrelated + "\n" + raw, job.id) == raw, "rejected unrelated object");
    check(sf::find_receipt(raw + "\n" + unrelated + "\n" + raw, job.id, true) == raw,
          "rejected identical Claude echo around unrelated object");
    {
        auto padded = raw;
        padded.resize(4 * 1024 * 1024 + 1, ' ');
        malformed(padded, "response one byte over the limit");
        padded.pop_back();
        check(sf::find_receipt(padded, job.id) == raw, "rejected response at the limit");
    }
    reject(raw + "\0junk"s, "NUL before trailing data");
    reject(changed({{"stdout_sha256", sf::sha256("other")}}), "bad stdout digest");
    reject(changed({{"stderr_sha256", sf::sha256("other")}}), "bad stderr digest");
    // Nonzero padding bits can decode to the correct bytes and pass a digest check.
    reject(changed({{"stdout", "AP8KAB=="}}), "noncanonical two-byte padding");
    for (const auto* encoded : {"+/9=", "+/8", "+/8==", "+=8=", "-_8=", "+/8=\n"})
        reject(changed({{"stderr", encoded}}), "bad base64 "s + encoded);
    reject(changed({{"stderr", "YWJjZGU="}, {"stderr_sha256", sf::sha256("abcde")}}),
           "decoded bytes over tail limit");
    // A valid digest does not prove the requested tail was retained.
    reject(changed({{"stdout", "YWJj"}, {"stdout_sha256", sf::sha256("abc")}, {"stdout_dropped", 1}}),
           "short stdout with dropped bytes");
    reject(changed({{"stdout_dropped", 0}, {"stderr_dropped", 1}}),
           "short stderr with dropped bytes");
    const auto empty = changed({{"stdout", ""}, {"stderr", ""},
                                {"stdout_sha256", sf::sha256("")}, {"stderr_sha256", sf::sha256("")},
                                {"stdout_dropped", 3}, {"stderr_dropped", 7}});
    reject(empty, "empty tails with dropped bytes and a positive limit");
    job.tail = -1;
    reject(raw, "negative tail limit");
    job.tail = 0;
    reject(raw, "nonempty output with zero tail");
    job.tail = 4;

    const auto decorated = R"(log {"msg":"\"}{"} )"s + other + "\n```json\n\x1b[32m" +
                           valid.dump(2) + "\x1b[0m\n```\nfinished";
    reject(decorated, "decorated input to strict importer");
    const auto conflicting = changed({{"exit", 1}});
    malformed(decorated + "\n" + conflicting, "appended conflicting receipt");
    const auto nested = R"({"history":[)" + conflicting + "]}";
    const auto found = sf::find_receipt(decorated + "\n" + nested, job.id);
    check(found && json::parse(*found) == valid, "failed to isolate matching receipt");
    size_t offset;
    const auto example = R"({"example":)" + raw + "}";
    check(sf::find_receipt(example + raw, job.id, false, &offset) == raw && offset == example.size(),
          "confused a nested copy with the top-level receipt");
    check(!sf::find_receipt(raw + raw, job.id, false, &offset) && offset == std::string::npos,
          "returned a position for an ambiguous reply");
    check(sf::find_receipt(decorated, job.id, false, &offset) && offset == std::string::npos,
          "returned a source position after stripping terminal controls");
    const auto success = sf::import_receipt(job, *found);
    check(success.state == "done" && success.code == 0, "wrong success outcome");
    auto read = [&](const char* name) { return sf::read_file(job.dir / name, 1024); };
    check(read("stdout") == out && read("stderr") == err, "binary output changed");
    check(success.receipt && success.receipt->logs_sha256.empty() &&
          success.receipt->out_dropped == max_count && success.receipt->err_dropped == 0,
          "wrong dropped counts or unexpected digest");
    check(!fs::exists(job.dir / "receipt.json"), "duplicate receipt metadata");

    // A bad second stream must leave even the first stream of a previous import intact.
    expect_rejection(job, changed({{"stdout", ""}, {"stdout_sha256", sf::sha256("")},
                                   {"stderr", "YWJj"}, {"stdout_dropped", 0}}),
                     "bad stderr on reimport");
    check(read("stdout") == out && read("stderr") == err && !fs::exists(job.dir / "receipt.json"),
          "rejected receipt changed previous files");

    const auto failed = sf::import_receipt(job, changed({{"exit", 255}}));
    check(failed.state == "failed" && failed.code == 255, "wrong failure outcome");
    const auto full = changed({{"stderr", "YWJjZA=="}, {"stderr_sha256", sf::sha256("abcd")},
                               {"stderr_dropped", 1}});
    check(sf::import_receipt(job, full).state == "done", "rejected full tails with dropped bytes");
    check(read("stdout") == out && read("stderr") == "abcd", "full tails changed");

    job.tail = 0;
    const auto zero = sf::import_receipt(job, empty);
    check(zero.state == "done", "rejected dropped bytes with zero tail");
    check(read("stdout").empty() && read("stderr").empty(), "empty streams retained old bytes");
    check(zero.receipt && zero.receipt->logs_sha256.empty() &&
          zero.receipt->out_dropped == 3 && zero.receipt->err_dropped == 7,
          "metadata retained old counts");

    // Discovery may discard parsed payloads, but must compare and return the original bytes.
    job.tail = 64 * 1024;
    const std::string large_out(job.tail, '\xff'), large_err(job.tail - 2, '\0');
    const auto large = changed({{"stdout", sf::b64_encode(large_out)}, {"stdout_sha256", sf::sha256(large_out)},
                                {"stderr", sf::b64_encode(large_err)}, {"stderr_sha256", sf::sha256(large_err)}});
    check(!sf::find_receipt(large + "\n" + raw, job.id, true), "accepted an echo with different streams");
    const auto cut = large.find(job.id) + 2;
    const auto boxed = "│ " + large.substr(0, cut) + " │\r\n│ " + large.substr(cut) + " │";
    check(!sf::find_receipt(boxed + "\n" + large, job.id), "missed a duplicate split across borders");
    const auto echoed = sf::find_receipt(boxed + "\n" + large, job.id, true);
    check(echoed == large, "lost the receipt split inside the job ID");
    sf::import_receipt(job, *echoed);
    check(sf::read_file(job.dir / "stdout", job.tail) == large_out &&
          sf::read_file(job.dir / "stderr", job.tail) == large_err, "large stream bytes changed");
}

void test_compressed_tails() {
    TempDir temp;
    sf::Job job;
    job.dir = temp.path;
    job.id = "compressed";
    job.provider = "gemini";
    job.tail = 8192;
    const auto pack = [](const std::string& body) {
        const auto n = static_cast<uLong>(body.size());
        auto size = compressBound(n);
        std::string result(size, '\0');
        check(compress2(reinterpret_cast<Bytef*>(result.data()), &size,
                        reinterpret_cast<const Bytef*>(body.data()), n, Z_BEST_SPEED) == Z_OK,
              "could not build test stream");
        result.resize(size);
        return result;
    };
    std::string out(job.tail, 'x');
    out[0] = '\0';
    out.back() = '\xff';
    const auto packed = pack(out);
    const json valid = {{"job", job.id}, {"exit", 23}, {"stdout_zlib", sf::b64_encode(packed)},
                        {"stdout_dropped", 11}, {"stdout_sha256", sf::sha256(out)},
                        {"stderr", "AA=="}, {"stderr_dropped", 0}, {"stderr_sha256", sf::sha256("\0"s)}};
    auto reject = [&](const json& changes, const std::string& label) {
        auto bad = valid;
        bad.update(changes);
        expect_rejection(job, bad.dump(), label);
    };
    const auto response = valid.dump();
    check(sf::find_receipt(response, job.id) == response, "compressed receipt not found");
    const auto result = sf::import_receipt(job, response);
    check(result.state == "failed" && result.code == 23, "compressed exit changed");
    check(result.receipt && result.receipt->logs_sha256.empty() &&
          result.receipt->out_dropped == 11,
          "compressed drop count changed");
    reject({{"stdout", "AA=="}}, "two representations of stdout");
    reject({{"stdout_sha256", sf::sha256(packed)}}, "digest over compressed bytes");
    reject({{"stdout_zlib", sf::b64_encode(packed.substr(0, packed.size() - 1))}}, "truncated zlib stream");
    reject({{"stdout_zlib", sf::b64_encode(packed + "X")}}, "trailing garbage after zlib");
    reject({{"stdout_zlib", sf::b64_encode(packed + packed)}}, "second zlib member");
    reject({{"stdout_zlib", sf::b64_encode(pack(out + "x"))}, {"stdout_sha256", sf::sha256(out + "x")},
            {"stdout_dropped", 0}}, "inflated stream larger than the tail");
    reject({{"stdout_zlib", sf::b64_encode(pack(out.substr(1)))},
            {"stdout_sha256", sf::sha256(out.substr(1))}}, "short inflated stream with a drop count");
    for (const auto* provider : {"codex-agent", "claude", "codex", "ssh", "raft"}) {
        job.provider = provider;
        expect_rejection(job, response, "unexpected compressed receipt for "s + provider);
    }
    check(sf::read_file(job.dir / "stdout", job.tail) == out &&
          sf::read_file(job.dir / "stderr", job.tail) == "\0"s, "rejected reply replaced saved bytes");
}

void test_compact_receipts() {
    TempDir temp;
    sf::Job job;
    job.dir = temp.path;
    job.id = "job-2";
    job.provider = "codex-agent";
    job.tail = 4;
    const auto dropped = std::numeric_limits<std::uint64_t>::max();
    auto compact = [&](const std::string& out, const std::string& err) {
        const auto fields =
            job.id + "\n17\n" + out + "\n" + std::to_string(dropped) + "\n" + err + "\n0";
        return json{{"job", job.id}, {"exit", 17}, {"o", out}, {"od", dropped},
                    {"e", err}, {"ed", 0}, {"h", sf::sha256_base64(fields)}};
    };
    const auto valid = compact("AP8KAA==", "+/8=");
    const auto raw = valid.dump();
    auto reject = [&](const std::string& input, const std::string& label) {
        expect_rejection(job, input, label);
        check(fs::is_empty(job.dir), "files created for " + label);
    };

    auto mixed = valid;
    mixed["stdout"] = valid.at("o");
    reject(mixed.dump(), "legacy field added to compact receipt");
    mixed.erase("o");
    reject(mixed.dump(), "legacy field replacing compact stdout");
    // A parser that silently keeps the last value would see a valid digest.
    const auto duplicate = R"({"\u006f":"AA==",)" + raw.substr(1);
    reject(duplicate, "duplicate compact stdout");
    check(!sf::find_receipt(duplicate, job.id), "found a compact receipt with duplicate keys");
    check(!sf::find_receipt(duplicate + "\n" + raw, job.id), "ignored duplicate compact key");
    auto invalid_number = [&](const char* field, const json& value) {
        auto copy = valid;
        copy[field] = value;
        const auto input = copy.dump();
        const auto label = "compact "s + field + " " + value.dump();
        reject(input, label);
        check(!sf::find_receipt(input, job.id), "found " + label);
    };
    invalid_number("od", std::to_string(dropped));
    // Wrapping or truncating these values would reproduce the original digest inputs.
    invalid_number("od", -1);
    invalid_number("ed", 0.5);
    invalid_number("exit", (1ULL << 32) + 17);

    auto changed = valid;
    changed["h"] = sf::sha256_base64("wrong");
    reject(changed.dump(), "bad compact digest");
    changed = valid;
    changed["exit"] = 0;
    reject(changed.dump(), "altered compact exit");
    // Recompute the digest so these cases exercise stream validation.
    reject(compact("AP8KAB==", "+/8=").dump(), "noncanonical compact stdout padding");
    reject(compact("AP8KAA==", "+/8").dump(), "unpadded compact stderr");
    reject(compact("AA==", "+/8=").dump(), "short compact tail with dropped bytes");
    for (const auto* provider :
         {"codex", "ssh", "local", "gemini", "colab", "colab-ssh", "dock", "raft"}) {
        job.provider = provider;
        reject(raw, "compact receipt for "s + provider);
    }

    job.id = "job-3";
    const auto stale = compact("AP8KAA==", "+/8=").dump();
    job.id = "job-2";
    check(sf::find_receipt(stale + "\n" + raw + "\n" + stale, job.id) == raw,
          "stale compact receipt masked the current job");
    check(!sf::find_receipt(raw + "\n" + raw, job.id), "accepted ambiguous compact answers");
    check(sf::find_receipt("result\n" + raw, job.id) == raw, "missed compact receipt");

    // The tail is full, so only the digest distinguishes these two valid counts.
    changed = valid;
    changed["od"] = dropped - 1;
    for (const auto* provider : {"codex-agent", "claude", "grok"}) {
        job.provider = provider;
        job.dir = temp.path / provider;
        fs::create_directory(job.dir);
        reject(changed.dump(), "altered compact count for "s + provider);
        const auto result = sf::import_receipt(job, raw);
        check(result.state == "failed" && result.code == 17, "wrong compact exit");
        check(sf::read_file(job.dir / "stdout", 4) == "\0\xff\n\0"s &&
              sf::read_file(job.dir / "stderr", 4) == "\xfb\xff"s, "compact stream bytes changed");
        check(result.receipt && result.receipt->logs_sha256.empty() &&
              result.receipt->out_dropped == dropped && result.receipt->err_dropped == 0,
              "wrong compact counts or unexpected digest");
    }
}
} // namespace

int main() {
    try {
        test_receipts();
        test_compressed_tails();
        test_compact_receipts();
    } catch (const std::exception& e) {
        std::cerr << "receipt test failed: " << e.what() << '\n';
        return 1;
    }
}
