"""Differential test: warm (cached) result vs --no-cache after a change."""
import json, os, shutil, subprocess, sys, textwrap, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
HOOK = sys.argv[1]; ROOT = Path(sys.argv[2]); shutil.rmtree(ROOT, ignore_errors=True); ROOT.mkdir(parents=True)
CT = "Checks: '-*,bugprone-integer-division,misc-definitions-in-headers,readability-braces-around-statements'\nHeaderFilterRegex: '.*'\n"
BAD = "#ifdef BAD\ndouble f(int a,int b){return a/b;}\n#else\ndouble f(double a,double b){return a/b;}\n#endif\n"
def w(p, s, mode="w"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(s)) if mode == "w" else p.write_bytes(s)
def db(d, args, file="a.cpp", where="build", command=None):
    e = {"directory": str(d), "file": file}
    if command: e["command"] = command
    else: e["arguments"] = ["clang++", *args, "-c", file]
    w(d/where/"compile_commands.json", json.dumps([e]))
def hook(d, args, files, env=None):
    e = {**os.environ, **(env or {})}
    for k in ("CI",): e.pop(k, None)
    p = subprocess.run([HOOK, "-v", *args, *files], cwd=d, env=e, capture_output=True, text=True, errors="replace")
    used = [l for l in p.stderr.splitlines() if "reused" in l]
    return p.returncode, p.stdout + "\n--ERR--\n" + p.stderr, (used[0].split("reused for ")[1].split(" files")[0] if used else "off")
S = {}
def sc(f): S[f.__name__] = f; return f
# each returns (args, files, change(d), env1, env2)
def base(d, src='#include "h.h"\n'+BAD, h="", args=("-Iinc",)):
    w(d/".clang-tidy", CT); w(d/"a.cpp", src); w(d/"inc/h.h", h); db(d, args)
@sc
def ctl_header(d): base(d); return [], lambda: w(d/"inc/h.h", "#define BAD\n")
@sc
def ctl_config(d): base(d, BAD.replace("#ifdef BAD","#if 1")); w(d/".clang-tidy", "Checks: '-*,misc-definitions-in-headers'\n"); return [], lambda: w(d/".clang-tidy", CT)
@sc
def ctl_db(d): base(d); return [], lambda: db(d, ["-Iinc","-DBAD"])
@sc
def ctl_source(d): base(d); return [], lambda: w(d/"a.cpp", "#define BAD\n"+BAD)
@sc
def nested_header(d): base(d, h='#include "n/x.h"\n'); w(d/"inc/n/x.h",""); return [], lambda: w(d/"inc/n/x.h", "#define BAD\n")
@sc
def forced_include(d): base(d, args=("-Iinc","-include","inc/f.h")); w(d/"inc/f.h",""); return [], lambda: w(d/"inc/f.h","#define BAD\n")
@sc
def forced_include_quoted(d):
    base(d); w(d/"inc/f.h",""); db(d, [], command='clang++ -Iinc "-include" "inc/f.h" -c a.cpp'); return [], lambda: w(d/"inc/f.h","#define BAD\n")
@sc
def forced_include_Wp(d): base(d, args=("-Iinc","-Wp,-include,inc/f.h")); w(d/"inc/f.h",""); return [], lambda: w(d/"inc/f.h","#define BAD\n")
@sc
def response_quoted(d):
    base(d); w(d/"f.rsp","-Iinc"); db(d, [], command='clang++ "@f.rsp" -c a.cpp'); return [], lambda: w(d/"f.rsp","-Iinc -DBAD")
@sc
def clang_cfg(d): base(d, args=("--config=%s/x.cfg"%d,"-Iinc")); w(d/"x.cfg","-DGOOD\n"); return [], lambda: w(d/"x.cfg","-DBAD\n")
@sc
def vfsoverlay(d):
    base(d); w(d/"real1.h",""); w(d/"real2.h","#define BAD\n")
    def ov(r): w(d/"ov.yaml", json.dumps({"version":0,"roots":[{"type":"file","name":str(d/"inc/h.h"),"external-contents":str(d/r)}]}))
    ov("real1.h"); return ["--vfsoverlay=ov.yaml"], lambda: ov("real2.h")
@sc
def compile_flags_in_p_dir(d):
    base(d); shutil.rmtree(d/"build"); w(d/"cfg/compile_flags.txt","-I%s/inc\n"%d); return ["-p=cfg"], lambda: w(d/"cfg/compile_flags.txt","-I%s/inc\n-DBAD\n"%d)
@sc
def compile_flags_root(d):
    base(d); shutil.rmtree(d/"build"); w(d/"compile_flags.txt","-Iinc\n"); return [], lambda: w(d/"compile_flags.txt","-Iinc\n-DBAD\n")
@sc
def modules_implicit(d):
    base(d, args=("-Iinc","-fmodules","-fcxx-modules","-fmodules-cache-path=%s/mc"%d)); w(d/"inc/module.modulemap",'module H { header "h.h" export * }\n'); return [], lambda: (time.sleep(1.1), w(d/"inc/h.h","#define BAD\n"))
@sc
def has_include_appears(d):
    base(d, '#if __has_include("gen.h")\n#include "gen.h"\n#endif\n'+BAD); return [], lambda: w(d/"inc/gen.h","#define BAD\n")
@sc
def shadow_header(d):
    base(d, args=("-Iinc0","-Iinc")); (d/"inc0").mkdir(); return [], lambda: w(d/"inc0/h.h","#define BAD\n")
@sc
def missing_header_linefilter(d):
    base(d, '#include "gen.h"\n'+BAD); return ["--line-filter=[{\"name\":\"a.cpp\",\"lines\":[[3,3]]}]"], lambda: w(d/"inc/gen.h","#define BAD\n")
@sc
def missing_header_nolint(d):
    base(d, '#include "gen.h" // NOLINT\n'+BAD); return [], lambda: w(d/"inc/gen.h","#define BAD\n")
@sc
def missing_header_in_header_nolint(d):
    base(d, h='#include "gen.h" // NOLINT(clang-diagnostic-error)\n'); return [], lambda: w(d/"inc/gen.h","#define BAD\n")
@sc
def header_dir_clang_tidy(d):
    base(d, h="int g(){ if(1) return 1; return 0;}\n"); w(d/"inc/.clang-tidy","Checks: '-*,misc-definitions-in-headers'\nInheritParentConfig: false\n"); return [], lambda: os.remove(d/"inc/.clang-tidy")
@sc
def config_file_opt(d):
    base(d, BAD.replace("#ifdef BAD","#if 1")); w(d/"ct.yaml","Checks: '-*,misc-definitions-in-headers'\n"); return ["--config-file=ct.yaml"], lambda: w(d/"ct.yaml",CT)
@sc
def cpath_env(d):
    base(d, args=()); w(d/"i2/h.h","#define BAD\n"); return [], (lambda: None), {"CPATH":str(d/"inc")}, {"CPATH":str(d/"i2")}
@sc
def symlink_header(d):
    base(d); os.remove(d/"inc/h.h"); w(d/"v1.h",""); w(d/"v2.h","#define BAD\n"); os.symlink("../v1.h", d/"inc/h.h")
    return [], lambda: (os.remove(d/"inc/h.h"), os.symlink("../v2.h", d/"inc/h.h"))
@sc
def symlink_dir_dotdot(d):
    base(d,'#include <hh.h>\n'+BAD); shutil.rmtree(d/"inc"); w(d/"o/v1/hh.h",""); w(d/"o/v1/sub/x",""); w(d/"hh.h","")
    os.symlink("o/v1/sub", d/"ln"); db(d, ["-Iln/.."]); return [], lambda: w(d/"o/v1/hh.h","#define BAD\n")
@sc
def embed_file(d):
    base(d, 'constexpr int x=\n#embed "d.bin"\n;\ntemplate<int N> double g(int a,int b){ if constexpr (N==65) return 1.0; else return a/b;}\ntemplate double g<x>(int,int);\n', args=("-std=c++26","-Wno-everything")); w(d/"d.bin","B"); 
    w(d/"d.bin","A"); return [], lambda: w(d/"d.bin","B")
@sc
def cxx_named_module_pcm(d):
    base(d, args=("-Iinc","-fmodule-map-file=m1.map")); w(d/"m1.map",""); return [], lambda: None
@sc
def env_clang_cfg_dir(d):
    base(d); w(d/"home/x",""); return [], (lambda: None)
@sc
def ccc_override(d):
    base(d); return [], (lambda: None), {}, {"CCC_OVERRIDE_OPTIONS":"+-DBAD"}
@sc
def db_added_later_nearer(d):
    base(d); shutil.rmtree(d/"build"); w(d/"compile_flags.txt","-I%s/inc\n"%d); return [], lambda: db(d, ["-Iinc","-DBAD"])
@sc
def pcm_file(d):
    base(d, args=("-Iinc","-std=c++20")); return [], lambda: None
@sc
def plain_two_token_cfg(d):
    base(d); w(d/"x.cfg","-DGOOD\n"); db(d, ["-Iinc","--config","x.cfg"]); return [], lambda: None
@sc
def fsyntax_modulemap(d):
    base(d, args=("-Iinc","-fmodules","-fmodules-cache-path=%s/mc"%d)); os.rename(d/"a.cpp", d/"a.m"); w(d/"a.m",'#import "h.h"\n'+BAD); db(d, ["-Iinc","-fmodules","-fmodules-cache-path=%s/mc"%d], file="a.m"); w(d/"inc/module.modulemap",'module H { header "h.h" export * }\n'); w(d/"a.cpp",""); return ["a.m"], lambda: (time.sleep(1.1), w(d/"inc/h.h","#define BAD\n"))
def one(name):
    d = ROOT/name; d.mkdir(); subprocess.run(["git","init","-q",str(d)])
    r = S[name](d); args, change = r[0], r[1]; e1, e2 = (r[2], r[3]) if len(r) > 2 else ({}, {})
    base_a = ["--all-lines", *args]; f = [str("a.cpp")]
    time.sleep(0.05)
    c = hook(d, base_a, f, e1); c2 = hook(d, base_a, f, e1); change()
    warm = hook(d, base_a, f, e2); ref = hook(d, ["--no-cache", *base_a], f, e2)
    st = "STALE " if warm[0] != ref[0] else "ok    "
    return f"{st} {name:34} cold={c[0]} rerun_hit={c2[2]:9} after: hit={warm[2]:9} rc={warm[0]} no-cache rc={ref[0]}", c[1], ref[1]
with ThreadPoolExecutor(4) as ex:
    for line, c, r in ex.map(one, S):
        print(line)
        if "-x" in sys.argv: print(c[:600], "\n=====REF\n", r[:600])
