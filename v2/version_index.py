"""Read Steam's v41 single file and v42 sharded public version indexes."""
import hashlib
import struct
import zlib
from settings import steam, APP_ID

HEADER = struct.Struct('<11I')
ENTRY_SIZE = 80

class CacheError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__({
            'missing': 'Steam 尚未生成版本缓存，请登录并等待同步。',
            'absent': '缓存中暂时没有该游戏或 DLC 的公开版本，请等待 Steam 同步。',
            'format': '暂不支持此 Steam 缓存格式，请导出诊断。',
            'invalid': 'Steam 版本缓存不完整或校验失败，请等待同步后重试。',
            'busy': '暂时无法读取 Steam 版本缓存，请稍后重试。',
        }[code])

def require(ok, code='invalid'):
    if not ok:
        raise CacheError(code)

def sources():
    base = steam / 'appcache'
    shards = sorted((base / 'appinfo').glob('appinfo_*.vdf'))
    if shards:
        return 'sharded', shards
    legacy = base / 'appinfo.vdf'
    return ('legacy', [legacy]) if legacy.is_file() else ('missing', [])

def _shard(path, app_id):
    with path.open('rb') as f:
        header = f.read(HEADER.size)
        magic, world, shard, count, n, table, nk, size, payload, crc, hcrc = HEADER.unpack(header)
        require(magic == 0x0756442A and world == 1, 'format')
        require(zlib.crc32(header[:40]) == hcrc and shard < count)
        require(path.stem.lower() == f'appinfo_{shard:02x}')
        # Some tables have extra data following the fixed-size records.
        require(n * ENTRY_SIZE <= table <= 64 * 1024**2 and nk <= size <= 64 * 1024**2)
        require(f.seek(0, 2) == HEADER.size + table + size + payload)
        f.seek(HEADER.size)
        records = f.read(table)
        require(len(records) == table)
        for i in range(n):
            app, pos, length = struct.unpack_from('<III', records, i * ENTRY_SIZE)
            if app != app_id:
                continue
            strings = f.read(size)
            require(zlib.crc32(strings, zlib.crc32(records)) == crc)
            keys = strings.split(b'\0')
            require(len(keys) == nk + 1 and not keys[-1])
            require(20 < length <= 64 * 1024**2 and pos + length <= payload)
            f.seek(HEADER.size + table + size + pos)
            digest = f.read(20)
            block = f.read(length - 20)
            require(len(block) == length - 20 and hashlib.sha1(block).digest() == digest)
            return _decode(block, keys[:-1], app_id)
    return None

def versions(app_id=int(APP_ID)):
    try:
        kind, paths = sources()
    except OSError as exc:
        raise CacheError('busy') from exc
    require(paths, 'missing')
    failure = None
    for path in paths:
        try:
            result = (_shard if kind == 'sharded' else _legacy)(path, app_id)
            if result is not None:
                return result
        except CacheError as exc:
            failure = exc
        except OSError:
            failure = CacheError('busy')
        except (ValueError, KeyError, IndexError, struct.error):
            failure = CacheError('invalid')
    # An unrelated shard may be updating. Never substitute stale legacy data.
    raise failure or CacheError('absent')

def _legacy(path, app_id):
    with path.open('rb') as f:
        magic,universe,lookup=struct.unpack('<IIQ',f.read(16))
        require(magic==0x07564429 and universe==1,"format")
        require(16<=lookup<=f.seek(0,2)-4)
        f.seek(16)
        while f.tell()<lookup:
            app=struct.unpack('<I',f.read(4))[0]
            if not app:return None
            length=struct.unpack('<I',f.read(4))[0]
            require(length>60 and f.tell()+length<=lookup)
            if app!=app_id:
                f.seek(length,1)
                continue
            f.seek(60,1)
            block=f.read(length-60)
            break
        else:return None
        f.seek(lookup)
        count=struct.unpack('<I',f.read(4))[0]
        keys=f.read().split(b'\0')
        require(count<=len(keys))
    return _decode(block, keys[:count], app_id)

def _decode(block, keys, app_id):
    cursor=0
    def cstring():
        nonlocal cursor
        end=block.index(0,cursor)
        v=block[cursor:end];cursor=end+1
        return v
    def walk(prefix):
        nonlocal cursor
        require(len(prefix)<64)
        while cursor<len(block):
            k=block[cursor];cursor+=1
            if k==8:return
            idx=struct.unpack_from('<I',block,cursor)[0];cursor+=4
            key=keys[idx].decode('utf8')
            names=prefix+(key,)
            if k==0:
                yield from walk(names)
                continue
            if k==1:value=cstring().decode('utf8','replace')
            elif k in (2,3,4,6,7,10):
                n=8 if k in (7,10) else 4
                require(cursor+n<=len(block))
                value=str(int.from_bytes(block[cursor:cursor+n],'little'));cursor+=n
            else:raise CacheError('format')
            if names==('appinfo','appid'):require(value==str(app_id))
            if names[:2]==('appinfo','depots'):yield names[2:],value
        raise CacheError("invalid")
    rows=dict(walk(()))
    build=rows.get(('branches','public','buildid'),'')
    gids={int(k[0]):v for k,v in rows.items() if len(k)==4 and k[0].isdigit() and k[1:]==('manifests','public','gid') and v.isascii() and v.isdigit() and int(v)>0}
    require(build.isascii() and build.isdigit() and int(build)>0 and gids,'absent')
    return build,gids
