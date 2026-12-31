#include "sf.hpp"

namespace sf {

std::string python_source(const Job& j) {
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        throw std::invalid_argument("Expected a command or script");
    if (j.timeout <= 0 || j.tail < 0)
        throw std::invalid_argument("Invalid timeout or tail size");

    // Keep arbitrary argument bytes out of the Python and shell syntax.
    json args = json::array();
    for (const auto& arg : j.argv)
        args.push_back(b64_encode(arg));
    std::string script = "None";
    if (!j.script.empty())
        script = "'" + b64_encode(read_file(j.script, 1024 * 1024)) + "'";

    // A Claude launcher must refuse to run a payload in a local session.
    const std::string guard = j.provider == "claude"
        ? "import os\nif os.environ.get('CLAUDE_CODE_REMOTE') != 'true': raise SystemExit(125)\n"
        : "";
    return guard + "from base64 import b64decode, b64encode\n"
           "job = b64decode('" + b64_encode(j.id) + "').decode()\n"
           "argv = [b64decode(a) for a in " + args.dump() + "]\n"
           "cwd = b64decode('" + b64_encode(j.cwd) + "') or None\n"
           "script = " + script + "\n"
           "timeout = " + std::to_string(j.timeout) + "\n"
           "limit = " + std::to_string(j.tail) + R"py(
import contextlib, hashlib, json, os, selectors, signal, subprocess, tempfile, time

tails = {"stdout": bytearray(), "stderr": bytearray()}
counts = {"stdout": 0, "stderr": 0}

def record(name, data):
    counts[name] += len(data)
    buf = tails[name]
    buf.extend(data)
    if len(buf) > limit:
        del buf[:len(buf) - limit]

def run():
    with contextlib.ExitStack() as stack:
        if script is not None:
            f = stack.enter_context(tempfile.NamedTemporaryFile())
            f.write(b64decode(script))
            f.flush()
            argv[:0] = [b"/bin/sh", os.fsencode(f.name)]

        sel = stack.enter_context(selectors.DefaultSelector())
        deadline = time.monotonic() + timeout
        p = stack.enter_context(subprocess.Popen(
            argv, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        try:
            for name in tails:
                sel.register(getattr(p, name), selectors.EVENT_READ, name)
            # Descendants can keep pipes open after the leader exits.
            while sel.get_map():
                left = deadline - time.monotonic()
                if left <= 0:
                    return 124
                for key, _ in sel.select(left):
                    data = os.read(key.fd, 65536)
                    if data:
                        record(key.data, data)
                    else:
                        sel.unregister(key.fd)
            code = p.wait(timeout=max(0, deadline - time.monotonic()))
            return code if code >= 0 else 128 - code
        except subprocess.TimeoutExpired:
            return 124
        finally:
            if p.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(p.pid, signal.SIGKILL)

try:
    code = run()
except (OSError, ValueError) as e:
    record("stderr", (str(e) + "\n").encode("utf-8", "replace"))
    code = 127 if isinstance(e, FileNotFoundError) else 126

receipt = {"job": job, "exit": code}
for name, buf in tails.items():
    receipt[name] = b64encode(buf).decode("ascii")
    receipt[name + "_sha256"] = hashlib.sha256(buf).hexdigest()
    receipt[name + "_dropped"] = counts[name] - len(buf)
print(json.dumps(receipt, separators=(",", ":")))
)py";
}

std::string remote_command(const Job& j) {
    return "python3 -I -c 'import base64;exec(base64.b64decode(\"" +
           b64_encode(python_source(j)) + "\"))'";
}

std::string make_prompt(const Job& j) {
    // The isolated Claude repository carries the wrapper, even for large jobs.
    if (j.provider == "claude")
        return "Run `python3 -I -B stratopass_job.py` once in the cloud VM. "
               "Do nothing else. Return only the exact JSON line from stdout.";
    return "Code task. Run this shell command exactly once in the cloud VM. "
           "Take no other action. Return only the JSON line from stdout verbatim, "
           "without Markdown.\n"
           "python3 - <<'PY'\n" + python_source(j) + "PY\n";
}

} // namespace sf
