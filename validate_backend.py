"""Run every smoke script in an isolated subprocess and report every failure."""
from pathlib import Path
import os, subprocess, sys, tempfile, py_compile
ROOT=Path(__file__).resolve().parent

def main():
    for source in sorted(ROOT.glob('*.py')):
        py_compile.compile(str(source),doraise=True)
    tests=sorted((ROOT/'tests').glob('*_smoke.py'))
    failures=[]
    with tempfile.TemporaryDirectory(prefix='fifa-regression-') as scratch:
        for test in tests:
            # Do not inherit any production credentials or Streamlit user secrets.
            env={k:v for k,v in os.environ.items() if k.upper() in {'PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','LANG','LC_ALL','LD_LIBRARY_PATH','VIRTUAL_ENV','PYTHONIOENCODING'}}
            work=Path(scratch)/test.stem;work.mkdir();home=work/'home';home.mkdir()
            env.update(PYTHONPATH=str(ROOT),HOME=str(home),USERPROFILE=str(home),TMPDIR=str(work),TEMP=str(work),TMP=str(work),PYTHONUTF8='1',PYTHONIOENCODING='utf-8',MPLBACKEND='Agg',FIFA_GALA_TEST_MODE='0')
            try:
                p=subprocess.run([sys.executable,str(test)],cwd=work,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
                ok=p.returncode==0; output=p.stdout+p.stderr
            except subprocess.TimeoutExpired:
                ok=False;output='TIMEOUT (180s)'
            print(('PASS ' if ok else 'FAIL ')+test.name,flush=True)
            if not ok:
                failures.append(test.name);print(output,flush=True)
    print(f'TOTAL {len(tests)} PASS {len(tests)-len(failures)} FAIL {len(failures)}',flush=True)
    return bool(failures)
if __name__=='__main__': sys.exit(main())
