"""Run every step of the pair training and write one log. python run.py HOME WORK real|estimated"""
import os, subprocess, sys, time
from pathlib import Path
home,work,kind=sys.argv[1:4]; here=Path(__file__).parent; Path(work).mkdir(parents=True,exist_ok=True)
workers=os.environ.get("WORKERS","2")
base=os.environ|{"HOME_DIR":home,"WORK":work,"SOURCE":kind,"WORKERS":workers,"THREADS":os.environ.get("THREADS","4"),"OPENBLAS_NUM_THREADS":"2","SPAWN":"1","PYTHONWARNINGS":"ignore","PYTHONPATH":str(here.parents[1]/"src"),"PYTHONUTF8":"1"}
with open(Path(work)/"log.txt","a",encoding="utf-8") as log:
    for step,extra in (("samples",{}),("exits",{}),("policy",{}),("buys",{}),("judge",{}),("judge",{"SLIP":"0.25"})):
        log.write("\n== "+{"samples":"Step 1 of 5: read the real option prices","exits":"Step 2 of 5: train the exit models","policy":"Step 3 of 5: try the exit models on days they had not seen","buys":"Step 4 of 5: train the models that buy a call or put","judge":"Step 5 of 5: judge every pair with your money rules"}[step]+" ==\n");log.flush()
        args=[sys.executable,str(here/("judge.py" if step=="judge" else "pair.py"))]+([] if step=="judge" else [step])
        t=time.time();r=subprocess.run(args,env=base|extra,stdout=log,stderr=subprocess.STDOUT,cwd=here);log.write(f"## {step} {extra} ended with {r.returncode} after {time.time()-t:.0f} s\n");log.flush()
        if r.returncode:break
    log.write("## finished\n")
