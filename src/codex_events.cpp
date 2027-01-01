#include "codex_events.hpp"
#include "metrics.hpp"

#include <algorithm>
#include <set>
#include <utility>

namespace sf {
namespace {
constexpr size_t mib = 1024 * 1024;
constexpr size_t max_fields = 4096;
constexpr auto truncated = "Codex CLI event output was truncated";
constexpr size_t short_string = 256;
constexpr size_t fragment_size = 1 + 16384; // includes the opening quote
constexpr size_t line_limit = 16 * mib;
// The complete event budget is distinct from the stricter 4 MiB receipt
// limit. A valid completed turn can report usage even for an invalid receipt.
constexpr size_t event_budget = 8 * mib;

bool thread_uuid(std::string_view id) {
    if (id.size() != 36) return false;
    constexpr std::string_view hex = "0123456789abcdefABCDEF";
    for (size_t i = 0; i < id.size(); ++i) {
        const bool dash = i == 8 || i == 13 || i == 18 || i == 23;
        if (dash ? id[i] != '-' : hex.find(id[i]) == hex.npos) return false;
    }
    return true;
}
} // namespace

// The receiver replaces every independently validated string (including keys)
// with "". SAX reports those tokens in wire order, including duplicate keys.
// This keeps the JSON lexer from buffering a multi-megabyte tool transcript.
struct CodexEvents::Event final : nlohmann::json_sax<json> {
    struct Level {
        std::set<std::string_view> keys;
        std::string_view key;
    };
    std::vector<Level> levels;
    std::vector<Token>& tokens;
    size_t next = 0, fields = 0, output = 0;
    std::string_view type, id, item_type;
    Token* text = nullptr;
    bool final_phase = true, measured = false;
    json counts;

    explicit Event(std::vector<Token>& values) : tokens(values) {}

    bool at(std::string_view parent, std::string_view key) const {
        return levels.size() == 2 && levels[0].key == parent && levels[1].key == key;
    }

    bool key(string_t&) override {
        if (++fields > max_fields || next == tokens.size() || levels.empty()) return false;
        const auto& token = tokens[next++];
        if (token.length > short_string) return false;
        auto& level = levels.back();
        level.key = token.text;
        return level.keys.insert(level.key).second;
    }

    bool string(string_t&) override {
        if (++fields > max_fields || next == tokens.size() || levels.empty()) return false;
        auto& token = tokens[next++];
        if (levels.size() == 1) {
            if (levels.front().key == "type") type = token.text;
            if (levels.front().key == "thread_id") id = token.text;
        } else if (at("item", "type")) {
            item_type = token.text;
        } else if (at("item", "phase")) {
            if (token.length > short_string) return false;
            final_phase = token.text == "final_answer";
        } else if (at("item", "text")) {
            text = &token;
        } else if (at("item", "aggregated_output")) {
            output = token.length;
        }
        return true;
    }

    bool scalar() { return !levels.empty() && !at("item", "phase") && ++fields <= max_fields; }

    bool number_unsigned(number_unsigned_t value) override {
        if (!scalar()) return false;
        if (levels.size() == 2 && levels[0].key == "usage") {
            for (auto name : metrics::codex_fields) {
                if (levels[1].key != name) continue;
                counts[name] = value;
                measured |= value != 0;
            }
        }
        return true;
    }
    bool number_integer(number_integer_t) override { return scalar(); }
    bool number_float(number_float_t, const string_t&) override { return scalar(); }
    bool boolean(bool) override { return scalar(); }
    bool null() override { return !levels.empty() && ++fields <= max_fields; }
    bool binary(binary_t&) override { return false; }
    bool start_object(size_t) override {
        if (levels.size() == 32 || at("item", "phase") || ++fields > max_fields) return false;
        levels.emplace_back();
        return true;
    }
    bool start_array(size_t n) override { return !levels.empty() && start_object(n); }
    bool end_object() override {
        levels.pop_back();
        return true;
    }
    bool end_array() override { return end_object(); }
    bool parse_error(size_t, const std::string&, const json::exception&) override { return false; }
};

CodexEvents::CodexEvents(Save save) : save_(std::move(save)) {}

void CodexEvents::reject(const char* reason) noexcept {
    if (!error_) error_ = reason;
    final_.reset();
    usage_ = nullptr;
    tokens_.clear();
}

// Decode complete quoted fragments. A UTF-8 character or a JSON surrogate
// pair can cross the nominal boundary, so allow up to 11 more bytes. Joining
// two valid JSON string bodies cannot change the meaning of either one.
void CodexEvents::fragment(bool last) {
    std::string_view bytes;
    json decoded;
    if (simple_) {
        bytes = std::string_view(part_).substr(1); // opening quote
    } else {
        part_ += '"';
        decoded = json::parse(part_, nullptr, false);
        part_.pop_back();
        if (!decoded.is_string()) {
            if (!last && part_.size() < fragment_size + 11) return;
            return reject();
        }
        bytes = decoded.get_ref<const std::string&>();
    }
    auto& token = tokens_.back();
    token.length += bytes.size();
    if (text_) {
        if (bytes.size() > event_budget - retained_) return reject();
        retained_ += bytes.size();
        token.text.append(bytes);
    } else if (token.length <= short_string) {
        token.text.append(bytes);
    } else {
        token.text.clear(); // keep only the decoded length
    }
    part_.resize(1);
    simple_ = true;
}

void CodexEvents::byte(char c) {
    if (!c) return reject();
    if (++line_ > line_limit) return reject(truncated);
    if (quoted_) {
        if (c == '"' && !escape_) {
            fragment(true);
            quoted_ = false;
            return;
        }
        if (static_cast<unsigned char>(c) < 0x20) return reject();
        if (c == '\\' || static_cast<unsigned char>(c) >= 0x80) simple_ = false;
        escape_ = c == '\\' && !escape_;
        part_ += c;
        if (part_.size() >= fragment_size) fragment(false);
        return;
    }
    if (c == ' ' || c == '\t' || c == '\r') {
        if (shape_.empty() || shape_.back() == ' ') return;
        c = ' '; // keep adjacent numbers or literals separate
    }
    // Bound the remaining syntax (including malformed numbers) independently.
    const size_t needed = c == '"' ? 2 : 1;
    if (static_cast<unsigned char>(c) >= 0x80 || needed > 256 * 1024 - shape_.size()) return reject();
    if (c != '"') {
        shape_ += c;
        return;
    }
    if (tokens_.size() == max_fields) return reject();
    // Only a member named text needs a long value. The structural parser
    // independently checks whether it really is the final agent message.
    const auto previous = shape_.find_last_not_of(' ');
    text_ = previous != shape_.npos && shape_[previous] == ':' &&
            !tokens_.empty() && tokens_.back().text == "text";
    tokens_.emplace_back();
    shape_ += "\"\"";
    quoted_ = true;
    part_ = '"';
}

void CodexEvents::accept(const Event& event) {
    if (event.type == "turn.started") {
        if (final_) return reject("Codex started another turn after a final answer");
        single_ = thread_ && !started_ && !complete_;
        started_ = true;
        complete_ = false;
        return;
    }
    if (complete_ || event.type == "error" || event.type == "turn.failed" ||
        event.type == "turn.aborted" || event.type == "turn.cancelled" ||
        event.type == "turn.canceled" || event.type == "turn.interrupted")
        return reject("Codex returned a failed or ambiguous turn");
    if (event.type == "thread.started") {
        if (thread_ || !thread_uuid(event.id))
            return reject("Codex returned an invalid thread identifier");
        thread_ = true;
        // The stdout pump is the only metadata writer until execute joins it.
        // Save the verified ID for recovery even if the CLI is interrupted.
        save_({{"remote_id", std::string(event.id)}});
    } else if (event.type == "item.completed") {
        if (event.item_type.empty()) return reject();
        if (event.item_type != "agent_message") return;
        if (!event.text || event.text->length != event.text->text.size()) return reject();
        if (!event.final_phase) return;
        if (!thread_) return reject("Codex returned an answer before identifying the thread");
        if (final_) return reject("Multiple Codex answers; verify the original session");
        final_ = std::move(event.text->text);
    } else if (event.type == "turn.completed") {
        complete_ = true;
        if (final_ && single_ && event.measured) usage_ = event.counts;
    }
}

void CodexEvents::line(bool lf) {
    if (quoted_) return reject();
    Event event(tokens_);
    size_t charge = line_ + static_cast<size_t>(lf);
    if (!shape_.empty()) {
        if (++events_ > 65536 || !json::sax_parse(shape_, &event) || event.next != tokens_.size())
            return reject();
        // Only a fully validated command before the answer can earn credit.
        // Whitespace, escape overhead and every byte after completion still count.
        if (thread_ && started_ && !complete_ && !final_ && event.type == "item.completed" &&
            event.item_type == "command_execution") {
            if (event.output > charge) return reject();
            charge -= event.output;
        }
    }
    if (charge > event_budget - charged_) return reject(truncated);
    if (!shape_.empty() && event.type.empty()) return reject();
    charged_ += charge;
    if (!shape_.empty()) accept(event);
    line_ = retained_ = 0;
    shape_.clear();
    tokens_.clear();
}

void CodexEvents::append(std::string_view bytes) noexcept {
    // On invalid input, keep draining both pipes without killing the child.
    try {
        while (!bytes.empty() && !error_) {
            // Tool transcripts usually contain long runs of plain ASCII. Copy a
            // run in one step, stopping before any byte that needs JSON handling
            // or could change which limit fails first.
            if (quoted_ && !escape_ && part_.size() < fragment_size) {
                const auto view = bytes.substr(0, std::min({fragment_size - part_.size(),
                                                           wire_limit - wire_, line_limit - line_}));
                const auto stop = std::find_if(view.begin(), view.end(), [](unsigned char c) {
                    return c < 0x20 || c >= 0x80 || c == '"' || c == '\\';
                });
                const auto n = static_cast<size_t>(stop - view.begin());
                if (n) {
                    part_.append(view.data(), n);
                    line_ += n;
                    wire_ += n;
                    bytes.remove_prefix(n);
                    if (part_.size() == fragment_size) fragment(false);
                    continue;
                }
            }
            const char c = bytes.front();
            bytes.remove_prefix(1);
            if (++wire_ > wire_limit) return reject(truncated);
            if (c == '\n') line(true);
            else byte(c);
        }
    } catch (...) {
        reject();
    }
}

const char* CodexEvents::finish(const Capture& result) noexcept {
    // Interrupted or clipped JSON should retain the transport diagnosis.
    const char* delivery = nullptr;
    if (result.launch_failed) delivery = "Could not start the Codex CLI";
    else if (result.cancelled) delivery = "Codex CLI wait was cancelled";
    else if (result.timed_out) delivery = "Codex CLI wait timed out";
    else if (result.stdout_truncated) delivery = truncated;
    else if (result.code != 0) delivery = "Codex CLI exited unsuccessfully";
    if (delivery) {
        reject(delivery);
        return delivery;
    }
    if (!error_ && line_) {
        try {
            line(false);
        } catch (...) {
            reject();
        }
    }
    if (!events_) reject("Codex CLI returned no events");
    else if (!complete_) reject("Codex CLI stream ended before turn completion");
    else if (!final_ || final_->empty())
        reject("Codex CLI reported turn completion without a final answer");
    return error_;
}

} // namespace sf
