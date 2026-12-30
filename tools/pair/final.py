"""Train the chosen pair once more on the newest days, and save it for the app. python final.py BUY EXIT MARGIN FILE"""
import sys, numpy as np
from pathlib import Path
import pair as A
from engine.pair import Line, Pair, Points
def points(m):
    f,sl,sh,raw=m
    return Points(Line(*(np.asarray(v,float) for v in f)) if isinstance(f,tuple) else f,sl,sh),raw
if __name__=="__main__":
    kind,ex,margin,file=sys.argv[1:5];n0=None
    A.prep("POL");D=A.D;POL=A.POL;N=len(D);A.prep("R","Y1","Y2");a=max(A.EXIT_FROM,N-A.MOST)
    leave=None
    if ex!="hold":
        Y=A.Y2 if ex=="trees2" else A.Y1;leave,raw=points(A.shrunk("xtrees" if ex=="trees" else ex,lambda p,q:A.exit_rows(p,q,Y),N-A.MOST,N));print("exit model worth on later days",round(raw,2))
    rules=kind.endswith("+rules");m=A.shrunk(kind.removesuffix("+rules"),lambda p,q:A.buy_rows(ex,rules,p,q),a,N);buy,raw=points(m);print("buy model worth on later days",round(raw,2),"shift",round(m[2],2))
    P=Pair(f"trained-{D[-1].date:%Y%m%d}",buy,leave,rules,float(margin),A.S.stop_points,A.S.slippage_points,str(D[-1].date));P.save(Path(file))
    again=Pair.load(Path(file));bars=A.IndexBars(A.HOME/"data"/"history").days(A.IDX.id);off=[];top=[]
    for d in range(N-40,N):
        x=D[d].x;full=np.full((2,A.F+x.shape[1],x.shape[2]),np.nan,np.float32);full[:,A.F:]=x
        live=again.promise(full,bars[D[d].date][:full.shape[1],3])[:,A.F:];z=A.seen(d,rules);back=A.said(m,z.reshape(-1,z.shape[2])).reshape(z.shape[:2]);ok=np.isfinite(live);off.append(np.abs(live-back)[ok].max());top.append(np.nanmax(live))
    print("largest difference between the saved pair and the training",max(off));print("highest promise on each of the last 40 days",np.round(top,1).tolist())
