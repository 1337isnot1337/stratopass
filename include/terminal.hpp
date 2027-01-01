#pragma once
#include <unistd.h>
#include "sf.hpp"
#include <cstdlib>
#include <utility>

namespace sf {
class Terminal {
    Proc base;
    fs::path temp;

  public:
    explicit Terminal(Proc p) : base(std::move(p)) {
        char path[] = "/tmp/stratopass-XXXXXX";
        if (!::mkdtemp(path)) throw std::runtime_error("Cannot create a private tmux directory");
        temp = path;
        base.args = {"tmux", "-u", "-f", "/dev/null", "-S", (temp / "socket").string()};
    }
    Terminal(const Terminal &) = delete;
    Terminal &operator=(const Terminal &) = delete;
    ~Terminal() {
        try {
            base.cancel_file.clear();
            call({"kill-server"});
        } catch (...) {
        }
        std::error_code ec;
        fs::remove(temp / "socket", ec);
        fs::remove(temp / "socket.lock", ec);
        fs::remove(temp, ec);
    }
  private:
    Capture run(const Args &args, const std::string &input = {}) const {
        Proc p = base;
        p.args.insert(p.args.end(), args.begin(), args.end());
        p.input = input;
        auto r = execute(p);
        if (r.code != 0 || r.timed_out || r.cancelled || r.truncated)
            throw std::runtime_error("Private terminal unavailable. Check tmux and provider sign-in");
        return r;
    }

  public:
    std::string call(const Args &args, const std::string &input = {}) const {
        return run(args, input).out;
    }
    Capture capture() const { return run({"capture-pane", "-p", "-J"}); }
    std::string screen() const { return capture().out; }
    const fs::path &directory() const { return base.cwd; }
};
} // namespace sf
