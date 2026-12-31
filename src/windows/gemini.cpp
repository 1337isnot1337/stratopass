#include "sf.hpp"
namespace sf {
Outcome run_gemini(const Job&,const Save&) {
    return {"blocked", {}, "The Antigravity adapter requires a POSIX terminal. Use StratoPass under WSL."};
}
}
