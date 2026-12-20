"""Synthetic same-build Steam queue reports. Do not touch an actual installation."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import bridge as ui
import same_build
import steam_manifest as sm


class SameBuild(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.base=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.acf=self.base/'appmanifest_2399830.acf'
        self.folder=self.base/'downloading'/'2399830'
        self.acf.write_text('''"AppState" {
            "appid" "2399830" "name" "Ark" "installdir" "Ark"
            "buildid" "27485696" "TargetBuildID" "27485696" "StateFlags" "550"
            "UpdateResult" "12" "SizeOnDisk" "100"
            "BytesToStage" "250000000000" "BytesStaged" "0"
            "BytesToDownload" "32000" "BytesDownloaded" "0"
            "InstalledDepots" {
               "2399831" { "manifest" "1001" "size" "80" }
               "3059650" { "manifest" "1002" "size" "20" "dlcappid" "3059650" }
            }
        }''')
        paths=dict(steam=self.base,root=self.base,acf=self.acf,home=self.base,
                   backups=self.base,settings=self.base/'no-job')
        if hasattr(ui.cfg,'base'):paths.update(base=self.base)
        stack.enter_context(patch.multiple(ui.cfg,**paths))
        stack.enter_context(patch.object(sm,'acf',self.acf))
        stack.enter_context(patch.object(ui,'sources',return_value=('sharded',[])))
        self.public=stack.enter_context(patch.object(ui,'versions',return_value=('27485696',{2399831:'1001',999:'888'})))
        self.dlc=stack.enter_context(patch.object(same_build,'versions',return_value=('777',{3059650:'1002'})))
        stack.enter_context(patch.object(ui,'proc',return_value=True))
        for method in ('prepare','start','launch_worker','fetch','transfer','require_safe'):
            stack.enter_context(patch.object(ui,method,side_effect=AssertionError('unexpected mutation '+method)))

    def change(self,old,new):
        text=self.acf.read_text()
        self.assertIn(old,text)
        self.acf.write_text(text.replace(old,new))

    def test_matching_while_steam_still_reports_a_task(self):
        before=self.acf.read_bytes()
        s=ui.status()
        self.assertEqual(s['mode'],'same')
        self.assertNotIn('尚未指定',s['title'])
        self.assertEqual((s['depotState'],s['installedCount'],s['differentCount']),('matched',2,0))
        self.assertEqual((s['stageBytes'],s['download'],s['downloaded'],s['staged']),(250000000000,32000,0,0))
        self.dlc.assert_called_once_with(3059650)
        for action in ('plan','apply','continue','scan','repair','clean'):
            with self.assertRaises(RuntimeError):ui.execute(action,s['job'])
        with self.assertRaises(RuntimeError):sm.parts()
        self.assertEqual(self.acf.read_bytes(),before)
        self.assertFalse(self.folder.exists())

    def test_changed_dlc_versus_unresolved_dlc(self):
        self.dlc.return_value=('777',{3059650:'2002'})
        s=ui.status()
        self.assertEqual((s['mode'],s['depotState'],s['differentCount'],s['depot']),('same','different',1,'3059650'))
        self.dlc.side_effect=OSError('PRIVATE')
        s=ui.status()
        self.assertEqual((s['mode'],s['depotState'],s['unknownCount']),('same','unknown',1))
        self.assertNotIn('PRIVATE',str(s))
        self.change('"3059650" {','"2399831" {')
        self.assertEqual(ui.status()['depotState'],'unknown')

    def test_existing_files_and_staged_depots_take_precedence(self):
        self.folder.mkdir(parents=True)
        file=self.folder/'PRIVATE'
        file.write_bytes(b'existing')
        s=ui.status()
        self.assertEqual((s['mode'],s['stagingState']),('waiting','files'))
        self.assertNotIn('PRIVATE',str(s))
        self.assertEqual(file.read_bytes(),b'existing')
        self.change('"InstalledDepots"','"StagedDepots" { "123" { "manifest" "999" } } "InstalledDepots"')
        self.assertEqual(ui.status()['stagingState'],'record')

    def test_library_label(self):
        self.assertEqual(ui.cfg.entry(self.acf)[3],'same')
        self.change('"TargetBuildID" "27485696"','"TargetBuildID" "333"')
        self.assertEqual(ui.cfg.entry(self.acf)[3],'pending')

    def test_target_missing_or_out_of_sync_is_separate(self):
        self.public.return_value=('333',{2399831:'1001'})
        s=ui.status()
        self.assertEqual(s['mode'],'pending')
        self.assertIn('仍是已装版本',s['title'])
        self.change('"TargetBuildID" "27485696"','"TargetBuildID" "0"')
        self.assertIn('尚未指定',ui.status()['title'])
        self.dlc.assert_not_called()

    def test_branch_touched_resume_and_clean_install(self):
        self.change('"BytesDownloaded" "0"','"BytesDownloaded" "42"')
        self.assertEqual(ui.status()['mode'],'waiting')
        self.change('"BytesDownloaded" "42"','"BytesDownloaded" "0"')
        self.change('"StateFlags" "550"','"StateFlags" "4"')
        self.assertEqual(ui.status()['mode'],'same')
        self.change('"UpdateResult" "12"','"UpdateResult" "0"')
        self.change('"BytesDownloaded" "0"','"BytesDownloaded" "32000"')
        self.change('"BytesStaged" "0"','"BytesStaged" "250000000000"')
        self.assertEqual(ui.status()['mode'],'current')
        self.change('"250000000000"','"0"')
        self.change('"32000"','"0"')
        self.assertEqual(ui.status()['mode'],'current')
        self.change('"StateFlags" "4"','"StateFlags" "550" "BetaKey" "beta"')
        self.assertEqual(ui.status()['mode'],'branch')
        self.assertEqual(ui.classify(ui.raw_status(),True,True)[0],'resume')


if __name__=='__main__':unittest.main(verbosity=2)
