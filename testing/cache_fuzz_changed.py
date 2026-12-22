"""Default changed-lines mode on staged commits of headers and sources: compare with main."""
import json, os, random, shutil, subprocess, sys, time
from pathlib import Path
MAIN, OLD, NEW, ROOT, SEED, SECS = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6])
R = random.Random(SEED); d = ROOT/f"c{SEED}"; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
os.environ.pop("CI", None)
def git(*a): return subprocess.run(["git","-c","user.name=a","-c","user.email=a@b",*a],cwd=d,capture_output=True,text=True).stdout
git("init","-q")
SRC=["src/a.cpp","src/b.cpp","src/sub/c.cpp"]; HDR=["inc/h1.h","inc/h2.hpp","inc/deep/h3.h","src/local.inl"]
def put(p,s): q=d/p; q.parent.mkdir(parents=True,exist_ok=True); q.write_text(s)
def line(k):
    n=R.randint(0,9999)
    return R.choice([f"inline int *n{k}{n}() {{ return 0; }}", f"inline int g{k}{n}(int a) {{ if (a) return 1; return 0; }}", f"inline double d{k}{n}(int a, int b) {{ return a / b; }}", f"inline int ok{k}{n}(int a) {{ return a; }}", "", f"// c{n}"])
hdr={h:[] for h in HDR}; src={s:[] for s in SRC}; opts={s:([],[]) for s in SRC}
def rh(h):
    k=Path(h).stem; g=k.upper(); body=[]
    for m,l in hdr[h]: body += [f"#ifdef M{m}",l,"#endif"] if m is not None else [l]
    put(h,"\n".join([f"#ifndef {g}_H",f"#define {g}_H",*body,"#endif",""]))
def rs(s):
    macros,incs=opts[s]; put(s,"\n".join([*[f"#define M{m}" for m in macros],*[f'#include "{i}"' for i in incs],*src[s],""]))
def edit():
    if R.random()<.55:
        h=R.choice(HDR); L=hdr[h]
        if L and R.random()<.35: L.pop(R.randrange(len(L)))
        else: L.insert(R.randint(0,len(L)),(R.choice([None,0,1,2]),line(Path(h).stem)))
        rh(h)
    else:
        s=R.choice(SRC); L=src[s]
        k=R.random()
        if k<.3: opts[s]=(R.sample([0,1,2],R.randint(0,2)),R.sample(["h1.h","h2.hpp","deep/h3.h","local.inl"],R.randint(1,3)))
        elif L and k<.5: L.pop(R.randrange(len(L)))
        else: L.insert(R.randint(0,len(L)),line(Path(s).stem))
        rs(s)
def cfg(): put(".clang-tidy","Checks: '-*,"+",".join(R.sample(["bugprone-integer-division","readability-braces-around-statements","modernize-use-nullptr"],R.randint(1,3)))+"'\nHeaderFilterRegex: '.*'\n")
put("build/compile_commands.json",json.dumps([{"directory":str(d),"file":s,"arguments":["clang++","-Iinc","-Isrc",*( ["-DM0"] if s.endswith("b.cpp") else []),"-c",s]} for s in SRC])); put(".gitignore","build\n")
for h in HDR: rh(h)
for s in SRC: opts[s]=([],["h1.h","local.inl"]); rs(s)
cfg(); git("add","-A"); git("commit","-qm","x")
def run(h,files,extra=()):
    p=subprocess.run([h,"-v",*extra,*files],cwd=d,capture_output=True,text=True)
    ls=[l.replace("\\","/").replace(str(d).replace("\\","/")+"/","") for l in p.stdout.splitlines() if ": warning:" in l or ": error:" in l]
    ls=[os.path.normpath(l.split(":",1)[0])+":"+l.split(":",1)[1] for l in ls]
    hit=[l for l in p.stderr.splitlines() if "reused for" in l]
    return p.returncode,set(ls),len(ls)-len(set(ls)),int(hit[0].split("for ")[1].split()[0]) if hit else 0
steps=both=files=0; st={"old":[0,0,0,0,0],"new":[0,0,0,0,0]}; shown=0; end=time.time()+SECS
while time.time()<end:
    for _ in range(R.randint(1,4)): edit()
    if R.random()<.1: cfg()
    git("add","-A"); fs=[f for f in git("diff","--cached","--name-only","--diff-filter=ACM").split() if f in SRC+HDR]
    if not fs: continue
    steps+=1; files+=len(fs); both+=any(f in HDR for f in fs) and any(f in SRC for f in fs)
    m=run(MAIN,fs)
    for name,h in (("old",OLD),("new",NEW)):
        r=run(h,fs); s=st[name]; s[0]+=m[0]==1 and r[0]==0; s[1]+=bool(m[1]-r[1]); s[2]+=bool(r[1]-m[1]); s[3]+=r[2]>0; s[4]+=r[3]
        if name=="new" and (m[1]!=r[1] or r[2]) and shown<2: shown+=1; print("DIFF seed",SEED,"step",steps,"only main",m[1]-r[1],"only new",r[1]-m[1],"dups",r[2],fs)
    if R.random()<.35: git("commit","-qm","x")
print(f"seed {SEED}: {steps} commits ({both} with header+source), {files} files; [false pass vs main, warnings lost, extra, duplicates, reused] bbd6f22={st['old']} fa3a3f1={st['new']}")
