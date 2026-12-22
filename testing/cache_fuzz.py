"""Random edits and reverts; the cached hook must always match --no-cache."""
import json, os, random, shutil, subprocess, sys, time
from pathlib import Path
HOOK, ROOT, SEED, SECS = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
R = random.Random(SEED); d = ROOT/f"f{SEED}"; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
subprocess.run(["git","init","-q",str(d)]); os.environ.pop("CI",None)
SRC = ["src/a.cpp","src/b.cpp","src/sub/c.cpp"]; HDR = ["inc/h1.h","inc/h2.h","inc/deep/h3.h","src/local.h"]
CHECKS = ["bugprone-integer-division","misc-definitions-in-headers","readability-braces-around-statements","modernize-use-nullptr","readability-identifier-naming"]
state = {}
def put(p, s):
    state[p] = s; q = d/p; q.parent.mkdir(parents=True, exist_ok=True)
    if s is None: q.unlink(missing_ok=True)
    else: q.write_text(s)
def hdr(p):
    g = p.replace("/","_").replace(".","_").upper()
    inc = R.choice(["", '#include "h2.h"\n' if p=="inc/h1.h" else "", '#include "deep/h3.h"\n' if p!="inc/deep/h3.h" else ""])
    body = R.choice(["", f"#define M{R.randint(0,2)} 1\n", f"int {g.lower()}_f(){{ return 0; }}\n", f"inline int {g.lower()}_g(int a){{ if(a) return 1; return 0; }}\n", f"inline int *{g.lower()}_n(){{ return 0; }}\n"])
    guard = R.choice([("#pragma once\n",""),(f"#ifndef {g}\n#define {g}\n","#endif\n")])
    return guard[0]+inc+body+guard[1]
def src(p):
    n = Path(p).stem
    incs = "".join(f'#include "{h}"\n' for h in ("h1.h","h2.h","deep/h3.h") if R.random()<.5) + ('#include "local.h"\n' if p!="src/sub/c.cpp" and R.random()<.5 else "")
    return incs + f"#ifdef M{R.randint(0,2)}\ndouble {n}_f(int a,int b){{ return a/b; }}\n#else\nint {n}_ok(int a){{ {R.choice(['if(a) return 1;',''])} return a; }}\n#endif\n"
def cfg(inherit=False):
    s = "Checks: '-*,"+",".join(R.sample(CHECKS, R.randint(1,4)))+"'\nHeaderFilterRegex: '"+R.choice([".*","inc/.*",""])+"'\n"
    s += R.choice(["","WarningsAsErrors: '*'\n","CheckOptions:\n  readability-identifier-naming.FunctionCase: CamelCase\n","ExtraArgs: ['-DM1']\n"])
    return s + (R.choice(["InheritParentConfig: true\n",""]) if inherit else "")
def db():
    es=[]
    for s in SRC:
        if R.random()<.85:
            a=["clang++","-I"+R.choice(["inc",str(d/"inc")]),*R.sample(["-DM0","-DM1","-DM2","-Wall","-std=c++20"],R.randint(0,2)),"-c",s]
            es.append({"directory":str(d),"file":s,**({"arguments":a} if R.random()<.5 else {"command":" ".join(a)})})
    return json.dumps(es)
for h in HDR: put(h,hdr(h))
for s in SRC: put(s,src(s))
put(".clang-tidy",cfg()); put("build/compile_commands.json",db())
hist=[]; steps=hits=files=bad=0
def norm(l): return l.replace(str(d)+"/","")
def ref():
    from concurrent.futures import ThreadPoolExecutor
    ps=[subprocess.run([HOOK,"--all-lines","--no-cache",s],cwd=d,capture_output=True,text=True) for s in SRC]
    return max(p.returncode for p in ps), sorted({norm(l) for p in ps for l in p.stdout.splitlines() if ": warning:" in l or ": error:" in l})
def run(extra):
    p=subprocess.run([HOOK,"-v","--all-lines",*extra,*SRC],cwd=d,capture_output=True,text=True)
    h=[l for l in p.stderr.splitlines() if "reused for" in l]
    return p.returncode, sorted(set(norm(l) for l in p.stdout.splitlines() if ": warning:" in l or ": error:" in l)), int(h[0].split("for ")[1].split()[0]) if h else 0
end=time.time()+SECS
while time.time()<end:
    for _ in range(R.choice([0,1,1,1,2])):
        if hist and R.random()<.4: p,s=R.choice(hist); hist.append((p,state.get(p))); put(p,s); continue
        k=R.random()
        if k<.4: p=R.choice(HDR); s=hdr(p)
        elif k<.6: p=R.choice(SRC); s=src(p)
        elif k<.72: p=".clang-tidy"; s=cfg()
        elif k<.88: p=R.choice(["inc/.clang-tidy","src/sub/.clang-tidy","inc/deep/.clang-tidy"]); s=R.choice([None,cfg(True)])
        else: p="build/compile_commands.json"; s=db()
        hist.append((p,state.get(p))); put(p,s)
    c=run([]); n=ref(); b=run(["--no-cache"]); batch=globals().get("batch",0)+(b[:2]!=n); steps+=1; hits+=c[2]; files+=len(SRC)
    if b[:2]!=n and batch==1: shutil.copytree(d,str(d)+"-batch",dirs_exist_ok=True); print("batch!=single",b[1],n[1])
    if c[:2]!=n[:2]:
        bad+=1; print("MISMATCH seed",SEED,"step",steps,c,n)
        if bad>3: break
print(f"seed {SEED}: {steps} steps, {files} file checks, {hits} hits, {bad} mismatches; one-process no-cache differs from per-file no-cache in {batch} steps")
