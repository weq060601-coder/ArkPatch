"""Offline patch engine. Read each original chunk before overwriting it.
A separate, hash-checked scratch copy protects cyclic and self-overlapping
reads. Windows write-through preserves the scheduler's write order. Durable
checkpoints allow an interrupted batch to be replayed without logging in."""
import ctypes,msvcrt,hashlib,time,os,json,sys,re,shutil,subprocess
from ctypes import wintypes
from pathlib import Path
from contextlib import contextmanager
from preflight import audit,load,check,cache,root,acf,vault,workspace,index_hash,check_path_hierarchy
from layout import layout
from verify_build import statinfo
import events
from steam_manifest import acf_fields,same_commit,idle_update_flags,no_staging
from settings import APP_ID,_tokens
from functools import lru_cache

def digest(b):return hashlib.sha1(b).hexdigest()
def durable(path,b):
    temp=path.with_name(path.name+'.part')
    check(temp.resolve()==temp and path.resolve()==path and not path.is_symlink() and not temp.is_symlink() and (not temp.exists() or temp.stat().st_nlink==1),'bad temporary path')
    with open(temp,'wb') as f:
        f.write(b);f.flush();os.fsync(f.fileno())
    os.replace(temp,path)
def saved(path,b):
    if path.exists():check(path.read_bytes()==b,'existing backup differs: '+path.name)
    else:durable(path,b)
def statefile(path,obj):
    durable(path,json.dumps(obj,ensure_ascii=False).encode('utf-8'))
def state(path,default):
    return json.loads(path.read_bytes()) if path.is_file() else default
@lru_cache(maxsize=1)
def game_processes():
    names=set()
    for folder,dirs,files in os.walk(root):
        dirs[:]=[d for d in dirs if d.lower() not in ('saved','mods','workshop') and not (Path(folder)/d).is_junction()]
        names.update(name.casefold() for name in files if name.lower().endswith('.exe'))
    return names

def _process_image_path(pid):
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    kernel.CloseHandle.restype=wintypes.BOOL
    query=kernel.QueryFullProcessImageNameW
    query.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    query.restype=wintypes.BOOL
    h=kernel.OpenProcess(0x1000,False,pid)
    if not h:
        return None,ctypes.get_last_error()
    try:
        buf=ctypes.create_unicode_buffer(32768)
        size=wintypes.DWORD(len(buf))
        if query(h,0,buf,ctypes.byref(size)):
            return buf.value,0
        return None,ctypes.get_last_error()
    finally:
        kernel.CloseHandle(h)

def _in_game_dir(image_path,bases):
    try:
        img=Path(os.path.normcase(os.path.normpath(str(Path(image_path).resolve()))))
    except OSError:
        img=Path(os.path.normcase(os.path.normpath(image_path)))
    for base in bases:
        try:
            target=Path(os.path.normcase(os.path.normpath(str(Path(base).resolve()))))
        except OSError:
            target=Path(os.path.normcase(os.path.normpath(str(base))))
        if img.is_relative_to(target):
            return True
    return False

def ensure_closed(include_steam=True):
    import csv
    import settings as cfg
    exe=str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe')
    result=subprocess.check_output([exe,'/FO','CSV','/NH'],creationflags=subprocess.CREATE_NO_WINDOW)
    procs=[]
    for row in csv.reader(result.decode('oem',errors='replace').splitlines()):
        if len(row)>=2 and row[1].isdigit():
            procs.append((row[0].casefold(),int(row[1])))
    check(not (include_steam and any(name=='steam.exe' for name,_ in procs)),'Exit Steam before patching')
    targets=game_processes()
    bases=[root]
    if cfg.installation is not None and cfg.installation!=root:
        bases.append(cfg.installation)
    for name,pid in procs:
        if name not in targets:
            continue
        img,err=_process_image_path(pid)
        if img is not None:
            if _in_game_dir(img,bases):
                check(False,f'检测到游戏目录内仍有程序运行（{name}），请先保存并退出后再继续。')
        elif err==5:
            check(False,f'检测到可能仍在运行的游戏进程（{name}），请先保存并退出后再继续。')

def quiet():
    ensure_closed()
@contextmanager
def ordered_handle(path):
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    cf=k.CreateFileW
    cf.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    cf.restype=wintypes.HANDLE
    h=cf(str(path),0xc0000000,1,None,3,0x80000000,None)
    if h==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    fd=msvcrt.open_osfhandle(h,os.O_RDWR|os.O_BINARY)
    with os.fdopen(fd,'r+b',buffering=0) as f:yield f
def get_at(file,off,n):
    file.seek(off)
    return file.read(n)
def check_build(path,record):
    check(path.stat().st_size==record['size'],'length '+path.name)
    with open(path,'rb',buffering=0) as f:
        h=hashlib.sha1()
        start=last=time.monotonic()
        while b:=f.read(4*1024*1024):
            h.update(b)
            events.progress('整文件回读',path.name,f.tell(),record['size'],f.tell()/max(.1,time.monotonic()-start))
            if time.monotonic()-last>30:
                print('readback',path.name,round(f.tell()/1024**3,2),'GiB',flush=True)
                last=time.monotonic()
        check(h.hexdigest()==record['sha'],'readback '+path.name)
def scratch_name(directory,h):return directory/(h+'.bin')
def protect(f,blocks,byindex,save,directory,replay):
    directory.mkdir(parents=True,exist_ok=True)
    check(directory.resolve()==directory,'恢复路径异常')
    for ix,i in enumerate(save):
        events.progress('保护重叠数据',f'{ix} / {len(save)} 块',ix,len(save))
        off,n,h=blocks[i]
        q=scratch_name(directory,h)
        if not q.is_file():
            check(not replay,'missing protected chunk '+h)
            buf=get_at(f,byindex[i],n)
            check(digest(buf)==h,'overlap source '+h)
            durable(q,buf)
        check(digest(q.read_bytes())==h,'bad protection data '+h)

def is_complete_target(path,target):
    try:
        check_build(path,target)
        return True
    except RuntimeError as exc:
        if str(exc).startswith(('readback ','length ')):return False
        raise

def repair_written_blocks(file,path,target,blocks,byindex,protectset,spare,fetch,guard,alt_fetch=None,*,on_plan=None,on_block=None,repair_plan=None,repairing_block=None):
    # Pass 1: read-only scan across the whole file. Refuse any damaged untouched
    # chunk or any damaged written chunk that lacks a verified source.
    allowed=None
    if repair_plan is not None:
        allowed={idx:prior_sha for idx,prior_sha in repair_plan.get('blocks',[])}
    bad=[]
    for i,(off,n,h) in enumerate(blocks):
        cur=get_at(file,off,n)
        if len(cur)==n and digest(cur)==h:continue
        check(i in byindex,f'无法自动修复：未修改区块内容异常（可能存在外部修改或磁盘损坏） {path.name}@{off}')
        prior_sha=hashlib.sha256(cur).hexdigest()
        if allowed is not None:
            check(i in allowed and prior_sha==allowed[i],
                  f'文件在修复中断后发生外部修改或写入内容无法确认，已停止自动修复 {path.name}@{off}')
        source=None
        if i in protectset:
            q=scratch_name(spare,h)
            if q.is_file():
                try:
                    cand=q.read_bytes()
                    if len(cand)==n and digest(cand)==h:source=('spare',q)
                except OSError:pass
        elif byindex[i]<0:
            try:
                cand=fetch(h)
                if len(cand)==n and digest(cand)==h:source=('fetch',h)
            except (FileNotFoundError,OSError):pass
        else:
            src=byindex[i]
            cand=get_at(file,src,n)
            if len(cand)==n and digest(cand)==h:source=('bytes',cand)
            if source is None:
                for loader in (fetch,alt_fetch):
                    if loader is None:continue
                    try:
                        cand=loader(h)
                        if len(cand)==n and digest(cand)==h:
                            source=('bytes',cand);break
                    except (FileNotFoundError,OSError):pass
        check(source is not None,f'无法自动修复：已写区块缺少可靠校验来源 {path.name}@{off}')
        bad.append((i,off,n,h,prior_sha,source[0],source[1]))
    if not bad:return
    # WAL: persist the exact set of damaged written blocks before mutating.
    if repair_plan is None and on_plan is not None:
        cur_stat=statinfo(path)
        on_plan({'inode':cur_stat[2],'size':target['size'],'blocks':[[i,prior_sha] for i,_,_,_,prior_sha,_,_ in bad]})
    # Pass 2: rewrite only verified bad written blocks, checking each readback.
    for i,off,n,h,_,kind,ref in bad:
        guard()
        if kind=='spare':data=ref.read_bytes()
        elif kind=='fetch':data=fetch(ref)
        else:data=ref
        check(len(data)==n and digest(data)==h,'bad source for '+path.name+' at '+str(off))
        if on_block is not None:on_block(i)
        file.seek(off)
        check(file.write(data)==n,'short write')
        check(get_at(file,off,n)==data,'short write')
        os.fsync(file.fileno())
        if on_block is not None:on_block(None,stat=statinfo(path))
    file.truncate(target['size'])
    os.fsync(file.fileno())

def patch_one(path,p,back,progress,spare,fetch,guard=quiet,hook=None,prior=None,alt_fetch=None):
    target=p['old' if back else 'target']
    blocks,byindex,order,save=layout(p,back)
    protectset=set(save)
    fingerprint=hashlib.sha256(str(order).encode()).hexdigest()
    log=state(progress,{})
    if log:
        check(log['id']==fingerprint and log['to']==target['sha'] and log['back']==back,'wrong progress file')
    replay=bool(log)
    start=log.get('cursor',0)
    next_sync=start+2048
    check(0<=start<=len(order),'写入进度无效')
    def note(i,**extra):
        payload={'id':fingerprint,'to':target['sha'],'back':back,'cursor':i}
        payload.update(extra)
        statefile(progress,payload)
    if replay and 'readback_failed' in log:
        cur=statinfo(path);expected=log['readback_failed']
        if cur!=expected:
            same_id=bool(cur and expected and cur[2]==expected[2] and cur[0]==target['size'])
            if same_id:
                guard()
                if prior is not None:check_active(path,p,prior,progress,back)
                if is_complete_target(path,target):
                    note(len(order))
                    return
            plan=log.get('repair_plan')
            check(same_id and isinstance(plan,dict) and plan.get('inode')==cur[2] and plan.get('size')==target['size'],
                  '文件在回读失败后发生变化，已停止自动修复 '+path.name)
    guard()
    with ordered_handle(path) as file:
        if prior is not None:check_active(path,p,prior,progress,back)
        protect(file,blocks,byindex,save,spare,bool(log))
        if not log:note(0)
        last=started=sync=time.monotonic();written=0
        for cursor in range(start,len(order)):
            i=order[cursor];off,n,h=blocks[i];src=byindex[i]
            # A previous attempt may have written beyond its last checkpoint.
            # Even after a new checkpoint, its source may already be gone.
            if replay and digest(get_at(file,off,n))==h:
                if time.monotonic()-sync>=6:
                    os.fsync(file.fileno());note(cursor+1);guard();sync=time.monotonic()
                continue
            if i in protectset:data=scratch_name(spare,h).read_bytes()
            elif src<0:data=fetch(h)
            else:data=get_at(file,src,n)
            check(len(data)==n and digest(data)==h,'bad source for '+path.name+' at '+str(off))
            file.seek(off)
            check(file.write(data)==n,'short write')
            written+=n
            if hook:hook(cursor)
            now=time.monotonic()
            if now-sync>=6 or (replay and cursor+1>=next_sync):
                os.fsync(file.fileno());note(cursor+1)
                guard();sync=time.monotonic();next_sync=cursor+2049
            if cursor%16==0:
                events.progress('原地写入',path.name,cursor+1,len(order),written/max(.1,now-started),can_pause=True,check_pause=False)
            if now-last>=25:
                print('writing',path.name,round((cursor+1)*100/len(order),2),'%',round(written/(now-started)/2**20,1),'MiB/s',flush=True)
                last=now
        if start<len(order) or file.seek(0,os.SEEK_END)!=target['size']:
            file.truncate(target['size'])
            os.fsync(file.fileno());note(len(order))
    guard()
    try:
        check_build(path,target)
    except RuntimeError as exc:
        if not str(exc).startswith('readback '):raise
        if not replay:
            note(len(order),readback_failed=statinfo(path))
            raise
        active_plan=log.get('repair_plan')
        active_stat=log.get('readback_failed') or statinfo(path)
        active_blk=log.get('repairing_block')
        def on_plan(plan):
            nonlocal active_plan
            active_plan=plan
            note(len(order),readback_failed=active_stat,repair_plan=active_plan)
        def on_block(blk,stat=None):
            nonlocal active_blk,active_stat
            active_blk=blk
            if stat is not None:active_stat=stat
            extra=dict(readback_failed=active_stat,repair_plan=active_plan)
            if active_blk is not None:extra['repairing_block']=active_blk
            note(len(order),**extra)
        guard()
        with ordered_handle(path) as file:
            if prior is not None:check_active(path,p,prior,progress,back)
            repair_written_blocks(file,path,target,blocks,byindex,protectset,spare,fetch,guard,alt_fetch=alt_fetch,
                                  on_plan=on_plan,on_block=on_block,repair_plan=active_plan,repairing_block=active_blk)
        guard()
        try:
            check_build(path,target)
        except RuntimeError as exc2:
            if str(exc2).startswith('readback '):
                extra=dict(readback_failed=statinfo(path))
                if active_plan is not None:extra['repair_plan']=active_plan
                if active_blk is not None:extra['repairing_block']=active_blk
                note(len(order),**extra)
            raise
    if any(k in log for k in ('readback_failed','repair_plan','repairing_block')):note(len(order))
def change_presence(path,p,back,progress,fetch,guard,prior):
    # Keep absent paths distinct from legitimate empty files in both directions.
    source,target=(p['target'],p['old']) if back else (p['old'],p['target'])
    log=state(progress,{})
    tag=dict(name=p['name'],back=back,source=source['sha'],target=target['sha'])
    if log:check(log['op']==tag,'wrong progress file')
    guard()
    if target.get('absent'):
        if log and statinfo(path) is None:return
        check(prior is not None and statinfo(path)==prior,'file changed '+path.name)
        check_build(path,source)
        if not log:statefile(progress,dict(op=tag))
        guard()
        check(statinfo(path)==prior,'file changed '+path.name)
        path.unlink()
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    check(path.parent.resolve()==path.parent,'目录位置发生改变')
    if not log:
        check(not os.path.lexists(path),'新增路径已被占用 '+path.name)
        log=dict(op=tag,token=os.urandom(16).hex())
        statefile(progress,log)
    check(re.fullmatch('[a-f0-9]{32}',log['token']),'暂存记录异常')
    stage=path.parent/('.arkpatch-'+log['token']+'.part')
    if os.path.lexists(path):
        check(not os.path.lexists(stage) and log.get('ready')==statinfo(path),'同名文件已存在 '+path.name)
        check_build(path,target)
        return
    if not os.path.lexists(stage):
        with stage.open('xb'):pass
    if 'inode' not in log:
        item=statinfo(stage)
        check(item[0]==0,'暂存路径被占用')
        log['inode']=item[2];statefile(progress,log)
    check(statinfo(stage)[2]==log.get('inode'),'暂存文件已改变')
    with ordered_handle(stage) as f:
        for j,(offset,n,h) in enumerate(target['chunks']):
            if j%32==0:
                events.progress('写入新增文件',path.name,offset,target['size'])
                events.checkpoint()
            if digest(get_at(f,offset,n))==h:continue
            data=fetch(h)
            check(len(data)==n and digest(data)==h,'invalid block '+h)
            f.seek(offset);check(f.write(data)==n,'short write')
        f.truncate(target['size']);os.fsync(f.fileno())
    check_build(stage,target)
    log['ready']=statinfo(stage);statefile(progress,log)
    guard()
    check(statinfo(stage)==log['ready'] and not os.path.lexists(path),'同名文件已存在或暂存文件改变')
    stage.rename(path)  # Windows rename never overwrites a competing file.
    check_build(path,target)

def inspect_old(meta,raw):
    check(meta.get('appid')==APP_ID and meta.get('game')==str(root),'恢复任务与游戏不匹配')
    from steam_manifest import require_public
    text=raw.decode('utf-8-sig')
    require_public(text)
    tree=acf_fields(raw)
    fields=tree['appstate']
    for k,v in [('appid',APP_ID),('buildid',meta['build']),('targetbuildid',meta['target']),('bytesdownloaded',0),('bytesstaged',0)]:
        check(fields.get(k)==str(v),'Steam state changed: '+k)
    check(no_staging(tree),'Steam has staged data')
    check(idle_update_flags(fields.get('stateflags','')),'Steam state changed: pause or branch')
    rows=fields.get('installeddepots')
    check(isinstance(rows,dict) and len(rows)==len(meta['depots']),'Steam depot set changed')
    for d in meta['depots']:
        row=rows.get(str(d['depot']))
        check(isinstance(row,dict) and row.get('manifest')==d['oldId'] and row.get('size')==str(d['oldSize']),
              'Steam depot set changed')
    check(fields.get('sizeondisk')==str(sum(d['oldSize'] for d in meta['depots'])),'Steam installed size changed')

def _rewrite_acf(text,meta):
    tokens=[(m[0],m.start(),m.end()) for m in _tokens.finditer(text) if not m[0].startswith('//')]
    pos=0
    def next_tok():
        nonlocal pos
        check(pos<len(tokens),'depot record')
        tok=tokens[pos]
        pos+=1
        return tok
    target={str(d['depot']):d for d in meta['depots']}
    required_fields={
        'stateflags':'4','updateresult':'0','buildid':str(meta['target']),
        'targetbuildid':str(meta['target']),'sizeondisk':str(sum(d['newSize'] for d in meta['depots'])),
        'lastupdated':str(int(time.time())),'bytestostage':'0','bytesstaged':'0',
        'bytestodownload':'0','bytesdownloaded':'0',
    }
    optional_fields={'stagingsize':'0','scheduledautoupdate':'0'}
    edits=[]
    depot_spans=[]
    found_groups=0
    found_depots=set()
    seen_root=set()
    expected_root_updates={}
    remove_single=False
    def walk(path):
        nonlocal found_groups,remove_single
        while pos<len(tokens):
            k_tok,k_start,_=next_tok()
            if k_tok=='}':
                check(bool(path),'depot record')
                return
            check(len(k_tok)>=2 and k_tok.startswith('"') and k_tok.endswith('"'),'depot record')
            key=k_tok[1:-1].casefold()
            v_tok,v_start,v_end=next_tok()
            if v_tok=='{':
                if path==('appstate',) and key=='installeddepots':found_groups+=1
                walk(path+(key,))
                continue
            check(len(v_tok)>=2 and v_tok.startswith('"') and v_tok.endswith('"'),'depot record')
            if path==('appstate',):
                if key in required_fields or key in optional_fields:
                    check(key not in seen_root and re.fullmatch(r'\d+',v_tok[1:-1]),'field '+key)
                    new_val=required_fields[key] if key in required_fields else optional_fields[key]
                    seen_root.add(key)
                    expected_root_updates[key]=new_val
                    edits.append((v_start,v_end,f'"{new_val}"'))
                elif key=='singlefileupdatemode' and re.fullmatch(r'\d+',v_tok[1:-1]):
                    remove_single=True
                    line_start=text.rfind('\n',0,k_start)+1
                    line_end=text.find('\n',v_end)
                    end_pos=len(text) if line_end==-1 else line_end+1
                    if text[line_start:k_start].strip(' \t')=='' and text[v_end:end_pos].strip(' \t\r\n')=='':
                        edits.append((line_start,end_pos,''))
                    else:
                        edits.append((k_start,v_end,''))
            elif path in (('mounteddepots',),('appstate','mounteddepots')):
                check(key in target and v_tok[1:-1]==target[key]['oldId'],'Steam depot set changed')
                edits.append((v_start,v_end,f'"{target[key]["newId"]}"'))
            elif len(path)==3 and path[:2]==('appstate','installeddepots') and path[2] in target:
                depot_key=path[2]
                d=target[depot_key]
                val=v_tok[1:-1]
                if key=='manifest':
                    check(val==d['oldId'],'depot record')
                    depot_spans.append((depot_key,'manifest'))
                    edits.append((v_start,v_end,f'"{d["newId"]}"'))
                elif key=='size':
                    check(val==str(d['oldSize']),'depot record')
                    depot_spans.append((depot_key,'size'))
                    edits.append((v_start,v_end,f'"{d["newSize"]}"'))
                found_depots.add(depot_key)
    walk(())
    check(found_groups==1 and found_depots==set(target),'depot record')
    check(len(depot_spans)==2*len(target) and len(set(depot_spans))==2*len(target),'depot record')
    for key in required_fields:
        check(key in seen_root,'field '+key)
    edits.sort(key=lambda x:x[0])
    for prev,cur in zip(edits,edits[1:]):
        check(prev[1]<=cur[0],'depot record')
    for start,end,repl in reversed(edits):
        text=text[:start]+repl+text[end:]
    return text,expected_root_updates,remove_single

def newacf(meta,raw):
    import copy
    inspect_old(meta,raw)
    has_bom=raw.startswith(b'\xef\xbb\xbf')
    before_tree=acf_fields(raw)
    text,root_updates,remove_single=_rewrite_acf(raw.decode('utf-8-sig'),meta)
    encoded=(b'\xef\xbb\xbf' if has_bom else b'')+text.encode('utf-8')
    after_tree=acf_fields(encoded)
    expected_tree=copy.deepcopy(before_tree)
    expected_app=expected_tree['appstate']
    expected_app.update(root_updates)
    if remove_single:expected_app.pop('singlefileupdatemode',None)
    expected_depots=expected_app['installeddepots']
    for d in meta['depots']:
        for container in (expected_app,expected_tree):
            mounted=container.get('mounteddepots',{})
            if str(d['depot']) in mounted:mounted[str(d['depot'])]=d['newId']
        row=expected_depots[str(d['depot'])]
        row['manifest']=d['newId']
        row['size']=str(d['newSize'])
    check(after_tree==expected_tree,'depot record')
    return encoded
def manifest(meta,direction):
    return vault/(f'appmanifest_{APP_ID}.'+direction+'.acf')
def staging_root(meta):
    return acf.parent.parent/('ArkPatch-staging-'+APP_ID+'-'+meta['target'])
def resolve_parked_path(rel):
    check(isinstance(rel,str) and rel and not Path(rel).is_absolute(),'staging root')
    parts=Path(rel).parts
    check(parts and all(part not in ('','.','..') for part in parts),'staging root')
    base=acf.parent.parent
    cur=base
    for part in parts:
        cur=cur/part
        check(cur.is_relative_to(base) and not cur.is_symlink() and not cur.is_junction(),'staging root')
    check(cur.resolve()==cur,'staging root')
    return cur
def check_staging_ready(meta,back,ready,validated=None):
    folder=acf.parent/'downloading'
    legacy=staging_root(meta)
    check(folder.resolve()==folder and not folder.is_symlink() and not folder.is_junction(),'staging root')
    if os.path.lexists(legacy):
        check(legacy.is_dir() and not legacy.is_symlink() and not legacy.is_junction() and legacy.resolve()==legacy,'staging root')
    if not back:
        for d in meta['depots']:
            name='depot_{}_{}_{}.delta'.format(d['depot'],d['oldId'],d['newId'])
            f=folder/name
            if os.path.lexists(f):
                check(f.is_file() and not f.is_symlink() and f.resolve()==f and f.stat().st_nlink==1,'staging conflict')
        sub=folder/APP_ID
        if os.path.lexists(sub):
            check(sub.is_dir() and not sub.is_symlink() and not sub.is_junction() and not list(sub.iterdir()),'Steam has staged other data')
    else:
        if validated and isinstance(validated.get('parked_files'),dict):
            pairs=[(name,resolve_parked_path(rel)) for name,rel in validated['parked_files'].items()]
            sub_src=resolve_parked_path(validated['parked_sub']) if validated.get('parked_sub') else None
        else:
            pairs=[(name,legacy/name) for name in ('depot_{}_{}_{}.delta'.format(d['depot'],d['oldId'],d['newId']) for d in meta['depots'])]
            sub_src=legacy/APP_ID
        for name,q in pairs:
            if os.path.lexists(q):
                check(q.is_file() and not q.is_symlink() and q.resolve()==q and not os.path.lexists(folder/name),'staging conflict')
        if sub_src is not None and os.path.lexists(sub_src) and not os.path.lexists(folder/APP_ID):
            check(sub_src.is_dir() and not sub_src.is_symlink() and not sub_src.is_junction(),'staging conflict')
def park(meta,back,ready=None,marker=None,validated=None):
    folder=acf.parent/'downloading'
    legacy=staging_root(meta)
    check(folder.resolve()==folder and not folder.is_symlink() and not folder.is_junction(),'staging root')
    if os.path.lexists(legacy):
        check(legacy.is_dir() and not legacy.is_symlink() and not legacy.is_junction() and legacy.resolve()==legacy,'staging root')
    if not back:
        has_plan=ready is not None and isinstance(ready.get('parked_files'),dict)
        if not has_plan:
            deltas=['depot_{}_{}_{}.delta'.format(d['depot'],d['oldId'],d['newId']) for d in meta['depots']]
            to_move=[name for name in deltas if (folder/name).exists()]
            sub=folder/APP_ID
            move_sub=sub.is_dir()
            if move_sub:
                check(not sub.is_symlink() and not sub.is_junction() and not list(sub.iterdir()),'Steam has staged other data')
            if not to_move and not move_sub:
                if ready is not None:
                    ready['parked_dir']=None
                    ready['parked_files']={}
                    ready['parked_sub']=None
                    if marker is not None:statefile(marker,ready)
                return
            if all(not os.path.lexists(legacy/name) for name in to_move) and (not move_sub or not os.path.lexists(legacy/APP_ID)):
                dest=legacy
            else:
                base_tag='job-'+(index_hash[:12] if index_hash else 'tx')
                cand=legacy/base_tag
                seq=1
                while os.path.lexists(cand):
                    if (cand.is_dir() and not cand.is_symlink() and not cand.is_junction()
                            and all(not os.path.lexists(cand/name) for name in to_move)
                            and (not move_sub or not os.path.lexists(cand/APP_ID))):
                        break
                    cand=legacy/f'{base_tag}-{seq}'
                    seq+=1
                dest=cand
            dest.mkdir(parents=True,exist_ok=True)
            check(dest.resolve()==dest and not dest.is_symlink() and not dest.is_junction(),'staging root')
            planned_files={name:str((dest/name).relative_to(acf.parent.parent)) for name in to_move}
            planned_sub=str((dest/APP_ID).relative_to(acf.parent.parent)) if move_sub else None
            if ready is not None:
                ready['parked_dir']=str(dest.relative_to(acf.parent.parent))
                ready['parked_files']=planned_files
                ready['parked_sub']=planned_sub
                if marker is not None:statefile(marker,ready)
        else:
            planned_files=ready['parked_files']
            planned_sub=ready.get('parked_sub')
            if ready.get('parked_dir'):
                dest=resolve_parked_path(ready['parked_dir'])
                dest.mkdir(parents=True,exist_ok=True)
                check(dest.resolve()==dest and not dest.is_symlink() and not dest.is_junction(),'staging root')
        for name,rel in planned_files.items():
            f,q=folder/name,resolve_parked_path(rel)
            if os.path.lexists(f):
                check(not os.path.lexists(q) and f.is_file() and not f.is_symlink() and f.resolve()==f,'staging conflict')
                f.rename(q)
            else:
                check(q.is_file() and not q.is_symlink() and q.resolve()==q,'staging conflict')
        if planned_sub:
            sub,q_sub=folder/APP_ID,resolve_parked_path(planned_sub)
            if os.path.lexists(sub):
                check(sub.is_dir() and not sub.is_symlink() and not sub.is_junction() and not list(sub.iterdir()),'Steam has staged other data')
                check(not os.path.lexists(q_sub),'staging conflict')
                sub.rename(q_sub)
            else:
                check(q_sub.is_dir() and not q_sub.is_symlink() and not q_sub.is_junction(),'staging conflict')
        return
    if validated is not None and isinstance(validated.get('parked_files'),dict):
        for name,rel in validated['parked_files'].items():
            q=resolve_parked_path(rel)
            dst=folder/name
            if os.path.lexists(q):
                check(not os.path.lexists(dst) and q.is_file() and not q.is_symlink() and q.resolve()==q,'staging conflict')
                q.rename(dst)
        if validated.get('parked_sub'):
            q_sub=resolve_parked_path(validated['parked_sub'])
            dst_sub=folder/APP_ID
            if os.path.lexists(q_sub) and not os.path.lexists(dst_sub):
                check(q_sub.is_dir() and not q_sub.is_symlink() and not q_sub.is_junction(),'staging conflict')
                q_sub.rename(dst_sub)
        if validated.get('parked_dir'):
            pdir=resolve_parked_path(validated['parked_dir'])
            if pdir!=legacy and pdir.is_dir() and not any(pdir.iterdir()):pdir.rmdir()
    else:
        for d in meta['depots']:
            name='depot_{}_{}_{}.delta'.format(d['depot'],d['oldId'],d['newId'])
            q,f=legacy/name,folder/name
            if q.exists():
                check(not os.path.lexists(f) and not q.is_symlink(),'staging conflict')
                q.rename(f)
        sub=folder/APP_ID
        if not sub.exists() and (legacy/APP_ID).exists():(legacy/APP_ID).rename(sub)
def finish_interrupted_commit(meta,back=False):
    # Both directions have a gap between replacing the ACF and saving completion.
    # Only attest an already committed result. Never rewrite Steam's live metadata.
    directory=vault/('undo' if back else 'write')
    marker=directory/'transaction.json'
    final=manifest(meta,'original' if back else 'patched')
    if not marker.is_file() or not final.is_file() or not acf.is_file():return False
    raw=acf.read_bytes()
    if not same_commit(raw,final.read_bytes()):return False
    initial=manifest(meta,'original').read_bytes()
    inspect_old(meta,initial)
    check(same_commit(manifest(meta,'patched').read_bytes(),newacf(meta,initial)),'Steam state changed: committed manifest')
    ready=state(marker,{})
    check(ready.get('index')==index_hash and ready.get('active') is None and not ready.get('repairing')
          and set(ready.get('files',{}))=={row['name'] for row in meta['files']},'Incomplete commit')
    for row in meta['files']:
        target=load(row)['old' if back else 'target']
        actual=statinfo(root/row['name'])
        check(actual==ready['files'][row['name']] and (actual is None)==bool(target.get('absent'))
              and (not actual or actual[0]==target['size']),'File changed after verification')
    quiet()
    check(acf.read_bytes()==raw,'Steam state changed')
    statefile(directory/'complete.json',ready)
    return True


def check_active(path,p,previous,log,back):
    # Before the per-file log exists, no bytes may have changed. Once it
    # exists we can have a partially extended file or a completed truncation.
    current=statinfo(path)
    if not log.exists():
        check(current==previous,'file changed: '+p['name'])
    elif not (p['old'].get('absent') or p['target'].get('absent')):
        size=p['old' if back else 'target']['size']
        check(previous and current and current[2]==previous[2] and
              (current[0]==size or previous[0]<=current[0]<=max(previous[0],size)),
              'file changed: '+p['name'])
    # change_presence validates its own operation, staging ID and rename result.

def check_disk_path_conflicts(order,back,ready):
    for row in order:
        name=row['name']
        if name in ready['files'] or ready['active']==name:continue
        p=load(row,allow_missing=True)
        target=p['old' if back else 'target']
        if target.get('absent'):continue
        cur=root
        for part in Path(name).parts[:-1]:
            cur=cur/part
            if os.path.lexists(cur):
                check(cur.is_dir() and not cur.is_symlink() and not cur.is_junction(),
                      f'暂不支持文件与目录同名切换：{cur.relative_to(root)} 与 {name}，请交由 Steam 更新。')

def run(back=False,*,repair_id=None):
    meta=audit();quiet()
    import settings as cfg
    peer=cfg.peer_interrupted()
    if peer:
        check(False,'检测到方舟专版有未完成的写入或回滚，或备份盘不可用/记录异常，请保持 Steam 和游戏关闭，检查或使用原来的方舟专版恢复。')
    if back:
        check((vault/'write'/'complete.json').is_file(),'Resume interrupted forward patch before rolling back')
    else:
        check(not (vault/'undo'/'transaction.json').exists(),'任务已经进入回滚。')
    if finish_interrupted_commit(meta,back):return
    directory=vault/('undo' if back else 'write')
    directory.mkdir(exist_ok=True)
    marker=directory/'transaction.json'
    check(not (directory/'complete.json').exists(),'该任务已完成，安装记录发生变化，请重新检查。')
    raw=acf.read_bytes()
    initial=manifest(meta,'original')
    if not back:
        inspect_old(meta,raw)
        nextacf=newacf(meta,raw)
        validated=state(workspace/'old-verified.json',{})
        check(validated.get('index')==index_hash,'verify current build first')
    else:
        check(same_commit(raw,manifest(meta,'patched').read_bytes()),'Steam state changed since patch')
        validated=state(vault/'write'/'complete.json',{})
        check(validated.get('index')==index_hash and not validated.get('active'),'wrong job')
        nextacf=initial.read_bytes()
        inspect_old(meta,nextacf)
        check(same_commit(raw,newacf(meta,nextacf)),'Steam state changed since patch')
    order=sorted(meta['files'],key=lambda f:0 if f['name'].endswith('.ucas') else 2 if f['name'].endswith('.exe') else 1)
    ready=state(marker,{'index':index_hash,'files':{},'active':None})
    check(ready['index']==index_hash,'wrong job')
    check_path_hierarchy(row['name'] for row in order)
    check_disk_path_conflicts(order,back,ready)
    def precheck():
        quiet()
        events.checkpoint()
        check(not (Path(__file__).resolve().parent/'pause').exists(),'已暂停，保留恢复数据，再次运行以继续')
        check(raw==acf.read_bytes(),'Steam state changed')
    for row in order:
        name=row['name']
        p=load(row)
        previous=ready.get('repaired',{}).get(name,validated['files'][name])
        if ready['active']==name:
            check_active(root/name,p,previous,directory/row['filename'],back)
            continue
        if not back and ready.get('repairing') and ready['repairing'][0]==name:continue
        check(statinfo(root/name)==ready['files'].get(name,previous),'file changed: '+name)
    # Recompute free space just before writing, also after a long pause.
    growth=protection=0
    for row in order:
        if row['name'] in ready['files']:continue
        p=load(row)
        target=p['old' if back else 'target']
        existing=statinfo(root/row['name'])
        current=existing[0] if existing else 0
        if not existing and ready['active']==row['name']:
            log=state(directory/row['filename'],{})
            if re.fullmatch('[a-f0-9]{32}',log.get('token','')):
                part=(root/row['name']).parent/('.arkpatch-'+log['token']+'.part')
                item=statinfo(part)
                if item and item[2]==log.get('inode'):current=item[0]
        growth+=max(0,target['size']-current)
        data,_,_,keep=layout(p,back)
        for i in keep:
            if not scratch_name(directory/'overlap',data[i][2]).is_file():protection+=data[i][1]
    if root.drive.lower()==vault.drive.lower():
        check(shutil.disk_usage(root).free>growth+protection+2*1024**3,'low space')
    else:
        check(shutil.disk_usage(vault).free>protection+2*1024**3 and shutil.disk_usage(root).free>growth+2*1024**3,'low space')
    from preflight import check_cache
    check(check_cache(order,back),'missing content')
    check_staging_ready(meta,back,ready,validated if back else None)
    if not back:
        import repair
        repair.protect_transaction(meta,validated,ready,marker.exists(),repair_id)
        precheck()
        if marker.exists():check(same_commit(raw,initial.read_bytes()),'Steam state changed since pause')
        else:
            # A retry before the first mutation may have a refreshed ACF.
            durable(initial,raw)
            statefile(marker,ready)
        repair.apply(meta,validated,ready,marker,precheck)
    for row in order:
        name=row['name'];file=root/name
        if name in ready['files']:continue
        check(ready['active'] in [None,name],'restart cursor mismatch')
        if not ready['active']:
            check(statinfo(file)==validated['files'][name],'unverified file: '+name)
        p=load(row)
        precheck()
        events.progress('准备写入',f"第 {len(ready['files'])+1} / {len(order)} 个文件   ·   {file.name}",len(ready['files']),len(order),force=True)
        print('start',len(ready['files'])+1,'/',len(order),name,flush=True)
        check_active(file,p,validated['files'][name],directory/row['filename'],back)
        ready['active']=name;statefile(marker,ready)
        depot=p['depot']
        def fetch(h):
            return (vault/f'old-{depot}'/f'{h}.bin' if back else cache/f'{depot}-{h}.bin').read_bytes()
        def alt_fetch(h):
            return (cache/f'{depot}-{h}.bin' if back else vault/f'old-{depot}'/f'{h}.bin').read_bytes()
        if p['old'].get('absent') or p['target'].get('absent'):
            change_presence(file,p,back,directory/row['filename'],fetch,precheck,validated['files'][name])
        else:
            patch_one(file,p,back,directory/row['filename'],directory/'overlap',fetch,guard=precheck,prior=validated['files'][name],alt_fetch=alt_fetch)
        actual=statinfo(file)
        check((actual is None)==bool(p['old' if back else 'target'].get('absent')),'file changed '+name)
        print('readback OK',name,flush=True)
        ready['active']=None;ready['files'][name]=actual;statefile(marker,ready)
    precheck()
    for name,s in ready['files'].items():check(statinfo(root/name)==s,'file changed '+name)
    check(len(ready['files'])==len(order),'file count')
    events.progress('提交版本记录','所有文件已通过回读校验',len(order),len(order),force=True,can_pause=False)
    if not back:durable(manifest(meta,'patched'),nextacf)
    park(meta,back,ready=ready,marker=marker,validated=validated if back else None);precheck()
    durable(acf,nextacf)
    check(acf.read_bytes()==nextacf,'manifest readback')
    statefile(directory/'complete.json',ready)
    print('SUCCESS: verified',len(order),'files, build',meta['build'] if back else meta['target'],flush=True)
if __name__=='__main__':
    check(len(sys.argv)==2 and sys.argv[1] in ['apply','rollback'],'select apply or rollback')
    run(sys.argv[1]=='rollback')
