"""Isolated Steam library, binary manifests and simulated Steam transport."""
import hashlib
import os
import subprocess
import sys
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def varint(value):
    result=bytearray()
    while value>=128:
        result.append(128|(value&127))
        value>>=7
    result.append(value)
    return bytes(result)


def field(key,value):
    if isinstance(value,int):return varint(key*8)+varint(value)
    return varint(key*8+2)+varint(len(value))+value


def manifest(depot,mid,items):
    files=b'';total=0
    for name,chunks in items.items():
        data=b''.join(chunks);total+=len(data)
        record=field(1,name.encode())+field(2,len(data))+field(5,hashlib.sha1(data).digest())
        pos=0
        for data in chunks:
            record+=field(6,field(1,hashlib.sha1(data).digest())+field(3,pos)+field(4,len(data)))
            pos+=len(data)
        files+=field(1,record)
    meta=field(1,depot)+field(2,mid)+field(5,total)
    return struct.pack('<II',0x71f617d0,len(files))+files+struct.pack('<II',0x1f4812be,len(meta))+meta


class MultiGame(unittest.TestCase):
    def test_squad_update(self):
        if __name__!='__main__':
            subprocess.run([sys.executable,'-B','-X','utf8',__file__],check=True)
            return
        with tempfile.TemporaryDirectory() as tmp:
            client=Path(tmp).resolve()/'Steam'
            apps=client/'steamapps'
            game=apps/'common'/'Squad'
            game.mkdir(parents=True)
            (client/'steam.exe').touch()
            (apps/'content').mkdir()
            depot=client/'depotcache';depot.mkdir()
            acf=apps/'appmanifest_393380.acf'
            common=apps/'common'
            other=common/'Unrelated';other.mkdir()
            unrelated=apps/'appmanifest_98765.acf'
            unrelated.write_text('"appid" "98765" "installdir" "Unrelated" "buildid" "111"')
            untouched=unrelated.read_bytes()
            (other/'SquadGame.exe').write_bytes(b'unrelated')
            (apps/'appmanifest_123.acf').write_text('"appid" "123" "installdir" ".."')
            path='SquadGame/Content/Paks/example.pak'
            a,b,c=b'A'*4096,b'B'*4096,b'C'*4096
            before={path:[a,b], 'obsolete.dat':[b'old']}
            after={path:[b,a,c], 'SquadGame.exe':[b'new']}
            for name,blocks in before.items():
                f=game/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(b''.join(blocks))
            (depot/'393381_101.manifest').write_bytes(manifest(393381,101,before))
            (depot/'393381_201.manifest').write_bytes(manifest(393381,201,after))
            hdr=dict(appid=393380,name='Squad',installdir='Squad',buildid=111,TargetBuildID=222,
                     StateFlags=550,UpdateResult=12,SizeOnDisk=8195,LastUpdated=0,BytesToStage=4099,
                     BytesStaged=0,BytesToDownload=4099,BytesDownloaded=0,StagingSize=0,ScheduledAutoUpdate=0)
            text='"AppState"\n{\n'+''.join(f'"{k}" "{v}"\n' for k,v in hdr.items())
            text+='"InstalledDepots" { "393381" { "manifest" "101" "size" "8195" } }\n}'
            acf.write_text(text)
            original=acf.read_bytes()
            with (patch.dict(os.environ,LOCALAPPDATA=tmp,ARKPATCH_APPID='393380',ARKPATCH_BACKUPS=str(client.parent/'recovery')),
                  patch('winreg.OpenKey'),patch('winreg.QueryValueEx',return_value=(str(client),1))):
                # Run this test in its own interpreter, like an actual selected game.
                import settings as cfg, bridge as ui, offline_engine as engine, project as project
                import steam_blocks as blocks, preflight as pf, verify_build as vb, steam_manifest as sm
                from test_version_index import shard_bytes
                self.assertEqual(cfg.steam,client)
                self.assertEqual(cfg.root,game)
                self.assertEqual(cfg.catalog(client),{'393380':'Squad','98765':'Unrelated'})
                self.assertEqual(cfg.home.name,'393380')
                self.assertEqual(cfg.backups.name,'393380')
                cfg.validate_paths()
                cfg.home.mkdir(parents=True)
                shard=client/'appcache'/'appinfo'/'appinfo_cd.vdf';shard.parent.mkdir(parents=True)
                # Other Steam titles may use arbitrary depot IDs unrelated to their App ID.
                shard.write_bytes(shard_bytes(393380,'222','201',depot=456789))
                acf.write_text(text.replace('393381','456789'))
                self.assertEqual(sm.parts()['depots'][0]['depot'],456789)
                acf.write_bytes(original)
                shard.write_bytes(shard_bytes(393380,'222','201'))
                with patch.object(ui,'proc',return_value=True):
                    self.assertEqual(ui.status()['mode'],'available')
                for bad in ('../x',r'..\evil',r'C:\test','Mods\\x','save.sav',r'SquadGame\Saved\Config\x',r'SquadGame\CON'):
                    with self.assertRaises(RuntimeError):pf.game_file(bad)
                for change in (text.replace('"550"','"6"'),text+' "SharedDepots" { "42" "1" }',text.replace('"393380"','"98765"')):
                    acf.write_text(change)
                    with self.assertRaises(RuntimeError):sm.parts()
                acf.write_bytes(original)
                meta=sm.parts();result=project.preview(meta)
                self.assertEqual((result['created'],result['modified'],result['deleted'],result['blocks']),(1,1,1,2))
                receipt=ui.plan_id(meta,result)
                with patch.object(cfg,'APP_ID','98765'):
                    self.assertNotEqual(receipt,ui.plan_id(meta,result))
                project.prepare(meta)
                work,vault,index_hash=cfg.configured()
                for mod in (cfg,pf,vb,blocks,engine):
                    for name,value in dict(workspace=work,vault=vault,index_hash=index_hash,cache=work/'patch-cache').items():
                        if hasattr(mod,name):setattr(mod,name,value)
                with patch.object(pf,'APP_ID','98765'),self.assertRaises(RuntimeError):pf.audit()
                payload={engine.digest(data):data for data in (c,b'new')}
                def send(args,**kwargs):
                    for i in range(5,len(args),4):
                        cmd,appid,dep,digest=args[i:i+4]
                        self.assertEqual((cmd,appid,dep),('+download_chunk','393380','393381'))
                        (blocks.out/f'{appid}_{dep}_{digest}.chunk').write_bytes(payload.pop(digest))
                with patch.object(blocks,'proc',return_value=True),patch.object(blocks.subprocess,'run',side_effect=send):
                    blocks.main()
                self.assertFalse(payload)
                vb.verify()
                with patch.object(engine,'quiet'):
                    with patch.object(engine,'patch_one',side_effect=InterruptedError),self.assertRaises(InterruptedError):engine.run()
                    self.assertEqual(cfg.interrupted(),'393380')
                    self.assertEqual(acf.read_bytes(),original)
                    engine.run()
                    self.assertEqual(cfg.interrupted(),'')
                    self.assertEqual((game/path).read_bytes(),b+a+c)
                    self.assertFalse((game/'obsolete.dat').exists())
                    self.assertEqual((game/'SquadGame.exe').read_bytes(),b'new')
                    self.assertIn('"buildid" "222"',acf.read_text())
                    self.assertIn('"manifest" "201"',acf.read_text())
                    self.assertTrue((vault/'appmanifest_393380.original.acf').is_file())
                    self.assertTrue(ui.summary()['matching'])
                    engine.run(True)
                self.assertEqual((game/path).read_bytes(),a+b)
                self.assertEqual(acf.read_bytes(),original)
                self.assertEqual((other/'SquadGame.exe').read_bytes(),b'unrelated')
                self.assertEqual(unrelated.read_bytes(),untouched)
                (apps/'appmanifest_567.acf').write_text('"appid" "567" "installdir" "Squad"')
                self.assertNotIn('393380',cfg.catalog(client))
                with self.assertRaises(RuntimeError):cfg.validate_paths()

if __name__=='__main__':unittest.main(verbosity=2)
