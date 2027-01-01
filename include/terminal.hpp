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
    class CaptureError : public std::runtime_error {
      public:
        const bool empty_read;
        explicit CaptureError(const Capture &r)
            : std::runtime_error("Private terminal unavailable. Check tmux and provider sign-in"),
              empty_read(r.code == 1 && r.out.empty() && !r.timed_out && !r.truncated &&
                         !r.cancelled && !r.launch_failed) {}
    };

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
        if (r.code != 0 || r.timed_out || r.cancelled || r.truncated || r.launch_failed) {
            if (!args.empty() && (args.front() == "capture-pane" || args.front() == "display-message"))
                throw CaptureError(r);
            throw std::runtime_error("Private terminal unavailable. Check tmux and provider sign-in");
        }
        return r;
    }

  public:
    std::string call(const Args &args, const std::string &input = {}) const {
        return run(args, input).out;
    }
    Capture capture() const { return run({"capture-pane", "-p", "-J"}); }
    std::string screen() const { return capture().out; }
    bool socket_missing() const {
        std::error_code ec;
        return fs::symlink_status(temp / "socket", ec).type() == fs::file_type::not_found;
    }
    const fs::path &directory() const { return base.cwd; }
};
} // namespace sf
