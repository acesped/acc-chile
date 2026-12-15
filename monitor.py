#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SISMONAUTA V7 — producción y publicación. pip install pillow requests edge-tts mutagen imageio-ffmpeg"""
from __future__ import annotations
import argparse, asyncio, base64, hashlib, html, io, ipaddress, json, math, os, random, re, shutil, socket, subprocess, sys, time, unicodedata, urllib.parse, wave
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageStat
BRAND='SISMONAUTA'; ACCOUNT='sismonauta'; STATE_PATH='groundshake/state.json'; EDITORIAL_PATH='dataviral/sismos_editorial.json'
GRAPH_VERSION=os.getenv('IG_GRAPH_VERSION','v25.0'); GRAPH_URL=os.getenv('IG_GRAPH_BASE','https://graph.instagram.com').rstrip('/')
VOICE=os.getenv('DV_VOICE','es-CL-CatalinaNeural'); HTTP=requests.Session(); HTTP.headers.update({'User-Agent':'SismonautaScience/7.1 educational Wikimedia Commons','Accept':'application/json'}); RNG=random.SystemRandom()
def norm(s): return ''.join(c for c in unicodedata.normalize('NFKD',str(s or '').lower()) if not unicodedata.combining(c))
def clean(s): return re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]*>',' ',str(s or '')))).strip()
def log(*s): print(*s,flush=True)
def utcnow(): return datetime.now(timezone.utc).isoformat()
def read_json(path,default):
    try: return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError: return default

def write_json(path,obj):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True); q=p.with_suffix(p.suffix+'.tmp'); q.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8'); q.replace(p)
def safe_error(e):
    s=str(e)
    for k in ('GH_TOKEN','INSTAGRAM_TOKEN','FACEBOOK_PAGE_TOKEN','GEMINI_API_KEY','OPENROUTER_API_KEY','GROQ_API_KEY','YT_CLIENT_ID','YT_CLIENT_SECRET','YT_REFRESH_TOKEN'):
        if os.getenv(k): s=s.replace(os.environ[k],'***')
    return s[:350]
def ffmpeg(args):
    r=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)],capture_output=True,text=True)
    if r.returncode: raise RuntimeError('FFmpeg: '+r.stderr[-1300:])
USGS='https://www.usgs.gov/programs/earthquake-hazards'; BGS='https://www.bgs.ac.uk/discovering-geology/earth-hazards/earthquakes/what-causes-earthquakes/'; NOAA='https://www.weather.gov/safety/tsunami-about'
FACT_BANK=[
('tectonica','placas_movimiento','Las placas tectónicas se mueven lentamente a lo largo del tiempo.','Sus límites concentran gran parte de la actividad sísmica.',USGS,['tectonic plates mountains','rift valley landscape']),
('tectonica','subduccion','En una zona de subducción, una placa se introduce por debajo de otra.','Algunas de estas zonas pueden generar grandes terremotos y tsunamis.',USGS,['Andes mountains coast','Pacific coast mountains']),
('tectonica','transformantes','En los límites transformantes, las placas se desplazan lateralmente.','La falla de San Andrés es un ejemplo de este movimiento.',USGS,['San Andreas Fault']),
('tectonica','divergencia','En los límites divergentes, las placas se separan.','La extensión puede formar valles de rift y fallas normales.',USGS,['East African Rift valley']),
('tectonica','colision_continental','La colisión entre placas continentales puede elevar y deformar las rocas.','Estos procesos contribuyen a formar grandes cordilleras.',BGS,['Himalaya mountains']),
('fallas','falla_normal','En una falla normal, un bloque desciende respecto del otro bajo extensión.','El relieve puede mostrar escarpes relacionados con ese movimiento.',BGS,['normal fault scarp']),
('fallas','falla_inversa','En una falla inversa, un bloque asciende respecto del otro por compresión.','Las fallas inversas son importantes en regiones de convergencia.',BGS,['thrust fault landscape']),
('fallas','ruptura_superficie','No todos los terremotos producen una ruptura visible en la superficie.','El desplazamiento de una falla puede permanecer bajo tierra.',USGS,['earthquake surface rupture']),
('fallas','escarpes','Un escarpe de falla puede quedar marcado en el paisaje.','La forma del terreno puede revelar desplazamientos acumulados.',USGS,['fault scarp landscape']),
('fallas','grietas','Las grietas superficiales pueden resultar de deformación o deslizamientos.','Una grieta por sí sola no describe toda la geometría de una falla.',USGS,['ground fissure landscape']),
('ondas','ondas_p','Las ondas P pueden propagarse por sólidos y líquidos.','Suelen ser las primeras señales detectadas por sensores sísmicos.',USGS,['seismometer']),
('ondas','ondas_s','Las ondas S no se propagan a través de líquidos.','Su comportamiento ayuda a investigar la estructura interna terrestre.',USGS,['mountain rock strata']),
('ondas','ondas_superficiales','Las ondas superficiales viajan a lo largo de la superficie terrestre.','Pueden contribuir de forma importante al movimiento del suelo.',USGS,['earthquake landscape']),
('ondas','atenuacion','El movimiento sísmico suele cambiar con la distancia al origen.','El tipo de suelo y la trayectoria también influyen en las sacudidas.',USGS,['valley landscape']),
('ondas','resonancia_suelo','Los suelos y sedimentos pueden modificar las sacudidas sísmicas.','Los efectos del terreno varían de un lugar a otro.',USGS,['sedimentary basin valley']),
('medicion','magnitud_intensidad','La magnitud describe el tamaño de un terremoto, mientras que la intensidad describe sus efectos en un lugar.','Un mismo sismo puede sentirse de forma distinta según la ubicación.',USGS,['city mountains panorama']),
('medicion','profundidad','Los terremotos pueden originarse a diferentes profundidades.','La profundidad es un dato importante para interpretar sus efectos.',USGS,['geological rock layers']),
('medicion','sismometros','Los sismómetros registran el movimiento del suelo.','Sus mediciones permiten estudiar ondas y localizar terremotos.',USGS,['seismometer']),
('medicion','epicentro','El epicentro es el punto de la superficie situado sobre el foco del terremoto.','No debe confundirse con el origen a profundidad.',USGS,['mountain terrain']),
('medicion','replicas','Después de un terremoto pueden ocurrir réplicas en la región afectada.','La actividad sísmica no necesariamente termina con el evento principal.',USGS,['earthquake landscape']),
('riesgo','peligro_riesgo','La amenaza sísmica y el riesgo no significan lo mismo.','El riesgo depende también de la exposición y la vulnerabilidad.',USGS,['city mountains panorama']),
('riesgo','alerta_temprana','La alerta temprana detecta un terremoto cuando ya comenzó.','No predice la fecha exacta de un sismo futuro.',USGS,['seismic monitoring station']),
('riesgo','prediccion','No existe un método científicamente validado para predecir con exactitud fecha, lugar y magnitud de un gran terremoto.','Las evaluaciones probabilísticas no son predicciones exactas.','https://www.usgs.gov/faqs/can-you-predict-earthquakes',['San Andreas Fault']),
('riesgo','deslizamientos','Las sacudidas intensas pueden desencadenar deslizamientos en laderas.','Los efectos de un terremoto pueden extenderse más allá de las estructuras.',USGS,['landslide mountain']),
('tsunamis','origen_tsunami','Algunos terremotos submarinos pueden desplazar el fondo marino y generar tsunamis.','No todos los terremotos bajo el océano producen un tsunami.',NOAA,['ocean coast']),
('tsunamis','primera_ola','La primera ola de un tsunami no tiene por qué ser la mayor.','Pueden llegar varias oleadas y el peligro continuar durante horas.',NOAA,['ocean waves coastline']),
('tsunamis','retroceso_mar','Algunos tsunamis producen un retiro inusual del mar antes de la llegada del agua.','Ese retiro no ocurre en todos los tsunamis y es una señal natural de peligro.',NOAA,['sea beach']),
('tsunamis','inundacion','Un tsunami puede llegar como una inundación rápida y no como una enorme ola que rompe.','Las corrientes y la inundación pueden ser muy peligrosas.',NOAA,['ocean shoreline']),
('tsunamis','estuarios','Las ondas de tsunami pueden avanzar por ríos y estuarios conectados al mar.','La inundación puede extenderse tierra adentro.',NOAA,['river estuary coast']),
('geologia','rocas_deformadas','Las rocas pueden conservar evidencias de esfuerzos y deformaciones tectónicas.','El paisaje geológico permite reconstruir procesos pasados.',BGS,['folded rock layers']),
('geologia','levantamiento','El movimiento tectónico puede elevar sectores de la corteza terrestre.','Las montañas registran largos procesos de deformación.',BGS,['Andes mountains']),
('geologia','valle_rift','Un valle de rift puede originarse donde la corteza se estira y fractura.','La separación tectónica deja huellas visibles en el relieve.',USGS,['East African Rift'])]
SUBJECTS={f[1]:f[1].replace('_',' ') for f in FACT_BANK}
ANGLES=[('mecanismo','¿Cómo funciona {subject}?','')]
STYLES=('descubrimiento','microdocumental','mito_realidad','mapa_explicado','pregunta_respuesta')
LEGACY_IDS=set('alerta colision deslizamientos falla falla_inversa falla_normal grietas magnitud ondas placas prediccion profundidad replicas rift ruptura sismografo subduccion terremoto transformante tsunami_inundacion tsunami_oleadas tsunami_retroceso tsunami_rios tsunamis valdivia'.split())
DESTINATIONS=('reel','story','facebook_reel','facebook_story','facebook_feed','youtube_short','youtube_video')
BLOCKED=('publicado','enviando','incierto','aplazado')
def make_candidate(fact,angle,style):
    domain,key,statement,lesson,source,queries=fact; aid,template,bridge=angle; cid=f'{domain}:{key}:{aid}'
    return dict(id=cid,topic_key=key,category='Divulgación sísmica',domain=domain,title=template.format(subject=SUBJECTS[key]),fact=statement,lesson=lesson,source=source,queries=queries,angle=aid,style=style,bridge=bridge,episode_id='sismos-'+hashlib.sha1(cid.encode()).hexdigest()[:12],created_at=utcnow(),base_verified=True,verified=False)
def legacy_topic_for_episode(eid):
    for key in LEGACY_IDS:
        for style in STYLES:
            for angle in ('¿Sabías esto?','La explicación científica','Lo que muestran los datos','La diferencia importante','La pregunta que importa','Un detalle sorprendente','Lo que no debemos confundir','Lo esencial en segundos'):
                if 'sismos-'+hashlib.sha1((key+style+angle).encode()).hexdigest()[:12]==eid: return key
    return None
def history_signatures(state,history):
    ids=set(); keys=set(); titles=[]
    rows=[(r.get('episode_id'),r) for r in history.get('items',[]) if isinstance(r,dict) and r.get('status') in BLOCKED]
    rows += [(eid,r) for eid,r in state.get('episodes',{}).items() if isinstance(r,dict) and any(r.get(k) in BLOCKED for k in DESTINATIONS)]
    for eid,r in rows:
        if eid: ids.add(eid)
        for k in ('topic','topic_key'):
            if r.get(k): keys.add(r[k])
        old=legacy_topic_for_episode(eid)
        if old: keys.add(old)
        if r.get('title'): titles.append(r['title'])
    return ids,keys,titles
def similarity(a,b):
    aa=set(re.findall(r'[a-z0-9]{4,}',norm(a))); bb=set(re.findall(r'[a-z0-9]{4,}',norm(b))); return len(aa&bb)/max(1,len(aa|bb))
def episode_hashtags(ep):
    return '#Sismonauta #Sismos #Sismologia #Geofisica #CienciaDeLaTierra #DivulgacionCientifica'+(' #Tsunamis' if ep['domain']=='tsunamis' else '')
def license_accepted(value):
    v=re.sub(r'[^a-z0-9]','',norm(value)); return v.startswith(('cc0','publicdomain','pdm','pdold','pdus','pdself'))
def photo_relevant(item,ep):
    title=norm(item.get('title')); return bool(title) and not any(x in title for x in ('diagram','illustration','map','graph','logo','poster','drawing','screenshot','vector','chart'))
def visual_photo_audit(path):
    try:
        with Image.open(path) as raw:
            im=ImageOps.exif_transpose(raw).convert('RGB'); return im.width>=500 and im.height>=350 and ImageStat.Stat(ImageOps.contain(im,(320,320)).convert('L')).stddev[0]>=2
    except Exception: return False
def commons(query):
    continuation={}
    for _ in range(3):
        r=HTTP.get('https://commons.wikimedia.org/w/api.php',params={'action':'query','format':'json','formatversion':2,'generator':'search','gsrsearch':query,'gsrnamespace':6,'gsrlimit':40,'prop':'imageinfo','iiprop':'url|extmetadata|size|mime','iiurlwidth':1600,**continuation},timeout=(10,35)); r.raise_for_status(); data=r.json()
        for page in data.get('query',{}).get('pages',[]):
            info=(page.get('imageinfo') or [{}])[0]; meta=info.get('extmetadata',{})
            def val(k): return clean(meta.get(k,{}).get('value',''))
            if not license_accepted(val('LicenseShortName')) or info.get('mime') not in ('image/jpeg','image/png','image/webp'): continue
            yield dict(url=info.get('thumburl') or info.get('url'),source=info.get('descriptionurl',''),license=val('LicenseShortName'),title=page.get('title',''),description=val('ImageDescription'),creator=val('Artist'),provider='Wikimedia',search_query=query)
        continuation=data.get('continue');
        if not continuation: break
_OPENVERSE_UNAVAILABLE_UNTIL=0
def openverse(query):
    global _OPENVERSE_UNAVAILABLE_UNTIL
    if os.getenv('ENABLE_OPENVERSE','true').lower() not in ('true','1','yes') or time.monotonic()<_OPENVERSE_UNAVAILABLE_UNTIL: return
    r=HTTP.get('https://api.openverse.org/v1/images/',params={'q':query,'license':'cc0,pdm','page_size':30},timeout=(8,20))
    if r.status_code in (401,403,429): _OPENVERSE_UNAVAILABLE_UNTIL=time.monotonic()+600; return
    r.raise_for_status()
    for x in r.json().get('results',[]):
        if license_accepted(x.get('license')) and not x.get('mature'):
            yield dict(url=x.get('url') or x.get('thumbnail'),source=x.get('foreign_landing_url',''),license=x['license'],title=x.get('title',''),description=x.get('description',''),creator=x.get('creator',''),provider='Openverse',search_query=query)
def valid_image_url(url):
    try:
        p=urllib.parse.urlparse(url); return p.scheme=='https' and bool(p.hostname) and not p.username and not p.password and p.port in (None,443) and all(ipaddress.ip_address(x[4][0]).is_global for x in socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM))
