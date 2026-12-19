#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SISMONAUTA V9.17 — microdocumentales de 4–5 minutos. Requiere ffmpeg y ffprobe. pip install pillow requests edge-tts mutagen imageio-ffmpeg"""
from __future__ import annotations
import argparse, asyncio, base64, hashlib, html, io, ipaddress, json, math, os, random, re, shutil, socket, subprocess, sys, tempfile, time, unicodedata, urllib.parse, wave
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageStat
BRAND='SISMONAUTA'; ACCOUNT='sismonauta'; STATE_PATH='groundshake/state.json'; EDITORIAL_PATH='dataviral/sismos_editorial.json'
GRAPH_VERSION=os.getenv('IG_GRAPH_VERSION','v25.0'); GRAPH_URL=os.getenv('IG_GRAPH_BASE','https://graph.instagram.com').rstrip('/')
VOICE=os.getenv('DV_VOICE','es-CL-CatalinaNeural'); HTTP=requests.Session(); HTTP.headers.update({'User-Agent':'SismonautaScience/9.0 educational Wikimedia Commons','Accept':'application/json'}); RNG=random.SystemRandom()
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
    s=re.sub(r'https://(?:www\.googleapis\.com|youtube\.googleapis\.com)/upload/[^\s\"\']+', '[URL de sesión YouTube oculta]', s)
    return s[:350]
def _seconds_env(name,default):
    value=int(os.getenv(name,str(default)))
    if value<=0: raise ValueError(name+' debe ser mayor que cero')
    return value

def ffmpeg(args):
    limit=_seconds_env('SISMONAUTA_FFMPEG_TIMEOUT',600)
    begin=time.monotonic()
    with subprocess.Popen(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y',*map(str,args)],
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as proc:
        try:
            while True:
                remaining=limit-(time.monotonic()-begin)
                if remaining<=0: raise RuntimeError('FFmpeg: tiempo máximo excedido ('+str(limit)+' s)')
                try:
