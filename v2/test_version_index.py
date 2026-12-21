"""Synthetic Steam appinfo v41 and v42 readers, isolated from user data."""
import hashlib
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch
import version_index as vi
import bridge as ui
import steam_manifest as sm


def encode_node(children, keys):
    out=bytearray()
    for name,value in children:
        index=keys.index(name.encode())
        out.append(0 if isinstance(value,list) else 1 if isinstance(value,str) else 2)
        out+=struct.pack('<I',index)
        if isinstance(value,list):out+=encode_node(value,keys)
        elif isinstance(value,str):out+=value.encode()+b'\0'
        else:out+=struct.pack('<I',value)
    out.append(8)
    return bytes(out)

def fixture(app=2399830,build='27411781',gid='8528773179250149944',depot=None,extra=None):
    depots=[('branches',[('public',[('buildid',build)])]),
            (str(depot or app+1),[('manifests',[('public',[('gid',gid)])])])]
    for key,value in (extra or {}).items():
        depots.append((str(key),[('manifests',[('public',[('gid',value)])])]))
    tree=[('appinfo',[('appid',app),('depots',depots)])]
    names=[]
    def collect(node):
        for key,value in node:
            b=key.encode()
            if b not in names:names.append(b)
            if isinstance(value,list):collect(value)
    collect(tree);keys=names
    block=encode_node(tree,keys)
    strings=b'\0'.join(keys)+b'\0'
    return keys,block,strings

def shard_bytes(app=2399830,build='27411781',gid='8528773179250149944',depot=None,extra=None):
    keys,block,strings=fixture(app,build,gid,depot,extra)
    shard=0xcd
    record=struct.pack('<III',app,0,20+len(block))+bytes(68)
    checksum=zlib.crc32(strings,zlib.crc32(record))
    header=struct.pack('<11I',0x0756442a,1,shard,256,1,len(record),len(keys),len(strings),20+len(block),checksum,0)
    header=header[:40]+struct.pack('<I',zlib.crc32(header[:40]))+header[44:]
    return header+record+strings+hashlib.sha1(block).digest()+block

def legacy_bytes(app=2399830,build='27411781',gid='8528773179250149944'):
    keys,block,_=fixture(app,build,gid)
    record=struct.pack('<II',app,60+len(block))+bytes(60)+block+b'\0\0\0\0'
    lookup=16+len(record)
    return struct.pack('<IIQ',0x07564429,1,lookup)+record+struct.pack('<I',len(keys))+b'\0'.join(keys)+b'\0'

class VersionIndexTests(unittest.TestCase):
    def test_reads_v42_app_from_steam_shard(self):
        app=2399830
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'appcache'/'appinfo').mkdir(parents=True)
            (root/'appcache'/'appinfo'/'appinfo_cd.vdf').write_bytes(shard_bytes())
            with patch.object(vi,'steam',root):
                self.assertEqual(vi.versions(app),('27411781',{app+1:'8528773179250149944'}))
                with self.assertRaisesRegex(vi.CacheError,'DLC'):
                    vi.versions(app+9)
    def test_reads_legacy_v41(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'appcache').mkdir()
            (root/'appcache'/'appinfo.vdf').write_bytes(legacy_bytes())
            with patch.object(vi,'steam',root):self.assertEqual(vi.versions(),('27411781',{2399831:'8528773179250149944'}))
    def test_corrupt_app_record_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'appcache'/'appinfo';folder.mkdir(parents=True)
            data=bytearray(shard_bytes());data[-1]^=1
            (folder/'appinfo_cd.vdf').write_bytes(data)
            with patch.object(vi,'steam',root),self.assertRaises(vi.CacheError) as error:vi.versions()
            self.assertEqual(error.exception.code,'invalid')
    def test_missing_cache_has_specific_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(vi,'steam',Path(tmp)),self.assertRaises(vi.CacheError) as error:vi.versions()
            self.assertEqual(error.exception.code,'missing')
    def test_partial_shards_never_fall_back_to_stale_cache(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(vi,'steam',Path(tmp)):
            folder=Path(tmp)/'appcache'/'appinfo';folder.mkdir(parents=True)
            (folder.parent/'appinfo.vdf').write_bytes(legacy_bytes(build='111'))
            p=folder/'appinfo_cd.vdf'
            for data,reason in [(shard_bytes(123),'absent'),(shard_bytes()[:16],'invalid'),
                                (shard_bytes(build='0'),'absent'),(bytes(44),'format')]:
                p.write_bytes(data)
                with self.assertRaises(vi.CacheError) as error:vi.versions()
                self.assertEqual(error.exception.code,reason)
            (folder/'appinfo_01.vdf').write_bytes(b'busy')
            p.write_bytes(shard_bytes(build='222'))
            self.assertEqual(vi.versions()[0],'222')

    def test_integrity_checks(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(vi,'steam',Path(tmp)):
            folder=Path(tmp)/'appcache'/'appinfo';folder.mkdir(parents=True)
            for offset in (40,70,130,-1):
                data=bytearray(shard_bytes());data[offset]^=1
                (folder/'appinfo_cd.vdf').write_bytes(data)
                with self.assertRaises(vi.CacheError) as error:vi.versions()
                self.assertEqual(error.exception.code,'invalid')

    def test_status_after_steam_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();acf=root/'appmanifest_2399830.acf'
            base='''"AppState"
            {
                "appid" "2399830" "StateFlags" "550" "buildid" "111" "TargetBuildID" "222"
                "BytesDownloaded" "0" "BytesStaged" "0" "SizeOnDisk" "80"
                "InstalledDepots" { "2399831" { "manifest" "101" "size" "80" } }
            }'''
            acf.write_text(base)
            with (patch.object(vi,'steam',root), patch.object(sm,'acf',acf),
                  patch.multiple(ui.cfg,steam=root,acf=acf,settings=root/'active.json',root=root,home=root,base=root,backups=root),
                  patch.object(ui,'proc',return_value=True),patch.object(ui,'prepare') as prepare):
                self.assertEqual(ui.status()['cacheError'],'missing')
                folder=root/'appcache'/'appinfo';folder.mkdir(parents=True)
                shard=folder/'appinfo_cd.vdf'
                shard.write_bytes(shard_bytes(build='333',gid='201'))
                self.assertEqual(ui.status()['mode'],'mismatch')
                with self.assertRaises(RuntimeError):ui.execute('apply','111-222')
                prepare.assert_not_called()
                shard.write_bytes(shard_bytes(build='222',gid='201'))
                depot=root/'depotcache';depot.mkdir()
                for mid,issue in [('101','missing_old'),('201','missing_new')]:
                    self.assertEqual(ui.status()['manifestIssue'],issue)
                    (depot/f'2399831_{mid}.manifest').touch()
                self.assertEqual(ui.status()['mode'],'available')
                self.assertEqual(acf.read_text(),base)
                for changed,mode in [(base.replace('"222"','"0"'),'pending'),
                                     (base+' "BetaKey" "test"','branch'),
                                     (base.replace('"BytesStaged" "0"','"BytesStaged" "1"'),'waiting'),
                                     (base.replace('"BytesDownloaded" "0"','"BytesDownloaded" "2"'),'waiting'),
                                     (base.replace('"550"','"4"').replace('"111"','"222"'),'current')]:
                    acf.write_text(changed)
                    self.assertEqual(ui.status()['mode'],mode)
                acf.write_text(base)
                stage=root/'downloading'/'2399830';stage.mkdir(parents=True)
                (stage/'busy').touch()
                self.assertEqual(ui.status()['mode'],'waiting')

if __name__=='__main__':unittest.main(verbosity=2)
