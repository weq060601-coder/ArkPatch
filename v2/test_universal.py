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
        self.run_game('393380','Squad','SquadGame/Content/Paks/example.pak','SquadGame.exe')

    def test_crimson_desert_update(self):
        self.run_game('3321460','Crimson Desert','data/example.paz','bin/CrimsonDesert.exe')

    def run_game(self,app,title,path,exe):
        # Each selection launches a fresh backend with its own imported settings.
        if os.environ.get('ARKPATCH_FIXTURE')!=app or __name__!='__main__':
            subprocess.run([sys.executable,'-B','-X','utf8',__file__,'MultiGame.'+self._testMethodName],
                           check=True,env=dict(os.environ,ARKPATCH_FIXTURE=app))
            return
        crimson=app=='3321460'
        main=3321461 if crimson else 393381
        with tempfile.TemporaryDirectory() as tmp:
            client=Path(tmp).resolve()/'Steam'
            apps=client/'steamapps'
            game=apps/'common'/title
            game.mkdir(parents=True)
            (client/'steam.exe').touch()
            (apps/'content').mkdir()
            depot=client/'depotcache';depot.mkdir()
            acf=apps/f'appmanifest_{app}.acf'
            common=apps/'common'
            other=common/'Unrelated';other.mkdir()
            unrelated=apps/'appmanifest_98765.acf'
            unrelated.write_text('"appid" "98765" "installdir" "Unrelated" "buildid" "111"')
            untouched=unrelated.read_bytes()
            (other/'SquadGame.exe').write_bytes(b'unrelated')
            (apps/'appmanifest_123.acf').write_text('"appid" "123" "installdir" ".."')
            a,b,c=b'A'*4096,b'B'*4096,b'C'*4096
            before={path:[a,b], 'obsolete.dat':[b'old']}
            after={path:[b,a,c], exe:[b'new']}
            for name,blocks in before.items():
                f=game/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(b''.join(blocks))
            (depot/f'{main}_101.manifest').write_bytes(manifest(main,101,before))
            (depot/f'{main}_201.manifest').write_bytes(manifest(main,201,after))
            hdr=dict(appid=app,name=title,installdir=title,buildid=111,TargetBuildID=222,
                     StateFlags=550,UpdateResult=12,SizeOnDisk=8195,LastUpdated=0,BytesToStage=4099,
                     BytesStaged=0,BytesToDownload=4099,BytesDownloaded=0,StagingSize=0,ScheduledAutoUpdate=0)
            if crimson:
                # One installed language pack. Other platforms and optional content are absent.
                hdr.update(SizeOnDisk=8199,BytesToStage=160*2**30)
                (game/'audio').mkdir()
                (game/'audio/voice.dat').write_bytes(b'lang')
                (depot/'3321463_301.manifest').write_bytes(manifest(3321463,301,{'audio/voice.dat':[b'lang']}))
            text='"AppState"\n{\n'+''.join(f'"{k}" "{v}"\n' for k,v in hdr.items())
            text+='"InstalledDepots" { "'+str(main)+'" { "manifest" "101" "size" "8195" } '
            if crimson:text+='"3321463" { "manifest" "301" "size" "4" } '
            text+='}\n"SharedDepots" { "228989" "228980" }\n}' if crimson else '}\n}'
            text+=' "UserConfig" { "BetaKey" "" } "MountedConfig" { "BetaKey" "PUBLIC" }'
            acf.write_text(text)
            original=acf.read_bytes()
            with (patch.dict(os.environ,LOCALAPPDATA=tmp,ARKPATCH_APPID=app,ARKPATCH_BACKUPS=str(client.parent/'recovery')),
                  patch('winreg.OpenKey'),patch('winreg.QueryValueEx',return_value=(str(client),1))):
                # Run this test in its own interpreter, like an actual selected game.
                import settings as cfg, bridge as ui, offline_engine as engine, project as project
                import steam_blocks as blocks, preflight as pf, verify_build as vb, steam_manifest as sm
                from test_version_index import shard_bytes
                self.assertEqual(cfg.steam,client)
                self.assertEqual(cfg.root,game)
                self.assertEqual(cfg.catalog(client),{app:title,'98765':'Unrelated'})
                self.assertEqual(cfg.home.name,app)
                self.assertEqual(cfg.backups.name,app)
                if crimson:
                    # A pending title sorts ahead of other pending games when its staging estimate exceeds free space.
                    unrelated.write_text('"appid" "98765" "installdir" "Unrelated" "name" "AAA" "StateFlags" "550"')
                    with patch.object(cfg.shutil,'disk_usage') as usage:
                        usage.return_value.free=80*2**30
                        games,states=cfg.scan(client)
                        self.assertEqual(list(games),[app,'98765'])
                        self.assertEqual(states,{app:'large','98765':'pending'})
                        usage.return_value.free=200*2**30
                        self.assertEqual(cfg.scan(client)[1][app],'pending')
                        acf.write_text(text.replace('"BytesStaged" "0"','"BytesStaged" "99"'))
                        self.assertEqual(cfg.scan(client)[1][app],'active')
                        acf.write_bytes(original)
                    unrelated.write_bytes(untouched)
                cfg.validate_paths()
                cfg.home.mkdir(parents=True)
                shard=client/'appcache'/'appinfo'/'appinfo_cd.vdf';shard.parent.mkdir(parents=True)
                # Other Steam titles may use arbitrary depot IDs unrelated to their App ID.
                if crimson:
                    # Simulate Steam's full public list with non-installed Mac, language and DLC depots.
                    extra={3321462:'999',3321463:'301',3321464:'888',5001841:'777'}
                    shard.write_bytes(shard_bytes(int(app),'222','201',depot=main,extra=extra))
                    self.assertEqual([d['depot'] for d in sm.parts()['depots']],[3321461,3321463])
                else:
                    shard.write_bytes(shard_bytes(int(app),'222','201',depot=456789))
                    acf.write_text(text.replace(str(main),'456789'))
                    self.assertEqual(sm.parts()['depots'][0]['depot'],456789)
                    acf.write_bytes(original)
                    shard.write_bytes(shard_bytes(int(app),'222','201'))
                with patch.object(ui,'proc',return_value=True):
                    status=ui.status()
                    self.assertEqual(status['mode'],'available')
                    self.assertEqual(status['stageBytes'],hdr['BytesToStage'])
                    self.assertEqual(status['appid'],app)
                for bad in ('../x',r'..\evil',r'C:\test','Mods\\x','save.sav',r'SquadGame\Saved\Config\x',r'SquadGame\CON'):
                    with self.assertRaises(RuntimeError):pf.game_file(bad)
                for ready in (text.replace('"550"','"6"'), text.replace('"550"','"38"'),
                              text + f' "MountedDepots" {{ "{main}" "101" }}'):
                    acf.write_text(ready)
                    parsed=sm.parts()
                    engine.inspect_old(parsed,acf.read_bytes())
                for change in ('"SharedDepots" { "42" "1" } '+text,
                               text + f' "StagedDepots" {{ "{main}" "101" }}', text.replace(app,'98765')):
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
                        self.assertEqual((cmd,appid,dep),('+download_chunk',app,str(main)))
                        (blocks.out/f'{appid}_{dep}_{digest}.chunk').write_bytes(payload.pop(digest))
                with patch.object(blocks,'proc',return_value=True),patch.object(blocks.subprocess,'run',side_effect=send):
                    acf.write_text(text+' "BetaKey" "experimental"')
                    with self.assertRaisesRegex(RuntimeError,'公开分支'):blocks.main()
                    self.assertEqual(len(payload),2)
                    acf.write_bytes(original)
                    blocks.main()
                self.assertFalse(payload)
                vb.verify()
                # Use the selected game's own app ID and depot for old-block repair.
                (game/path).write_bytes(b'!'*len(a)+b)
                payload[engine.digest(a)]=a
                with (patch.object(blocks,'proc',return_value=True),patch.object(blocks.subprocess,'run',side_effect=send),
                      patch.object(ui,'require_safe'),patch.object(ui,'proc',return_value=True),patch.object(ui,'emit') as result):
                    ui.verify_source(meta,scan=True)
                    self.assertEqual(result.call_args.args[0],'repairPlan')
                    self.assertEqual(result.call_args.kwargs['missing'],1)
                    repair_id=ui.authorize_repair(meta,result.call_args.kwargs['approval'])
                    self.assertFalse(payload)
                self.assertEqual((game/path).read_bytes(),b'!'*len(a)+b)
                with patch.object(engine,'quiet'):
                    with patch.object(engine,'patch_one',side_effect=InterruptedError),self.assertRaises(InterruptedError):engine.run(repair_id=repair_id)
                    self.assertEqual(cfg.interrupted(),app)
                    self.assertEqual(acf.read_bytes(),original)
                    engine.run()
                    self.assertEqual(cfg.interrupted(),'')
                    self.assertEqual((game/path).read_bytes(),b+a+c)
                    self.assertFalse((game/'obsolete.dat').exists())
                    self.assertEqual((game/exe).read_bytes(),b'new')
                    self.assertIn('"buildid" "222"',acf.read_text())
                    self.assertIn('"manifest" "201"',acf.read_text())
                    self.assertTrue((vault/f'appmanifest_{app}.original.acf').is_file())
                    self.assertTrue(ui.summary()['matching'])
                    engine.run(True)
                self.assertEqual((game/path).read_bytes(),a+b)
                self.assertEqual(acf.read_bytes(),original)
                self.assertEqual((other/'SquadGame.exe').read_bytes(),b'unrelated')
                self.assertEqual(unrelated.read_bytes(),untouched)
                (apps/'appmanifest_567.acf').write_text(f'"appid" "567" "installdir" "{title}"')
                self.assertNotIn(app,cfg.catalog(client))
                with self.assertRaises(RuntimeError):cfg.validate_paths()

if __name__=='__main__':unittest.main(verbosity=2)
