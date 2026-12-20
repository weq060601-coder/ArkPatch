"""Use the existing signed-in Steam client as the only network transport."""
import os,sys,subprocess,time,hashlib,shutil,re
from pathlib import Path
from events import progress,checkpoint
from preflight import audit,load,unique,cache,check,acf
from settings import steam, APP_ID, client_apps
from steam_manifest import require_public
out=client_apps/'content'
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
                if valid(src,n,h):return False
                before=stamp(src)
                if known:digest=hashlib.file_digest(handle,'sha256').hexdigest()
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

    def verified(self,src):
        # Caller has read back and validated the matching cache block.
        self.pending.pop(src.name,None)
        self.intents.pop(src.name,None)
        self.issued.discard(src.name)
        self.deferred.extend(self.collect(self.partials.pop(src.name,[])))

    @staticmethod
    def collect(entries):
        # Only already-verified blocks enter the deferred collection list.
        # A subsequent job can finish cleanup after a transient sharing error.
        retained=[]
        for name,identity,digest in entries:
            if not re.fullmatch(r'\.arkpatch-[a-f0-9]{32}\.partial',name):continue
            if not discard_verified(out/name,identity,digest):retained.append([name,identity,digest])
        return retained


def same_volume(source,destination):
    return source.drive.casefold()==destination.drive.casefold()


def reserve_space(amount):
    check(shutil.disk_usage(cache).free>amount+2**31,'low cache space')
    if not same_volume(out,cache):
        check(shutil.disk_usage(out.anchor).free>amount+2**31,'Steam 所在磁盘空间不足，已保留缓存。')


def transfer(meta,needed,*,repair=False):
    stage='下载旧版修复块' if repair else '下载补丁'
    cache.mkdir(exist_ok=True)
    todo={}
    check(cache.resolve()==cache,'缓存路径指向其他目录')
    requests=Requests(meta)
    recovered=False
    for ix,(f,(size,h)) in enumerate(needed.items()):
        if ix%16==0:progress('检查下载缓存',f'已检查 {ix} / {len(needed)} 块',ix,len(needed))
        check(f.resolve()==f and not f.is_symlink() and (not f.exists() or f.stat().st_nlink==1),'缓存文件路径异常')
        depot=f.name.split('-')[0]
        check(depot in {str(d['depot']) for d in meta['depots']} and re.fullmatch('[a-f0-9]{40}',h),'unknown block')
        src=out/f'{APP_ID}_{depot}_{h}.chunk'
        check(f==cache/f'{depot}-{h}.bin','缓存块与请求不匹配')
        if valid(f,size,h):
            if src.name in requests.partials or src.name in requests.pending:
                requests.verified(src)
                recovered=True
            continue
        try:output_id(src)
        except (PermissionError,FileNotFoundError):pass
        todo[src]=(f,depot,h,size)
    if recovered:requests.save()
    total=len(needed)
    print('Steam blocks',total,'pending',len(todo),'cache bytes',sum(x[0] for x in needed.values()),flush=True)
    amount=sum(x[3] for x in todo.values())
    started=last=time.monotonic()
    finished=0
    progress(stage,f'已缓存 {total-len(todo)} / {total} 块',0,amount,force=True)
    busy=set()
    for attempt in range(4):
        # Quarantined bytes still consume space on retries. Recheck the
        # remaining requirement before sending another round to Steam.
        reserve_space(sum(item[3] for item in todo.values()))
        pending=list(todo);active={}
        busy.clear()
        while pending or active:
            changed=False
            for src in active:changed=requests.observe(src) or changed
            if changed:requests.save()
            checkpoint()
            now=time.monotonic()
            progress(stage,f'已校验 {total-len(todo):,} / {total:,} 块   ·   第 {attempt+1} 轮',finished,amount,finished/max(.1,now-started))
            for src in list(active):
                f,depot,h,n=todo[src]
                if valid(src,n,h):
                    try:
                        inode=output_id(src)
                        owned=bool(inode) and requests.pending.get(src.name)==inode and src.name in requests.issued
                        if not owned or not same_volume(src,f):
                            from offline_engine import durable
                            identity=stamp(src)
                            data=src.read_bytes()
                            if len(data)!=n or hashlib.sha1(data).hexdigest()!=h:raise OutputBusy()
                            durable(f,data)
                            check(valid(f,n,h),'缓存文件核对失败')
                            if owned and identity[1]==inode:
                                discard_verified(src,identity,hashlib.sha256(data).hexdigest())
                        else:
                            os.replace(src,f)
                            check(valid(f,n,h),'缓存文件核对失败')
                    except (PermissionError,FileNotFoundError,OutputBusy):
                        busy.add(src)
                        if now-active[src]>42:del active[src]
                        continue
                    requests.verified(src)
                    finished+=n
                    del active[src];del todo[src]
                elif now-active[src]>42:del active[src]
            if pending and len(active)<=7:
                check(proc(),'Steam has exited')
                cur=acf.read_text(encoding='utf-8-sig')
                require_public(cur)
                check(all(re.search(r'"'+k+r'"\s+"'+str(v)+r'"',cur) for k,v in [('appid',APP_ID),('buildid',meta['build']),('TargetBuildID',meta['target']),('BytesStaged',0),('BytesDownloaded',0)]),'Steam state changed')
                batch=[]
                for src in pending[:9]:
                    f,depot,h,n=todo[src]
                    active[src]=now
                    try:
                        if not valid(src,n,h) and requests.reserve(src,n,h):
                            batch.append((depot,h))
                    except (PermissionError,FileNotFoundError,OutputBusy):
                        # Keep polling this output, and send the rest of the batch.
                        busy.add(src)
                del pending[:9]
                if batch:
                    requests.save()
                    dispatch(batch)
            if now-last>12:
                print('verified',total-len(todo),'/',total,'elapsed',int(now-started),'s',flush=True);last=now
            time.sleep(.2)
        if not todo:break
        print('retry',len(todo),'missing blocks',flush=True)
    if amount:requests.save()
    print('verified',total-len(todo),'/',total,'elapsed',int(time.monotonic()-started),'s',flush=True)
    if busy.intersection(todo):
        raise RuntimeError('Steam 数据块仍被占用，已保留其他下载进度。请稍后继续。')
    if todo and repair:
        raise RuntimeError(f'Steam 未能提供 {len(todo)} 个旧版数据块。旧块可能已下架，或客户端暂时无法下载。尚未写入游戏，已保留通过校验的块。请检查网络和登录状态，再点「扫描修复」。')
    check(not todo,f'还有 {len(todo)} 个数据块下载失败，已保留校验通过的块。请检查 Steam 登录和网络后继续。')
    progress('下载完成',f'{total:,} 个数据块已就绪',amount,amount,force=True)
if __name__=='__main__':main()
