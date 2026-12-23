"""Windows integration tests. All downloads, game files and saves are fixtures."""
from pathlib import Path
import os,sys,tempfile,io,contextlib,unittest
from unittest.mock import patch,Mock
import bridge as ui, offline_engine as eng, preflight as pf, steam_blocks as dl
import events, test_offline, project as pj, apply_start as app, steam_manifest as sm

class Tests(unittest.TestCase):
    def fixture(self,exercise):
        with tempfile.TemporaryDirectory(prefix='ark-v2-') as tmp,contextlib.redirect_stdout(io.StringIO()),contextlib.ExitStack() as stack:
            self.stack=stack
            self.path=Path(tmp).resolve()
            for module in (eng,pf,test_offline.vb,sm,dl):
                for key in ('root','workspace','vault','cache','acf','index_hash','quiet'):
                    if hasattr(module,key):stack.enter_context(patch.object(module,key,getattr(module,key)))
            stack.enter_context(patch.object(events,'home',self.path))
            stack.enter_context(patch.dict(os.environ,ARK_LOCAL_REQUEST='f'*32))
            stack.enter_context(patch.object(ui,'proc',return_value=True))
            stack.enter_context(patch.object(ui,'versions',return_value=('222',{})))
            stack.enter_context(patch.object(dl,'proc',return_value=True))
            stack.enter_context(patch.object(dl,'out',self.path/'steam-out'))
            stack.enter_context(patch.object(eng.subprocess,'Popen',side_effect=AssertionError('No external process in tests')))
            def setup(meta,arr,acf):
                for module in (ui.cfg,app,pj):
                    for k in ('workspace','vault','cache','acf','root','index_hash'):
                        if hasattr(module,k):
                            stack.enter_context(patch.object(module,k,getattr(eng,k)))
                stack.enter_context(patch.object(ui.cfg,'home',self.path))
                stack.enter_context(patch.object(ui.cfg,'base',self.path))
                stack.enter_context(patch.object(ui.cfg,'job_cache_root',self.path))
                stack.enter_context(patch.object(ui.cfg,'storage_file',self.path/'storage.json'))
                stack.enter_context(patch.object(ui.cfg,'settings',self.path/'active.json'))
                stack.enter_context(patch.object(ui,'HERE',self.path))
                ui.cfg.settings.write_text('{}')
                dl.out.mkdir()
                for p in [eng.root,eng.acf,eng.workspace,eng.vault,dl.out,eng.cache]:
                    self.assertTrue(p.resolve().is_relative_to(self.path))
                exercise(meta,arr,acf)
            test_offline.isolate(self.path,setup)

    def test_added_removed_resume_and_rollback(self):
        def run(meta,arr,original):
            from test_offline import create,vb
            import hashlib
            old=r'ShooterGame\Content\old.bin'
            new=r'Engine\New Folder\new.bin'
            empty=r'Engine\New Folder\empty.txt'
            zero=r'ShooterGame\Content\oldzero.txt'
            before=[b'abcd',b'efgh'];after=[b'ijkl',b'12345']
            (eng.root/old).write_bytes(b''.join(before));(eng.root/zero).touch()
            prev={old:create(before),zero:create([])};nxt={new:create(after),empty:create([])}
            d=meta['depots'][0];d['oldSize']=8;d['newSize']=9
            meta['depots']=[d];meta['files']=[]
            # The fixture now has just one installed depot, totalling eight bytes.
            import re
            original=re.sub(rb'"SizeOnDisk"\s+"\d+"',b'"SizeOnDisk" "8"',original.split(b'"InstalledDepots"')[0])
            original+=b'"InstalledDepots" { "2399831" { "manifest" "101" "size" "8" } }\n}\n'
            eng.acf.write_bytes(original)
            base=self.path/'sample';store=base/'recovery';work=base/'work';work.mkdir(parents=True)
            depot=base/'depotcache';depot.mkdir()
            for n in ('101','201'):(depot/('2399831_'+n+'.manifest')).write_bytes(b'test')
            for mod in (eng,vb,pf,ui.cfg):
                for key,value in dict(workspace=work,vault=store,cache=work/'patch-cache',index_hash='').items():
                    self.stack.enter_context(patch.object(mod,key,value))
            self.stack.enter_context(patch.object(pj,'settings',ui.cfg.settings))
            self.stack.enter_context(patch.object(pj,'steam',base))
            self.stack.enter_context(patch.object(pj,'open_project',return_value=(work,store)))
            self.stack.enter_context(patch.object(pj,'read_manifest',side_effect=lambda _,dep,id:prev if id=='101' else nxt))
            plan=pj.preview(meta)
            self.assertEqual((plan['created'],plan['deleted'],plan['modified'],plan['space']['game'],plan['old']),(2,2,0,9,8))
            pj.prepare(meta)
            for mod in (eng,vb,pf,ui.cfg):mod.index_hash=hashlib.sha256((store/'index.json').read_bytes()).hexdigest()
            eng.cache.mkdir()
            for data in after:(eng.cache/('2399831-'+eng.digest(data)+'.bin')).write_bytes(data)
            vb.verify()
            actual=eng.change_presence
            for cut in (old,new):
                def interrupt(path,*args):
                    actual(path,*args)
                    if path==eng.root/cut:raise InterruptedError()
                with patch.object(eng,'change_presence',interrupt),self.assertRaises(InterruptedError):eng.run()
                self.assertEqual(eng.acf.read_bytes(),original)
            eng.run()
            self.assertEqual((eng.root/new).read_bytes(),b''.join(after))
            self.assertFalse((eng.root/old).exists());self.assertFalse((eng.root/zero).exists())
            self.assertEqual((eng.root/empty).read_bytes(),b'')
            self.assertTrue(ui.summary()['matching'])
            for block in eng.cache.glob('*.bin'):block.unlink()
            eng.run(True)
            self.assertEqual(eng.acf.read_bytes(),original)
            self.assertEqual((eng.root/old).read_bytes(),b''.join(before))
            self.assertTrue((eng.root/zero).is_file())
            self.assertFalse((eng.root/new).exists());self.assertFalse((eng.root/empty).exists())
        self.fixture(run)

    def test_conflict_and_staged_write(self):
        def run(meta,arr,original):
            name=r'Engine\example.bin';f=eng.root/name;f.parent.mkdir()
            chunks=[b'chunk a',b'chunk b'];new={name:test_offline.create(chunks)}
            p,=sm.compare({},new,2399831)
            progress=self.path/'stage.json'
            def interrupted(h):
                if h==eng.digest(chunks[1]):raise InterruptedError()
                return chunks[0]
            with self.assertRaises(InterruptedError):eng.change_presence(f,p,False,progress,interrupted,lambda:None,None)
            self.assertFalse(f.exists());f.write_bytes(b'local file')
            with self.assertRaises(RuntimeError):list(sm.compare({},new,2399831))
            with self.assertRaises(RuntimeError):eng.change_presence(f,p,False,progress,interrupted,lambda:None,None)
            self.assertEqual(f.read_bytes(),b'local file');f.unlink()
            eng.change_presence(f,p,False,progress,lambda h:chunks[1],lambda:None,None)
            self.assertEqual(f.read_bytes(),b''.join(chunks))
            for n in (r'ShooterGame\Saved\a',r'Engine\Mods\bar',r'Engine\..\other',r'Engine\CON'):
                with self.assertRaises(RuntimeError):list(sm.changes({}, {n:new[name]},1))
        self.fixture(run)

    def test_library_discovery(self):
        with tempfile.TemporaryDirectory(prefix='ark-library-') as tmp:
            folder = Path(tmp).resolve()
            client = folder / 'Steam'
            other = folder / 'Steam Library'
            for lib in (client, other):
                (lib / 'steamapps').mkdir(parents=True)
            self.assertIsNone(ui.cfg.find_game(client))
            paths = client / 'steamapps' / 'libraryfolders.vdf'
            escaped = str(other).replace('\\', '\\\\')
            paths.write_text(f'"libraryfolders"\n{{\n\t"path"\t"{escaped}"\n}}', encoding='utf-8')
            manifest = Path('steamapps') / 'appmanifest_2399830.acf'
            (other / manifest).write_text('"appid" "2399830" "installdir" "ARK Survival Ascended"')
            self.assertEqual(ui.cfg.find_game(client), other / 'steamapps' / 'common' / 'ARK Survival Ascended')
            (client / manifest).write_bytes((other / manifest).read_bytes())
            self.assertIsNone(ui.cfg.find_game(client))

    def test_shared_volume(self):
        space = pj.required_volumes([
            (Path('D:/Games'), 10, 2), (Path('d:/Backups'), 30, 3),
            (Path('C:/Steam'), 0, 2), (Path('C:/Cache'), 60, 2)])
        self.assertEqual(space, {'D:\\': (40, 3), 'C:\\': (60, 2)})

    def test_states(self):
        r=dict(flags=4,build='111',target='111',result='0',latest='111',touched=False)
        mode=lambda:ui.classify(r)[0]
        self.assertEqual(mode(),'current')
        r['latest']=''
        self.assertEqual(mode(),'unknown')
        r.update(flags=550,latest='222',target='222')
        self.assertEqual(mode(),'available')
        self.assertEqual(ui.classify(r,True,False)[0],'continue')
        r['touched']=True
        self.assertEqual(mode(),'waiting')
        r.update(flags=4,build='222')
        self.assertEqual(ui.classify(r,True,True)[0],'resume')
        with self.assertRaisesRegex(RuntimeError,'Unexpected content'):
            list(sm.changes({'test':test_offline.create([])},{},1))

    def test_confirmation_must_match_plan(self):
        def run(meta,arr,original):
            result={'write':1234,'space':{'cache':120,'backup':240,'game':42}}
            with patch.object(ui,'require_safe'),patch.object(ui,'status',return_value={'job':'111-222','mode':'available','download':33}),patch.object(ui,'parts',return_value=meta),patch.object(ui,'preview',return_value=result),patch.object(ui,'emit') as out,patch.object(ui,'prepare') as prepare:
                ui.execute('plan','111-222')
                receipt=out.call_args.kwargs['approval']
                self.assertEqual(receipt,ui.plan_id(meta,result))
                result['space']['backup']+=1
                with self.assertRaisesRegex(RuntimeError,'重新计算'):ui.execute('apply','111-222',receipt)
                prepare.assert_not_called()
                self.assertEqual(eng.acf.read_bytes(),original)
        self.fixture(run)

    def test_corrupt_refused_before_write(self):
        def run(meta,arr,original):
            file=next(eng.cache.glob('*.bin'))
            file.write_bytes(b'x'*file.stat().st_size)
            with self.assertRaisesRegex(RuntimeError,'invalid block'):eng.run()
            self.assertEqual(eng.acf.read_bytes(),original)
            self.assertFalse((eng.vault/'write'/'transaction.json').exists())
            for f,(a,b) in arr.items():self.assertEqual((eng.root/f).read_bytes(),b''.join(a))
        self.fixture(run)

    def test_pause_resume_and_commit_gap(self):
        def run(meta,arr,original):
            marker=eng.vault/'write'/'complete.json'
            real=eng.patch_one
            def pause(*args,**kw):
                def hook(i):
                    if i==1:events.pause_path().touch()
                kw['hook']=hook
                real(*args,**kw)
            with patch.object(eng,'patch_one',pause), self.assertRaises(events.Paused):eng.run()
            self.assertFalse(marker.exists())
            self.assertEqual(ui.status()['mode'],'resume')
            self.assertEqual(eng.acf.read_bytes(),original)
            events.pause_path().unlink()
            save=eng.statefile
            def cut(path,payload):
                if path==marker:raise InterruptedError('simulated power loss')
                save(path,payload)
            with patch.object(eng,'statefile',cut), self.assertRaises(InterruptedError):eng.run()
            self.assertFalse(marker.exists())
            self.assertIn('"buildid"\t"222"',eng.acf.read_text())
            self.assertEqual(ui.status()['mode'],'resume')
            with patch.object(eng,'patch_one',side_effect=AssertionError('Must not rewrite')):
                app.start()
            self.assertEqual(ui.status()['mode'],'current')
            self.assertTrue(marker.is_file())
            for f,(a,b) in arr.items():self.assertEqual((eng.root/f).read_bytes(),b''.join(b))
            (eng.root/next(iter(arr))).write_bytes(b'changed')
            self.assertEqual(ui.status()['mode'],'changed')
        self.fixture(run)

    def test_cache_guard(self):
        def run(meta,arr,original):
            with self.assertRaises(RuntimeError):ui.execute('clean','222')
            eng.run()
            with self.assertRaisesRegex(RuntimeError,'版本已变化'):ui.execute('clean','111')
            files=list(eng.cache.glob('*.bin'))
            other=eng.cache/('2399831-'+'f'*40+'.bin');other.write_bytes(b'unrelated')
            selected=files[0];original=selected.read_bytes()
            selected.write_bytes(b'x'*len(original))
            with self.assertRaisesRegex(RuntimeError,'缓存内容变化'):ui.execute('clean','222')
            self.assertTrue(all(f.is_file() for f in files))
            selected.write_bytes(original)
            self.assertEqual(len(ui.cache_files()),len(files))
            ui.execute('clean','222')
            self.assertFalse(any(f.exists() for f in files))
            self.assertEqual(other.read_bytes(),b'unrelated')
            self.assertTrue(list(eng.vault.rglob('*.bin')))
            self.assertTrue((eng.vault/'write'/'complete.json').exists())
        self.fixture(run)

    def test_reuse_and_network_retry(self):
        def run(meta,arr,original):
            files=list(eng.cache.glob('*.bin'));self.assertGreater(len(files),2)
            payload={f.stem.split('-')[1]:f.read_bytes() for f in files}
            a,b=files[:2]
            a.unlink();b.write_bytes(b'broken')
            clock=Mock();clock.monotonic.side_effect=iter(range(0,1000000,25))
            requests=[]
            def send(args,**kw):
                self.assertEqual(args[1:5],['-ifrunning','-silent','-url','steam://'])
                self.assertTrue(kw['startupinfo'].dwFlags & dl.subprocess.STARTF_USESHOWWINDOW)
                self.assertEqual(kw['startupinfo'].wShowWindow,dl.subprocess.SW_HIDE)
                for i in range(5,len(args),4):
                    cmd,game,dep,h=args[i:i+4]
                    self.assertEqual((cmd,game),('+download_chunk','2399830'))
                    requests.append(h)
                    data=b'error' if len(requests)==1 else payload[h]
                    (dl.out/f'2399830_{dep}_{h}.chunk').write_bytes(data)
            with patch.object(dl.subprocess,'run',side_effect=send),patch.object(dl,'time',clock):
                dl.main()
                self.assertEqual(len(requests),3)
                self.assertEqual(set(requests),{a.stem.split('-')[1],b.stem.split('-')[1]})
                dl.main()
                self.assertEqual(len(requests),3)
            self.assertEqual(eng.acf.read_bytes(),original)
            self.assertTrue(pf.check_cache(meta['files']))
        self.fixture(run)

    def test_save_snapshot(self):
        def run(meta,arr,original):
            saved=eng.root/'ShooterGame'/'Saved'
            for sub in ('Config','SavedArksLocal','SaveGames','LocalProfiles','Logs'):
                f=saved/sub/'test.data'
                f.parent.mkdir(parents=True);f.write_bytes(b'example')
            dest=self.path/'saves'
            pj.snap_saves(dest)
            entries=eng.state(dest/'saves-sha256.json',{})
            self.assertEqual(len(entries),4)
            for rel,h in entries.items():
                self.assertEqual(ui.hashfile(dest/rel),h)
                self.assertEqual(ui.hashfile(eng.root/rel),h)
        self.fixture(run)

if __name__=='__main__':unittest.main(verbosity=2)
