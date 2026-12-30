"""A buy model and an exit model, trained and judged as a pair. Every opinion about a day comes from earlier days.

python pair.py samples|exits|policy|buys|judge   (WORK, HOME_DIR, SOURCE from the environment)
1 samples  no profit target: a trade ends at the stop, at 15:29, or when the exit model says sell
2 exits    walk forward: points that holding should gain over selling now
3 policy   what buying at every minute would have earned with each exit model, on days it had not seen
4 buys     walk forward: points a purchase should earn with that exit model
5 judge    Gautham's account: every lot it can buy, stop at 10% down, carried through each year
"""
import os, sys, time, pickle, numpy as np
from dataclasses import replace
from multiprocessing import Pool
from pathlib import Path
import lightgbm as lgb
from collector.indexes import INDEXES
from engine import settings as es
from engine.samples import SampleStore
from engine.holding import held_minutes, sampled_trades, first_sell
from engine.day import FIRST_SIGNAL as F, EXIT_BAR
from engine.features import NAMES
from engine import pair as EP
from engine.sources import IndexBars
E_=os.environ.get; W=Path(E_("WORK","/tmp/pair")); HOME=Path(E_("HOME_DIR","/tmp/fixhome")); IDX=INDEXES[E_("INDEX","NIFTY")]
BASE=es.load(HOME,IDX); S=replace(BASE,target_points=10_000.0)
WORKERS=int(E_("WORKERS","4"))
EXIT_FROM,BUY_FROM,STEP,MOST,GAP=120,250,40,750,2
EXITS=("hold","trees","trees2","line"); BUYS=("line","small","trees","line+rules","small+rules","trees+rules")
T={"objective":"regression","feature_fraction":0.5,"bagging_fraction":0.7,"bagging_freq":1,"max_bin":63,"seed":7,"deterministic":True,"force_row_wise":True,"verbosity":-1,"num_threads":int(E_("THREADS","1"))}
if E_("SOURCE")=="practice":  # a made-up market with a real pattern planted in it: the training must find it
    from engine.settings import Settings
    S=Settings(capital=50_000,target_points=10_000,stop_points=30,max_premium=5_000)
def source():
    if E_("SOURCE")=="practice":
        sys.path.insert(0,"tests");from practice import PracticeSource;return PracticeSource(500,edge=float(E_("EDGE","0.15")))
    from engine import sources
    return (sources.EstimatedSource if E_("SOURCE","estimated")=="estimated" else sources.RealSource)(HOME/"data",IDX)
DROP=set(E_("DROP","2025-04-30 2025-05-08 2025-10-20 2025-10-21").split())  # days whose stored option prices are mixed up or odd
def load():
    d=[x for x in SampleStore(W/"samples",S).build(source()) if x.date.isoformat() not in DROP]
    return d[-int(E_("LAST","9999")):]
def table(day,side,at,h):
    """What the exit model sees each minute: the market, and the trade's own price path so far."""
    first=at+F+1+S.delay_minutes;t=EP.path_inputs(day.price[side,first:h.bars[-1]+1,day.contract[side,at]],float(day.paid[side,at]),first,S.slippage_points)
    return np.hstack([h.inputs[:,:len(NAMES)],t[h.bars-first]]).astype(np.float32)
def line_fit(x,y,shrink=.01):
    with np.errstate(all="ignore"): c=np.array([np.nanmean(v,dtype=float) for v in x.T]);s=np.array([np.nanstd(v,dtype=float) for v in x.T])
    c=np.nan_to_num(c);s=np.where(np.nan_to_num(s)>1e-9,s,1);k=x.shape[1]+1;G=np.zeros((k,k));H=np.zeros(k)
    for i in range(0,len(x),50000):  # in parts, because the whole table in full precision needs too much memory
        t=np.nan_to_num(np.clip((x[i:i+50000]-c)/s,-4,4)).astype(float);t=np.column_stack([t,np.ones(len(t))]);G+=t.T@t;H+=t.T@y[i:i+50000]
    P=np.eye(k)*len(x)*shrink;P[-1,-1]=0
    return c,s,np.linalg.solve(G+P,H)
def guess(m,x):
    if isinstance(m,tuple): c,s,w=m;return np.nan_to_num(np.clip((x-c)/s,-4,4))@w[:-1]+w[-1]
    return m.predict(x,num_threads=1)
SHAPES={"trees2":(6,150,50.,1000),"xtrees":(6,150,50.,1000),"small":(4,200,20.,500),"trees":(15,120,20.,500)}
def fit(kind,x,y):
    if kind=="line": return line_fit(x,y)
    l,r,l2,leaf=SHAPES[kind]
    return lgb.train(T|{"num_leaves":l,"learning_rate":.04,"lambda_l2":l2,"min_data_in_leaf":min(leaf,max(20,len(y)//50))},lgb.Dataset(x,label=y),r)
def shrunk(kind,rows,a,b,folds=2):
    """Fit on days a..b, and shrink the opinion to what it was worth on later days inside them."""
    n=b-a;size=n//(folds+2);G=[];Y=[]
    for f in range(folds):
        st=b-(folds-f)*size;sp=st+size if f<folds-1 else b
        m=fit(kind,*rows(a,st-GAP));x,y=rows(st,sp);G.append(guess(m,x));Y.append(y)
    g=np.concatenate(G);y=np.concatenate(Y);c=g-g.mean();v=float(c@c);raw=float(c@y)/v if v>0 else 0.
    sl=min(max(raw,0.),1.);return fit(kind,*rows(a,b)),sl,float(y.mean()-sl*g.mean()),raw
said=lambda m,x:m[1]*guess(m[0],x)+m[2]
def blocks(start,n): return range(start,n,STEP)
def pack(m): return (m[0] if isinstance(m[0],tuple) else m[0].model_to_string(),*m[1:])
def unpack(m): return (m[0] if isinstance(m[0],tuple) else lgb.Booster(model_str=m[0]),*m[1:])
# ---- exits
def rows_of(day):
    X=[];M=[]
    for side,at,h in sampled_trades(day,S): X.append(table(day,side,at,h));M.append((float(day.net[side,at]),h.net_now.astype(np.float32),h.bars.astype(np.int16)))
    return (np.concatenate(X) if X else np.empty((0,len(NAMES)+13),np.float32)),M
def exit_rows(a,b,Y):
    x=[];y=[]
    for d in range(a,b): k=slice(d%3,None,3);x.append(R[d][0][k]);y.append(Y[d][k])
    return np.concatenate(x),np.concatenate(y)
def exit_block(job):
    kind,start=job;b=start-GAP;a=max(0,b-MOST);Y=Y2 if kind=="trees2" else Y1
    m=shrunk("xtrees" if kind=="trees" else kind,lambda p,q:exit_rows(p,q,Y),a,b)
    out=[said(m,R[d][0]).astype(np.float32) if len(R[d][0]) else np.empty(0,np.float32) for d in range(start,min(start+STEP,len(R)))] if kind=="trees" else None
    return kind,start,pack(m),out
def later(day_rows,p):
    """What holding is worth when the first exit model decides from the next minute on."""
    o=0;y=[]
    for net,now,bars in day_rows[1]:
        n=len(bars);low=p[o:o+n]<=-.1*S.stop_points;ok=np.r_[False,low[1:]&low[:-1]&(np.diff(bars)==1)];v=net;r=np.empty(n)
        for t in range(n-1,-1,-1): r[t]=v-now[t];v=float(now[t]) if ok[t] else v
        y.append(r);o+=n
    return np.concatenate(y).astype(np.float32) if y else np.empty(0,np.float32)
# ---- policy
def policy(d):
    day=D[d];ms={k:unpack(MODELS[k,(d-EXIT_FROM)//STEP*STEP+EXIT_FROM]) for k in EXITS[1:]};sh=day.net.shape
    out={k:[day.net.copy(),day.net_wide.copy(),day.exit_bar.copy()] for k in EXITS};X=[];H=[]
    for side in (0,1):
        for at in np.flatnonzero(day.usable[side]&day.allowed[side]):
            h=held_minutes(day,side,int(at),S)
            if h is not None: X.append(table(day,side,int(at),h));H.append((side,at,h))
    if H:
        ends=np.cumsum([len(x) for x in X]);X=np.concatenate(X)
        for k,m in ms.items():
            for (side,at,h),p in zip(H,np.split(said(m,X),ends[:-1])):
                i=first_sell(p,h.bars,S.stop_points)
                if i>=0: o=out[k];o[0][side,at]=h.net_now[i];o[1][side,at]=h.net_now_wide[i];o[2][side,at]=h.sold_bar[i]
    return d,out
# ---- buys
def seen(d,rules):
    """The buy model's inputs for each side and signal minute."""
    x=D[d].x
    if not rules: return x
    if d not in RULED:
        if not BARS: BARS.append(IndexBars(HOME/"data"/"history").days(IDX.id))
        full=np.full((2,F+x.shape[1],x.shape[2]),np.nan,np.float32);full[:,F:]=x
        RULED[d]=EP.rule_inputs(full,BARS[0][D[d].date][:F+x.shape[1],3])[:,F:]
    return np.concatenate([x,RULED[d]],2)
RULED={};BARS=[]
def buy_rows(ex,rules,a,b,every=3):
    x=[];y=[]
    for d in range(a,b):
        day=D[d];net=POL[d][ex][0];z=seen(d,rules)
        for s in (0,1):
            t=np.arange(d%every,net.shape[1],every);t=t[(day.usable[s]&day.allowed[s])[t]];x.append(z[s,t]);y.append(net[s,t])
    return np.concatenate(x).astype(np.float32),np.concatenate(y).astype(float)
def buy_block(job):
    ex,kind,start=job;b=start-GAP;a=max(EXIT_FROM,b-MOST);rules=kind.endswith('+rules');m=shrunk(kind.removesuffix('+rules'),lambda p,q:buy_rows(ex,rules,p,q),a,b);out={}
    for d in range(start,min(start+STEP,len(D))):
        x=seen(d,rules);q=said(m,x.reshape(-1,x.shape[2])).reshape(x.shape[:2]).astype(np.float32);q[~np.isfinite(x[:,:,1:len(NAMES)]).any(2)]=np.nan;out[d]=q
    return ex,kind,start,m[3],out
def save(n,o): pickle.dump(o,open(W/n,"wb"),-1)
def read(n): return pickle.load(open(W/n,"rb"))
# ---- running. Windows starts each worker empty, so workers read what they need from WORK.
def prep(*names):
    g=globals()
    if "R" not in names: g["D"]=load();g["N"]=len(g["D"])
    import warnings;warnings.filterwarnings("ignore")
    for n in names:
        if n=="R":
            M,ends=read("meta.pkl");X=np.memmap(W/"X.raw",np.float32,"r",shape=(int(ends[-1]),len(NAMES)+13));st=np.r_[0,ends[:-1]];g["R"]=[(X[a:b],m) for a,b,m in zip(st,ends,M)]
        else: g[n]=read(n+".pkl")
def pool(*names): return Pool(WORKERS,prep,names)
def rows_at(d): return rows_of(D[d])
def main(step):
    t0=time.time();say=lambda *a:print(*a,round(time.time()-t0),"s",flush=True);W.mkdir(exist_ok=True,parents=True)
    prep();n=len(D);say(step,n,"days",D[0].date,D[-1].date)
    if step=="exits":
        M=[];k=[];w=len(NAMES)+13
        with pool() as p,open(W/"X.raw","wb") as f:
            for x,m in p.imap(rows_at,range(n),chunksize=5): f.write(x.tobytes());M.append(m);k.append(len(x))
        ends=np.cumsum(k);a=int(ends[-1]);globals()["D"]=None;out=[(None,m) for m in M];save("meta.pkl",(M,ends))
        y1=[np.concatenate([net-now for net,now,_ in m]).astype(np.float32) if m else np.empty(0,np.float32) for m in M];say("rows",a);save("Y1.pkl",y1);P=[None]*n;ms={}
        with pool("R","Y1") as p:
            for k,s,m,o in p.imap_unordered(exit_block,[(k,s) for k in ("trees","line") for s in blocks(EXIT_FROM,n)]):
                ms[k,s]=m;say(f"   exit models: {len(ms)} of {3*len(blocks(EXIT_FROM,n))} trained")
                for i,q in enumerate(o or []):P[s+i]=q
        say("first exit models");save("Y2.pkl",[y1[d] if P[d] is None else later(out[d],P[d]) for d in range(n)]);del out
        with pool("R","Y2") as p:
            for k,s,m,_ in p.imap_unordered(exit_block,[("trees2",s) for s in blocks(EXIT_FROM,n)]):ms[k,s]=m;say(f"   exit models: {len(ms)} of {3*len(blocks(EXIT_FROM,n))} trained")
        save("MODELS.pkl",ms)
        for k in EXITS[1:]:say(k,"worth on later days",np.round([ms[k,s][3] for s in blocks(EXIT_FROM,n)],2).tolist())
    if step=="policy":
        pol={}
        with pool("MODELS") as p:
            for d,o in p.imap_unordered(policy,range(EXIT_FROM,n),chunksize=5):
                pol[d]=o
                if len(pol)%50==0:say(f"   exits tried on {len(pol)} of {n-EXIT_FROM} days")
        save("POL.pkl",pol)
        for k in EXITS:
            v=[];f=[]
            for d in pol:
                u=D[d].usable&D[d].allowed
                if u.any():v.append(pol[d][k][0][u].mean());f.append(v[-1]-pol[d]["hold"][0][u].mean())
            f=np.array(f);say(f"{k:7} buying at any minute {np.mean(v):+.2f} points, against holding {f.mean():+.3f} t {f.mean()/f.std()*len(f)**.5 if f.any() else 0:+.1f}")
    if step=="buys":
        out={};jobs=[(e,k,s) for s in blocks(BUY_FROM,n) for e in EXITS for k in BUYS];c=0
        with pool("POL") as p:
            for ex,k,s,raw,o in p.imap_unordered(buy_block,jobs):
                out.setdefault((ex,k),{}).update(o);out.setdefault(("raw",ex,k),{})[s]=raw;c+=1
                if c%6==0:say(f"   buy models: {c} of {len(jobs)} trained")
        save("BUY.pkl",out);say("done")
if __name__=="__main__":
    if E_("SPAWN"): import multiprocessing as mp; mp.set_start_method("spawn")
    main(sys.argv[1])
