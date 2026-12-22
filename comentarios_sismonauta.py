#!/usr/bin/env python3
"""SISMONAUTA 6.6 — menciones personalizadas; Python 3.11+, requests. --test / --publish / preview."""
import argparse, base64, json, os, re, sys, time, unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
import requests

VERSION=os.getenv('FB_GRAPH_VERSION','v25.0')
BASE=f'https://graph.facebook.com/{VERSION}'
STATE_PATH='sismonauta_comentarios/state.json'
EDGES=tuple(dict.fromkeys(os.getenv('FB_COMMENT_EDGES','posts,feed,published_posts,photos,videos,video_reels').split(',')))
LIMIT=int(os.getenv('MAX_COMMENT_REPLIES','100'))
AI_LIMIT=int(os.getenv('MAX_AI_REPLIES_PER_RUN','100'))
RUNTIME=int(os.getenv('MAX_RUNTIME_SECONDS','720'))
WINDOW_SECONDS=24*60*60
RECENT_POST_SECONDS=24*60*60
BATCH_SIZE=max(1,min(50,int(os.getenv("GRAPH_BATCH_SIZE","50"))))
PRIORITY_SECONDS=60
ZERO_RECHECK_SECONDS=6*3600
BUILD="6.6"
# auto: solicitar mención activa; name: solo nombre; off: respuesta original.
# Si Meta no permite mencionar, se utiliza el nombre o una respuesta genérica.
def mention_mode():
    mode=os.getenv('FB_REPLY_MENTION_MODE','auto').strip().lower()
    return mode if mode in ('auto','name','off') else 'name'

INVENTORY_REFRESH=int(os.getenv("INVENTORY_REFRESH_SECONDS","3600"))

def comment_priority(c, reference):
    t=timestamp(c.get("created_time"))
    return (0 if t is not None and t>=reference-PRIORITY_SECONDS else 1, -(t or 0), str(c.get("id", "")))
RETRIES=4
SESSION=requests.Session()
DEADLINE=float('inf')
TRANSIENT={408,429,500,502,503,504}
FIELDS=('id,message,from{id,name},created_time,parent{id},comment_count,can_comment','id,message,from{id},created_time,comment_count','id,message,from{id},created_time','id,message,created_time')
