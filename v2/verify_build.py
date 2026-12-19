"""Verify installed content before the first write, or diagnose one reported file."""
from preflight import *
import time,sys
from events import progress

class VerificationError(RuntimeError):
    def __init__(self,code,name,expected=None,actual=None,offset=None):
        self.code,self.name,self.offset=code,name,offset
        self.expected,self.actual=expected,actual
        reason={'hash':'整文件与旧版清单不符','size':'文件大小与旧版不符',
                'changed':'校验期间文件被改动','unexpected':'新增位置已有同名文件',
                'missing':'缺少旧版文件','target':'文件已是目标版本，安装记录仍为旧版',
                'chunk':f'数据块与旧版不符，起始字节 {offset}'}[code]
        advice={'changed':'请关闭占用文件的程序，再复查该文件。',
                'unexpected':'请先独立备份并核对同名文件，勿直接删除。',
                'target':'请在 Steam 中核对安装状态，不要手动改版本号。'}.get(
                code,'请先还原同一版本的原文件，或备份存档后用 Steam 验证游戏文件完整性。Steam 可能启动更新并需要额外空间。')
        super().__init__(f'{reason}\n{name}\n\n尚未写入游戏。{advice}\n补丁缓存已保留，开关 Steam 无法修复文件内容。')

def statinfo(f):
    if not os.path.lexists(f):return None
    check(f.is_file() and not f.is_symlink() and f.resolve()==f,'path '+str(f))
    s=f.stat()
    check(s.st_nlink==1,'linked file '+str(f))
    return [s.st_size,s.st_mtime_ns,s.st_ino]

def _blocks(stream,record,name,diagnose):
    # On a targeted recheck, stop at the first failing chunk. A full hash
    # remains mandatory even if every individual chunk matched.
    if diagnose:
        for offset,size,expected in record['chunks']:
            if stream.tell()!=offset:break
            check(0<size<=64*1024**2,'无效的数据块长度')
            block=stream.read(size)
            actual=hashlib.sha1(block).hexdigest()
            if len(block)!=size or actual!=expected:
                raise VerificationError('chunk',name,expected,actual,offset)
            yield block
    while block:=stream.read(4*1024**2):
        yield block

def verify(which='old', *, only=None):
    meta=audit()
    result={'index':index_hash,'files':{}}
    started=last=time.monotonic()
    done=0
    rows=meta['files'] if only is None else [r for r in meta['files'] if r['name']==only]
    check(rows and (only is None or len(rows)==1),'校验文件不属于当前方案。')
    def length(row):return (statinfo(root/row['name']) or [0])[0]
    total=sum(map(length,rows))
    stage='校验旧版' if only is None else '复查问题文件'
    for row in sorted(rows,key=length,reverse=True):
        name=row['name']
        p=load(row,allow_missing=True);r=p[which];file=root/name;before=statinfo(file)
        if r.get('absent'):
            if before is not None:raise VerificationError('unexpected',name)
            result['files'][name]=None
            continue
        if before is None:raise VerificationError('missing',name)
        if before[0]!=r['size']:raise VerificationError('size',name,r['size'],before[0])
        digest=hashlib.sha1()
        progress(stage,file.name,done,total,force=True)
        with open(file,'rb',buffering=0) as h:
            for block in _blocks(h,r,name,only is not None):
                digest.update(block)
                done+=len(block)
                now=time.monotonic()
                progress(stage,file.name,done,total,done/max(.1,now-started))
                if now-last>25:
                    print('read',round(done/1024**3,2),'GiB',round(done/1024**2/(now-started),1),'MiB/s',flush=True)
                    last=now
        if statinfo(file)!=before:raise VerificationError('changed',name)
        actual=digest.hexdigest()
        if actual!=r['sha']:
            code='target' if which=='old' and actual==p['target']['sha'] else 'hash'
            raise VerificationError(code,name,r['sha'],actual)
        print('verified',which,file.name,flush=True)
        result['files'][name]=before
    if only is not None:return
    from offline_engine import statefile
    statefile(workspace/f'{which}-verified.json',result)
    print('all files verified, elapsed',round(time.monotonic()-started,1),flush=True)
if __name__=='__main__':verify(*sys.argv[1:])
