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


class Requests:
    """A request only claims an absent output. Persist intent before dispatch.
    Steam may finish after the worker exits, so never delete a partial result.
    """
    def __init__(self,meta):
        from offline_engine import state
        self.path=cache/'steam-requests.json'
        output_id(self.path)
        self.job=[meta['build'],meta['target'],str(out)]
        old=state(self.path,{})
        self.pending=old['pending'] if old.get('job')==self.job else {}

    def save(self):
        from offline_engine import statefile
        output_id(self.path)
        statefile(self.path,dict(job=self.job,pending=self.pending))

    def observe(self,src):
        if src.name in self.pending and self.pending[src.name] is None:
            inode=output_id(src)
            if inode is not None:
                self.pending[src.name]=inode
                return True
        return False

    def reserve(self,src,n,h):
        from offline_engine import ordered_handle
        inode=output_id(src)
        if inode is not None:
            check(src.name in self.pending and self.pending[src.name] in (None,inode),
                  'Steam 的原有同名数据块校验失败，请先核对 '+src.name)
            # Windows denies this handle while another process is writing.
            # If the first worker died before observing an ID, retain the
            # bytes under a unique name too. Never replace an existing file.
            try:
                with ordered_handle(src):
                    check(output_id(src)==inode,'Steam 数据块已更换，请重新检查。')
                    if valid(src,n,h):return False
                    before=src.stat()
                after=src.stat()
                check(output_id(src)==inode and (before.st_size,before.st_mtime_ns)==(after.st_size,after.st_mtime_ns),
                      'Steam 正在写入数据块，请稍后继续。')
                src.rename(src.with_name('.arkpatch-'+os.urandom(16).hex()+'.partial'))
            except PermissionError as exc:
                raise RuntimeError('Steam 数据块仍被占用，请稍后继续。') from exc
        check(not os.path.lexists(src),'Steam 正在写入数据块，请稍后继续。')
        self.pending[src.name]=None
        return True


def transfer(meta,needed,*,repair=False):
    stage='下载旧版修复块' if repair else '下载补丁'
    cache.mkdir(exist_ok=True)
    todo={}
    check(cache.resolve()==cache,'缓存路径指向其他目录')
    for ix,(f,(size,h)) in enumerate(needed.items()):
        if ix%16==0:progress('检查下载缓存',f'已检查 {ix} / {len(needed)} 块',ix,len(needed))
        check(f.resolve()==f and not f.is_symlink() and (not f.exists() or f.stat().st_nlink==1),'缓存文件路径异常')
        if valid(f,size,h):continue
        depot=f.name.split('-')[0]
        check(depot in {str(d['depot']) for d in meta['depots']} and re.fullmatch('[a-f0-9]{40}',h),'unknown block')
        src=out/f'{APP_ID}_{depot}_{h}.chunk'
        check(src.resolve()==src and not src.is_symlink() and (not src.exists() or src.stat().st_nlink==1),'Steam 返回路径异常')
        todo[src]=(f,depot,h,size)
    total=len(needed)
    print('Steam blocks',total,'pending',len(todo),'cache bytes',sum(x[0] for x in needed.values()),flush=True)
    amount=sum(x[3] for x in todo.values())
    check(shutil.disk_usage(cache).free>amount+2**31,'low cache space')
    if out.drive.lower()!=cache.drive.lower():
        check(shutil.disk_usage(out.anchor).free>amount+2**31,'Steam 所在磁盘空间不足，已保留缓存。')
    started=last=time.monotonic()
    finished=0
    progress(stage,f'已缓存 {total-len(todo)} / {total} 块',0,amount,force=True)
    requests=Requests(meta)
    previously={p for p in todo if p.exists()}
    for attempt in range(4):
        pending=list(todo);active={}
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
                    inode=output_id(src)
                    owned=inode is not None and requests.pending.get(src.name)==inode and src not in previously
                    try:
                        if not owned or src.drive.lower()!=f.drive.lower():
                            from offline_engine import durable
                            durable(f,src.read_bytes())
                        else:os.replace(src,f)
                    except PermissionError:
                        if now-active[src]>42:del active[src]
                        continue
                    check(valid(f,n,h),'缓存文件核对失败')
                    requests.pending.pop(src.name,None)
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
                    if not valid(src,n,h) and requests.reserve(src,n,h):
                        previously.discard(src)
                        batch.append((depot,h))
                del pending[:9]
                if batch:
                    requests.save()
                    dispatch(batch)
            if now-last>12:
                print('verified',total-len(todo),'/',total,'elapsed',int(now-started),'s',flush=True);last=now
            time.sleep(.2)
        if not todo:break
        print('retry',len(todo),'missing blocks',flush=True)
    if previously or amount:requests.save()
    print('verified',total-len(todo),'/',total,'elapsed',int(time.monotonic()-started),'s',flush=True)
    if todo and repair:
        raise RuntimeError(f'Steam 未能提供 {len(todo)} 个旧版数据块。旧块可能已下架，或客户端暂时无法下载。尚未写入游戏，已保留通过校验的块。请检查网络和登录状态，再点「扫描修复」。')
    check(not todo,f'还有 {len(todo)} 个数据块下载失败，已保留校验通过的块。请检查 Steam 登录和网络后继续。')
    progress('下载完成',f'{total:,} 个数据块已就绪',amount,amount,force=True)
if __name__=='__main__':main()
