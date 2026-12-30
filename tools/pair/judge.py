"""Judge every pair the way Gautham trades: every lot the balance can buy, stop at 10% down, carried through the year."""
import os, sys, pickle, numpy as np
from dataclasses import replace
from multiprocessing import Pool
import pair as A
from engine.account import carry, growth
from engine.replay import replay_day
B_=A; F_=A.BUY_FROM
MARGIN=float(os.environ.get("MARGIN","1")); SLIP=float(os.environ.get("SLIP",A.S.slippage_points))
SET=replace(A.S,slippage_points=SLIP)
def cheaper(net,wide): return net+(1-SLIP/A.S.slippage_points)*(net-wide)
def days_for(ex):
    out=[]
    for d in range(F_,len(D)):
        n,w,e=POL[d][ex]; n2=cheaper(n,w)
        out.append(replace(D[d],net=n2,net_wide=n2-(n-w)*SLIP/A.S.slippage_points,exit_bar=e,paid=D[d].paid-(A.S.slippage_points-SLIP)))
    return out
TOP=float(os.environ.get("TOP","0"))  # with 0.02, buy only at moments promising more than 98% of those in the 250 days before
def bars_to_clear(ex,k):
    if not TOP: return {d:MARGIN for d in range(F_,len(D))}
    q={d:BUY[ex,k][d][D[d].usable&D[d].allowed] for d in range(F_,len(D))};out={}
    for d in range(F_,len(D)):
        z=[q[i] for i in range(max(F_,d-250),d)];z=np.concatenate(z) if len(z)>=60 else np.empty(0);out[d]=float(np.nanquantile(z,1-TOP)) if len(z) else 1e9
    return out
def run(ex,k,days):
    lift=A.S.slippage_points-SLIP  # expected points rise by what both sides save
    need=bars_to_clear(ex,k)
    op={D[d].date:0.55+.05*(BUY[ex,k][d]+(0 if TOP else 2*lift)-need[d]) for d in range(F_,len(D))}
    play=lambda day,s:replay_day(day,np.minimum(op[day.date],.99),0.,s)
    one=[t for day in days for t in play(day,SET)]
    return one,carry(days,SET,play,100),carry(days,SET,play,1)
def line(name,one,al,fx):
    by={}
    for t in one: by[t.date.year]=by.get(t.date.year,0)+1
    r=np.array([t.rupees for t in one]);days={}
    for t in one: days[t.date]=days.get(t.date,0)+t.rupees
    v=np.array(list(days.values())+[0]*(len(D)-F_-len(days))) if len(one) else np.zeros(1);tt=v.sum()/(v.std()*len(v)**.5) if v.any() else 0
    c=sum(t.side==0 for t in one)
    return f"{name:18} trades {len(r):4} calls {c:4} wins {np.mean(r>0) if len(r) else 0:4.0%} total one lot {r.sum():+9,.0f} t {tt:+.1f} | all lots "+" ".join(f"{y.end:9,.0f}" for y in al)+f" | one lot "+" ".join(f"{y.end:8,.0f}" for y in fx)+f" | trades a year {list(by.values())}"
def prep():
    g=globals();A.prep();g["D"]=A.D;g["POL"]=A.read("POL.pkl");g["BUY"]=A.read("BUY.pkl")
def job(p):
    ex,k=p; o,a,f=run(ex,k,days_for(ex)); return p,o,a,f
if __name__=="__main__":
    if os.environ.get("SPAWN"): import multiprocessing as mp; mp.set_start_method("spawn")
    prep();pairs=[(e,k) for e in A.EXITS for k in A.BUYS]
    with Pool(A.WORKERS,prep) as p: res=p.map(job,pairs,chunksize=1)
    print("slippage",SLIP,"margin",MARGIN,"top",TOP,"years",[y.first.year for y in res[0][2]])
    for (e,k),o,a,f in res: print(line(f"{k}+{e}",o,a,f)); 
    for e,k in pairs:
        q=np.concatenate([BUY[e,k][d][D[d].usable] for d in range(F_,len(D))]);n=np.concatenate([POL[d][e][0][D[d].usable] for d in range(F_,len(D))]);i=np.argsort(q);top=i[-len(i)//50:]
        print(f"  {k}+{e}: highest opinion {q.max():+.1f}, best 2% of minutes earned {n[top].mean():+.2f} points against {n.mean():+.2f}; worth on later days {np.round(list(BUY['raw',e,k].values()),2).tolist()[:30]}")
    print("picked only on earlier years:")
    ys=[y.first.year for y in res[0][2]]
    for j in range(1,len(ys)):
        b=max(res,key=lambda r:growth(r[2][:j]));print("  ",ys[j],f"{b[0][1]}+{b[0][0]}",f"{b[2][j].end:,.0f}")
