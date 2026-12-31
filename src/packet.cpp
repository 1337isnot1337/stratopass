#include "sf.hpp"

namespace sf {

// These bytes are sent to a VM on every request. Encode inputs separately
// from code and keep just the requested suffix of each pipe in memory.
std::string python_source(const Job& j) {
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        throw std::invalid_argument("Expected a command or script");
    if (j.timeout <= 0 || j.tail < 0)
        throw std::invalid_argument("Invalid timeout or tail size");

    json args = json::array();
    for (const auto& arg : j.argv) args.push_back(b64_encode(arg));
    std::string source;
    if (j.provider == "claude")
        source = "import os\nif os.environ.get('CLAUDE_CODE_REMOTE') != 'true': raise SystemExit(125)\n";
    source += "import os,json,hashlib,subprocess as sp,time,select\n"
              "from base64 import b64decode as d,b64encode as b\n"
              "a=list(map(d," + args.dump() + "))\n";
    if (!j.script.empty()) {
        source += "import tempfile\nf=tempfile.NamedTemporaryFile()\n"
                  "f.write(d('" + b64_encode(read_file(j.script,1024*1024)) + "'))\n"
                  "f.flush()\na[:0]=['/bin/sh',f.name]\n";
    }
    source += "r={'job':" + json(j.id).dump() + "}\n"
              "n=" + std::to_string(j.tail) + "\n"
              "end=time.monotonic()+" + std::to_string(j.timeout) + "\n";
    const auto cwd = j.cwd.empty() ? std::string{} : ",cwd=d('" + b64_encode(j.cwd) + "')";
    // Don't reap the leader while a descendant can still hold either pipe.
    // The process group stays addressable if we hit the deadline first.
    return source + R"py(buf=[b'',b'']
size=[0,0]
def keep(i,x):
    size[i]+=len(x)
    if n: buf[i]=(buf[i]+x)[-n:]
try:
    p=sp.Popen(a,stdin=sp.DEVNULL,stdout=-1,stderr=-1,start_new_session=True)py" + cwd + R"py()
except OSError as e:
    keep(1,(e.strerror+'\n').encode())
    rc=127 if e.errno==2 else 126
else:
    q={p.stdout:0,p.stderr:1}
    try:
        while q:
            t=end-time.monotonic()
            if t<=0: raise TimeoutError
            for f in select.select(list(q),[],[],t)[0]:
                x=os.read(f.fileno(),65536)
                if x: keep(q[f],x)
                else: del q[f]
        rc=p.wait(max(0,end-time.monotonic()))
    except (TimeoutError,sp.TimeoutExpired):
        rc=124
    finally:
        if p.returncode is None:
            try: os.killpg(p.pid,9)
            except ProcessLookupError: pass
            p.kill()
            p.wait()
r['exit']=rc if rc>=0 else 128-rc
for i,k in enumerate(['stdout','stderr']):
    r[k]=b(buf[i]).decode()
    r[k+'_dropped']=size[i]-len(buf[i])
    r[k+'_sha256']=hashlib.sha256(buf[i]).hexdigest()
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
