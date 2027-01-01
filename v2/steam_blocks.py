"""Use the existing signed-in Steam client as the only network transport."""
import os,sys,subprocess,time,hashlib,shutil,re
from pathlib import Path
from collections import deque
from events import progress,checkpoint
from preflight import audit,load,unique,cache,check,acf
from settings import steam, APP_ID, client_apps
from steam_manifest import require_public, acf_fields, idle_update_flags, no_staging, read_steady_acf
out=client_apps/'content'
STEAM_STAGE_CAP = 512 * 2**20  # Cross-drive streaming keeps at most a small batch on Steam's volume.


def steam_stage_bytes(amount):
    return min(max(0, amount), STEAM_STAGE_CAP)
def steam_io():
    # The client's lifetime is independent of the UI and its pipes.
    return dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,env={k:v for k,v in os.environ.items() if k not in ('ARK_LOCAL_REQUEST','ARKPATCH_APPID')})
def dispatch(batch):
    # The running client raises its main window for a bare command line,
    # even with -silent. Put the empty Steam URL BEFORE all +commands.
    # With a trailing URL this client only executed the first download.
    if not batch:return
    args=[str(steam/'steam.exe'),'-ifrunning','-silent','-url','steam://']
    for depot,h in batch:
        check(re.fullmatch('[0-9]+',depot) and re.fullmatch('[a-f0-9]{40}',h),'invalid block request')
        args.extend(['+download_chunk',APP_ID,depot,h])
    si=subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow=subprocess.SW_HIDE
    subprocess.run(args,cwd=steam,timeout=25,check=True,startupinfo=si,**steam_io())

ELEVATED_STEAM_MSG = 'Steam 正以管理员权限运行，普通权限的 ArkPatch 无法向其发送下载或退出指令。请先彻底退出 Steam 后以普通权限重开（勿由加速器提权启动），或右键「以管理员身份运行」ArkPatch。'

def steam_pids():
    import csv
    cmd=[str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe'),'/FI','IMAGENAME eq steam.exe','/FO','CSV','/NH']
    try:
        out=subprocess.check_output(cmd,creationflags=subprocess.CREATE_NO_WINDOW).decode('oem',errors='replace')
    except (OSError,subprocess.SubprocessError):
        return []
    pids=[]
    for row in csv.reader(out.splitlines()):
        if len(row)>=2 and row[0].casefold()=='steam.exe' and row[1].isdigit():
            pids.append(int(row[1]))
    return pids

def _process_elevation(pid):
    import ctypes
    from ctypes import wintypes as w
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    advapi=ctypes.WinDLL('advapi32',use_last_error=True)
    kernel.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
    kernel.OpenProcess.restype=w.HANDLE
    kernel.CloseHandle.argtypes=[w.HANDLE]
    kernel.CloseHandle.restype=w.BOOL
    advapi.OpenProcessToken.argtypes=[w.HANDLE,w.DWORD,ctypes.POINTER(w.HANDLE)]
    advapi.OpenProcessToken.restype=w.BOOL
    advapi.GetTokenInformation.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD,ctypes.POINTER(w.DWORD)]
    advapi.GetTokenInformation.restype=w.BOOL
    hproc=kernel.OpenProcess(0x1000,False,pid)
    if not hproc:
        return None,ctypes.get_last_error()
    try:
        htok=w.HANDLE()
        if not advapi.OpenProcessToken(hproc,0x0008,ctypes.byref(htok)):
            return None,ctypes.get_last_error()
        try:
            elev=w.DWORD()
            ret=w.DWORD()
            if not advapi.GetTokenInformation(htok,20,ctypes.byref(elev),ctypes.sizeof(elev),ctypes.byref(ret)):
                return None,ctypes.get_last_error()
            return bool(elev.value),0
        finally:
            kernel.CloseHandle(htok)
    finally:
        kernel.CloseHandle(hproc)

def steam_elevated_mismatch():
    try:
        self_elev,self_err=_process_elevation(os.getpid())
        if self_elev is True:
            return False
        for pid in steam_pids():
            elev,err=_process_elevation(pid)
            if elev is True or err==5:
                return True
    except (OSError,AttributeError):
        return False
    return False

def proc():
    cmd=[str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe'),'/FI','IMAGENAME eq steam.exe','/FO','CSV','/NH']
    return b'"steam.exe"' in subprocess.check_output(cmd,creationflags=subprocess.CREATE_NO_WINDOW).lower()
def valid(f,size,h):
    try:return f.stat().st_size==size and hashlib.sha1(f.read_bytes()).hexdigest()==h
    except (FileNotFoundError,PermissionError):return False
def main():
    meta=audit()
    needed={}
    for row in meta['files']:needed.update(unique(load(row)))
    transfer(meta,needed)

def output_id(src):
    if not os.path.lexists(src):return None
    check(src.resolve()==src and not src.is_symlink() and src.is_file() and src.stat().st_nlink==1,
          'Steam 数据块路径异常')
    return src.stat().st_ino


class OutputBusy(Exception):
    """The client can finish a previous request while this batch proceeds."""


def stamp(path):
    s=path.stat()
    return [s.st_dev,s.st_ino,s.st_birthtime_ns,s.st_size,s.st_mtime_ns]


def discard_verified(path,identity,sha256):
    """Delete only the opened file we verified, never a later name replacement.
    Return False for busy handles so cleanup can be retried independently.
    """
    import ctypes,msvcrt
    from ctypes import wintypes as w
    try:
        if not os.path.lexists(path):return True
        if output_id(path)!=identity[1] or stamp(path)!=identity:return True
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        open_file=kernel.CreateFileW
        open_file.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
        open_file.restype=w.HANDLE
        # GENERIC_READ | DELETE, FILE_SHARE_READ, OPEN_EXISTING, OPEN_REPARSE_POINT
        handle=open_file(str(path),0x80010000,1,None,3,0x00200000,None)
        if handle==ctypes.c_void_p(-1).value:return False
        try:fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
        except OSError:
            kernel.CloseHandle(w.HANDLE(handle))
            raise
        with os.fdopen(fd,'rb') as source:
            if output_id(path)!=identity[1] or stamp(path)!=identity:return True
            if hashlib.file_digest(source,'sha256').hexdigest()!=sha256:return True
            disposition=kernel.SetFileInformationByHandle
            disposition.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD]
            disposition.restype=w.BOOL
            delete=ctypes.c_ubyte(1)
            return bool(disposition(handle,4,ctypes.byref(delete),ctypes.sizeof(delete)))
    except RuntimeError:return True  # No longer an ordinary single-link file.
    except OSError:return False


class Requests:
    """Steam outputs are shared by all jobs of one game and client.
    Only observed IDs can follow a block to another job. An unobserved
    intent is local to the original job and never authorizes deletion.
    """
    def __init__(self,meta):
        from offline_engine import state
        folder=cache.parent.parent
        self.scope=[APP_ID,str(out)]
        key=hashlib.sha256(os.path.normcase(str(out)).encode()).hexdigest()[:20]
        self.path=folder/f'steam-requests-{APP_ID}-{key}.json'
        output_id(self.path)
        self.job=[meta['build'],meta['target'],cache.parent.name]
        old=state(self.path,{})
        check(not old or old.get('scope')==self.scope,'Steam 请求记录与当前客户端不符。')
        self.pending=old.get('pending',{})
        self.intents=old.get('intents',{})
        self.partials=old.get('partials',{})
        self.deferred=old.get('deferred',[])
        self.issued=set()
        if not old:self.import_previous(folder)
        if self.deferred:
            self.deferred=self.collect(self.deferred)
            self.save()

    def import_previous(self,folder):
        # The previous release wrote one log per job. Migrate only matching
        # records for this app and Steam directory, without editing old logs.
        from offline_engine import state
        for job in folder.iterdir():
            match=re.fullmatch(r'(\d+)-(\d+)(?:-r[1-9]\d*)?',job.name)
            if not match:continue
            try:
                path=job/'patch-cache'/'steam-requests.json'
                if job.is_junction() or job.is_symlink() or output_id(path) is None:continue
                old=state(path,{})
                if not isinstance(old,dict) or old.get('job')!=[*match.groups(),str(out)]:continue
                if not isinstance(old.get('pending'),dict):continue
                for name,inode in old['pending'].items():
                    if not re.fullmatch(APP_ID+r'_\d+_[0-9a-f]{40}\.chunk',name):continue
                    if type(inode) is int and inode>0 and output_id(out/name)==inode:
                        self.pending[name]=inode
                    elif inode is None and [*match.groups(),job.name]==self.job and name not in self.pending:
                        self.pending[name]=None
                        self.intents[name]=self.job
            except (OSError,ValueError,RuntimeError):continue

    def save(self):
        from offline_engine import statefile
        output_id(self.path)
        statefile(self.path,dict(scope=self.scope,pending=self.pending,intents=self.intents,
                                 partials=self.partials,deferred=self.deferred))

    def observe(self,src):
        if src.name in self.issued and self.pending.get(src.name) is None:
            try:inode=output_id(src)
            except (PermissionError,FileNotFoundError):return False
            if inode:
                self.pending[src.name]=inode
                self.intents.pop(src.name,None)
                return True
        return False

    def reserve(self,src,n,h):
        from offline_engine import ordered_handle
        inode=output_id(src)
        if inode is not None:
            known=bool(inode) and self.pending.get(src.name)==inode
            uncertain=self.pending.get(src.name) is None and self.intents.get(src.name)==self.job
            check(known or uncertain,'Steam 的原有同名数据块校验失败，请先核对 '+src.name)
            with ordered_handle(src) as handle:
                check(output_id(src)==inode,'Steam 数据块已更换，请重新检查。')
                before=stamp(src)
                check_sha1=before[3]==n
                if check_sha1 or known:
                    s1=hashlib.sha1() if check_sha1 else None
                    s2=hashlib.sha256() if known else None
                    total_read=0
                    while chunk:=handle.read(1024*1024):
                        total_read+=len(chunk)
                        if s1:s1.update(chunk)
                        if s2:s2.update(chunk)
                    if s1 and total_read==n and s1.hexdigest()==h:return False
                    if s2:digest=s2.hexdigest()
            if stamp(src)!=before:raise OutputBusy()
            partial=src.with_name('.arkpatch-'+os.urandom(16).hex()+'.partial')
            if known:
                # Journal before rename. An interrupted retry can then recover
                # the association even if no second request was dispatched.
                self.partials.setdefault(src.name,[]).append([partial.name,before,digest])
                self.save()
            if output_id(src)!=inode or stamp(src)!=before:raise OutputBusy()
            src.rename(partial)
        if os.path.lexists(src):raise OutputBusy()
        self.pending[src.name]=None
        self.intents[src.name]=self.job
        self.issued.add(src.name)
        return True

    def verified(self,src,cleanup=None):
        # Caller has read back and validated the matching cache block.
        self.pending.pop(src.name,None)
        self.intents.pop(src.name,None)
        self.issued.discard(src.name)
        entries=self.partials.pop(src.name,[])
        if cleanup is not None:entries=[*entries,cleanup]
        retained=self.collect(entries)
        for item in retained:
            if item not in self.deferred:self.deferred.append(item)
        return bool(retained)

    @staticmethod
    def collect(entries):
        # Only already-verified blocks enter the deferred collection list.
        # A subsequent job can finish cleanup after a transient sharing error.
        retained=[]
        for name,identity,digest in entries:
            if not (re.fullmatch(r'\.arkpatch-[a-f0-9]{32}\.partial',name) or
                    re.fullmatch(APP_ID+r'_\d+_[a-f0-9]{40}\.chunk',name)):
                continue
            if not discard_verified(out/name,identity,digest):retained.append([name,identity,digest])
        return retained


def same_volume(source,destination):
    return source.drive.casefold()==destination.drive.casefold()


def reserve_space(amount):
    check(shutil.disk_usage(cache).free>amount+2**31,'low cache space')
    if not same_volume(out,cache):
        need_out=steam_stage_bytes(amount)
        free_out=shutil.disk_usage(out.anchor).free
        check(free_out>need_out+2**31,
              f'Steam 所在磁盘空间不足（需 {need_out/2**30:.2f} GiB + 2 GiB 余量，当前可用 {free_out/2**30:.2f} GiB），已保留缓存。')


def verify_cached(f,size,h):
    for attempt in range(8):
        try:
            data=f.read_bytes()
            check(len(data)==size and hashlib.sha1(data).hexdigest()==h,'缓存文件核对失败')
            return
        except PermissionError:
            if attempt==7:raise OutputBusy()
            time.sleep(.1)


def transfer(meta,needed,*,repair=False):
    stage='下载旧版修复块' if repair else '下载补丁'
    cache.mkdir(exist_ok=True)
    todo={}
    check(cache.resolve()==cache,'缓存路径指向其他目录')
    requests=Requests(meta)
    recovered=False
    precheck_done=False
    try:
        for ix,(f,(size,h)) in enumerate(needed.items()):
            if ix%16==0:progress('检查下载缓存',f'已检查 {ix} / {len(needed)} 块',ix,len(needed))
            check(f.resolve()==f and not f.is_symlink() and (not f.exists() or f.stat().st_nlink==1),'缓存文件路径异常')
            depot=f.name.split('-')[0]
            check(depot in {str(d['depot']) for d in meta['depots']} and re.fullmatch('[a-f0-9]{40}',h),'unknown block')
            src=out/f'{APP_ID}_{depot}_{h}.chunk'
            check(f==cache/f'{depot}-{h}.bin','缓存块与请求不匹配')
            if valid(f,size,h):
                if src.name in requests.partials or src.name in requests.pending:
                    cleanup=None
                    preserve_pending=False
                    if src.name in requests.pending:
                        try:
                            inode=output_id(src)
                            if inode and requests.pending.get(src.name)==inode:
                                identity=stamp(src)
                                if identity[3]==size:
                                    cached=f.read_bytes()
                                    if len(cached)==size and hashlib.sha1(cached).hexdigest()==h:
                                        cleanup=[src.name,identity,hashlib.sha256(cached).hexdigest()]
                        except (PermissionError,OutputBusy):
                            preserve_pending=True
                        except (FileNotFoundError,OSError,RuntimeError):
                            cleanup=None
                    if preserve_pending:
                        retained=requests.collect(requests.partials.pop(src.name,[]))
                        for item in retained:
                            if item not in requests.deferred:requests.deferred.append(item)
                        recovered=True
                        if retained:
                            requests.save()
                            recovered=False
                    else:
                        retained=requests.verified(src,cleanup=cleanup)
                        recovered=True
                        if retained:
                            requests.save()
                            recovered=False
                continue
            try:output_id(src)
            except (PermissionError,FileNotFoundError):pass
            todo[src]=(f,depot,h,size)
        precheck_done=True
    finally:
        if recovered:
            try:
                requests.save()
                recovered=False
            except OSError:
                if precheck_done:raise
    total=len(needed)
    print('Steam blocks',total,'pending',len(todo),'cache bytes',sum(x[0] for x in needed.values()),flush=True)
    amount=sum(x[3] for x in todo.values())
    started=last=time.monotonic()
    finished=0
    progress(stage,f'已缓存 {total-len(todo)} / {total} 块',0,amount,force=True)
    busy=set()
    cross_drive=not same_volume(out,cache)
    # A timed-out request can still arrive. Charge it until its block verifies,
    # including requests from the current plan that were pending on restart.
    reserved={src:item[3] for src,item in todo.items() if src.name in requests.pending}
    reserved_bytes=sum(reserved.values())
    dirty=False
    completed_loop=False
    def check_space():
        raw_amount=sum(item[3] for item in todo.values())
        free_cache=shutil.disk_usage(cache).free
        cross=not same_volume(out,cache)
        free_out=shutil.disk_usage(out.anchor).free if cross else free_cache
        if free_cache>raw_amount+2**31 and (not cross or free_out>steam_stage_bytes(raw_amount)+2**31):return
        reclaimable=0
        for src,(f,depot,h,n) in todo.items():
            if not same_volume(src,f):continue
            try:
                inode=output_id(src)
                if inode and requests.pending.get(src.name)==inode and valid(src,n,h):
                    reclaimable+=n
            except (PermissionError,FileNotFoundError,OSError,RuntimeError):
                continue
        amount_needed=raw_amount-reclaimable
        check(free_cache>amount_needed+2**31,'low cache space')
        if cross:
            need_out=steam_stage_bytes(amount_needed)
            check(free_out>need_out+2**31,
                  f'Steam 所在磁盘空间不足（需 {need_out/2**30:.2f} GiB + 2 GiB 余量，当前可用 {free_out/2**30:.2f} GiB），已保留缓存。')
    def check_steam_state():
        check(proc(),'Steam has exited')
        raw_acf=read_steady_acf(acf)
        require_public(raw_acf.decode('utf-8-sig'))
        tree=acf_fields(raw_acf)
        fields=tree['appstate']
        check(fields.get('appid')==APP_ID and fields.get('buildid')==str(meta['build'])
              and fields.get('targetbuildid')==str(meta['target']) and no_staging(tree)
              and idle_update_flags(fields.get('stateflags','')), 'Steam state changed')
    def ingest_ready(src,f,n,h):
        nonlocal dirty,finished,reserved_bytes
        if requests.observe(src):
            requests.save()
            dirty=False
        if not os.path.lexists(src):
            if valid(f,n,h):
                retained=requests.verified(src)
                dirty=True
                if retained:
                    requests.save()
                    dirty=False
                finished+=n
                active.pop(src,None)
                todo.pop(src,None)
                reserved_bytes-=reserved.pop(src,0)
                return True
            return False
        identity=stamp(src)
        if identity[3]!=n:return False
        data=src.read_bytes()
        if len(data)!=n or hashlib.sha1(data).hexdigest()!=h:return False
        inode=output_id(src)
        owned=bool(inode) and requests.pending.get(src.name)==inode
        cleanup=None
        if not owned or not same_volume(src,f):
            from offline_engine import durable
            if stamp(src)!=identity:raise OutputBusy()
            durable(f,data)
            verify_cached(f,n,h)
            if owned and identity[1]==inode:
                cleanup=[src.name,identity,hashlib.sha256(data).hexdigest()]
        else:
            if stamp(src)!=identity:raise OutputBusy()
            os.replace(src,f)
            verify_cached(f,n,h)
        retained=requests.verified(src,cleanup=cleanup)
        dirty=True
        if retained:
            requests.save()
            dirty=False
        finished+=n
        active.pop(src,None)
        todo.pop(src,None)
        reserved_bytes-=reserved.pop(src,0)
        return True
    try:
        for attempt in range(4):
            # Quarantined bytes still consume space on retries. Recheck the
            # remaining requirement before sending another round to Steam.
            check_space()
            pending=deque(sorted(todo,key=lambda src:src not in reserved));active={}
            busy.clear()
            while pending or active:
                changed=False
                for src in active:changed=requests.observe(src) or changed
                if changed:
                    requests.save()
                    dirty=False
                checkpoint()
                now=time.monotonic()
                detail=f'等待 Steam 下载并校验  {total-len(todo):,} / {total:,} 块'+(f'  ·  第 {attempt+1} 轮重试' if attempt else '')
                progress(stage,detail,finished,amount,finished/max(.1,now-started))
                for src in list(active):
                    f,depot,h,n=todo[src]
                    try:
                        ready=ingest_ready(src,f,n,h)
                    except (PermissionError,FileNotFoundError,OutputBusy):
                        busy.add(src)
                        ready=False
                    if not ready and now-active[src]>42:del active[src]
                if pending and len(active)<=7:
                    check_steam_state()
                    batch=[]
                    free=shutil.disk_usage(out.anchor if cross_drive else cache).free
                    blocked=''
                    for _ in range(min(9,len(pending))):
                        src=pending[0]
                        f,depot,h,n=todo[src]
                        try:
                            if ingest_ready(src,f,n,h):
                                pending.popleft()
                                continue
                            projected=reserved_bytes+(n if src not in reserved else 0)
                            if cross_drive and src not in reserved and projected>STEAM_STAGE_CAP:
                                blocked='Steam 仍有数据块未返回，已达到跨盘暂存上限。已保留缓存，请稍后继续。'
                                break
                            if free<=projected+2**31:
                                blocked=(f'{out.drive} Steam 暂存空间不足（需 {projected/2**30:.2f} GiB + 2 GiB 余量，'
                                         f'当前可用 {free/2**30:.2f} GiB）。已保留缓存，请释放该盘空间后继续。'
                                         if cross_drive else 'low cache space')
                                break
                            if requests.reserve(src,n,h):
                                batch.append((depot,h))
                                reserved_bytes=projected
                                reserved[src]=n
                        except (PermissionError,FileNotFoundError,OutputBusy):
                            # Keep polling this output, and send the rest of the batch.
                            busy.add(src)
                        active[src]=now
                        pending.popleft()
                    if batch:
                        check_steam_state()
                        requests.save()
                        dirty=False
                        dispatch(batch)
                    if blocked and not active:
                        raise RuntimeError(blocked)
                if now-last>12:
                    print('verified',total-len(todo),'/',total,'elapsed',int(now-started),'s',flush=True);last=now
                time.sleep(.2)
            if not todo:break
            print('retry',len(todo),'missing blocks',flush=True)
        completed_loop=True
    finally:
        if dirty:
            try:
                requests.save()
                dirty=False
            except OSError:
                if completed_loop:raise
    print('verified',total-len(todo),'/',total,'elapsed',int(time.monotonic()-started),'s',flush=True)
    if busy.intersection(todo):
        raise RuntimeError('Steam 数据块仍被占用，已保留其他下载进度。请稍后继续。')
    if todo and repair:
        raise RuntimeError(f'Steam 未能提供 {len(todo)} 个旧版数据块。旧块可能已下架，或客户端暂时无法下载。尚未写入游戏，已保留通过校验的块。请检查网络和登录状态，再点「扫描修复」。')
    check(not todo,f'还有 {len(todo)} 个数据块下载失败，已保留校验通过的块。请检查 Steam 登录和网络后继续。')
    progress('下载完成',f'{total:,} 个数据块已就绪',amount,amount,force=True)
if __name__=='__main__':main()
