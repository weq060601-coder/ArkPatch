from preflight import *
import time,sys
from events import progress

class VerificationError(RuntimeError):
    def __init__(self, code, name, expected=None, actual=None):
        self.code=code
        self.name=name
        self.expected=expected
        self.actual=actual
        if code=='hash':
            message='旧版文件与 Steam 清单不符：'+name+'。未开始写入，请重新计算更新方案。'
        elif code=='size':
            message='旧版文件大小与 Steam 清单不符：'+name+'。未开始写入，请重新计算更新方案。'
        elif code=='changed':
            message='校验期间文件发生变化：'+name+'。未开始写入，请关闭占用它的程序后重新计算。'
        elif code=='unexpected':
            message='检测到不应存在的文件：'+name+'。未开始写入，请重新计算更新方案。'
        else:
            message='旧版文件校验失败：'+name
        super().__init__(message)
def statinfo(f):
    if not os.path.lexists(f):return None
    check(f.is_file() and not f.is_symlink() and f.resolve()==f,'path '+str(f))
    s=f.stat()
    check(s.st_nlink==1,'linked file '+str(f))
    return [s.st_size,s.st_mtime_ns,s.st_ino]
def verify(which='old'):
    meta=audit()
    result={'index':index_hash,'files':{}}
    started=last=time.monotonic()
    done=0
    def length(row):return (statinfo(root/row['name']) or [0])[0]
    total=sum(map(length,meta['files']))
    for row in sorted(meta['files'],key=length,reverse=True):
        p=load(row);r=p[which];file=root/p['name'];before=statinfo(file)
        if r.get('absent'):
            if before is not None:raise VerificationError('unexpected',row['name'])
            result['files'][row['name']]=None
            continue
        if before is None:raise VerificationError('size',row['name'],r['size'],None)
        if before[0]!=r['size']:raise VerificationError('size',row['name'],r['size'],before[0])
        digest=hashlib.sha1()
        with open(file,'rb',buffering=0) as h:
            while block:=h.read(4*1024**2):
                digest.update(block)
                done+=len(block)
                now=time.monotonic()
                progress('校验旧版',file.name,done,total,done/max(.1,now-started))
                if now-last>25 or (done==1024**3 and last==started):
                    print('read',round(done/1024**3,2),'GiB',round(done/1024**2/(now-started),1),'MiB/s',flush=True)
                    last=now
        if statinfo(file)!=before:raise VerificationError('changed',row['name'])
        actual=digest.hexdigest()
        if actual!=r['sha']:raise VerificationError('hash',row['name'],r['sha'],actual)
        print('verified',which,file.name,flush=True)
        result['files'][row['name']]=before
    from offline_engine import statefile
    statefile(workspace/f'{which}-verified.json',result)
    print('all files verified, elapsed',round(time.monotonic()-started,1),flush=True)
if __name__=='__main__':verify(*sys.argv[1:])
