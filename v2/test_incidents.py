"""Regressions for old UCAS failures and the Steam exit / continue loop."""
from unittest.mock import patch,Mock
import unittest
import apply_start as starter
import bridge as ui
import offline_engine as eng
import steam_manifest as sm
import test_v2
from verify_build import VerificationError


class IncidentTests(unittest.TestCase):
    fixture=test_v2.Tests.fixture

    def test_hash_failure_blocks_download_and_retry_until_original_restored(self):
        def exercise(meta,arr,original):
            row=meta['files'][0]
            file=eng.root/row['name']
            original_file=file.read_bytes()
            saved_blocks=list(eng.cache.glob('*.bin'))
            second=len(arr[row['name']][0][0])
            bad=bytearray(original_file)
            bad[second]^=1
            file.write_bytes(bad)
            verified=eng.workspace/'old-verified.json'
            verified.unlink()
            with (patch.object(ui,'open_project',return_value=(eng.workspace,eng.vault)),
                  patch.object(ui,'parts',return_value=meta),patch.object(ui,'require_safe'),
                  patch.object(ui,'manifest_status',side_effect=lambda r,*s,**kw:s),
                  patch.object(ui,'emit') as emit,patch.object(ui,'fetch') as fetch,
                  patch.object(ui,'start') as start,patch.object(ui,'launch_worker') as launch):
                ui.worker('111-222')
                self.assertEqual(emit.call_args.args[0],'repairPlan')
                self.assertEqual(emit.call_args.kwargs['blocks'],1)
                emit.reset_mock()
                status=ui.status()
                self.assertEqual(status['mode'],'repair')
                self.assertEqual(status['failureFile'],file.name)
                with self.assertRaises(RuntimeError):ui.execute('continue','111-222')
                with self.assertRaises(VerificationError):ui.execute('recheck','111-222')
                status=ui.status()
                self.assertEqual((status['failureCode'],status['failureOffset']),('chunk',second))
                self.assertEqual(file.read_bytes(),bad)
                file.write_bytes(original_file)
                ui.execute('recheck','111-222')
                emit.assert_called_once_with('rechecked')
                self.assertFalse(verified.exists())
                self.assertEqual(ui.status()['mode'],'continue')
                launch.assert_not_called();fetch.assert_not_called();start.assert_not_called()
                self.assertEqual(eng.acf.read_bytes(),original)
                self.assertTrue(all(f.exists() for f in saved_blocks))
                self.assertFalse((eng.vault/'write'/'transaction.json').exists())
        self.fixture(exercise)

    def test_legacy_marker_stale_job_and_write_recovery_precedence(self):
        def exercise(meta,arr,original):
            failure=dict(job='111-222',name=meta['files'][0]['name'],code='hash')
            marker=eng.workspace/'verify-error.json'
            eng.statefile(marker,failure)
            self.assertEqual(ui.status()['mode'],'repair')
            self.assertEqual(ui.classify({},True,True,failure)[0],'resume')
            self.assertEqual(ui.classify(dict(beta=True),True,False,failure)[0],'branch')
            self.assertEqual(ui.classify(dict(flags=550,touched=True),True,False,failure)[0],'waiting')
            for values in [dict(job='111-333'),dict(index='x'),dict(name=r'C:\private\file.ucas')]:
                eng.statefile(marker,dict(failure,**values))
                self.assertIsNone(ui.verification_failure(meta))
        self.fixture(exercise)

    def test_missing_and_resized_files_reported(self):
        def exercise(meta,arr,original):
            file=eng.root/meta['files'][0]['name']
            for why in ('size','missing'):
                if why=='size':file.write_bytes(b'truncated')
                else:file.unlink()
                with self.assertRaises(VerificationError) as err:ui.verify_source(meta)
                self.assertEqual(err.exception.code,why)
                self.assertEqual(ui.status()['failureCode'],why)
                self.assertEqual(eng.acf.read_bytes(),original)
        self.fixture(exercise)

    def test_cached_continue_without_running_steam_commits_only_after_validation(self):
        def exercise(meta,arr,original):
            with (patch.object(ui,'open_project',return_value=(eng.workspace,eng.vault)),
                  patch.object(ui,'parts',return_value=meta),patch.object(sm,'parts',return_value=meta),
                  patch.object(ui,'proc',return_value=False),patch.object(starter,'proc',return_value=False),
                  patch.object(ui.cfg,'validate_paths'),patch.object(ui,'quiet'),patch.object(starter,'quiet'),
                  patch.object(ui,'fetch') as fetch,patch.object(ui,'require_safe') as online,
                  patch.object(ui,'verify',wraps=ui.verify) as verify,patch.object(ui,'emit') as emit,
                  patch.object(starter.subprocess,'Popen') as restart):
                ui.worker('111-222')
                verify.assert_called_once()
                fetch.assert_not_called();online.assert_not_called()
                restart.assert_called_once()
                self.assertEqual(emit.call_args.args[0],'completed')
                self.assertTrue((eng.vault/'write'/'complete.json').is_file())
                for f,(_,after) in arr.items():self.assertEqual((eng.root/f).read_bytes(),b''.join(after))
        self.fixture(exercise)

    def test_no_offline_commit_with_missing_or_changed_inputs(self):
        def exercise(meta,arr,original):
            f=next(eng.cache.glob('*.bin'));data=f.read_bytes();f.unlink()
            with (patch.object(ui,'open_project',return_value=(eng.workspace,eng.vault)),
                  patch.object(ui,'parts',return_value=meta),patch.object(ui,'proc',return_value=False),
                  patch.object(ui,'quiet'),patch.object(ui,'start') as start,patch.object(ui,'fetch') as fetch):
                with self.assertRaisesRegex(RuntimeError,'补丁缓存不全'):ui.worker('111-222')
                f.write_bytes(data)
                game=eng.root/meta['files'][0]['name']
                game.write_bytes(b'!'*game.stat().st_size)
                with patch.object(ui,'emit') as emit:ui.worker('111-222')
                self.assertEqual(emit.call_args.args[0],'repairPlan')
                start.assert_not_called();fetch.assert_not_called()
                self.assertEqual(eng.acf.read_bytes(),original)
        self.fixture(exercise)

    def test_wait_across_old_timeout_and_transient_steam_restart(self):
        clock=Mock();clock.monotonic.side_effect=[0,10,190,215]
        with (patch.object(starter,'time',clock),patch.object(starter,'proc',side_effect=[True,True,False,True,False,False]),
              patch.object(starter,'quiet') as quiet,patch.object(starter.events,'checkpoint'),
              patch.object(starter.events,'progress') as progress):
            starter.wait_for_steam_exit()
            quiet.assert_called_once()
            self.assertIn('215 秒',progress.call_args.args[1])
            self.assertTrue(progress.call_args.kwargs.get('can_pause',True))

    def test_abandoned_wait_stops_before_writing(self):
        clock=Mock();clock.monotonic.side_effect=[0,901]
        with (patch.object(starter,'time',clock),patch.object(starter,'proc',return_value=True),
              patch.object(starter.events,'checkpoint'),self.assertRaises(ui.Paused)):
            starter.wait_for_steam_exit()

    def test_steam_wait_can_pause(self):
        with (patch.object(starter,'proc',return_value=True),patch.object(starter,'quiet') as quiet,
              patch.object(starter.events,'checkpoint',side_effect=ui.Paused('pause')),
              self.assertRaises(ui.Paused)):
            starter.wait_for_steam_exit()
        quiet.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
