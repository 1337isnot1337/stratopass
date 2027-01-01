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
    struct Cancelled : std::runtime_error {
        Cancelled() : std::runtime_error("Terminal operation cancelled") {}
    };
    class CaptureError : public std::runtime_error {
      public:
        const bool empty_read, no_server;
        CaptureError(const Capture &r, const fs::path &socket)
            : std::runtime_error("Private terminal unavailable. Check tmux and provider sign-in"),
              empty_read(r.code == 1 && r.out.empty() && !r.timed_out && !r.truncated &&
                         !r.cancelled && !r.launch_failed),
              no_server(empty_read && r.err == "no server running on " + socket.string() + "\n") {}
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
        if (r.cancelled) throw Cancelled{};
        if (r.code != 0 || r.timed_out || r.truncated || r.launch_failed) {
            if (!args.empty() && (args.front() == "capture-pane" || args.front() == "display-message"))
                throw CaptureError(r, temp / "socket");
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
    bool server_gone(const CaptureError &pane, const CaptureError &title) const {
        std::error_code ec;
        const auto type = fs::symlink_status(temp / "socket", ec).type();
        // tmux can leave the socket behind when its final client exits.
        // Require agreement on the exact private path before reusing it.
        return type == fs::file_type::not_found ||
               (type == fs::file_type::socket && pane.no_server && title.no_server);
    }
    const fs::path &directory() const { return base.cwd; }
    const fs::path &socket_directory() const { return temp; }
};
} // namespace sf
