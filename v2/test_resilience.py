"""Simulated Steam records, interrupted downloads and real temporary file I/O."""
import os
import re
import shutil
import unittest
from copy import deepcopy
from unittest.mock import patch, Mock

import apply_start as app
import bridge as ui
import events
import offline_engine as eng
import preflight as pf
import project as pj
import repair
import steam_blocks as dl
import steam_manifest as sm
import test_v2
import verify_build as vb


class Resilience(unittest.TestCase):
    fixture=test_v2.Tests.fixture

    def test_pause_rollback_before_first_write_and_offline_resume(self):
        def run(m,arr,acf):
            eng.run()
            with patch.object(eng,'patch_one',side_effect=InterruptedError),self.assertRaises(InterruptedError):
                eng.run(True)
            with patch.object(ui,'summary',side_effect=OSError):
                status=ui.status()
                self.assertEqual((status['mode'],status['job']),('resume','111-222'))
                self.assertTrue(status['rollback'])
                for action in ('clean','cache','continue','plan','apply'):
                    with self.assertRaises(RuntimeError):ui.execute(action,'111-222')
            with (patch.object(ui,'open_project',return_value=(eng.workspace,eng.vault)),
                  patch.object(ui,'start') as start,patch.object(ui,'quiet'),patch.object(ui.cfg,'validate_paths'),
                  patch.object(ui,'emit') as emit):
                with self.assertRaises(RuntimeError):ui.worker('111-222')
                ui.execute('rollback','111-222')
                start.assert_not_called()
                emit.assert_called_once_with('rolledBack',build='111',count=4)
                with self.assertRaises(RuntimeError):ui.execute('rollback','111-222')
            self.assertEqual(eng.acf.read_bytes(),acf)
            self.assertFalse(ui.summary())
            for name,(old,_) in arr.items():self.assertEqual((eng.root/name).read_bytes(),b''.join(old))
        self.fixture(run)

    def test_commit_gap_both_directions(self):
        def run(m,arr,acf):
            save=eng.statefile
            for back in (False,True):
                final=eng.vault/('undo' if back else 'write')/'complete.json'
                def cut(f,data):
                    if f==final:raise InterruptedError()
                    save(f,data)
                with patch.object(eng,'statefile',side_effect=cut),self.assertRaises(InterruptedError):eng.run(back)
                self.assertFalse(final.exists())
                self.assertEqual(ui.status()['mode'],'resume')
                self.assertEqual(bool(ui.status().get('rollback')),back)
                raw=eng.acf.read_bytes()
                new=re.sub(rb'"LastUpdated"\s+"[0-9]+"',b'"LastUpdated" "123" "LastPlayed" "55"',raw)
                self.assertNotEqual(raw,new)
                for key in ('appid','buildid','TargetBuildID','SizeOnDisk','manifest','BytesStaged','UpdateResult'):
                    changed=re.sub(b'"'+key.encode()+rb'"\s+"[0-9]+"',b'"'+key.encode()+b'" "999999"',new,count=1)
                    self.assertNotEqual(changed,new)
                    eng.acf.write_bytes(changed)
                    self.assertFalse(eng.finish_interrupted_commit(m,back))
                    self.assertFalse(final.exists())
                for extra in (b'"installdir" "other"',b'"UserConfig" { "BetaKey" "test" }',b'"StagedDepots" { "123" "4" }'):
                    self.assertFalse(sm.same_commit(new.replace(b'"InstalledDepots"',extra+b' "InstalledDepots"'),raw))
                eng.acf.write_bytes(new)
                with patch.object(eng,'patch_one',side_effect=AssertionError('must not rewrite')):
                    if back:eng.run(True)
                    else:app.start()
                self.assertTrue(final.exists())
                self.assertEqual(eng.acf.read_bytes(),new)
        self.fixture(run)

    def test_partial_rollback_and_original_source_stay_pinned(self):
        def run(m,arr,acf):
            real=eng.patch_one
            def cut(*args,**kw):
                def fail(i):raise InterruptedError()
                real(*args,**kw,hook=fail)
            for back in (False,True):
                with patch.object(eng,'patch_one',cut),self.assertRaises(InterruptedError):eng.run(back)
                raw=eng.acf.read_bytes()
                changed=raw.replace(b'"InstalledDepots"',b'"UserConfig" { "Language" "changed" } "InstalledDepots"')
                eng.acf.write_bytes(changed)
                with self.assertRaises(RuntimeError):eng.run(back)
                self.assertEqual(eng.acf.read_bytes(),changed)
                eng.acf.write_bytes(re.sub(rb'"LastUpdated"\s+"[0-9]+"',b'"LastUpdated" "55"',raw))
                eng.run(back)
                for name,data in arr.items():self.assertEqual((eng.root/name).read_bytes(),b''.join(data[0 if back else 1]))
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_commit_gap_modified_file_cannot_finalize(self):
        def run(m,arr,acf):
            eng.run()
            done=eng.vault/'write'/'complete.json'
            done.unlink()
            (eng.root/next(iter(arr))).write_bytes(b'local changes')
            with self.assertRaises(RuntimeError):eng.finish_interrupted_commit(m)
            self.assertFalse(done.exists())
        self.fixture(run)

    def test_exit_rechecks_live_depot_and_accepts_dlc(self):
        def run(m,arr,acf):
            original=acf.replace(b'"size"',b'"dlcappid" "777" "size"',1)
            eng.inspect_old(m,original)
            dlc=acf.replace(b' }\n',b' "dlcappid" "777" }\n',1)
            self.assertIn(b'"dlcappid" "777"',eng.newacf(m,dlc))
            extra=acf.replace(b'"InstalledDepots" {',b'"InstalledDepots" { "1234" { "manifest" "55" "size" "0" }')
            for changed in (extra,acf.replace(b'"InstalledDepots"',b'"StagedDepots" { "123" "4" } "InstalledDepots"')):
                with self.assertRaises(RuntimeError):eng.inspect_old(m,changed)
            second=deepcopy(m)
            second['depots'][1]['newId']='99999'
            with (patch.object(sm,'parts',side_effect=[m,second]) as reads,patch.object(app,'safe_exit') as shutdown,
                  patch.object(app,'run') as start, self.assertRaisesRegex(RuntimeError,'清单已变化')):app.start()
            self.assertEqual(reads.call_count,2)
            shutdown.assert_called_once()
            start.assert_not_called()
            self.assertEqual(eng.acf.read_bytes(),acf)
            self.assertFalse((eng.vault/'write'/'transaction.json').exists())
        self.fixture(run)

    def test_replaced_active_file_with_and_without_progress(self):
        for partial in (False,True):
            def run(m,arr,acf):
                path=eng.root/next(iter(arr))
                real=eng.patch_one
                def cut(*args,**kw):
                    def fail(i):raise InterruptedError()
                    if partial:real(*args,**kw,hook=fail)
                    raise InterruptedError()
                with patch.object(eng,'patch_one',cut),self.assertRaises(InterruptedError):eng.run()
                other=self.path/'external'
                local=b'!'*path.stat().st_size
                other.write_bytes(local)
                os.replace(other,path)
                with self.assertRaisesRegex(RuntimeError,'file changed'):eng.run()
                self.assertEqual(path.read_bytes(),local)
                self.assertEqual(eng.acf.read_bytes(),acf)
            self.fixture(run)

    def test_recovery_from_source_and_atomic_failure(self):
        def run(m,arr,acf):
            dest=next(eng.vault.glob('old-*/*.bin'))
            good=dest.read_bytes()
            self.assertFalse(m.get('pendingRecovery'))
            for corrupt in (b'',b'?'*len(good)):
                dest.write_bytes(corrupt)
                with patch.object(eng.os,'replace',side_effect=OSError('full disk')),self.assertRaises(OSError):
                    repair.fill_recovery(m)
                self.assertEqual(dest.read_bytes(),corrupt)
                repair.fill_recovery(m)
                self.assertEqual(dest.read_bytes(),good)
            self.assertTrue(pf.check_cache(m['files']))
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_partial_download_after_pause_and_abrupt_stop(self):
        for crash in (False,True):
            def run(m,arr,acf):
                f=next(eng.cache.glob('*.bin'))
                data=f.read_bytes();f.unlink()
                dep,h=f.stem.split('-')
                src=dl.out/f'2399830_{dep}_{h}.chunk'
                def send(batch):
                    src.write_bytes(data[:10])
                    if crash:raise InterruptedError()
                def stop():
                    if src.exists():raise events.Paused('pause')
                needed={f:(len(data),h)}
                with (patch.object(dl,'dispatch',send),patch.object(dl,'checkpoint',stop),
                      self.assertRaises(InterruptedError if crash else events.Paused)):
                    dl.transfer(m,needed)
                self.assertFalse(f.exists())
                with patch.object(dl,'dispatch',side_effect=lambda batch:src.write_bytes(data)) as dispatched:
                    dl.transfer(m,needed)
                    dispatched.assert_called_once_with([(dep,h)])
                self.assertEqual(f.read_bytes(),data)
                if crash:
                    # No observed ID before a hard stop. Never dispose of uncertain data.
                    self.assertEqual(next(dl.out.glob('*.partial')).read_bytes(),data[:10])
                else:self.assertFalse(list(dl.out.glob('*.partial')))
                self.assertEqual(eng.acf.read_bytes(),acf)
            self.fixture(run)

    def test_unrelated_or_busy_outputs_are_never_overwritten(self):
        def run(m,arr,acf):
            f=next(eng.cache.glob('*.bin'))
            data=f.read_bytes();f.unlink()
            dep,h=f.stem.split('-')
            src=dl.out/f'2399830_{dep}_{h}.chunk'
            needed={f:(len(data),h)}
            src.write_bytes(b'untouched')
            with patch.object(dl,'dispatch') as dispatch:
                with self.assertRaisesRegex(RuntimeError,'原有同名'):dl.transfer(m,needed)
                journal=dl.Requests(m)
                journal.pending[src.name]=src.stat().st_ino
                journal.save()
                clock=Mock()
                clock.monotonic.side_effect=iter(range(0,100000,22))
                with src.open('ab'),patch.object(dl,'time',clock),self.assertRaisesRegex(RuntimeError,'占用'):
                    dl.transfer(m,needed)
                self.assertGreaterEqual(clock.monotonic.call_count,12)
                other=self.path/'new'
                other.write_bytes(b'changed')
                os.replace(other,src)
                with self.assertRaisesRegex(RuntimeError,'原有同名'):dl.transfer(m,needed)
                self.assertEqual(src.read_bytes(),b'changed')
                src.write_bytes(data)
                dl.transfer(m,needed)
                dispatch.assert_not_called()
                self.assertEqual(src.read_bytes(),data)
                self.assertEqual(f.read_bytes(),data)
        self.fixture(run)

    def test_changed_depot_before_writing_requires_a_new_plan_and_preserves_the_old_one(self):
        def run(m,arr,acf):
            refreshed=deepcopy(m)
            refreshed['depots'][0]['newId']='87654'
            refreshed['files']=[]
            backup=self.path/'backups'
            archive=backup/'Patch-111-222'/'recovery'
            shutil.copytree(eng.vault,archive)
            previous=(archive/'index.json').read_bytes()
            client=self.path/'steam'
            manifests=client/'depotcache'
            manifests.mkdir(parents=True)
            for d in refreshed['depots']:
                for key in ('oldId','newId'):
                    (manifests/f"{d['depot']}_{d[key]}.manifest").touch()
            with (patch.object(ui,'parts',return_value=refreshed),patch.object(ui.cfg,'steam',client),
                  patch.multiple(pj,home=self.path,backups=backup)):
                for failure in (False,True):
                    if failure:eng.statefile(eng.workspace/'verify-error.json',dict(job='111-222',code='hash',name=m['files'][0]['name']))
                    status=ui.status()
                    self.assertEqual(status['mode'],'available')
                    self.assertEqual(status['manifestIssue'],'superseded')
                    self.assertNotIn('failureCode',status)
                    with self.assertRaises(RuntimeError):ui.execute('continue','111-222')
                pj.choose_cycle(refreshed)
                self.assertEqual(pj.folder_id(refreshed),'111-222-r1')
                self.assertEqual((archive/'index.json').read_bytes(),previous)
                (archive/'write').mkdir()
                (archive/'write'/'transaction.json').touch()
                with self.assertRaises(RuntimeError):pj.choose_cycle(dict(refreshed,cycle=0))
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_reapply_uses_new_workspace_and_preserves_prior_rollback(self):
        def run(m,arr,acf):
            eng.run()
            eng.run(True)
            self.assertEqual(eng.acf.read_bytes(),acf)
            base=self.path/'projects'
            backup=self.path/'backups'
            client=self.path/'client'
            manifests=client/'depotcache'
            manifests.mkdir(parents=True)
            for d in m['depots']:
                for key in ('oldId','newId'):
                    (manifests/f"{d['depot']}_{d[key]}.manifest").write_bytes(b'test')
            plans=[pf.load(r) for r in m['files']]
            original=backup/'Patch-111-222'/'recovery'
            shutil.copytree(eng.vault,original)
            before={p:p.read_bytes() for p in original.rglob('*') if p.is_file()}
            source=eng.cache
            def parts():return dict(m,files=[])
            def launch(key):
                work,vault,idx=ui.cfg.configured()
                self.assertEqual(work,base/'111-222-r1')
                self.assertEqual(vault,backup/'Patch-111-222-r1'/'recovery')
                cache=work/'patch-cache'
                shutil.copytree(source,cache)
                for mod in (eng,ui.cfg,app,pf,vb,dl):
                    for k,v in dict(workspace=work,vault=vault,cache=cache,index_hash=idx).items():
                        if hasattr(mod,k):self.stack.enter_context(patch.object(mod,k,v))
                ui.worker(key)
                self.assertTrue((vault/'write'/'complete.json').is_file())
                self.assertFalse((vault/'undo').exists())
            with (patch.multiple(pj,home=base,backups=backup,settings=ui.cfg.settings,steam=client),
                  patch.multiple(ui.cfg,home=base,backups=backup,validate_paths=Mock()),
                  patch.object(ui,'manifest_status',side_effect=lambda r,*a:a),
                  patch.object(ui,'parts',side_effect=parts),patch.object(sm,'parts',side_effect=parts),
                  patch.object(pj,'generate',side_effect=lambda job:iter(plans)),
                  patch.object(ui,'launch_worker',side_effect=launch),patch.object(ui,'require_safe'),
                  patch.object(app,'safe_exit'),patch.object(app.subprocess,'Popen'),patch.object(ui,'emit') as emit):
                base.mkdir()
                self.assertEqual(ui.status()['mode'],'available')
                ui.execute('plan','111-222')
                ui.execute('apply','111-222',emit.call_args.kwargs['approval'])
                self.assertEqual(emit.call_args.args[0],'completed')
                self.assertEqual(ui.status()['mode'],'current')
                self.assertEqual(before,{p:p.read_bytes() for p in original.rglob('*') if p.is_file()})
                for name,(_,after) in arr.items():self.assertEqual((eng.root/name).read_bytes(),b''.join(after))
                with self.assertRaises(RuntimeError):ui.worker('111-222')
        self.fixture(run)

    def test_rollback_blocks_other_titles_even_on_repeat(self):
        def run(m,arr,acf):
            home=self.path/'2399830'
            home.mkdir()
            eng.statefile(home/'active.json',dict(job='111-222-r1',backups=str(self.path)))
            vault=self.path/'Patch-111-222-r1'/'recovery'
            (vault/'undo').mkdir(parents=True)
            (vault/'write').mkdir()
            (vault/'index.json').touch()
            (vault/'write'/'complete.json').touch()
            (vault/'undo'/'transaction.json').touch()
            self.assertEqual(ui.cfg.interrupted(),'2399830')
            (vault/'undo'/'complete.json').touch()
            self.assertEqual(ui.cfg.interrupted(),'')
        self.fixture(run)


if __name__=='__main__':unittest.main(verbosity=2)
