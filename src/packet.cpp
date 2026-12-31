#include "sf.hpp"

namespace sf {

// These bytes are sent to a VM on every request. Encode inputs separately
// from code and keep just the requested suffix of each pipe in memory.
std::string python_source(const Job& j) {
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        throw std::invalid_argument("Expected a command or script");
    if (j.timeout <= 0 || j.tail < 0)
        throw std::invalid_argument("Invalid timeout or tail size");

    std::string source;
    if (j.provider == "claude")
        source = "import os\nif os.environ.get('CLAUDE_CODE_REMOTE') != 'true': raise SystemExit(125)\n";
    source += "import os,json,hashlib,subprocess as sp,select,base64 as b\n"
              "from time import monotonic as now\n";
    // Splitting empty bytes yields one empty argument. A script can also have none.
    if (j.argv.empty()) {
        source += "a=[]\n";
    } else {
        std::string packed;
        for (size_t i = 0; i < j.argv.size(); ++i) {
            const auto& arg = j.argv[i];
            if (arg.find('\0') != std::string::npos)
                throw std::invalid_argument("NUL in command argument");
            if (i) packed += '\0';
            packed += arg;
        }
        source += "a=b.b64decode('" + b64_encode(packed) + "').split(b'\\0')\n";
    }
    if (!j.script.empty()) {
        source += "import tempfile\nscript=tempfile.NamedTemporaryFile()\n"
                  "script.write(b.b64decode('" + b64_encode(read_file(j.script,1024*1024)) + "'))\n"
                  "script.flush()\na[:0]=['/bin/sh',script.name]\n";
    }
    source += "r={'job':" + json(j.id).dump() + "}\n"
              "n=" + std::to_string(j.tail) + "\n"
              "end=now()+" + std::to_string(j.timeout) + "\n";
    const auto cwd = j.cwd.empty() ? std::string{} : ",cwd=b.b64decode('" + b64_encode(j.cwd) + "')";
    // Don't reap the leader while a descendant can still hold either pipe.
    // The process group stays addressable if we hit the deadline first.
    return source + R"py(buf=[bytearray(),bytearray()]
size=[0,0]
def keep(i,x):
    size[i]+=len(x)
    if n:
        buf[i]+=x
        del buf[i][:-n]
try:
    p=sp.Popen(a,stdin=sp.DEVNULL,stdout=-1,stderr=-1,start_new_session=True)py" + cwd + R"py()
except OSError as e:
    keep(1,(e.strerror+'\n').encode())
    rc=127 if e.errno==2 else 126
else:
    q={p.stdout:0,p.stderr:1}
    try:
        while q:
            t=end-now()
            if t<=0: raise TimeoutError
            for f in select.select(q,[],[],t)[0]:
                x=f.read1(65536)
                if x: keep(q[f],x)
                else: del q[f]
        rc=p.wait(max(0,end-now()))
    except (TimeoutError,sp.TimeoutExpired):
        rc=124
    finally:
        if p.returncode is None:
            try: os.killpg(p.pid,9)
            except ProcessLookupError: p.kill()
            p.wait()
r['exit']=rc if rc>=0 else 128-rc
for k,x,total in zip(['stdout','stderr'],buf,size):
    r[k]=b.b64encode(x).decode()
    r[k+'_dropped']=total-len(x)
    r[k+'_sha256']=hashlib.sha256(x).hexdigest()
print(json.dumps(r,separators=(',',':')))
)py";
}

std::string remote_command(const Job& j) {
    return "python3 -I -c 'import base64;exec(base64.b64decode(\"" +
           b64_encode(python_source(j)) + "\"))'";
}

std::string make_prompt(const Job& j) {
    if (j.provider == "claude")
        return "Run `python3 -I -B stratopass_job.py` once in the cloud VM. "
               "Return only its exact JSON output.";
    return "Run once in the cloud VM. Return only the exact JSON output.\n"
           "python3 -I - <<'PY'\n" + python_source(j) + "PY\n";
}
} // namespace sf
