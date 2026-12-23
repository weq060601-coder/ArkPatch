"""Single-process progress sink. Cancellation is checked only at safe points."""
import os,sys,time,json
from pathlib import Path
from settings import control_dir as home

class Paused(Exception):pass
def emit(kind,**fields):
    item=json.dumps(dict(event=kind,**fields),ensure_ascii=False,separators=(',',':'))
    try:print('@@'+item,flush=True)
    except (OSError,ValueError):pass
def pause_path():
    run=os.environ.get('ARK_LOCAL_REQUEST','')
    if len(run)==32 and all(c in '0123456789abcdef' for c in run):return home/(run+'.pause')
def checkpoint():
    p=pause_path()
    if p and p.is_file():raise Paused('已在安全位置暂停。保留缓存和恢复材料，稍后可继续。')
_last=0
def progress(stage,detail,done=0,total=0,speed=0,force=False,can_pause=True,check_pause=None):
    global _last
    now=time.monotonic()
    if not force and now-_last<.65:return
    _last=now
    if (can_pause if check_pause is None else check_pause):checkpoint()
    if os.environ.get('ARK_LOCAL_REQUEST'):
        emit('progress',stage=stage,detail=detail,done=done,total=total,speed=speed,canPause=can_pause)
