#pragma once

#include "sf.hpp"

namespace sf {

// One producer (the stdout pump) until execute joins it. The caller then
// checks transport status and finalizes once before accessing the answer.
class CodexEvents {
public:
    static constexpr size_t wire_limit = 32 * 1024 * 1024;
    explicit CodexEvents(Save save);
    void append(std::string_view bytes) noexcept;
    const char* finish(const Capture& result) noexcept;
    const std::string& answer() const { return final_.value(); }
    const json& usage() const { return usage_; }

private:
    struct Token {
        std::string text;
        size_t length = 0;
    };
    struct Event;
    Save save_;
    std::optional<std::string> final_;
    json usage_;
    const char* error_ = nullptr;
    bool thread_ = false, started_ = false, single_ = false, complete_ = false;
    size_t wire_ = 0, charged_ = 0, events_ = 0;

    std::vector<Token> tokens_;
    std::string shape_, part_;
    bool quoted_ = false, escape_ = false, simple_ = true, text_ = false;
    size_t line_ = 0, retained_ = 0;

    void reject(const char* reason = "Codex CLI returned an invalid event") noexcept;
    void fragment(bool last);
    void byte(char c);
    void line(bool lf);
    void accept(const Event& event);
};

} // namespace sf
