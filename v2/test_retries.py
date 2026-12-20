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
            with (patch.object(dl.shutil,'disk_usage',side_effect=[Mock(free=2**33),Mock(free=2**31)]),
                  self.assertRaisesRegex(RuntimeError,'low cache space')):dl.transfer(m,needed)
            self.assertEqual(dl.dispatch.call_count,1)
            self.assertEqual(src.read_bytes(),b'half')
            self.assertFalse(f.exists())
            self.assertEqual(eng.acf.read_bytes(),acf)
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


if __name__=='__main__':unittest.main(verbosity=2)
