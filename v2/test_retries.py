"""Regression tests for re-planning and Steam output lifetimes. Only synthetic I/O."""
import unittest
from copy import deepcopy
from unittest.mock import Mock,patch
import os
import events
import preflight as pf
import project as pj
import steam_blocks as dl
import offline_engine as eng
import settings as cfg
import test_v2


class RetryTests(unittest.TestCase):
    fixture=test_v2.Tests.fixture

    def simulate(self):
        clock=Mock()
        clock.monotonic.side_effect=iter(range(0,100000,22))
        self.stack.enter_context(patch.object(dl,'time',clock))
        self.stack.enter_context(patch.object(dl,'dispatch',side_effect=AssertionError('unexpected Steam request')))

    def block(self,job='111-222',data=b'expected-data'):
        dl.cache=self.path/job/'patch-cache'
        dl.cache.mkdir(exist_ok=True,parents=True)
        h=eng.digest(data)
        f=dl.cache/f'2399831-{h}.bin'
        return f,dl.out/f'2399830_2399831_{h}.chunk',{f:(len(data),h)}

    def prepare_inputs(self,m):
        client=self.path/'client'
        manifests=client/'depotcache'
        manifests.mkdir(parents=True)
        for d in m['depots']:
            for key in ('oldId','newId'):
                (manifests/f"{d['depot']}_{d[key]}.manifest").write_bytes(b'fixture')
        self.stack.enter_context(patch.multiple(pj,steam=client,home=self.path/'jobs',
                                              backups=self.path/'backups',settings=cfg.settings))
        return manifests,[pf.load(row) for row in m['files']]

    def test_new_manifest_after_interrupted_preparation(self):
        def run(m,arr,acf):
            manifests,plans=self.prepare_inputs(m)
            first=dict(m,files=[])
            def stop(meta):
                yield plans[0]
                raise events.Paused()
            with patch.object(pj,'generate',stop),self.assertRaises(events.Paused):pj.prepare(first)
            _,old=pj.open_project(first)
            prior=(old/'plan-0.json').read_bytes()
            self.assertFalse((old/'index.json').exists())
            fresh=deepcopy(dict(m,files=[]))
            fresh['depots'][0]['newId']='888'
            (manifests/'2399831_888.manifest').write_bytes(b'new')
            with patch.object(pj,'generate',side_effect=lambda m:iter(plans[::-1])):
                pj.preview(fresh)
                pj.prepare(fresh)
            self.assertEqual(pj.folder_id(fresh),'111-222-r1')
            self.assertTrue((pj.open_project(fresh)[1]/'index.json').exists())
            self.assertEqual((old/'plan-0.json').read_bytes(),prior)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_shared_chunk_across_real_job_directories(self):
        def run(m,arr,acf):
            self.simulate()
            _,src,_=self.block()
            src.write_bytes(b'half')
            old=dl.cache/'steam-requests.json'
            eng.statefile(old,dict(job=['111','222',str(dl.out)],pending={src.name:src.stat().st_ino}))
            f,_,needed=self.block('111-333')
            eng.acf.write_bytes(acf.replace(b'"222"',b'"333"'))
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            dl.transfer(dict(m,target='333'),needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertEqual(dl.dispatch.call_count,1)
        self.fixture(run)

    def test_busy_chunk_does_not_stop_other_downloads(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            g,other,second=self.block(data=b'second')
            src.write_bytes(b'half')
            journal=dl.Requests(m);journal.pending[src.name]=src.stat().st_ino;journal.save()
            with src.open('ab') as writer:
                def send(batch):
                    self.assertEqual(batch,[('2399831',eng.digest(b'second'))])
                    other.write_bytes(b'second')
                    writer.close()
                    src.write_bytes(b'expected-data')
                dl.dispatch.side_effect=send
                dl.transfer(m,needed|second)
            self.assertEqual(dl.dispatch.call_count,1)
            self.assertEqual((f.read_bytes(),g.read_bytes()),(b'expected-data',b'second'))
        self.fixture(run)

    def test_repeated_failures_clean_only_tracked_partials_after_verification(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            other=dl.out/('.arkpatch-'+'9'*32+'.partial')
            other.write_bytes(b'user-owned')
            def send(batch):
                self.assertEqual(len(list(dl.out.glob('*.partial'))),dl.dispatch.call_count)
                src.write_bytes(b'half' if dl.dispatch.call_count<4 else b'expected-data')
            dl.dispatch.side_effect=send
            dl.transfer(m,needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertEqual(list(dl.out.glob('*.partial')),[other])
            self.assertEqual(other.read_bytes(),b'user-owned')
        self.fixture(run)

    def test_resume_matching_preparation_but_preserve_unidentified_old_plans(self):
        def run(m,arr,acf):
            manifests,plans=self.prepare_inputs(m)
            first=dict(m,files=[])
            _,legacy=pj.open_project(first)
            legacy.mkdir(parents=True)
            (legacy/'plan-0.json').write_bytes(b'keep me')
            with patch.object(pj,'generate',side_effect=lambda meta:iter(plans)):
                pj.preview(first)
                self.assertEqual(pj.folder_id(first),'111-222-r1')
            def stop(meta):
                yield plans[0]
                raise events.Paused()
            with patch.object(pj,'generate',stop),self.assertRaises(events.Paused):pj.prepare(first)
            _,partial=pj.open_project(first)
            marker=(partial/'plan-0.json').stat().st_ino
            second=dict(m,files=[])
            with patch.object(pj,'generate',side_effect=lambda meta:iter(plans)):
                pj.preview(second)
                pj.prepare(second)
            self.assertEqual(pj.folder_id(second),'111-222-r1')
            self.assertEqual((partial/'plan-0.json').stat().st_ino,marker)
            self.assertEqual((legacy/'plan-0.json').read_bytes(),b'keep me')
        self.fixture(run)

    def test_pause_new_job_uses_only_owned_outputs(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            def stop():
                if src.exists():raise events.Paused()
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'half')
            with patch.object(dl,'checkpoint',stop),self.assertRaises(events.Paused):dl.transfer(m,needed)
            self.assertFalse(f.exists())
            f,_,needed=self.block('111-333-r2')
            eng.acf.write_bytes(acf.replace(b'"222"',b'"333"'))
            changed=dict(m,target='333')
            newout=self.path/'different-client';newout.mkdir()
            with patch.object(dl,'out',newout):
                (newout/src.name).write_bytes(b'another file')
                with self.assertRaisesRegex(RuntimeError,'原有同名'):dl.transfer(changed,needed)
                self.assertEqual((newout/src.name).read_bytes(),b'another file')
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            dl.transfer(changed,needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertFalse(list(dl.out.glob('*.partial')))
            self.assertEqual(dl.dispatch.call_count,2)
        self.fixture(run)

    def test_replaced_partial_is_preserved_even_with_same_bytes_or_timestamp(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            def send(batch):
                if dl.dispatch.call_count<3:
                    src.write_bytes(b'half')
                    return
                first,second=dl.out.glob('*.partial')
                swap=dl.out/'replacement'
                swap.write_bytes(first.read_bytes())
                os.replace(swap,first)
                info=second.stat()
                second.write_bytes(b'user')
                os.utime(second,ns=(info.st_atime_ns,info.st_mtime_ns))
                src.write_bytes(b'expected-data')
            dl.dispatch.side_effect=send
            dl.transfer(m,needed)
            self.assertCountEqual([p.read_bytes() for p in dl.out.glob('*.partial')],[b'half',b'user'])
            self.assertEqual(f.read_bytes(),b'expected-data')
        self.fixture(run)

    def test_defer_busy_partial_and_retry_after_restart(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            opened=[]
            def send(batch):
                if dl.dispatch.call_count==1:src.write_bytes(b'half')
                else:
                    partial=next(dl.out.glob('*.partial'))
                    opened.append(self.stack.enter_context(partial.open('rb')))
                    src.write_bytes(b'expected-data')
            dl.dispatch.side_effect=send
            dl.transfer(m,needed)
            self.assertEqual(opened[0].read(),b'half')
            opened[0].close()
            self.block('111-222-r1')
            dl.transfer(dict(m,cycle=1),{})
            self.assertFalse(list(dl.out.glob('*.partial')))
            self.assertEqual(dl.dispatch.call_count,2)
        self.fixture(run)

    def test_interrupted_after_quarantine_before_dispatch(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            src.write_bytes(b'broken')
            requests=dl.Requests(m)
            requests.pending[src.name]=src.stat().st_ino
            requests.save()
            self.assertTrue(requests.reserve(src,*needed[f]))
            self.assertFalse(src.exists())
            self.assertTrue(list(dl.out.glob('*.partial')))
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            dl.transfer(m,needed)
            self.assertFalse(list(dl.out.glob('*.partial')))
            self.assertEqual(f.read_bytes(),b'expected-data')
        self.fixture(run)

    def test_released_writer_is_retried_and_only_correct_bytes_cached(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            src.write_bytes(b'half')
            journal=dl.Requests(m);journal.pending[src.name]=src.stat().st_ino;journal.save()
            original=eng.ordered_handle
            def transient(path):
                if opened.call_count==1:raise PermissionError('writer')
                return original(path)
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            with patch.object(eng,'ordered_handle',side_effect=transient) as opened:dl.transfer(m,needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertEqual(opened.call_count,2)
            self.assertEqual(dl.dispatch.call_count,1)
        self.fixture(run)

    def test_cross_drive_copy_removes_only_our_verified_output(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            g,other,second=self.block(data=b'second')
            other.write_bytes(b'second')
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            with patch.object(dl,'same_volume',return_value=False):dl.transfer(m,needed|second)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertEqual(g.read_bytes(),other.read_bytes())
            self.assertFalse(src.exists())
        self.fixture(run)

    def test_disk_margin_is_rechecked_before_retry(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'half')
            with (patch.object(dl.shutil,'disk_usage',side_effect=[Mock(free=2**33),Mock(free=2**33),Mock(free=2**31)]),
                  self.assertRaisesRegex(RuntimeError,'low cache space')):dl.transfer(m,needed)
            self.assertEqual(dl.dispatch.call_count,1)
            self.assertEqual(src.read_bytes(),b'half')
            self.assertFalse(f.exists())
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_download_checks_each_batch_and_charges_timed_out_requests(self):
        def run(m,arr,acf):
            self.simulate()
            dl.time.monotonic.side_effect=iter(range(0,100000,44))
            self.block()
            mib=2**20
            needed={dl.cache/f'2399831-{i:040x}.bin':(mib,f'{i:040x}') for i in range(40)}
            calls=[]
            reads=[]
            def dispatch(batch):
                calls.extend(batch)
            def disk_usage(path):
                if path!=dl.out.anchor:return Mock(free=10*2**30)
                reads.append(len(calls))
                return Mock(free=2**31+23*mib)
            with (patch.object(dl,'same_volume',return_value=False),patch.object(dl,'STEAM_STAGE_CAP',20*mib),
                  patch.object(dl.shutil,'disk_usage',side_effect=disk_usage),
                  patch.object(dl,'dispatch',side_effect=dispatch),
                  self.assertRaisesRegex(RuntimeError,'跨盘暂存上限')):
                dl.transfer(m,needed)
            self.assertEqual(len(calls),20)
            self.assertIn(9,reads)
            self.assertIn(18,reads)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_missing_recovery_keeps_version_and_blocks_apply(self):
        import bridge as ui
        def run(m,arr,acf):
            missing=eng.vault.parent/'offline'/'Patch-111-222'/'recovery'
            with patch.object(cfg,'vault',missing),patch.object(ui,'prepare') as prepare:
                status=ui.status()
                self.assertEqual((status['mode'],status['build'],status['target']),('recovery','111','222'))
                self.assertEqual(status['backupPath'],str(missing.parent))
                self.assertFalse(status['canChangeStorage'])
                self.assertFalse(status['canCleanCache'])
                with self.assertRaises(RuntimeError):ui.execute('apply','111-222')
                prepare.assert_not_called()
        self.fixture(run)

    def test_no_cross_job_claim_without_observed_file_id(self):
        def run(m,arr,acf):
            self.simulate()
            _,src,_=self.block()
            journal=dl.Requests(m)
            journal.reserve(src,13,eng.digest(b'expected-data'))
            journal.save()
            src.write_bytes(b'unconfirmed')
            f,_,needed=self.block('111-333')
            eng.acf.write_bytes(acf.replace(b'"222"',b'"333"'))
            with self.assertRaisesRegex(RuntimeError,'原有同名'):dl.transfer(dict(m,target='333'),needed)
            self.assertFalse(f.exists())
            self.assertEqual(src.read_bytes(),b'unconfirmed')
            dl.dispatch.assert_not_called()
        self.fixture(run)

    def test_resumed_valid_owned_chunk_is_moved_same_drive(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            def stop():
                if src.exists():raise events.Paused('pause')
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'half')
            with patch.object(dl,'checkpoint',stop),self.assertRaises(events.Paused):dl.transfer(m,needed)
            ino=src.stat().st_ino
            # Steam finishes writing the same file in place while paused.
            src.write_bytes(b'expected-data')
            self.assertEqual(src.stat().st_ino,ino)
            dl.transfer(m,needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertFalse(src.exists())
            self.assertEqual(dl.dispatch.call_count,1)
            journal=dl.Requests(m)
            self.assertEqual((journal.pending,journal.intents,journal.deferred),({}, {}, []))
        self.fixture(run)

    def test_cross_drive_busy_chunk_deferred_and_cleaned_later(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'expected-data')
            with patch.object(dl,'same_volume',return_value=False),patch.object(dl,'discard_verified',return_value=False):
                dl.transfer(m,needed)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertTrue(src.exists())
            journal_path=next(dl.cache.parent.parent.glob('steam-requests-*.json'))
            saved=eng.state(journal_path,{})
            self.assertEqual(len(saved['deferred']),1)
            self.assertEqual(saved['deferred'][0][0],src.name)
            dl.transfer(dict(m,cycle=1),{})
            self.assertFalse(src.exists())
            self.assertFalse(eng.state(journal_path,{})['deferred'])
        self.fixture(run)

    def test_precheck_cleans_owned_leftover_and_preserves_busy(self):
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            f.write_bytes(b'expected-data')
            # 1) Same inode overwritten with different size or same size/different bytes -> never deleted.
            for tampered in (b'other-size',b'wrong-payload'):
                src.write_bytes(tampered)
                ino=src.stat().st_ino
                journal=dl.Requests(m);journal.pending[src.name]=ino;journal.save()
                dl.transfer(m,needed)
                self.assertTrue(src.exists())
                self.assertEqual(src.stat().st_ino,ino)
                self.assertEqual(src.read_bytes(),tampered)
            # 2) Valid leftover busy via real open handle -> deferred persisted, cleaned on new job.
            src.write_bytes(b'expected-data')
            journal=dl.Requests(m);journal.pending[src.name]=src.stat().st_ino;journal.save()
            with src.open('rb'):
                dl.transfer(m,needed)
            self.assertTrue(src.exists())
            journal_path=next(dl.cache.parent.parent.glob('steam-requests-*.json'))
            self.assertEqual(len(eng.state(journal_path,{})['deferred']),1)
            dl.transfer(dict(m,target='333'),{})
            self.assertFalse(src.exists())
            self.assertFalse(eng.state(journal_path,{})['deferred'])
            # 3) Precheck cleans item 0, pauses at progress() on item 16 -> journal persisted.
            extra={}
            for idx in range(17):
                d=f'blk-{idx:02d}'.encode()
                fp,sp,np=self.block(data=d)
                fp.write_bytes(d)
                extra.update(np)
                if idx==0:
                    s0=sp;s0.write_bytes(d)
                    journal=dl.Requests(m);journal.pending[s0.name]=s0.stat().st_ino;journal.save()
            calls=0
            def stop_on_second(stage,detail,*args,**kw):
                nonlocal calls
                calls+=1
                if calls==2:raise events.Paused('pause')
            with patch.object(dl,'progress',side_effect=stop_on_second),self.assertRaises(events.Paused):
                dl.transfer(m,extra)
            self.assertFalse(s0.exists())
            self.assertNotIn(s0.name,eng.state(journal_path,{})['pending'])
            # 4) Precheck finds busy leftover then pauses at item 16 -> deferred persisted & cleaned on new job.
            s0.write_bytes(b'blk-00')
            journal=dl.Requests(m);journal.pending[s0.name]=s0.stat().st_ino;journal.save()
            calls=0
            with s0.open('rb'),patch.object(dl,'progress',side_effect=stop_on_second),self.assertRaises(events.Paused):
                dl.transfer(m,extra)
            self.assertTrue(s0.exists())
            self.assertEqual(len(eng.state(journal_path,{})['deferred']),1)
            dl.transfer(dict(m,target='333'),{})
            self.assertFalse(s0.exists())
            self.assertFalse(eng.state(journal_path,{})['deferred'])
        self.fixture(run)

    def test_deferred_partial_persisted_across_pause_and_new_target(self):
        def run(m,arr,acf):
            self.simulate()
            d1,d2=b'block-one-111',b'block-two-222'
            f1,s1,n1=self.block(data=d1)
            f2,s2,n2=self.block(data=d2)
            s1.write_bytes(b'old-half')
            journal=dl.Requests(m);journal.pending[s1.name]=s1.stat().st_ino;journal.save()
            calls=0
            def send(batch):
                nonlocal calls
                calls+=1
                if calls==1:s1.write_bytes(d1)
            def stop():
                if f1.exists():raise events.Paused('pause')
            with (patch.object(dl,'checkpoint',stop),patch.object(dl,'discard_verified',return_value=False),
                  self.assertRaises(events.Paused)):
                dl.dispatch.side_effect=send
                dl.transfer(m,n1|n2)
            journal_path=next(dl.cache.parent.parent.glob('steam-requests-*.json'))
            saved=eng.state(journal_path,{})
            self.assertEqual(saved['partials'],{})
            self.assertEqual(len(saved['deferred']),1)
            f2b,_,n2b=self.block('111-333',data=d2)
            eng.acf.write_bytes(acf.replace(b'"222"',b'"333"'))
            dl.dispatch.side_effect=lambda batch:s2.write_bytes(d2)
            dl.transfer(dict(m,target='333'),n2b)
            self.assertEqual(f2b.read_bytes(),d2)
            self.assertFalse(list(dl.out.glob('*.partial')))
            self.assertFalse(eng.state(journal_path,{})['deferred'])
        self.fixture(run)

    def test_transfer_rejects_staged_depots_and_missing_update_flag(self):
        import steam_manifest as sm
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            staged=acf.replace(b'"InstalledDepots"',b'"StagedDepots" { "2399831" { "manifest" "999" } } "InstalledDepots"')
            eng.acf.write_bytes(staged)
            with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,needed)
            no_flag=acf.replace(b'"StateFlags"\t"550"',b'"StateFlags"\t"4"')
            eng.acf.write_bytes(no_flag)
            with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,needed)
            staging_size=acf.replace(b'"StagingSize"\t"0"',b'"StagingSize"\t"128"')
            eng.acf.write_bytes(staging_size)
            with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,needed)
            with self.assertRaisesRegex(RuntimeError,'Steam has staged'):eng.inspect_old(m,staging_size)
            for flag in (64,256,2048,4096,65536,131072,262144,524288,1048576,2097152,4194304,8388608):
                active_flags=str(550|flag).encode()
                modified=acf.replace(b'"StateFlags"\t"550"',b'"StateFlags"\t"'+active_flags+b'"')
                eng.acf.write_bytes(modified)
                with self.subTest(flag=flag):
                    with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,needed)
                    with self.assertRaisesRegex(RuntimeError,'Steam state changed'):eng.inspect_old(m,modified)
                    with self.assertRaisesRegex(RuntimeError,'Steam has staged'):sm.parts()
            dl.dispatch.assert_not_called()
        self.fixture(run)

    def test_parts_handles_reordered_depot_fields_and_rejects_staged_depots(self):
        import steam_manifest as sm
        def run(m,arr,acf):
            reordered='''"AppState"
{
    "appid" "2399830"
    "StateFlags" "518"
    "UpdateResult" "0"
    "buildid" "111"
    "TargetBuildID" "222"
    "SizeOnDisk" "150"
    "LastUpdated" "0"
    "BytesToStage" "0"
    "BytesStaged" "0"
    "BytesToDownload" "0"
    "BytesDownloaded" "0"
    "StagingSize" "0"
    "ScheduledAutoUpdate" "0"
    "InstalledDepots"
    {
        "3059650"
        {
            "dlcappid" "3059650"
            "size" "50"
            "manifest" "11"
        }
        "2399831"
        {
            "size" "100"
            "manifest" "10"
        }
    }
    "UserConfig" { "BetaKey" "" }
}'''
            eng.acf.write_text(reordered,encoding='utf-8')
            def fake_versions(app_id=2399830):
                return ('222',{2399831:'20'}) if app_id==2399830 else ('777',{3059650:'21'})
            with patch('version_index.versions',side_effect=fake_versions):
                parsed=sm.parts()
            self.assertEqual(parsed['depots'],[
                dict(depot=3059650,oldId='11',newId='21',oldSize=50),
                dict(depot=2399831,oldId='10',newId='20',oldSize=100),
            ])
            raw=eng.acf.read_bytes()
            eng.inspect_old(parsed,raw)
            parsed['depots'][0]['newSize']=60
            parsed['depots'][1]['newSize']=120
            updated=eng.newacf(parsed,raw)
            fields=sm.acf_fields(updated)['appstate']
            self.assertEqual(fields['buildid'],'222')
            self.assertEqual(fields['sizeondisk'],'180')
            self.assertEqual(fields['installeddepots']['3059650'],dict(dlcappid='3059650',size='60',manifest='21'))
            self.assertEqual(fields['installeddepots']['2399831'],dict(size='120',manifest='20'))
            eng.acf.write_text(reordered.replace('"InstalledDepots"','"StagedDepots" { "2399831" { "manifest" "999" } } "InstalledDepots"'),encoding='utf-8')
            with patch('version_index.versions',side_effect=fake_versions),self.assertRaisesRegex(RuntimeError,'Steam has staged'):
                sm.parts()
        self.fixture(run)

    def test_preview_uses_steam_out_volume_and_prepare_reuses_unchanged_saves(self):
        from pathlib import Path
        def run(m,arr,acf):
            _,plans=self.prepare_inputs(m)
            fake_out=Path('Z:/steamapps/content')
            def fake_usage(vol):
                return Mock(free=10**12)
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(dl,'out',fake_out),
                  patch.object(pj,'same_volume',side_effect=lambda a,b:a!=fake_out and b!=fake_out),
                  patch.object(pj.shutil,'disk_usage',side_effect=fake_usage) as usage):
                quote=pj.preview(dict(m,files=[]))
            self.assertGreater(quote['space']['steam'],0)
            checked_vols={c.args[0] for c in usage.call_args_list}
            self.assertIn('Z:\\',checked_vols)

            saved_file=eng.root/'ShooterGame'/'Saved'/'Config'/'Game.ini'
            saved_file.parent.mkdir(parents=True,exist_ok=True)
            saved_file.write_bytes(b'x'*(1024*1024))
            first=dict(m,files=[])
            def stop(meta):
                yield plans[0]
                raise events.Paused()
            with patch.object(pj,'generate',stop),self.assertRaises(events.Paused):pj.prepare(first)
            work,v=pj.open_project(first)
            snaps1=list(v.parent.glob('saves-*'))
            self.assertEqual(len(snaps1),1)
            # With backup already verified, preview must not double-charge the 1 MiB save.
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',side_effect=fake_usage)):
                reused_quote=pj.preview(dict(m,files=[]))
            self.assertEqual(reused_quote['saves'],0)
            baseline=reused_quote['space']['cache']+reused_quote['space']['backup']+reused_quote['space']['game']+reused_quote['space']['steam']
            tight=baseline+3*2**30+512*1024
            def tight_usage(vol):
                return Mock(free=tight if vol==v.anchor.upper() else 10**12)
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',side_effect=tight_usage)):
                self.assertEqual(pj.preview(dict(m,files=[]))['saves'],0)
            second=dict(m,files=[])
            with patch.object(pj,'generate',stop),self.assertRaises(events.Paused):pj.prepare(second)
            self.assertEqual(len(list(v.parent.glob('saves-*'))),1)
            saved_file.write_bytes(b'y'*(1024*1024))
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',side_effect=tight_usage),
                  self.assertRaisesRegex(RuntimeError,'没有足够的临时空间')):
                pj.preview(dict(m,files=[]))
            third=dict(m,files=[])
            with patch.object(pj,'generate',side_effect=lambda meta:iter(plans)):pj.prepare(third)
            self.assertEqual(len(list(v.parent.glob('saves-*'))),2)
        self.fixture(run)

    def test_resumed_cross_drive_valid_chunk_reads_chunk_once_before_copy(self):
        from pathlib import Path
        def run(m,arr,acf):
            self.simulate()
            f,src,needed=self.block()
            def stop():
                if src.exists():raise events.Paused('pause')
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'half')
            with patch.object(dl,'checkpoint',stop),self.assertRaises(events.Paused):dl.transfer(m,needed)
            src.write_bytes(b'expected-data')
            real_read=Path.read_bytes
            reads=[]
            def count_read(self_path):
                reads.append(self_path)
                return real_read(self_path)
            with patch.object(dl,'same_volume',return_value=False),patch.object(Path,'read_bytes',count_read):
                dl.transfer(m,needed)
            self.assertEqual(reads.count(src),1)
            self.assertEqual(reads.count(f),1)
            self.assertEqual(f.read_bytes(),b'expected-data')
            self.assertFalse(src.exists())
        self.fixture(run)

    def test_progress_can_pause_without_checking_pause(self):
        def run(m,arr,acf):
            events.pause_path().touch()
            with patch.object(events,'_last',0),patch.object(events,'emit') as emit:
                events.progress('原地写入','test.ucas',1,10,100,force=True,can_pause=True,check_pause=False)
                emit.assert_called_once()
                self.assertTrue(emit.call_args.kwargs['canPause'])
            with patch.object(events,'_last',0),self.assertRaises(events.Paused):
                events.progress('验证','test.ucas',1,10,100,force=True,can_pause=True)
        self.fixture(run)

    def test_newacf_targets_root_fields_only_and_handles_missing_staging_size(self):
        import steam_manifest as sm
        def run(m,arr,acf):
            # Comment between key and value + nested homonymous buildid in UserConfig
            changed=acf.replace(b'"buildid"\t"111"',b'"buildid" // current\n "111"\n "UserConfig" { "buildid" "111" }')
            changed=changed.replace(b'\t"StagingSize"\t"0"\n',b'')
            eng.acf.write_bytes(changed)
            with patch('version_index.versions',return_value=(m['target'],{d['depot']:d['newId'] for d in m['depots']})):
                parsed=sm.parts()
            self.assertEqual(parsed['target'],'222')
            eng.run()
            data=sm.acf_fields(eng.acf.read_bytes())['appstate']
            self.assertTrue((eng.vault/'write'/'complete.json').is_file())
            self.assertEqual((data['buildid'],data['userconfig']['buildid']),('222','111'))
            self.assertNotIn('stagingsize',data)
        self.fixture(run)

    def test_state_rechecked_before_dispatch_and_pause_bit_required(self):
        import steam_manifest as sm
        def run(m,arr,acf):
            self.simulate()
            f,src,one=self.block();src.write_bytes(b'expected-data')
            g,other,two=self.block(data=b'second')
            real=eng.durable
            def during_copy(path,buf):
                real(path,buf)
                if path==f:
                    eng.acf.write_bytes(acf.replace(b'"InstalledDepots"',b'"StagedDepots" { "2399831" { "manifest" "123" } } "InstalledDepots"'))
            after=[]
            def send(batch):
                if sm.acf_fields(eng.acf.read_bytes())['appstate'].get('stageddepots'):after.append(True)
                other.write_bytes(b'second')
            dl.dispatch.side_effect=send
            with patch.object(eng,'durable',side_effect=during_copy):
                with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,one|two)
            self.assertFalse(after)
            # Idle states without pause bit 512 (e.g., 38 = UpdateRequired|UpdateStarted? or 6 = queued) are allowed.
            eng.acf.write_bytes(acf)
            f2,src2,needed=self.block(data=b'third-block')
            def drop_pause(batch):
                eng.acf.write_bytes(acf.replace(b'"StateFlags"\t"550"',b'"StateFlags"\t"38"'))
                src2.write_bytes(b'third-block')
            dl.dispatch.reset_mock();dl.dispatch.side_effect=drop_pause
            dl.transfer(m,needed)
            self.assertEqual(dl.dispatch.call_count,1)
            # Active operation flags still block dispatch immediately.
            f3,src3,needed3=self.block(data=b'fourth-block')
            dl.dispatch.reset_mock()
            for flag in (64,256,65536,131072,524288,1048576,2097152,4194304):
                eng.acf.write_bytes(acf.replace(b'"StateFlags"\t"550"',f'"StateFlags"\t"{2|flag}"'.encode()))
                with self.assertRaisesRegex(RuntimeError,'Steam state changed'):dl.transfer(m,needed3)
            dl.dispatch.assert_not_called()
        self.fixture(run)

    def test_resumed_same_volume_space_busy_precheck_and_readback_retry(self):
        from pathlib import Path
        def run(m,arr,acf):
            self.simulate()
            # 1) Same-volume owned complete chunk does not double-charge space.
            data=b'a'*1048576
            f,src,needed=self.block(data=data)
            def stop():
                if src.exists():raise events.Paused()
            dl.dispatch.side_effect=lambda batch:src.write_bytes(b'half')
            with patch.object(dl,'checkpoint',stop),self.assertRaises(events.Paused):dl.transfer(m,needed)
            ino=src.stat().st_ino
            src.write_bytes(data)
            self.assertEqual(src.stat().st_ino,ino)
            with patch.object(dl.shutil,'disk_usage',return_value=Mock(free=2**31+2**19)):
                dl.transfer(m,needed)
            self.assertFalse(src.exists())
            self.assertTrue(dl.valid(f,*needed[f]))
            # 2) Precheck temporary PermissionError preserves pending ownership.
            f2,src2,n2=self.block(data=b'expected-data')
            src2.write_bytes(b'expected-data');f2.write_bytes(b'expected-data')
            j=dl.Requests(m);j.pending[src2.name]=src2.stat().st_ino;j.save()
            real_id=dl.output_id
            with patch.object(dl,'output_id',side_effect=lambda p:(_ for _ in ()).throw(PermissionError('busy')) if p==src2 else real_id(p)):
                dl.transfer(m,n2)
            self.assertTrue(src2.exists())
            self.assertIn(src2.name,eng.state(j.path,{})['pending'])
            dl.transfer(m,n2)
            self.assertFalse(src2.exists())
            # 3) Transient PermissionError on cache readback retries instead of failing.
            f3,src3,n3=self.block(data=b'readback-ok')
            dl.dispatch.side_effect=lambda batch:src3.write_bytes(b'readback-ok')
            real_read=Path.read_bytes
            hits=[]
            def flaky_read(self_path):
                if self_path==f3 and self_path.exists():
                    hits.append(1)
                    if len(hits)==1:raise PermissionError('av scan')
                return real_read(self_path)
            with patch.object(Path,'read_bytes',flaky_read):
                dl.transfer(m,n3)
            self.assertGreaterEqual(len(hits),2)
            self.assertTrue(dl.valid(f3,*n3[f3]))
        self.fixture(run)

    def test_save_snapshot_resume_and_changed_save_recheck_in_prepare(self):
        def run(m,arr,acf):
            _,plans=self.prepare_inputs(m)
            base=eng.root/'ShooterGame'/'Saved'/'Config';base.mkdir(parents=True,exist_ok=True)
            for i in range(3):(base/f'{i}.ini').write_bytes(bytes([i])*2**20)
            count=0
            def stop_on_third(stage,*a,**kw):
                nonlocal count
                if stage=='备份存档':
                    count+=1
                    if count==3:raise events.Paused()
            def stop_after_saves(meta):
                yield plans[0]
                raise events.Paused()
            for _ in range(2):
                count=0
                with (patch.object(events,'progress',side_effect=stop_on_third),
                      patch.object(pj,'generate',stop_after_saves),
                      self.assertRaises(events.Paused)):
                    pj.prepare(dict(m,files=[]))
            _,v=pj.open_project(m)
            self.assertTrue(list(v.parent.rglob('saves-sha256.json')))
            self.assertFalse(list(v.parent.rglob('saves-partial.json')))
            self.assertEqual(sum(k.stat().st_size for k in v.parent.rglob('*.ini')),3*2**20)
            # Quote reused saves=0, then save changes same size before prepare -> rejected.
            a=dict(m,files=[])
            with patch.object(pj,'generate',side_effect=lambda meta:iter(plans)):
                q=pj.preview(a)
            self.assertEqual(q['saves'],0)
            (base/'0.ini').write_bytes(b'Z'*2**20)
            with patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),self.assertRaisesRegex(RuntimeError,'存档已变化'):
                pj.prepare(a,expected_saves=q['saves'])
            self.assertFalse((v/'index.json').exists())
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',return_value=Mock(free=3*2**30+2**19)),
                  self.assertRaisesRegex(RuntimeError,'没有足够的临时空间')):
                pj.prepare(a)
            self.assertFalse((v/'index.json').exists())
        self.fixture(run)

    def test_partial_snapshot_missing_file_requotes_and_blocks_before_copy(self):
        def run(m,arr,acf):
            _,plans=self.prepare_inputs(m)
            base=eng.root/'ShooterGame'/'Saved'/'Config';base.mkdir(parents=True,exist_ok=True)
            unit=1024*1024
            for i in range(3):(base/f'{i}.ini').write_bytes(bytes([i])*unit)
            count=0
            def pause_on_third(stage,*a,**kw):
                nonlocal count
                if stage=='备份存档':
                    count+=1
                    if count==3:raise events.Paused()
            with patch.object(events,'progress',side_effect=pause_on_third),self.assertRaises(events.Paused):
                pj.prepare(dict(m,files=[]))
            _,v=pj.open_project(m)
            folder=next(v.parent.glob('saves-*/saves-partial.json')).parent
            backups=sorted(folder.rglob('*.ini'))
            self.assertEqual(len(backups),2)
            backups[0].rename(self.path/'removed-backup.ini')
            _,verified=pj.resumable_save_dir(v.parent)
            self.assertEqual(len(verified),1)
            def tight(vol):
                return Mock(free=3*2**30+unit+unit//2 if vol==v.anchor.upper() else 10**12)
            task=dict(m,files=[])
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',side_effect=tight),
                  self.assertRaisesRegex(RuntimeError,'没有足够的临时空间')):
                pj.preview(task)
            self.assertEqual(len(list(v.parent.rglob('*.ini'))),1)
            self.assertFalse((v/'index.json').exists())
            with (patch.object(pj,'generate',side_effect=lambda meta:iter(plans)),
                  patch.object(pj.shutil,'disk_usage',return_value=Mock(free=10**12))):
                q=pj.preview(task)
                self.assertEqual(q['saves'],2*unit)
                pj.prepare(task,expected_saves=q['saves'])
            self.assertTrue((v/'index.json').is_file())
            self.assertEqual(len(list(v.parent.rglob('*.ini'))),3)
            # Also verify snap_saves directly refuses before copying when max_copy is too small.
            extra=self.path/'snap-cap'
            with self.assertRaisesRegex(RuntimeError,'存档已变化'):
                pj.snap_saves(extra,max_copy=unit)
            self.assertFalse(list(extra.rglob('*.ini')))
        self.fixture(run)

    def test_status_reads_top_level_appstate_after_commit_and_rollback(self):
        import bridge as ui
        import version_index as vi
        def run(m,arr,acf):
            self.prepare_inputs(m)
            changed=acf.replace(b'"buildid"\t"111"',b'"buildid" // current\n "111"\n "UserConfig" { "buildid" "111" }')
            eng.acf.write_bytes(changed)
            ver=(m['target'],{d['depot']:d['newId'] for d in m['depots']})
            with (patch.object(vi,'versions',return_value=ver),
                  patch.object(ui,'versions',return_value=ver),
                  patch.object(ui.cfg,'steam',pj.steam),
                  patch.object(ui,'sources',return_value=('fixture',[])),
                  patch.object(ui,'proc',return_value=True)):
                eng.run()
                after=ui.status()
                self.assertEqual((after['build'],after['mode']),('222','current'))
                eng.run(True)
                rolled=ui.status()
                self.assertEqual((rolled['build'],rolled['mode']),('111','available'))
        self.fixture(run)

    def test_unpaused_apply_and_online_worker_stop_early_but_offline_and_resume_work(self):
        import bridge as ui
        import version_index as vi
        def run(m,arr,acf):
            _,plans=self.prepare_inputs(m)
            # Idle queue / disk-full states (StateFlags=6 or 38) without bit 512 are accepted.
            for idle_flag in ('6','38'):
                eng.acf.write_bytes(acf.replace(b'"StateFlags"\t"550"',f'"StateFlags"\t"{idle_flag}"'.encode()))
                with patch.object(ui.cfg,'acf',eng.acf):
                    ui.require_steam_paused()
            # Truly active flags (e.g. Downloading 1048576, UpdateRunning 256) are still rejected.
            active_acf=acf.replace(b'"StateFlags"\t"550"',b'"StateFlags"\t"1048578"')
            eng.acf.write_bytes(active_acf)
            ver=(m['target'],{d['depot']:d['newId'] for d in m['depots']})
            temp_settings=self.path/'not-configured.json'
            with (patch.object(vi,'versions',return_value=ver),
                  patch.object(ui,'versions',return_value=ver),
                  patch.object(ui,'sources',return_value=('fixture',[])),
                  patch.multiple(ui.cfg,steam=pj.steam,settings=temp_settings,backups=pj.backups),
                  patch.object(pj,'settings',temp_settings),
                  patch.object(pj,'generate',side_effect=lambda x:iter(plans)),
                  patch.object(ui.cfg,'validate_paths'),
                  patch.object(ui,'require_safe'),
                  patch.object(ui,'launch_worker') as launched,
                  patch.object(ui,'emit') as emit):
                with self.assertRaisesRegex(RuntimeError,'暂停'):
                    ui.require_steam_paused()
                self.assertFalse(launched.called)
                self.assertFalse(temp_settings.exists())
            # Online worker stops before verify_source when cache is missing and Steam is actively downloading.
            for row in m['files']:
                for f,(sz,h) in pf.unique(pf.load(row)):
                    if f.exists():f.unlink()
            with (patch.object(vi,'versions',return_value=ver),
                  patch.object(ui,'open_project',return_value=(ui.cfg.workspace,ui.cfg.vault)),
                  patch.object(ui,'proc',return_value=True),
                  patch.object(ui,'require_safe'),
                  patch.object(ui,'verify_source') as verified,
                  self.assertRaisesRegex(RuntimeError,'暂停|active operation')):
                ui.worker(pj.jobid(m))
            verified.assert_not_called()
            # Offline cached-only worker still succeeds even when StateFlags=38.
            eng.acf.write_bytes(acf.replace(b'"StateFlags"\t"550"',b'"StateFlags"\t"38"'))
            for row in m['files']:
                for f,(sz,h) in pf.unique(pf.load(row)):
                    f.parent.mkdir(parents=True,exist_ok=True)
                    if not f.exists():
                        for name,(old,new) in arr.items():
                            for b in new:
                                if eng.digest(b)==h:f.write_bytes(b)
            with (patch.object(vi,'versions',return_value=ver),
                  patch.object(ui,'open_project',return_value=(ui.cfg.workspace,ui.cfg.vault)),
                  patch.object(ui,'proc',return_value=False),
                  patch.object(ui,'emit') as emit,
                  patch.object(ui,'start') as started,
                  patch.object(ui.cfg,'validate_paths'),
                  patch.object(ui,'quiet')):
                ui.worker(pj.jobid(m))
                started.assert_called_once()
                self.assertEqual(emit.call_args.args[0],'completed')
            # Interrupted transaction.json resume works when unpaused (offline).
            original=eng.patch_one
            def cut(*a,**kw):
                def stop(n):
                    if n==3:raise InterruptedError()
                kw['hook']=stop
                return original(*a,**kw)
            with patch.object(eng,'patch_one',side_effect=cut),self.assertRaises(InterruptedError):
                eng.run()
            self.assertTrue((eng.vault/'write'/'transaction.json').is_file())
            eng.run()
            self.assertTrue((eng.vault/'write'/'complete.json').is_file())
        self.fixture(run)

    def test_peer_interrupted_blocks_status_actions_and_supports_custom_backups(self):
        import bridge as ui
        def run(m,arr,acf):
            peer_home=self.path/'UniversalPreview'/'2399830'
            peer_home.mkdir(parents=True)
            custom_backups=self.path/'CustomPeerBackups'
            rec=custom_backups/'Patch-111-222'/'recovery'
            for phase in ('write','undo'):
                d=rec/phase;d.mkdir(parents=True,exist_ok=True)
                (rec/'index.json').write_bytes(b'{}')
                (d/'transaction.json').write_bytes(b'{}')
                # Legacy-style active.json omitting 'record' and 'appid'
                eng.statefile(peer_home/'active.json',{'job':'111-222','hash':'a'*64,'backups':str(custom_backups)})
                with (patch.object(ui.cfg,'control_dir',self.path),
                      patch.object(ui.cfg,'home',self.path),
                      patch.object(ui,'sources',return_value=('fixture',[])),
                      patch.object(ui,'proc',return_value=False)):
                    st=ui.status()
                    self.assertEqual(st['mode'],'peer')
                    self.assertEqual(st['peerEdition'],'universal')
                    self.assertEqual(st['peerPhase'],phase)
                    for action in ('plan','apply','continue','clean','cache'):
                        with self.assertRaisesRegex(RuntimeError,'通用版'):
                            ui.execute(action,'111-222')
                    with self.assertRaisesRegex(RuntimeError,'通用版'):
                        ui.worker('111-222')
                    with self.assertRaisesRegex(RuntimeError,'通用版'):
                        eng.run(phase=='undo')
                (d/'complete.json').write_bytes(b'{}')
            # Once both complete, peer is clean.
            with patch.object(ui.cfg,'control_dir',self.path), patch.object(ui.cfg,'home',self.path):
                self.assertIsNone(ui.cfg.peer_interrupted())
        self.fixture(run)

    def test_staging_delta_conflict_preserves_existing_and_recovers_stuck_job(self):
        def run(m,arr,acf):
            store=eng.acf.parent.parent/('ArkPatch-staging-'+m['target'])
            store.mkdir()
            delta=next((eng.acf.parent/'downloading').glob('depot_2399832_*.delta'))
            parked=store/delta.name
            parked.write_bytes(b'previous update metadata')
            # Simulate a job stuck with 4 files already updated and no parked_dir recorded yet.
            marker=eng.vault/'write'/'transaction.json'
            marker.parent.mkdir(parents=True,exist_ok=True)
            ready={'index':eng.index_hash,'files':{},'active':None}
            for row in m['files']:
                p=pf.load(row)
                data=b''.join(arr[row['name']][1])
                (eng.root/row['name']).write_bytes(data)
                ready['files'][row['name']]=eng.statinfo(eng.root/row['name'])
            eng.statefile(marker,ready)
            eng.durable(eng.manifest(m,'original'),acf)
            eng.run()
            self.assertEqual(parked.read_bytes(),b'previous update metadata')
            self.assertTrue((eng.vault/'write'/'complete.json').is_file())
            done=eng.state(eng.vault/'write'/'complete.json',{})
            self.assertIn('parked_dir',done)
            self.assertNotEqual(done['parked_dir'],'ArkPatch-staging-'+m['target'])
            # Rollback restores ONLY this job's delta and leaves pre-existing file intact.
            eng.run(True)
            self.assertEqual(parked.read_bytes(),b'previous update metadata')
            self.assertTrue(delta.is_file())
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_readback_recovery_repairs_written_block_and_refuses_unsafe_cases(self):
        def run(m,arr,acf):
            row=m['files'][0];plan=pf.load(row);path=eng.root/row['name']
            ix=next(i for i,src,_ in plan['forward'] if src<0)
            offset,size,h=plan['target']['chunks'][ix]
            orig=eng.check_build
            def flip_once(p,rec):
                if p==path and rec['sha']==plan['target']['sha']:
                    with path.open('r+b') as f:
                        f.seek(offset);b=f.read(1);f.seek(offset);f.write(bytes([b[0]^1]))
                return orig(p,rec)
            # 1) Single-byte fault in written cached block recovers cleanly at cursor==len(order).
            with patch.object(eng,'check_build',side_effect=flip_once),self.assertRaisesRegex(RuntimeError,'readback'):
                eng.run()
            eng.run()
            self.assertTrue((eng.vault/'write'/'complete.json').is_file())
            for name,(_,after) in arr.items():
                self.assertEqual((eng.root/name).read_bytes(),b''.join(after))
        self.fixture(run)
        def run_refuse_untouched(m,arr,acf):
            row=m['files'][0];plan=pf.load(row);path=eng.root/row['name']
            written={i for i,_,flag in plan['forward'] if flag!=1}
            untouched=next((i for i in range(len(plan['target']['chunks'])) if i not in written),None)
            if untouched is None:return
            u_off,_,_=plan['target']['chunks'][untouched]
            orig=eng.check_build
            def flip_untouched(p,rec):
                if p==path and rec['sha']==plan['target']['sha']:
                    with path.open('r+b') as f:
                        f.seek(u_off);b=f.read(1);f.seek(u_off);f.write(bytes([b[0]^1]))
                return orig(p,rec)
            with patch.object(eng,'check_build',side_effect=flip_untouched),self.assertRaisesRegex(RuntimeError,'readback'):
                eng.run()
            before=path.read_bytes()
            with self.assertRaisesRegex(RuntimeError,'未修改区块'):
                eng.run()
            self.assertEqual(path.read_bytes(),before)
        self.fixture(run_refuse_untouched)
        def run_refuse_missing_source_and_external_edit(m,arr,acf):
            row=m['files'][0];plan=pf.load(row);path=eng.root/row['name']
            ix=next(i for i,src,_ in plan['forward'] if src<0)
            offset,size,h=plan['target']['chunks'][ix]
            orig=eng.check_build
            def flip(p,rec):
                if p==path and rec['sha']==plan['target']['sha']:
                    with path.open('r+b') as f:
                        f.seek(offset);b=f.read(1);f.seek(offset);f.write(bytes([b[0]^1]))
                return orig(p,rec)
            with patch.object(eng,'check_build',side_effect=flip),self.assertRaisesRegex(RuntimeError,'readback'):
                eng.run()
            # Corrupt cached source -> must refuse before touching file.
            cache_file=eng.cache/f"{plan['depot']}-{h}.bin"
            good=cache_file.read_bytes()
            cache_file.write_bytes(b'X'*len(good))
            before=path.read_bytes()
            with self.assertRaisesRegex(RuntimeError,'invalid block|可靠校验来源'):
                eng.run()
            self.assertEqual(path.read_bytes(),before)
            # Restore cache, then modify file externally after readback failure -> must refuse.
            cache_file.write_bytes(good)
            with path.open('r+b') as f:
                f.seek(offset+1);b=f.read(1);f.seek(offset+1);f.write(bytes([b[0]^1]))
            with self.assertRaisesRegex(RuntimeError,'发生变化'):
                eng.run()
        self.fixture(run_refuse_missing_source_and_external_edit)

    def test_parent_child_path_conflicts_rejected_before_mutation(self):
        import hashlib, verify_build as vb
        def run(m,arr,acf):
            # 1) Direct unit checks: case-insensitive & multi-segment conflicts rejected;
            # siblings and prefix-similar names (Bundle vs Bundle2) allowed.
            for bad in (
                [r'Engine\Bundle', r'Engine\Bundle\new.bin'],
                [r'Engine\Bundle', r'engine\bundle\sub\new.bin'],
                [r'Engine\Bundle\old.bin', r'Engine\Bundle'],
            ):
                with self.assertRaisesRegex(RuntimeError,'文件与目录同名切换'):
                    pf.check_path_hierarchy(bad)
            pf.check_path_hierarchy([r'Engine\Dir\a.bin', r'Engine\Dir\b.bin'])
            pf.check_path_hierarchy([r'Engine\Bundle', r'Engine\Bundle2'])
            pf.check_path_hierarchy([r'Engine\Bundle', r'Engine\Bundle2\new.bin'])
            # 2) Cross-depot conflict caught in generate()/preview() before yielding plans.
            old_path=eng.root/'Engine'/'Bundle'
            old_path.parent.mkdir(parents=True,exist_ok=True)
            old_path.write_bytes(b'old-data')
            sib_path=eng.root/'Engine'/'Bundle2'
            sib_path.write_bytes(b'sib-data')
            rec_old=test_v2.test_offline.create([b'old-data'])
            rec_sib=test_v2.test_offline.create([b'sib-data'])
            rec_new=test_v2.test_offline.create([b'new-data'])
            blobs={
                (2399831,'101'):{r'Engine\Bundle':rec_old, r'Engine\Bundle2':rec_sib},
                (2399831,'201'):{r'Engine\Bundle2':rec_sib},
                (2399832,'102'):{},
                (2399832,'202'):{r'engine\bundle\new.bin':rec_new},
            }
            meta=dict(m,depots=[
                dict(depot=2399831,oldId='101',newId='201',oldSize=16),
                dict(depot=2399832,oldId='102',newId='202',oldSize=0),
            ],files=[])
            with (patch.object(pj,'read_manifest',side_effect=lambda _,dep,mid:blobs[(dep,mid)]),
                  self.assertRaisesRegex(RuntimeError,'文件与目录同名切换')):
                list(pj.generate(meta))
            # Non-conflicting sibling Bundle2 + Bundle2\new.bin? No, Bundle + Bundle2\new.bin is allowed.
            blobs_ok={
                (2399831,'101'):{r'Engine\Bundle':rec_old},
                (2399831,'201'):{r'Engine\Bundle':rec_old},
                (2399832,'102'):{},
                (2399832,'202'):{r'Engine\Bundle2\new.bin':rec_new},
            }
            meta_ok=dict(m,depots=[
                dict(depot=2399831,oldId='101',newId='201',oldSize=8),
                dict(depot=2399832,oldId='102',newId='202',oldSize=0),
            ],files=[])
            with patch.object(pj,'read_manifest',side_effect=lambda _,dep,mid:blobs_ok[(dep,mid)]):
                self.assertEqual(len(list(pj.generate(meta_ok))),1)
            # 3) Legacy pre-built index with Engine\Bundle -> Engine\Bundle\new.bin rejected by verify() and run().
            import json
            work=self.path/'legacy-conflict'/'work';vault=self.path/'legacy-conflict'/'vault'
            work.mkdir(parents=True);vault.mkdir(parents=True)
            plans=[
                dict(depot=2399831,name=r'Engine\Bundle',old=rec_old,target=dict(absent=True,size=0,sha=None,chunks=[]),forward=[],reverse=[[0,-1,0]]),
                dict(depot=2399831,name=r'Engine\Bundle\new.bin',old=dict(absent=True,size=0,sha=None,chunks=[]),target=rec_new,forward=[[0,-1,0]],reverse=[]),
            ]
            files=[]
            for i,pl in enumerate(plans):
                raw=json.dumps(pl,separators=(',',':')).encode()
                (vault/f'plan-{i}.json').write_bytes(raw)
                files.append(dict(name=pl['name'],depot=2399831,filename=f'plan-{i}.json',digest=hashlib.sha256(raw).hexdigest()))
            idx_raw=json.dumps(dict(build='111',target='222',depots=[dict(depot=2399831,oldId='101',newId='201',oldSize=8,newSize=8)],files=files)).encode()
            (vault/'index.json').write_bytes(idx_raw)
            idx_hash=hashlib.sha256(idx_raw).hexdigest()
            eng.statefile(work/'old-verified.json',dict(index=idx_hash,files={r['name']:None for r in files}))
            with (patch.object(vb,'vault',vault),patch.object(vb,'index_hash',idx_hash),
                  patch.object(pf,'vault',vault),patch.object(pf,'index_hash',idx_hash),
                  self.assertRaisesRegex(RuntimeError,'文件与目录同名切换')):
                vb.verify()
            self.assertEqual(old_path.read_bytes(),b'old-data')
            self.assertEqual(sib_path.read_bytes(),b'sib-data')
            self.assertFalse((vault/'write'/'transaction.json').exists())
            import re
            single_acf=re.sub(rb'"SizeOnDisk"\s+"\d+"',b'"SizeOnDisk" "8"',acf.split(b'"InstalledDepots"')[0])
            single_acf+=b'"InstalledDepots" { "2399831" { "manifest" "101" "size" "8" } }\n}\n'
            eng.acf.write_bytes(single_acf)
            with (patch.object(eng,'vault',vault),patch.object(eng,'workspace',work),patch.object(eng,'index_hash',idx_hash),
                  patch.object(pf,'vault',vault),patch.object(pf,'index_hash',idx_hash),
                  self.assertRaisesRegex(RuntimeError,'文件与目录同名切换')):
                eng.run()
            self.assertEqual(old_path.read_bytes(),b'old-data')
            self.assertFalse((vault/'write'/'transaction.json').exists())
        self.fixture(run)

    def test_park_wal_and_multi_block_repair_pause_resume(self):
        from pathlib import Path
        def run_park(m,arr,acf):
            folder=eng.acf.parent/'downloading'
            store=eng.staging_root(m);folder.rename(store);folder.mkdir()
            before={p.name:p.read_bytes() for p in store.glob('*.delta')}
            eng.run();eng.run(True)
            self.assertEqual({p.name:p.read_bytes() for p in store.glob('*.delta')},before)
            self.assertEqual(list(folder.iterdir()),[])
        self.fixture(run_park)
        def run_multi_repair(m,arr,acf):
            from layout import layout
            row=m['files'][0];plan=pf.load(row);path=eng.root/row['name']
            blocks,byindex,order,save=layout(plan,False)
            protectset=set(save)
            idxs=[i for i in order if byindex[i]<0 or i in protectset][:2]
            self.assertEqual(len(idxs),2)
            offs=[blocks[i][0] for i in idxs]
            orig=eng.check_build
            def flip_two(p,rec):
                if p==path and rec['sha']==plan['target']['sha']:
                    with path.open('r+b') as f:
                        for off in offs:
                            f.seek(off);b=f.read(1);f.seek(off);f.write(bytes([b[0]^1]))
                return orig(p,rec)
            with patch.object(eng,'check_build',side_effect=flip_two),self.assertRaisesRegex(RuntimeError,'readback'):
                eng.run()
            # Pause right after the first block is repaired (when checkpoint runs for the second block).
            prog=eng.vault/'write'/row['filename']
            real_cp=events.checkpoint
            seen=[]
            def pause_before_second():
                real_cp()
                log=eng.state(prog,{})
                if log.get('repair_plan') and 'repairing_block' not in log:
                    seen.append(1)
                    if len(seen)==2:raise events.Paused('simulated pause between blocks')
            with patch.object(events,'checkpoint',side_effect=pause_before_second),self.assertRaises(events.Paused):
                eng.run()
            # External edit to the still-pending second block must be rejected.
            snap=path.read_bytes()
            with path.open('r+b') as f:
                f.seek(offs[1]+1);b=f.read(1);f.seek(offs[1]+1);f.write(bytes([b[0]^1]))
            edited=path.read_bytes()
            with self.assertRaisesRegex(RuntimeError,'外部修改'):
                eng.run()
            self.assertEqual(path.read_bytes(),edited)
            # Restore the pre-edit bytes and resume -> finishes block 2, commits, rolls back cleanly.
            path.write_bytes(snap)
            eng.run()
            self.assertTrue((eng.vault/'write'/'complete.json').is_file())
            for name,(_,after) in arr.items():
                self.assertEqual((eng.root/name).read_bytes(),b''.join(after))
            eng.run(True)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run_multi_repair)

    def test_inflight_repair_edit_preserved_and_peer_missing_shows_peer(self):
        import bridge as ui
        def run_inflight(edit):
            def run(m,arr,acf):
                row=m['files'][0];plan=pf.load(row);path=eng.root/row['name']
                ix=next(i for i,src,_ in plan['forward'] if src<0)
                off=plan['target']['chunks'][ix][0]
                orig=eng.check_build
                def flip(p,rec):
                    if p==path and rec['sha']==plan['target']['sha']:
                        with path.open('r+b') as f:
                            f.seek(off);b=f.read(1);f.seek(off);f.write(bytes([b[0]^1]))
                    return orig(p,rec)
                with patch.object(eng,'check_build',side_effect=flip),self.assertRaisesRegex(RuntimeError,'readback'):
                    eng.run()
                real_sf=eng.statefile
                def cut(p,data):
                    real_sf(p,data)
                    if isinstance(data,dict) and data.get('repairing_block') is not None:
                        raise InterruptedError('stop after intent')
                with patch.object(eng,'statefile',cut),self.assertRaises(InterruptedError):
                    eng.run()
                if edit:
                    with path.open('r+b') as f:f.seek(off+16);f.write(b'USEREDIT')
                    snap=path.read_bytes()
                    with self.assertRaisesRegex(RuntimeError,'无法确认|外部修改'):
                        eng.run()
                    self.assertEqual(path.read_bytes(),snap)
                    self.assertEqual(eng.acf.read_bytes(),acf)
                else:
                    eng.run()
                    self.assertTrue((eng.vault/'write'/'complete.json').is_file())
            self.fixture(run)
        run_inflight(True)
        run_inflight(False)
        def run_peer_missing(m,arr,acf):
            marker=eng.vault/'write'/'transaction.json'
            marker.parent.mkdir(parents=True,exist_ok=True)
            eng.statefile(marker,{'index':eng.index_hash,'files':{},'active':None})
            peer_home=self.path/'UniversalPreview'/'2399830';peer_home.mkdir(parents=True)
            peer_backups=self.path/'PeerBackups'
            rec=peer_backups/'Patch-111-222'/'recovery';rec.mkdir(parents=True)
            (rec/'index.json').write_bytes(b'{}')
            eng.statefile(peer_home/'active.json',{'job':'111-222','backups':str(peer_backups)})
            moved=rec.rename(rec.parent/'offline')
            with (patch.object(ui.cfg,'control_dir',self.path),
                  patch.object(ui.cfg,'home',self.path),
                  patch.object(ui,'sources',return_value=('fixture',[])),
                  patch.object(ui,'proc',return_value=False)):
                st=ui.status()
                self.assertEqual(st['mode'],'peer')
                self.assertEqual(st['peerPhase'],'missing')
                with self.assertRaisesRegex(RuntimeError,'备份盘'):
                    ui.execute('continue','111-222')
                moved.rename(rec)
                self.assertEqual(ui.status()['mode'],'resume')
        self.fixture(run_peer_missing)


    def test_cross_drive_steam_stage_cap_and_detailed_space_errors(self):
        from pathlib import Path
        import repair
        def run(m,arr,acf):
            big=10*2**30
            fake_plan=deepcopy(pf.load(m['files'][0]))
            h='a'*40
            fake_plan['old']={'size':0,'sha':'0'*40,'chunks':[],'absent':True}
            fake_plan['target']={'size':big,'sha':'1'*40,'chunks':[[0,big,h]]}
            fake_plan['forward']=[[0,-1,0]]
            fake_plan['reverse']=[]
            fake_out=Path('Z:/steamapps/content')
            # Z: has 2 GiB + 600 MiB free -> passes with 512 MiB cap even for a 10 GiB patch!
            enough_z=2*2**30+600*2**20
            tight_z=2*2**30+100*2**20
            def usage(free_z):
                return lambda vol: Mock(free=free_z if str(vol).upper().startswith('Z:') else 50*2**30)
            with (patch.object(pj,'generate',return_value=iter([fake_plan])),
                  patch.object(dl,'out',fake_out),
                  patch.object(pj,'same_volume',return_value=False),
                  patch.object(pj.shutil,'disk_usage',side_effect=usage(enough_z))):
                quote=pj.preview(dict(m,files=[]))
            self.assertEqual(quote['space']['steam'],dl.STEAM_STAGE_CAP)
            self.assertEqual(quote['space']['cache'],big)
            with (patch.object(pj,'generate',return_value=iter([fake_plan])),
                  patch.object(dl,'out',fake_out),
                  patch.object(pj,'same_volume',return_value=False),
                  patch.object(pj.shutil,'disk_usage',side_effect=usage(tight_z)),
                  self.assertRaises(RuntimeError) as ctx):
                pj.preview(dict(m,files=[]))
            msg=str(ctx.exception)
            for token in ('Z:\\','没有足够的临时空间','Steam 盘临时暂存','当前可用','还差约','释放空间'):
                self.assertIn(token,msg)
            # Check transfer() reserve check also uses the 512 MiB cap on cross-drive Steam volume.
            self.simulate()
            f=eng.cache/f"{fake_plan['depot']}-{h}.bin"
            needed={f:(big,h)}
            with (patch.object(dl,'out',fake_out),
                  patch.object(dl,'same_volume',return_value=False),
                  patch.object(dl.shutil,'disk_usage',side_effect=usage(tight_z)),
                  self.assertRaisesRegex(RuntimeError,'Steam 所在磁盘空间不足')):
                dl.transfer(m,needed)
            # Check repair.estimate() also caps Steam staging space.
            row=m['files'][0]
            p=pf.load(row)
            name=p['name']
            scan={'index':eng.index_hash,'files':{r['name']:repair.statinfo(eng.root/r['name']) for r in m['files']},
                  'bad':{name:[[0,'0'*64]]}}
            with (patch.object(dl,'out',fake_out),
                  patch.object(dl,'same_volume',return_value=False),
                  patch.object(repair,'original',return_value=b''),
                  patch.object(dl,'valid',return_value=False),
                  patch.object(repair.shutil,'disk_usage',side_effect=lambda vol:Mock(free=2*2**30+512*2**20+1024 if vol.upper().startswith('Z:') else 50*2**30))):
                rquote,_=repair.estimate(m,scan)
            self.assertEqual(rquote['extra'],min(p['old']['chunks'][0][1],dl.STEAM_STAGE_CAP))
        self.fixture(run)

    def test_clean_cache_unlocked_when_update_available_and_blocked_when_active(self):
        import bridge as ui
        def run(m,arr,acf):
            eng.run()
            # Completed job on build 222, now Steam offers 222 -> 333.
            new_acf=acf.replace(b'"buildid"\t"111"',b'"buildid"\t"222"').replace(b'"TargetBuildID"\t"222"',b'"TargetBuildID"\t"333"')
            eng.acf.write_bytes(new_acf)
            eng.statefile(ui.cfg.settings,{'job':'111-222','hash':eng.index_hash,'game':str(eng.root),'cache':str(self.path),'backups':str(eng.vault.parents[1])})
            marker_copy=eng.vault.parents[1]/'Patch-111-222'/'recovery'/'write'/'complete.json'
            marker_copy.parent.mkdir(parents=True,exist_ok=True)
            for name in ('index.json','write/transaction.json','write/complete.json'):
                (marker_copy.parent.parent/name).write_bytes((eng.vault/name).read_bytes())
            # Simulate switching working directory after completion; cleaning old cache must still succeed.
            alt=self.path/'new-storage'/'Cache';alt.mkdir(parents=True)
            with (patch.object(ui.cfg,'home',alt),
                  patch.object(ui.cfg,'job_cache_root',self.path),
                  patch.object(ui,'versions',return_value=('333',{})),
                  patch.object(ui,'sources',return_value=('fixture',[])),
                  patch.object(ui,'manifest_status',side_effect=lambda r,mode,title,detail,**kw:(mode,title,detail))):
                st=ui.status()
                self.assertEqual(st['mode'],'available')
                self.assertTrue(st['canCleanCache'])
                self.assertTrue(st['canChangeStorage'])
                files=list(eng.cache.glob('*.bin'))
                self.assertTrue(files)
                ui.execute('clean','222')
                self.assertFalse(any(f.exists() for f in files))
                self.assertTrue(list(eng.vault.rglob('*.bin')))
                self.assertFalse(ui.status()['canCleanCache'])
        self.fixture(run)

    def test_storage_validation_auto_default_and_unfinished_guard(self):
        import bridge as ui
        def run(m,arr,acf):
            steam_dir=self.path/'Steam';steam_dir.mkdir()
            apps_dir=steam_dir/'steamapps';apps_dir.mkdir()
            game_dir=apps_dir/'common'/'Game';game_dir.mkdir(parents=True)
            fake_acf=apps_dir/'appmanifest_2399830.acf';fake_acf.write_text('')
            # Drive root normalizes to ArkPatchData.
            self.assertEqual(cfg.normalize_storage_target('H:\\'),cfg.Path('H:\\ArkPatchData'))
            for bad in ('relative',r'\\server\share\dir',str(steam_dir),str(steam_dir/'sub'),str(apps_dir),str(game_dir),str(self.path)):
                with self.assertRaises(cfg.PathIssue):
                    cfg.validate_storage_choice(bad,steam_dir,game_dir,fake_acf,apps_dir)
            good=self.path/'GoodData'
            self.assertEqual(cfg.validate_storage_choice(str(good),steam_dir,game_dir,fake_acf,apps_dir),good)
            # Non-system fixed drive auto-selects <drive>:\ArkPatchData when no active job exists.
            other_root=cfg.Path('Z:\\SteamLibrary\\steamapps\\common\\ARK Survival Ascended')
            other_acf=cfg.Path('Z:\\SteamLibrary\\steamapps\\appmanifest_2399830.acf')
            with (patch.dict(os.environ,{'ARKPATCH_STORAGE':'','ARKPATCH_BACKUPS':''}),
                  patch.object(cfg,'storage_file',self.path/'no-storage.json'),
                  patch.object(cfg,'control_dir',self.path/'ctrl'),
                  patch.object(cfg.ctypes.windll.kernel32,'GetDriveTypeW',return_value=3),
                  patch.object(cfg,'validate_storage_choice',return_value=cfg.Path('Z:\\ArkPatchData'))):
                chosen,source,d_dir,b_dir=cfg.default_storage_paths(steam_dir,other_root,other_acf,apps_dir)
            self.assertEqual((chosen,source,d_dir,b_dir),(cfg.Path('Z:\\ArkPatchData'),'auto',cfg.Path('Z:\\ArkPatchData\\Cache'),cfg.Path('Z:\\ArkPatchData\\Backups')))
            # Unfinished active.json preserves legacy paths instead of auto-switching.
            ctrl=self.path/'ctrl2';ctrl.mkdir()
            legacy_bak=self.path/'LegacyBak'
            eng.statefile(ctrl/'active.json',{'job':'111-222','hash':'a'*64,'backups':str(legacy_bak)})
            with (patch.dict(os.environ,{'ARKPATCH_STORAGE':'','ARKPATCH_BACKUPS':''}),
                  patch.object(cfg,'storage_file',ctrl/'storage.json'),
                  patch.object(cfg,'control_dir',ctrl)):
                _,source,d_dir,b_dir=cfg.default_storage_paths(steam_dir,other_root,other_acf,apps_dir)
            self.assertEqual((source,d_dir,b_dir),('legacy',ctrl,legacy_bak))
            # Unfinished task blocks set_storage.
            with patch.object(ui.cfg,'settings',ctrl/'active.json'),self.assertRaisesRegex(RuntimeError,'未完成'):
                ui.set_storage(str(good))
            # Completed job allows changing storage, and configured() keeps reading completed report.
            rec=legacy_bak/'Patch-111-222'/'recovery';(rec/'write').mkdir(parents=True)
            (rec/'write'/'complete.json').write_bytes(b'{}')
            active=ctrl/'active.json'
            self.assertTrue(cfg.has_unfinished_active(active))
            eng.run()
            eng.statefile(active,dict(appid=cfg.APP_ID,job='111-222',hash=eng.index_hash,
                                      game=str(eng.root),backups=str(legacy_bak)))
            for name in ('index.json','write/transaction.json','write/complete.json'):
                (rec/name).write_bytes((eng.vault/name).read_bytes())
            self.assertFalse(cfg.has_unfinished_active(active))
            eng.run(True)
            (rec/'undo').mkdir()
            (rec/'undo'/'transaction.json').write_bytes((eng.vault/'undo'/'transaction.json').read_bytes())
            self.assertTrue(cfg.has_unfinished_active(active))
            (rec/'undo'/'complete.json').write_bytes(b'{}')
            self.assertTrue(cfg.has_unfinished_active(active))
            (rec/'undo'/'complete.json').write_bytes((eng.vault/'undo'/'complete.json').read_bytes())
            self.assertFalse(cfg.has_unfinished_active(active))
            new_store=self.path/'NewStore'
            with (patch.object(ui.cfg,'settings',ctrl/'active.json'),
                  patch.object(ui.cfg,'storage_file',ctrl/'storage.json'),
                  patch.object(ui.cfg,'client_path',return_value=steam_dir),
                  patch.object(ui.cfg,'find_game',return_value=game_dir),
                  patch.object(ui,'emit') as out):
                ui.set_storage(str(new_store))
            self.assertEqual(out.call_args.kwargs['storagePath'],str(new_store))
            self.assertEqual(cfg.read_storage_root(ctrl/'storage.json'),new_store)
            # Peer interrupted blocks set_storage.
            with (patch.object(ui.cfg,'settings',self.path/'none.json'),
                  patch.object(ui.cfg,'peer_interrupted',return_value={'phase':'write','edition':'universal','app':'2399830'}),
                  self.assertRaisesRegex(RuntimeError,'通用版')):
                ui.set_storage(str(new_store))
        self.fixture(run)


    def test_rescan_even_when_file_id_size_and_mtime_are_unchanged(self):
        import time
        import verify_build as vb
        def run(m,arr,acf):
            row=m['files'][0]
            target=eng.root/row['name']
            stamp=time.time()-3600
            os.utime(target,(stamp,stamp))
            vb.verify(scan=True)
            before=target.stat()
            data=bytearray(target.read_bytes())
            data[0]^=1
            target.write_bytes(data)
            os.utime(target,ns=(before.st_atime_ns,before.st_mtime_ns))
            cert=eng.state(eng.workspace/'old-verified.json',{})
            self.assertEqual(vb.statinfo(target),cert['files'][row['name']])
            # Include the metadata-only certificate used by preview.10.
            cert.update(complete=True,verified_ns=time.time_ns())
            eng.statefile(eng.workspace/'old-verified.json',cert)
            self.assertIn(row['name'],vb.verify(scan=True)['bad'])
            with self.assertRaises(vb.VerificationError):vb.verify()
            self.assertEqual(target.read_bytes(),data)
            self.assertFalse((eng.vault/'write'/'transaction.json').exists())
        self.fixture(run)

    def test_elevated_steam_mismatch_blocked_with_clear_message(self):
        import bridge as ui
        import apply_start as starter
        def run(m,arr,acf):
            # Non-elevated self + elevated steam.exe -> mismatch True
            with (patch.object(dl,'steam_pids',return_value=[4242]),
                  patch.object(dl,'_process_elevation',side_effect=lambda pid:(False,0) if pid==os.getpid() else (True,0))):
                self.assertTrue(dl.steam_elevated_mismatch())
                with self.assertRaisesRegex(RuntimeError,'管理员权限'):
                    ui.require_safe()
                with (patch.object(starter,'proc',return_value=True),
                      patch.object(starter.subprocess,'check_output',return_value=b''),
                      self.assertRaisesRegex(RuntimeError,'管理员权限')):
                    starter.safe_exit()
            # Access denied (err=5) when querying steam.exe -> mismatch True
            with (patch.object(dl,'steam_pids',return_value=[4242]),
                  patch.object(dl,'_process_elevation',side_effect=lambda pid:(False,0) if pid==os.getpid() else (None,5))):
                self.assertTrue(dl.steam_elevated_mismatch())
            # Elevated self -> mismatch False
            with (patch.object(dl,'steam_pids',return_value=[4242]),
                  patch.object(dl,'_process_elevation',side_effect=lambda pid:(True,0))):
                self.assertFalse(dl.steam_elevated_mismatch())
        self.fixture(run)


if __name__=='__main__':unittest.main(verbosity=2)
