#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SISMONAUTA ETAS multipaís. Aproximación experimental, no alerta ni riesgo.
Cada ejecución procesa un solo país. --publish usa rotación persistente en GitHub.
--country permite una ejecución manual sin avanzar el ciclo.
--run-id (o ETAS_RUN_ID) identifica reintentos de cron externo. No requiere módulos propios.
"""
from __future__ import annotations
from contextlib import contextmanager
import uuid
import argparse, asyncio, base64, hashlib, io, json, math, os, random, re, shutil, subprocess, sys, tempfile, time, traceback, zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm, PowerNorm
from matplotlib.ticker import FuncFormatter
from scipy.optimize import minimize
from scipy.ndimage import gaussian_filter
from scipy.io import wavfile
from numba import njit
from PIL import Image, ImageDraw, ImageFont
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from cartopy.io import shapereader
from shapely.geometry import Point
from shapely.ops import unary_union
from shapely.prepared import prep
import pycountry
from geopy.geocoders import Nominatim

COUNTRIES=(('Chile','CHL','America/Santiago'),('México','MEX','America/Mexico_City'),('Perú','PER','America/Lima'),('Colombia','COL','America/Bogota'))
START='2018-01-01'; DOWNLOAD_M=3.; REQUESTED_M=4.; FPS=24; FIT_N=1300
W,H=1080,1350; HORIZON=1.; MAX_GRID=15000
ORIGINAL='ETAS_DOBLE_HEATMAP_CON_LIKE.mp4'; REEL='sismonauta_etas_reel_9x16.mp4'; HORIZONTAL='sismonauta_etas_youtube_16x9.mp4'
GRAPH=os.getenv('META_GRAPH_VERSION','v25.0'); IG=os.getenv('IG_GRAPH_BASE','https://graph.instagram.com').rstrip('/')+'/'+GRAPH
FB='https://graph.facebook.com/'+GRAPH; GH='https://api.github.com'; YT='https://www.googleapis.com/youtube/v3'
HTTP=requests.Session(); HTTP.headers['User-Agent']='Sismonauta-ETAS/7.2'; TRANSIENT={429,500,502,503,504}
DISCLAIMER='Modelo experimental no calibrado prospectivamente. No constituye alerta ni predicción oficial.'

def log(*a): print(*a,flush=True)
def now(): return datetime.now(timezone.utc).isoformat()
def atomic(path,data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding='utf-8'); tmp.replace(path)
def binary(name):
    p=shutil.which(name)
    if not p: raise RuntimeError(f'Falta {name}')
    return p
def ffmpeg(*a):
    r=subprocess.run([binary('ffmpeg'),'-hide_banner','-loglevel','error','-y',*map(str,a)],capture_output=True,text=True)
    if r.returncode: raise RuntimeError(r.stderr[-2000:])
def probe(path):
    r=subprocess.run([binary('ffprobe'),'-v','error','-show_entries','format=duration,size:stream=codec_type,codec_name,width,height','-of','json',str(path)],capture_output=True,text=True,check=True)
    return json.loads(r.stdout)
def duration(path): return float(probe(path)['format']['duration'])
def api(method,url,token=None,**kw):
    headers=kw.pop('headers',{}).copy(); timeout=kw.pop('timeout',(20,180))
    if token: headers['Authorization']='Bearer '+token
    for attempt in range(5 if method=='GET' else 1):
        try:
            r=HTTP.request(method,url,headers=headers,timeout=timeout,**kw)
        except requests.RequestException as e:
            if method!='GET' or attempt==4: raise RuntimeError(f'{method} {urlparse(url).path}: conexión incierta') from e
        else:
            if r.ok: return r.json()
            if method!='GET' or r.status_code not in TRANSIENT or attempt==4:
                raise RuntimeError(f'{method} {urlparse(url).path}: HTTP {r.status_code} {r.text[:240]}')
        time.sleep(min(30,2**(attempt+1)))
def github(method,suffix,**kw):
    return api(method,GH+suffix,os.environ['GH_TOKEN'],headers={'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28'},**kw)
def remote_enabled(): return bool(os.getenv('GH_TOKEN') and os.getenv('GITHUB_REPOSITORY'))
def endpoint(path): return '/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/'+quote(path,safe='/')
def state_read(path):
    try: r=github('GET',endpoint(path),params={'ref':os.getenv('GITHUB_REF_NAME','main')})
    except RuntimeError as e:
        if 'HTTP 404' in str(e): return None,None
        raise
    return json.loads(base64.b64decode(r['content'])),r['sha']
def state_put(path,data,sha):
    payload={'message':'SISMONAUTA ETAS: '+path,'branch':os.getenv('GITHUB_REF_NAME','main'),'content':base64.b64encode(json.dumps(data,ensure_ascii=False,indent=2,default=str).encode()).decode()}
    if sha: payload['sha']=sha
    try: github('PUT',endpoint(path),json=payload)
    except RuntimeError:
        current,_=state_read(path)
        if current!=data: raise

def state_save(path,data):
    old,sha=state_read(path)
    if old==data: return
    state_put(path,data,sha)
def country_by_name(s):
    import unicodedata
    def norm(v): return ''.join(c for c in unicodedata.normalize('NFD',v.lower().strip()) if unicodedata.category(c)!='Mn')
    for c in COUNTRIES:
        if norm(s) in (norm(c[0]),norm(c[1])): return c
    raise ValueError('País no admitido: '+s)
ROTATION_PATH = 'sismonauta_etas/rotation_v7.json'
LOCK_PATH = 'sismonauta_etas/execution_lock.json'

@contextmanager
def execution_lock(root, run_id, publish):
    """Exclusive execution; never steal a remote lock after an ambiguous failure."""
    if not publish:
        # Local preview only. OS releases the lock even if the process dies.
        import fcntl
        with (root / '.preview.lock').open('a+') as fd:
            try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: raise RuntimeError('Otra vista previa está en ejecución')
            yield
        return
    owner = uuid.uuid4().hex
    old, sha = state_read(LOCK_PATH)
    if old and old.get('active'):
        raise RuntimeError('Otra ejecución tiene el bloqueo GitHub: '+str(old.get('run_id'))+
                           '. Si terminó abruptamente, comprobar que ya no está activa antes de liberar manualmente '+LOCK_PATH)
    lock = {'active':True, 'owner':owner, 'run_id':run_id, 'acquired_at':now()}
    state_put(LOCK_PATH, lock, sha)  # CAS: only one concurrent acquisition wins.
    try:
        yield
    finally:
        current, sha = state_read(LOCK_PATH)
        if not current or current.get('owner') != owner or not current.get('active'):
            raise RuntimeError('Se perdió la propiedad del bloqueo; revisar estado remoto')
        state_put(LOCK_PATH, {**current, 'active':False, 'released_at':now()}, sha)


def select_country(root,run_id,requested,publish=False):
    """Reserve once per run, before processing; failures do not rewind rotation."""
    path=ROTATION_PATH; local=root/'.rotation_preview.json'
    explicit=country_by_name(requested) if requested and requested.lower()!='auto' else None
    for attempt in range(8):
        if publish: old,sha=state_read(path)
        else: old,sha=(json.loads(local.read_text()) if local.exists() else None),None
        old=old or {}; assignments=dict(old.get('assignments',{}))
        if run_id in assignments:
            c=country_by_name(assignments[run_id])
            if explicit and c!=explicit: raise RuntimeError('El run_id ya está asignado a '+c[0])
            return c,'rotation_recovered'
        index=int(old.get('next',0))
        if not 0<=index<len(COUNTRIES): raise RuntimeError('Índice de rotación inválido; revisar historial')
        c=explicit or COUNTRIES[index]
        assignments[run_id]=c[1]
        data={**old,'next':index if explicit else (index+1)%len(COUNTRIES),
              'assignments':assignments,'last_country':c[1],'last_run_id':run_id,'updated':now()}
        if not publish: atomic(local,data); return c,'explicit_preview' if explicit else 'local_rotation'
        try: state_put(path,data,sha); return c,'explicit' if explicit else 'github_rotation'
        except RuntimeError as e:
            if 'HTTP 409' not in str(e) and 'HTTP 422' not in str(e): raise
            time.sleep(1+attempt)
    raise RuntimeError('Conflicto de rotación persistente')

class Region:
    def __init__(self,country):
        self.name,self.iso,self.tz=country; self.cities=[]; self.capital=None; self.layers={}
        shp=shapereader.natural_earth('110m','cultural','admin_0_countries'); reader=shapereader.Reader(shp)
        geoms=[r.geometry for r in reader.records() if self.iso in [r.attributes.get(k) for k in ('ADM0_A3','SOV_A3','ISO_A3','GU_A3','SU_A3')]]; reader.close()
        if not geoms: raise RuntimeError('Sin geometría '+self.iso)
        g=unary_union(geoms); parts=list(g.geoms) if hasattr(g,'geoms') else [g]; polys=[p for p in parts if p.geom_type=='Polygon']; largest=max(p.area for p in polys)
        self.geom=unary_union([p for p in polys if p.area>=.025*largest]); x0,y0,x1,y1=self.geom.bounds
        self.bounds=(x0-2.5,x1+2.5,y0-2.5,y1+2.5); x0,x1,y0,y1=self.bounds
        self.step=max(.20,math.sqrt((x1-x0)*(y1-y0)/MAX_GRID)); self.lons=np.arange(x0,x1+self.step/2,self.step); self.lats=np.arange(y0,y1+self.step/2,self.step)
        self.xx,self.yy=np.meshgrid(self.lons,self.lats)
        # Dominio rectangular completo, incluidos océano y países vecinos.
        self.mask=np.ones(self.xx.shape,dtype=bool)
        self.city_source='GeoNames cities15000'; self.load_cities(); log(self.name,'celdas',self.xx.size,'malla',self.step)
    def load_cities(self):
        try:
            r=HTTP.get('https://download.geonames.org/export/dump/cities15000.zip',timeout=(15,90)); r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                with z.open('cities15000.txt') as f: df=pd.read_csv(f,sep='\t',header=None,usecols=[1,4,5,8],names=['name','lat','lon','iso2'])
            # Incluir países vecinos: una referencia no equivale a jurisdicción.
            x0,x1,y0,y1=self.bounds; df=df[df.lat.between(y0-3,y1+3)&df.lon.between(x0-3,x1+3)]
            self.cities=list(df.itertuples(index=False,name=None)); cap={'CHL':'Santiago','MEX':'Mexico City','PER':'Lima','COL':'Bogotá'}[self.iso]; iso2=pycountry.countries.get(alpha_3=self.iso).alpha_2
            self.capital=next((c for c in self.cities if c[0].casefold()==cap.casefold() and c[3]==iso2),None)
        except Exception as e: log('GeoNames no disponible:',str(e)[:160]); self.city_source='Nominatim/OpenStreetMap'
    def nearest(self,lat,lon):
        if self.cities:
            a=np.array([(c[1],c[2]) for c in self.cities]); ds=haversine(lat,lon,a[:,0],a[:,1]); i=int(ds.argmin()); c=self.cities[i]; return float(ds[i]),f'{c[0]} ({c[3]})'
        return None,'localidad no identificada'
    def detail(self):
        if self.layers: return self.layers
        for key,res,cat,name in [('coast','10m','physical','coastline'),('border','10m','cultural','admin_0_boundary_lines_land'),('state','50m','cultural','admin_1_states_provinces_lines')]:
            try:
                x0,x1,y0,y1=self.bounds; rd=shapereader.Reader(shapereader.natural_earth(res,cat,name),bbox=(x0,y0,x1,y1)); self.layers[key]=list(rd.geometries()); rd.close()
            except Exception as e: log('Cartografía',key,str(e)[:100]); self.layers[key]=[]
        return self.layers

def haversine(lat,lon,lat2,lon2):
    a=np.sin(np.radians(np.asarray(lat2)-lat)/2)**2+np.cos(np.radians(lat))*np.cos(np.radians(lat2))*np.sin(np.radians(np.asarray(lon2)-lon)/2)**2
    return 12742*np.arcsin(np.sqrt(np.clip(a,0,1)))

def catalog(region,cutoff,cache):
    cache.mkdir(parents=True,exist_ok=True); begin=pd.Timestamp(START,tz='UTC'); frames=[]; x0,x1,y0,y1=region.bounds
    def fetch(a,b):
        params={'format':'csv','starttime':a.isoformat(),'endtime':b.isoformat(),'minlatitude':y0,'maxlatitude':y1,'minlongitude':x0,'maxlongitude':x1,'minmagnitude':DOWNLOAD_M,'orderby':'time-asc','limit':20000,'eventtype':'earthquake'}
        for attempt in range(4):
            try:
                r=HTTP.get('https://earthquake.usgs.gov/fdsnws/event/1/query',params=params,timeout=(15,90)); r.raise_for_status()
                if r.status_code==204: return pd.DataFrame(columns=['time','latitude','longitude','mag','id','depth'])
                p=pd.read_csv(io.StringIO(r.text))
                if len(p)>=20000:
                    if b-a<pd.Timedelta(minutes=2): raise RuntimeError('Límite USGS no divisible')
                    m=a+(b-a)/2; return pd.concat([fetch(a,m),fetch(m,b)],ignore_index=True)
                return p
            except Exception:
                if attempt==3: raise
                time.sleep(2**attempt)
    while begin<cutoff:
        end=min(begin+pd.DateOffset(months=1),cutoff); file=cache/f'{region.iso}_{begin:%Y-%m}_v7.csv'
        # Reconsultar los últimos 90 días para incorporar revisiones del catálogo.
        if end<cutoff-pd.Timedelta(days=90) and file.exists(): p=pd.read_csv(file)
        else:
            p=fetch(begin,end)
            if end<cutoff-pd.Timedelta(days=90):
                tmp=file.with_suffix('.tmp'); p.to_csv(tmp,index=False); tmp.replace(file)
        frames.append(p); begin=end
    df=pd.concat(frames,ignore_index=True); df.time=pd.to_datetime(df.time,utc=True,errors='coerce',format='mixed')
    for k in ('latitude','longitude','mag','depth'): df[k]=pd.to_numeric(df[k],errors='coerce')
    df=df.dropna(subset=['time','latitude','longitude','mag','id']); df=df[(df.time<cutoff)&(df.mag>=DOWNLOAD_M)]
    keep=df.longitude.between(x0,x1)&df.latitude.between(y0,y1)
    df=df.loc[keep].drop_duplicates('id').sort_values('time').reset_index(drop=True)
    if len(df)<200: raise RuntimeError('Catálogo insuficiente')
    log('Eventos',region.iso,len(df)); return df

def estimate_mc_b(df):
    mags=df.mag.to_numpy(); bins=np.arange(np.floor(mags.min()*10)/10-.05,np.ceil(mags.max()*10)/10+.16,.1); hist,_=np.histogram(mags,bins=bins)
    mc=round(float(bins[hist.argmax()]+.05),1); sel=mags[mags>=mc]; denom=sel.mean()-(mc-.05)
    if len(sel)<100 or denom<=0: raise RuntimeError('Mc/b insuficiente')
    return mc,float(np.log10(np.e)/denom)

@njit
def negll(theta,t,m,mc,T):
    mu,K,alpha,c,p=theta; out=mu*T
    for i in range(len(t)):
        rate=mu
        for j in range(i):
            dt=t[i]-t[j]
            if dt>0: rate+=K*np.exp(alpha*(m[j]-mc))*(dt+c)**(-p)
        if rate<=0 or not np.isfinite(rate): return 1e90
        out-=np.log(rate)
    for j in range(len(t)):
        age=T-t[j]
        if age>0: out+=K*np.exp(alpha*(m[j]-mc))*((age+c)**(1-p)-c**(1-p))/(1-p)
    return out if np.isfinite(out) else 1e90

def fit_etas(df,mc,end):
    sub=df[df.mag>=mc].tail(FIT_N); origin=sub.time.iloc[0]; t=(sub.time-origin).dt.total_seconds().to_numpy()/86400; m=sub.mag.to_numpy(); T=(end-origin).total_seconds()/86400
    if len(sub)<100: raise RuntimeError('ETAS requiere 100 eventos')
    bounds=[(1e-6,100),(1e-8,5),(0,3),(.002,2),(1.01,2.8)]; fits=[]
    for x in ([.2,.01,.8,.02,1.2],[.5,.005,1.,.08,1.3],[1.,.001,.6,.1,1.5]):
        r=minimize(negll,x,args=(t,m,mc,T),method='L-BFGS-B',bounds=bounds,options={'maxiter':260})
        if r.success and np.isfinite(r.fun): fits.append(r)
    if not fits: raise RuntimeError('ETAS no convergió')
    return dict(zip(('mu','K','alpha','c','p'),map(float,min(fits,key=lambda r:r.fun).x)))

def background(region,events,sigma):
    bl=np.r_[region.lats-region.step/2,region.lats[-1]+region.step/2]; bo=np.r_[region.lons-region.step/2,region.lons[-1]+region.step/2]
    h,_,_=np.histogram2d(events.latitude,events.longitude,bins=[bl,bo]); h=(gaussian_filter(h,sigma)+1e-10)*region.mask
    return (h/h.sum()).astype(np.float64)

def temporal_mass(age,m,mc,theta,horizon=1.):
    c,p=theta['c'],theta['p']; return theta['K']*np.exp(np.clip(theta['alpha']*(m-mc),-40,40))*((age+horizon+c)**(1-p)-(age+c)**(1-p))/(1-p)

def kernel(region,event,scale,gamma,mc):
    d=haversine(event.latitude,event.longitude,region.yy,region.xx); length=np.clip(scale*10**(gamma*(event.mag-mc)),5,350)
    w=(1+(d/length)**2)**(-1.5)*region.mask; return (w/w.sum()).ravel().astype(np.float32)

def tune_spatial(region,training,mc,theta):
    """Selección retrospectiva por log-verosimilitud espacial condicional.
    Últimos hasta 100 eventos anteriores a la ventana visual; no validación independiente.
    """
    sub=training[training.mag>=mc].reset_index(drop=True); n=min(100,len(sub)//5); val=sub.tail(n); pre=sub.iloc[:-n]
    candidates=[]; t=sub.time.astype('int64').to_numpy()/86400e9; mags=sub.mag.to_numpy(); rows=np.clip(np.rint((val.latitude.to_numpy()-region.lats[0])/region.step).astype(int),0,len(region.lats)-1); cols=np.clip(np.rint((val.longitude.to_numpy()-region.lons[0])/region.step).astype(int),0,len(region.lons)-1)
    # Se puntúa la distribución espacial en la celda observada, con antecedentes disponibles en cada evento.
    for sigma in (1.,2.,4.):
        bg=background(region,pre,sigma).ravel()
        for scale,gamma in ((15.,0.),(25.,0.),(25.,.25),(40.,.35),(60.,.25)):
            for window in (30,90,365):
                score=0.; used=0
                for k,(row,col) in enumerate(zip(rows,cols)):
                    i=len(pre)+k; cell=row*len(region.lons)+col
                    if not region.mask.ravel()[cell]: continue
                    ages=t[i]-t[:i]; ix=np.flatnonzero((ages>0)&(ages<=window)); rate=theta['mu']*bg[cell]; total=theta['mu']
                    # Normalización espacial exacta de cada antecedente; cálculo por lotes limitado.
                    if len(ix):
                        mass=theta['K']*np.exp(np.clip(theta['alpha']*(mags[ix]-mc),-40,40))*(ages[ix]+theta['c'])**(-theta['p'])
                        # Aproximación continua en km² para selección, no para mapas finales.
                        d=haversine(val.latitude.iloc[k],val.longitude.iloc[k],sub.latitude.to_numpy()[ix],sub.longitude.to_numpy()[ix]); lengths=np.clip(scale*10**(gamma*(mags[ix]-mc)),5,350)
                        cell_area=(111.32*region.step)**2*max(.05,np.cos(np.radians(val.latitude.iloc[k])))
                        w=np.minimum(1.,cell_area/(2*np.pi*lengths**2)*(1+(d/lengths)**2)**(-1.5))
                        rate+=float(mass@w); total+=float(mass.sum())
                    score+=math.log(max(rate/total,1e-30)); used+=1
                candidates.append({'sigma':sigma,'scale_km':scale,'gamma':gamma,'window_days':window,'score':score/max(used,1),'events_scored':used})
    best=max(candidates,key=lambda x:x['score']); log('Ajuste espacial exploratorio',best); return best,candidates

def evolution(region,df,theta,mc,b,mag,cutoff,spatial):
    times=pd.date_range(end=cutoff,periods=25,freq='h'); start=times[0]; training=df[(df.time<start)&(df.mag>=mc)]
    # Fondo fijo durante las 25 evaluaciones para separar el cambio temporal de la actualización histórica.
    bg=background(region,training,spatial['sigma']); base_rate=theta['mu']*bg.ravel(); window=spatial['window_days']; chosen=df[(df.time>=start-pd.Timedelta(days=window))&(df.time<cutoff)&(df.mag>=mc)].reset_index(drop=True)
    ages=(times.asi8[:,None]-chosen.time.astype('int64').to_numpy()[None,:])/86400e9; valid=(ages>0)&(ages<=window); masses=np.zeros(ages.shape); mags=chosen.mag.to_numpy(); masses[valid]=temporal_mass(ages[valid],np.broadcast_to(mags,ages.shape)[valid],mc,theta)
    # Procesamiento en bloques: sin abortar por más de 2500 disparadores.
    triggered=np.zeros((25,region.xx.size),dtype=np.float64)
    for j in range(0,len(chosen),128):
        block=chosen.iloc[j:j+128]; kernels=np.stack([kernel(region,e,spatial['scale_km'],spatial['gamma'],mc) for e in block.itertuples(index=False)])
        triggered+=masses[:,j:j+len(block)]@kernels
    factor=10**(-b*(mag-mc)); maps=-np.expm1(-(triggered+base_rate[None,:])*factor); maps=maps.reshape((25,*region.xx.shape)); maps[:,~region.mask]=0
    if not np.isfinite(maps).all(): raise RuntimeError('Mapas no finitos')
    info=[]; diagnostics=[]; first=maps[0]; previous=first
    for k,(stamp,p) in enumerate(zip(times,maps)):
        delta=(p-first)*100; flat=np.argmax(np.where(region.mask,p,-1)); row,col=np.unravel_index(flat,p.shape); lat,lon=float(region.lats[row]),float(region.lons[col]); dist,city=region.nearest(lat,lon); points=[]
        for idx in np.argsort(np.where(region.mask,delta,-np.inf).ravel())[::-1]:
            val=float(delta.ravel()[idx]);
            if val<=0: break
            r,c=np.unravel_index(idx,p.shape); y,x=float(region.lats[r]),float(region.lons[c]);
            if all(haversine(y,x,q['lat'],q['lon'])>=90 for q in points):
                d,n=region.nearest(y,x); points.append({'lat':y,'lon':x,'val':val,'city':n,'dist':d})
                if len(points)==3: break
        item={'time_utc':str(stamp),'prob_lat':lat,'prob_lon':lon,'prob_val':float(p[row,col]*100),'prob_city':city,'prob_dist':dist,'delta_points':points,'mag':mag,'delta_val':float(max(0,delta.max())),'max_change_pp':float(np.max(np.abs(p-previous))*100),'baseline_change_at_max_pp':float(delta[row,col])}; info.append(item)
        diag={'time_utc':str(stamp),'new_events_1h':int(((df.time>=stamp-pd.Timedelta(hours=1))&(df.time<stamp)).sum()),'new_events_24h':int(((df.time>=stamp-pd.Timedelta(hours=24))&(df.time<stamp)).sum()),'background_expected_M_target':float(base_rate.sum()*factor),'triggered_expected_M_target':float(triggered[k].sum()*factor),'changed_cells_pct':float(100*np.mean(np.abs(p[region.mask]-previous[region.mask])>1e-10)),'max_change_pp':item['max_change_pp'],'max_value_pct':item['prob_val'],'max_lat':lat,'max_lon':lon}; diagnostics.append(diag); log(region.iso,k+1,'/25',diag); previous=p
    summary={'distinct_max_coordinates':len({(x['prob_lat'],x['prob_lon']) for x in info}),'max_displacement_km':float(max(haversine(info[0]['prob_lat'],info[0]['prob_lon'],x['prob_lat'],x['prob_lon']) for x in info)),'max_field_change_pp':float(np.max(np.abs(maps-first))*100),'max_value_change_pp':info[-1]['prob_val']-info[0]['prob_val'],'triggers':len(chosen),'hourly':diagnostics}
    return times,maps,info,summary

def draw_snapshot(region,stamp,index,p,baseline,info,clims,dmax,work,initial_max):
    fig=plt.figure(figsize=(10.8,13.5),dpi=100,facecolor='#F3F7FA'); delta=(p-baseline)*100; axes=[]
    local=stamp.tz_convert(region.tz); fig.text(.5,.966,f'SISMONAUTA | {region.name.upper()}',ha='center',fontsize=19,fontweight='bold',color='#19374B')
    fig.text(.5,.935,f'{local:%d/%m/%Y %H:%M %Z} · Evaluación {index+1}/25 · Horizonte 24 h',ha='center',fontsize=12,color='#19374B')
    fig.text(.5,.908,f'M ≥ {info["mag"]:.1f} · Máximo inicial {initial_max:.6f}% · Actual {info["prob_val"]:.6f}%',ha='center',fontsize=11,color='#19374B')
    for j,(data,title,norm,label) in enumerate(((p*100,'PROBABILIDAD MODELADA',LogNorm(*clims,clip=True),'Probabilidad por celda (%) · escala log'),(np.maximum(delta,0),'AUMENTO DE PROBABILIDAD',PowerNorm(.5,vmin=0,vmax=dmax),'Aumento desde inicio (pp)'))):
        x=.055+j*.47
        ax=fig.add_axes([x,.29,.42,.55],projection=ccrs.PlateCarree()); axes.append(ax)
        ax.set_extent(region.bounds,crs=ccrs.PlateCarree())
        cmap=plt.get_cmap('jet').copy()
        ax.set_facecolor(cmap(0.0))
        # No hay capas LAND/OCEAN opacas por encima del campo calculado.
        # El piso logarítmico afecta únicamente la presentación, no el modelo.
        data=np.asarray(data,dtype=np.float64)
        if not np.isfinite(data).all(): raise RuntimeError('Campo cartográfico no finito')
        display=np.maximum(data,clims[0]) if j==0 else np.maximum(data,0.)
        xe=np.r_[region.lons-region.step/2,region.lons[-1]+region.step/2]
        ye=np.r_[region.lats-region.step/2,region.lats[-1]+region.step/2]
        # Cubrir exactamente toda la extensión visible, incluso los bordes.
        xe[0],xe[-1]=region.bounds[:2]; ye[0],ye[-1]=region.bounds[2:]
        mesh=ax.pcolormesh(xe,ye,display,cmap=cmap,norm=norm,shading='flat',transform=ccrs.PlateCarree(),alpha=1.,zorder=5)
        for key,width in [('coast',1.1),('border',.8),('state',.4)]:
            if region.detail().get(key): ax.add_geometries(region.layers[key],ccrs.PlateCarree(),facecolor='none',edgecolor='#203747',linewidth=width,zorder=15)
        if not region.detail().get('coast'): ax.coastlines('110m',linewidth=.8,zorder=15)
        gl=ax.gridlines(draw_labels=True,linewidth=.3,alpha=.3); gl.top_labels=False; gl.right_labels=False; gl.xlabel_style={'size':7}; gl.ylabel_style={'size':7}
        if region.capital:
            name,y,l,_=region.capital; ax.plot(l,y,'o',color='white',markeredgecolor='#19374B',ms=4,zorder=20); ax.text(l+.1,y+.1,name,fontsize=7,zorder=21,bbox={'facecolor':'white','alpha':.8,'pad':1,'edgecolor':'none'})
        fig.text(x+.21,.864,title,ha='center',fontsize=10.5,fontweight='bold',color='#19374B'); bar=fig.colorbar(mesh,cax=fig.add_axes([x+.02,.235,.38,.015]),orientation='horizontal'); bar.ax.tick_params(labelsize=8); bar.ax.xaxis.set_major_formatter(FuncFormatter(lambda v,pos:f'{v:.3g}')); bar.set_label(label,fontsize=9)
    for x in (.055,.525): fig.patches.append(plt.Rectangle((x,.075),.42,.12,transform=fig.transFigure,facecolor='#E8EFF5',edgecolor='#D1DDE6'))
    fig.text(.07,.17,'Máximo absoluto por celda',fontsize=10,fontweight='bold',color='#19374B'); fig.text(.07,.148,f'{info["prob_val"]:.6f}% · {info["prob_lat"]:+.2f}, {info["prob_lon"]:+.2f}',fontsize=10,color='#19374B'); fig.text(.07,.124,info['prob_city'][:33]+(f' · {info["prob_dist"]:.0f} km' if info['prob_dist'] is not None else ''),fontsize=9,color='#19374B'); fig.text(.07,.10,f'Cambio en esta celda: {info["baseline_change_at_max_pp"]:+.6f} pp',fontsize=9,color='#19374B')
    fig.text(.54,.17,'Hasta tres zonas de mayor aumento',fontsize=10,fontweight='bold',color='#19374B')
    for rank,q in enumerate(info['delta_points'],1):
        axes[1].scatter(q['lon'],q['lat'],s=75,facecolor='none',edgecolor='white',linewidth=2,zorder=25); axes[1].annotate(str(rank),(q['lon'],q['lat']),xytext=(12,12),textcoords='offset points',color='white',weight='bold',bbox={'boxstyle':'circle','facecolor':'#19374B'},zorder=26); fig.text(.54,.146-(rank-1)*.023,f'{rank}. {q["city"][:25]} · {q["val"]:+.6f} pp',fontsize=8.5,color='#19374B')
    if not info['delta_points']: fig.text(.54,.135,'Sin aumentos positivos',fontsize=10,color='#19374B')
    fig.text(.5,.045,'MODELO EXPERIMENTAL · NO ES ALERTA SÍSMICA',ha='center',fontsize=11,fontweight='bold',color='#A13A33'); fig.text(.5,.024,'USGS · Natural Earth · GeoNames | Dominio rectangular: tierra y océano',ha='center',fontsize=8,color='#415B6D')
    off=work/f'{index:03d}_off.png'; on=work/f'{index:03d}_on.png'; fig.savefig(off,dpi=100)
    for ax,lon,lat in [(axes[0],info['prob_lon'],info['prob_lat'])]+[(axes[1],q['lon'],q['lat']) for q in info['delta_points']]: ax.scatter(lon,lat,s=190,marker='*',c='#FFE55B',edgecolors='#142B3A',linewidths=1.2,zorder=40)
    fig.savefig(on,dpi=100); plt.close(fig); return on,off

def narration(country,final,first=None):
    value = min(100., max(0., float(final['prob_val'])))
    index = ('100 sobre 100' if value >= 100. else f'{value:.2f}'.replace('.', ',') + ' sobre 100')
    city = str(final.get('prob_city') or '').strip()
    dist = final.get('prob_dist')
    if city and city.casefold() not in ('localidad no identificada', 'una zona sin ciudad identificada'):
        if dist is not None and math.isfinite(float(dist)) and float(dist) >= 0:
            location = (f'La coordenada del máximo se ubica aproximadamente '
                        f'a {float(dist):.0f} kilómetros de {city}. ')
        else:
            location = f'La localidad de referencia más cercana identificada es {city}. '
    else:
        location = 'No fue posible identificar una localidad cercana a esa coordenada. '
    areas = final.get('delta_points', [])
    pieces = []
    for rank, point in enumerate(areas, 1):
        city_delta = str(point.get('city') or 'una zona sin localidad identificada')
        amount = f'{point["val"]:.4f}'.replace('.', ',')
        pieces.append(f'La zona {rank} está cerca de {city_delta}, '
                      f'con un incremento de {amount} puntos porcentuales.')
    delta_text = (' '.join(pieces) if pieces else 'No se detectaron aumentos positivos durante este período.')
    if pieces and len(areas) < 3:
        delta_text += ' No se identificaron otras zonas positivas suficientemente separadas.'
    magnitude = f'{final["mag"]:.1f}'.replace('.', ',')
    a = (f'Hola, a continuación te invitamos a revisar una actualización del modelo '
         f'sísmico experimental en {country} para las próximas 24 horas. '
         'En el mapa de la izquierda, la celda con el valor modelado más alto '
         'tiene un índice de presentación de ' + index + '. ' + location +
         f'El umbral evaluado corresponde a sismos de magnitud {magnitude} '
         'o superior durante las próximas 24 horas.')
    b = ('En el gráfico de la derecha en tanto, observamos las zonas donde la '
         'probabilidad modelada aumentó más durante el período. ' + delta_text +
         '\n\nIMPORTANTE: los resultados de este modelo son experimentales, '
         'no constituyen una alerta sísmica ni una predicción oficial.')
    return a,b,'Dale me gusta y comparte para seguir recibiendo esta importante información!'

def voice(text,path):
    try:
        import edge_tts
        async def make(): await edge_tts.Communicate(text,'es-CL-CatalinaNeural',rate='+0%').save(str(path))
        asyncio.run(make())
        if path.stat().st_size>1000: return
    except Exception as e: log('Edge TTS:',str(e)[:100])
    from gtts import gTTS
    gTTS(text,lang='es',tld='cl').save(str(path))
    if path.stat().st_size<=1000: raise RuntimeError('Voz incompleta')

def music_wav(path,seconds,sr=24000):
    t=np.arange(sr*math.ceil(seconds))/sr; audio=np.zeros_like(t); chords=[(196,246.94,293.66),(174.61,220,261.63),(164.81,196,246.94),(146.83,185,220)]
    for start in range(0,math.ceil(seconds),4):
        q=t-start; env=np.sin(np.pi*np.clip(q,0,4)/4)**1.3*((q>=0)&(q<4))
        for f in chords[(start//4)%4]: audio+=(.6*np.sin(2*np.pi*f*t)+.13*np.sin(4*np.pi*f*t))*env/3
    for beat in np.arange(0,seconds,2):
        q=t-beat; audio+=.12*np.sin(2*np.pi*98*t)*np.exp(-9*np.maximum(q,0))*((q>=0)&(q<.55))
    audio*=np.clip(t/1.2,0,1)*np.clip((seconds-t)/2.4,0,1); audio*=.67/max(np.max(np.abs(audio)),1e-9); wavfile.write(path,sr,(audio*32767).astype(np.int16))
def outro_frame(work,visible):
    path=work/f'outro_{visible}.png'; im=Image.new('RGB',(W,H),'black'); d=ImageDraw.Draw(im); ft=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',110)
    if visible:
        pts=[(310,380),(410,380),(470,280),(515,200),(555,220),(555,350),(690,350),(740,385),(720,540),(680,610),(470,610),(410,570),(310,570),(310,380)]; d.line(pts,fill='#1877F2',width=25,joint='curve'); d.line([(410,380),(410,570)],fill='#1877F2',width=20)
    for y,s in [(760,'Dale Like'),(910,'y Comenta!')]: d.text((W/2,y),s,font=ft,fill='white',anchor='mm')
    im.save(path); return path

def create_video(region,times,maps,info,out):
    with tempfile.TemporaryDirectory(prefix='sismonauta_') as td:
        work=Path(td); positive=maps[maps>0]*100; vmax=float(positive.max()); vmin=min(vmax*.999,max(float(np.percentile(positive,2)),vmax/1000,1e-15)); dmax=max(1e-12,float(((maps-maps[0])*100).max())); frames=[]
        for i,(t,p,m) in enumerate(zip(times,maps,info)):
            frames.append(draw_snapshot(region,t,i,p,maps[0],m,(vmin,vmax),dmax,work,info[0]['prob_val'])); log('Render',i+1,'/25')
        texts=narration(region.name,info[-1],info[0]); log('NARRACIÓN',*texts); audios=[]; lengths=[]
        for i,text in enumerate(texts):
            mp=work/f'voice{i}.mp3'; wav=work/f'voice{i}.wav'; voice(text,mp); ffmpeg('-i',mp,'-ar','24000','-ac','1',wav); audios.append(wav); lengths.append(math.ceil((duration(wav)+(.35 if i==2 else .25))*FPS)/FPS)
        seq=work/'seq'; seq.mkdir(); all_paths=[]; n=round(lengths[0]*FPS); q,r=divmod(n,25)
        for i,pair in enumerate(frames):
            for _ in range(q+(i<r)): all_paths.append(pair[(len(all_paths)//(FPS//2))%2])
        for _ in range(round(lengths[1]*FPS)): all_paths.append(frames[-1][(len(all_paths)//(FPS//2))%2])
        ends=(outro_frame(work,True),outro_frame(work,False))
        for i in range(round(lengths[2]*FPS)): all_paths.append(ends[(i//(FPS//2))%2])
        for i,p in enumerate(all_paths):
            dest=seq/f'{i:06d}.png'
            try: os.symlink(p,dest)
            except OSError: shutil.copyfile(p,dest)
        silent=work/'silent.mp4'; ffmpeg('-framerate',FPS,'-i',seq/'%06d.png','-c:v','libx264','-preset','veryfast','-crf','21','-pix_fmt','yuv420p',silent)
        spoken=work/'spoken.wav'; filters=';'.join(f'[{i}:a]apad,atrim=duration={sec:.8f},asetpts=PTS-STARTPTS[a{i}]' for i,sec in enumerate(lengths))+';[a0][a1][a2]concat=n=3:v=0:a=1[a]'; ffmpeg(*[a for p in audios for a in ('-i',p)],'-filter_complex',filters,'-map','[a]',spoken)
        music=work/'music.wav'; music_wav(music,sum(lengths)); dest=out/ORIGINAL
        ffmpeg('-i',silent,'-i',spoken,'-i',music,'-filter_complex','[2:a]volume=0.37[m];[1:a]asplit=2[s][v];[m][s]sidechaincompress=threshold=0.025:ratio=6:attack=25:release=350[d];[d][v]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.92[a]','-map','0:v','-map','[a]','-t',sum(lengths),'-c:v','copy','-c:a','aac','-b:a','160k','-movflags','+faststart',dest)
        if abs(duration(dest)-sum(lengths))>1: raise RuntimeError('Duración incorrecta')
        return dest

def make_formats(original,out):
    reel=out/REEL; horizontal=out/HORIZONTAL
    ffmpeg('-i',original,'-vf','scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=0x071727,setsar=1','-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-b:a','128k','-movflags','+faststart',reel)
    ffmpeg('-i',original,'-filter_complex','[0:v]split=2[b][f];[b]scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,boxblur=25:8,eq=brightness=-0.24[bg];[f]scale=-2:720[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]','-map','[v]','-map','0:a','-c:v','libx264','-preset','veryfast','-crf','23','-c:a','aac','-movflags','+faststart',horizontal)
    for p,w,h in [(reel,1080,1920),(horizontal,1280,720)]:
        streams=probe(p)['streams']; v=next(s for s in streams if s['codec_type']=='video'); assert (v['width'],v['height'])==(w,h) and any(s['codec_type']=='audio' for s in streams)
    return reel,horizontal

def caption(meta):
    return f'🌎 SISMONAUTA | {meta["country"]} · {meta["cutoff_local"]}\n\nETAS experimental: estimación por celda para las próximas 24 horas. Magnitud M≥{meta["magnitude_target"]:.1f}. El mapa derecho muestra aumentos respecto al inicio del período. No equivale a riesgo municipal.\n\n⚠️ {DISCLAIMER}\n\n#Sismonauta #ETAS #Sismologia #Terremotos #Ciencia'
def verify_accounts():
    required=['GH_TOKEN','GITHUB_REPOSITORY','INSTAGRAM_TOKEN','INSTAGRAM_USER_ID','FACEBOOK_PAGE_ID','FACEBOOK_PAGE_TOKEN','YT_CLIENT_ID','YT_CLIENT_SECRET','YT_REFRESH_TOKEN','YT_CHANNEL_ID']; missing=[x for x in required if not os.getenv(x)]
    if missing: raise RuntimeError('Faltan variables: '+', '.join(missing))
    uid=os.environ['INSTAGRAM_USER_ID']; ig=api('GET',f'{IG}/{uid}',os.environ['INSTAGRAM_TOKEN'],params={'fields':'id,username'})
    if str(ig['id'])!=uid or ig['username'].lower()!='sismonauta': raise RuntimeError('Instagram incorrecto')
    page=os.environ['FACEBOOK_PAGE_ID']; fb=api('GET',f'{FB}/{page}',os.environ['FACEBOOK_PAGE_TOKEN'],params={'fields':'id,name'})
    if str(fb['id'])!=page or 'sismonauta' not in fb['name'].lower(): raise RuntimeError('Facebook incorrecto')
    if os.getenv('IG_UPLOAD_MODE','url')=='url' and github('GET','/repos/'+os.environ['GITHUB_REPOSITORY']).get('private'): raise RuntimeError('GitHub debe ser público para Instagram URL')
    yt=api('POST','https://oauth2.googleapis.com/token',data={'client_id':os.environ['YT_CLIENT_ID'],'client_secret':os.environ['YT_CLIENT_SECRET'],'refresh_token':os.environ['YT_REFRESH_TOKEN'],'grant_type':'refresh_token'})['access_token']; channels=api('GET',YT+'/channels',yt,params={'part':'snippet','mine':'true','maxResults':50})['items']
    if not any(c['id']==os.environ['YT_CHANNEL_ID'] for c in channels): raise RuntimeError('Canal YouTube incorrecto')
    return yt

def release_video(reel,target,persist,country,run_id):
    repo=os.environ['GITHUB_REPOSITORY']; tag='sismonauta-etas-'+country+'-'+run_id; release=github('POST',f'/repos/{repo}/releases',json={'tag_name':tag,'target_commitish':os.getenv('GITHUB_REF_NAME','main'),'name':'SISMONAUTA ETAS '+country,'prerelease':True,'body':DISCLAIMER}); target['release_id']=str(release['id']); persist(); url=release['upload_url'].split('{')[0]+'?name='+quote(reel.name)
    with reel.open('rb') as f: asset=api('POST',url,os.environ['GH_TOKEN'],headers={'Content-Type':'video/mp4'},data=f,timeout=(30,900))
    target['video_url']=asset['browser_download_url']; persist(); return target['video_url']
def publish_ig(reel,meta,target,persist,run_id):
    token=os.environ['INSTAGRAM_TOKEN']; uid=os.environ['INSTAGRAM_USER_ID']; mode=os.getenv('IG_UPLOAD_MODE','url'); data={'media_type':'REELS','caption':caption(meta)[:2200],'share_to_feed':'true'}
    if mode=='url': data['video_url']=release_video(reel,target,persist,meta['iso'],run_id)
    elif mode=='resumable': data['upload_type']='resumable'
    else: raise RuntimeError('IG_UPLOAD_MODE inválido')
    c=api('POST',f'{IG}/{uid}/media',token,data=data); cid=str(c['id']); target['container_id']=cid; persist()
    if mode=='resumable':
        url=c.get('uri') or f'https://rupload.facebook.com/ig-api-upload/{GRAPH}/{cid}'; parsed=urlparse(url)
        if parsed.scheme!='https' or parsed.hostname!='rupload.facebook.com': raise RuntimeError('URL Instagram inesperada')
        with reel.open('rb') as f: r=HTTP.post(url,headers={'Authorization':'OAuth '+token,'offset':'0','file_size':str(reel.stat().st_size),'Content-Type':'application/octet-stream'},data=f,timeout=(30,900)); r.raise_for_status()
    for _ in range(30):
        status=api('GET',f'{IG}/{cid}',token,params={'fields':'status_code,status'}).get('status_code'); log('IG',status)
        if status=='FINISHED': break
        if status in ('ERROR','EXPIRED'): raise RuntimeError('Instagram '+status)
        time.sleep(20)
    else: raise RuntimeError('Instagram no terminó procesamiento')
    mid=str(api('POST',f'{IG}/{uid}/media_publish',token,data={'creation_id':cid})['id']); return mid

def publish_fb(video,meta):
    with video.open('rb') as f: r=api('POST',f'{FB}/{os.environ["FACEBOOK_PAGE_ID"]}/videos',os.environ['FACEBOOK_PAGE_TOKEN'],data={'description':caption(meta),'title':'SISMONAUTA | ETAS '+meta['country'],'published':'true'},files={'source':(video.name,f,'video/mp4')},timeout=(30,900))
    return str(r['id'])

def yt_privacy():
    p=os.getenv('YT_PRIVACY','private').lower()
    if p not in ('private','public','unlisted'): raise RuntimeError('YT_PRIVACY inválido')
    return p

def yt_upload(path,meta,token,short,target,persist):
    total=path.stat().st_size; title=f'Actividad Sísmica Experimental {meta["country"]} {meta["cutoff_local"][:10]}'
    body={'snippet':{'title':title[:100],'description':caption(meta)+('\n#Shorts' if short else ''),'categoryId':'27','defaultLanguage':'es','tags':['Sismonauta',meta['country'],'ETAS','Sismologia']},'status':{'privacyStatus':yt_privacy(),'selfDeclaredMadeForKids':False}}
    r=HTTP.post('https://www.googleapis.com/upload/youtube/v3/videos',params={'uploadType':'resumable','part':'snippet,status'},headers={'Authorization':'Bearer '+token,'X-Upload-Content-Type':'video/mp4','X-Upload-Content-Length':str(total)},json=body,timeout=60,allow_redirects=False); r.raise_for_status(); url=r.headers['Location']; u=urlparse(url)
    if u.scheme!='https' or u.hostname not in ('www.googleapis.com','youtube.googleapis.com'): raise RuntimeError('URL YouTube inesperada')
    # No guardar URL de sesión sensible en el repositorio público.
    offset=0; failures=0; stalls=0
    with path.open('rb') as f:
        while offset<total:
            f.seek(offset); chunk=f.read(min(8*1024*1024,total-offset)); prev=offset
            try:
                r=HTTP.put(url,headers={'Authorization':'Bearer '+token,'Content-Type':'video/mp4','Content-Range':f'bytes {offset}-{offset+len(chunk)-1}/{total}'},data=chunk,timeout=240,allow_redirects=False)
            except (requests.Timeout,requests.ConnectionError): r=None
            if r is None or r.status_code in TRANSIENT:
                failures+=1
                if failures>7: raise RuntimeError('Subida YouTube incierta')
                time.sleep(min(30,2**failures)); r=HTTP.put(url,headers={'Authorization':'Bearer '+token,'Content-Length':'0','Content-Range':f'bytes */{total}'},timeout=60,allow_redirects=False)
            if r.status_code in (200,201):
                mid=str(r.json().get('id',''))
                if not re.fullmatch(r'[A-Za-z0-9_-]{11}',mid): raise RuntimeError('YouTube ID inválido')
                target.update(id=mid,url='https://www.youtube.com/watch?v='+mid,status='published',requested_privacy=yt_privacy()); persist()
                try:
                    item=api('GET',YT+'/videos',token,params={'part':'status,processingDetails','id':mid})['items'][0]; target.update(actual_privacy=item['status'].get('privacyStatus'),processing_status=item.get('processingDetails',{}).get('processingStatus')); persist()
                except Exception as e: log('Estado YouTube no verificado',str(e)[:120])
                return mid
            if r.status_code!=308: raise RuntimeError(f'YouTube HTTP {r.status_code}: revisar sesión')
            m=re.search(r'bytes=0-(\d+)',r.headers.get('Range','')); offset=int(m.group(1))+1 if m else 0; stalls=stalls+1 if offset<=prev else 0
            if stalls>7 or not 0<=offset<=total: raise RuntimeError('Subida YouTube sin progreso')
    raise RuntimeError('YouTube sin ID confirmado')

def run_country(country,origin,root,run_id,publish):
    name,iso,tz=country; out=(root if publish else root/'preview')/iso/run_id; out.mkdir(parents=True,exist_ok=True); record=out/'estado_publicacion.json'; remote=f'sismonauta_etas/runs_v7/{iso}/{run_id}.json'; scientific_path=f'sismonauta_etas/science_v7/{iso}/{run_id}.json'
    targets=('instagram','facebook','youtube_short','youtube_video'); existing=None
    if publish: existing,_=state_read(remote)
    receipt=existing or {'run_id':run_id,'country':name,'iso':iso,'selection_origin':origin,'created_at':now(),'status':'starting','targets':{k:{'status':'pending'} for k in targets}}
    def persist():
        receipt['updated_at']=now(); atomic(record,receipt)
        if publish: state_save(remote,receipt)
    if existing and existing.get('status')=='published': log('Ejecución ya publicada:',iso,run_id); atomic(record,existing); return
    if existing and any(t['status'] in ('uncertain','published') for t in existing['targets'].values()):
        # No mezclar pronósticos generados en fechas diferentes ni repetir una carga ambigua.
        atomic(record,existing); raise RuntimeError('Publicación anterior parcial o incierta: revisar recibo remoto y plataformas; no repetir automáticamente')
    try:
        persist(); yt=verify_accounts() if publish else None; receipt['status']='generating'; persist()
        cutoff=pd.Timestamp.now(tz='UTC').floor('min'); region=Region(country); df=catalog(region,cutoff,root/'catalog_cache'/iso); end=cutoff-pd.Timedelta(hours=24); training=df[df.time<end]; mc,b=estimate_mc_b(training); mag=max(REQUESTED_M,mc); theta=fit_etas(training,mc,end); spatial,scores=tune_spatial(region,training,mc,theta); times,maps,info,diag=evolution(region,df,theta,mc,b,mag,cutoff,spatial)
        meta={'country':name,'iso':iso,'cutoff_utc':str(cutoff),'cutoff_local':cutoff.tz_convert(tz).strftime('%d/%m/%Y %H:%M %Z'),'start_catalog':START,'events_catalog':len(df),'mc':mc,'b':b,'magnitude_target':mag,'etas_parameters':theta,'spatial_parameters':spatial,'spatial_candidate_scores':scores,'grid_degrees':region.step,'grid_cells':int(region.xx.size),'active_cells':int(region.mask.sum()),'spatial_domain':'full_rectangle_land_ocean','domain_bounds':list(region.bounds),'snapshots':25,'final':info[-1],'hourly_maxima':info,'diagnostics':diag,'city_source':region.city_source,'disclaimer':DISCLAIMER,'limitations':['Ajuste temporal ETAS con distribución espacial aproximada; selección retrospectiva no independiente','No modela cascadas futuras indirectas; transformación Poisson aproximada','Profundidad conservada en catálogo pero no utilizada en el modelo','No constituye medición de riesgo ni probabilidad municipal']}
        atomic(out/'modelo_etas_resultados.json',meta); np.savez_compressed(out/'mapas_etas.npz',maps=maps,times_utc=times.asi8,lats=region.lats,lons=region.lons,mask=region.mask)
        if publish: state_save(scientific_path,meta)
        original=create_video(region,times,maps,info,out); reel,horizontal=make_formats(original,out); sec=duration(original); receipt.update(duration_seconds=sec,scientific_path=scientific_path if publish else None,scientific={'mc':mc,'b':b,'magnitude_target':mag,'snapshots':25,'distinct_max_coordinates':diag['distinct_max_coordinates'],'max_field_change_pp':diag['max_field_change_pp']},files=[str(p) for p in (original,reel,horizontal)])
        if not publish: receipt['status']='preview_only'; persist(); return
        if not 3<=sec<=900: raise RuntimeError('Duración fuera del límite interno para Reel')
        receipt['status']='publishing'; persist(); errors=[]
        for key,path in zip(targets,(reel,original,reel,horizontal)):
            target=receipt['targets'][key]
            try:
                if key=='youtube_short' and sec>180: raise ValueError('Duración supera 180 s; no se subirá como Short')
                target.update(status='uncertain',started_at=now()); persist()
                if key=='instagram': mid=publish_ig(path,meta,target,persist,run_id)
                elif key=='facebook': mid=publish_fb(path,meta)
                else: mid=yt_upload(path,meta,yt,key=='youtube_short',target,persist)
                if not mid: raise RuntimeError('Sin ID de publicación')
                target.update(status='published',id=mid,uploaded_at=now()); persist(); log(iso,key,'aceptado',mid)
            except Exception as e:
                target['error']=str(e)[:400]; errors.append(key+': '+str(e)); persist(); traceback.print_exc()
        receipt['status']='partial_or_uncertain' if errors else 'published'; persist()
        if errors: raise RuntimeError(' | '.join(errors))
    except Exception as e:
        receipt['status']='partial_or_uncertain' if any(t['status'] in ('published','uncertain') for t in receipt['targets'].values()) else 'error'; receipt['error']=str(e)[:500]
        try: persist()
        except Exception: atomic(record,receipt); traceback.print_exc()
        raise

def tests():
    assert [country_by_name(x)[1] for x in ('Chile','Mexico','Peru','Colombia')]==['CHL','MEX','PER','COL']
    sample={'prob_val':2.35,'prob_city':'Santiago','prob_dist':18.4,'prob_lat':-33.5,'prob_lon':-70.7,'mag':4.,'delta_points':[{'city':'Valparaíso','val':.0031}]}; a,b,c=narration('Chile',sample,sample); assert '18 kilómetros' in a and '2,35 sobre 100' in a and 'Valparaíso' in b and 'comparte' in c
    th={'K':.01,'alpha':.8,'c':.02,'p':1.2}; assert temporal_mass(np.array([.1]),np.array([4.]),3.,th)[0]>temporal_mass(np.array([1.]),np.array([4.]),3.,th)[0]
    # Validar la rotación local a través de ejecuciones distintas, sin tocar GitHub.
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,{'GH_TOKEN':'','GITHUB_REPOSITORY':'','ETAS_COUNTRY_OVERRIDE':''}):
        root=Path(td); assert [select_country(root,str(i),'')[0][1] for i in range(5)]==['CHL','MEX','PER','COL','CHL']; assert select_country(root,'1','')[0][1]=='MEX'
    # Remote CAS simulation: persistent cursor, retries, explicit runs, exclusive lock.
    store={}
    def read_mock(path):
        import copy
        item=store.get(path)
        return (copy.deepcopy(item[0]),item[1]) if item else (None,None)
    def put_mock(path,data,sha):
        import copy
        _,current=read_mock(path)
        if current!=sha: raise RuntimeError('HTTP 409')
        store[path]=(copy.deepcopy(data),uuid.uuid4().hex)
    with tempfile.TemporaryDirectory() as td, patch(__name__+'.state_read',side_effect=read_mock), patch(__name__+'.state_put',side_effect=put_mock):
        root=Path(td)
        for i,iso in enumerate(('CHL','MEX','PER','COL','CHL')):
            with execution_lock(root,str(i),True):
                assert select_country(root,str(i),'',True)[0][1]==iso
                try:
                    with execution_lock(root,'concurrent',True): pass
                except RuntimeError: pass
                else: raise AssertionError('Bloqueo concurrente no funcionó')
        assert select_country(root,'1','',True)[0][1]=='MEX'
        assert select_country(root,'manual','Colombia',True)[0][1]=='COL'
        assert select_country(root,'6','',True)[0][1]=='MEX'
        try:
            with execution_lock(root,'failed',True):
                assert select_country(root,'failed','',True)[0][1]=='PER'
                raise ValueError('Fallo simulado')
        except ValueError: pass
        with execution_lock(root,'next',True):
            assert select_country(root,'next','',True)[0][1]=='COL'
        assert not store[LOCK_PATH][0]['active']
    log('Pruebas unitarias básicas aprobadas')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',default=os.getenv('ETAS_OUTPUT_DIR','output_etas'))
    p.add_argument('--country',default='',help='País manual; no avanza la rotación')
    p.add_argument('--run-id',default='',help='Identificador estable de una activación externa')
    p.add_argument('--publish',action='store_true')
    p.add_argument('--test-rotation',action='store_true')
    p.add_argument('--test-narration',action='store_true')
    p.add_argument('--test',action='store_true')
    args=p.parse_args()
    if args.test or args.test_rotation or args.test_narration: tests(); return
    if args.publish and not remote_enabled():
        raise RuntimeError('Publicación requiere GH_TOKEN y GITHUB_REPOSITORY; no se permite rotación local')
    root=Path(args.out).resolve(); root.mkdir(parents=True,exist_ok=True)
    binary('ffmpeg'); binary('ffprobe')
    run_id=args.run_id or os.getenv('ETAS_RUN_ID') or os.getenv('GITHUB_RUN_ID') or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',run_id): p.error('run_id inválido')
    if os.getenv('ETAS_COUNTRY_OVERRIDE'):
        log('AVISO: ETAS_COUNTRY_OVERRIDE se ignora; usar --country solo para pruebas manuales')
    with execution_lock(root,run_id,args.publish):
        c,origin=select_country(root,run_id,args.country,args.publish)
        log('PAÍS ÚNICO:',c[0],origin,'run',run_id)
        run_country(c,origin,root,run_id,args.publish)
if __name__=='__main__':
    try: main()
    except Exception as e: log('SISMONAUTA ETAS ERROR:',e); traceback.print_exc(); sys.exit(1)
