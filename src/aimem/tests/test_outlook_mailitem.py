"""Outlook non-mail items are counted, not opened or treated as failures."""
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from aimem.config import Config
from aimem.db import connect, init_db
from aimem.email.backend import NotMailItem
from aimem.email.outlook_com import OutlookCOMBackend
from aimem.ledger import MemoryStore
from aimem.scheduler import _sync_email


class InlineSta:
    def submit(self, fn):
        result = Future()
        try:
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)
        return result

    def stop(self):
        pass


class Items(list):
    def Sort(self, *_):
        pass

    def Restrict(self, _):
        return self


class Meeting:
    Class = 53

    def __getattr__(self, attr):
        raise AssertionError(f"Non-mail property accessed: {attr}")


class Broken:
    @property
    def Class(self):
        raise RuntimeError("Unreadable object")


def mail(eid):
    return SimpleNamespace(Class=43, EntryID=eid, Subject="Synthetic CAC email",
                           SenderName="Tester", ReceivedTime="2026-11-26T10:30:00+08:00",
                           To="Tester", Body="Synthetic mail paragraph.")


class OutlookMailItemTest(unittest.TestCase):
    def setUp(self):
        self.items = Items([Meeting(), mail("one"), mail("two")])
        self.lookups = []
        cac = SimpleNamespace(Name="CAC", Folders=[], Items=self.items)
        account = SimpleNamespace(Name="Account", Folders=[cac])
        self.backend = OutlookCOMBackend(InlineSta())
        self.backend._ns = SimpleNamespace(Folders=[account], GetItemFromID=self.resolve)

    def test_native_picker_and_replaced_folder(self):
        folder = self.backend._ns.Folders[0].Folders[0]
        folder.FolderPath = r"\\Account\CAC"
        folder.DefaultItemType = 0
        folder.StoreID, folder.EntryID = "store", "folder"
        self.backend._ns.PickFolder = lambda: folder
        self.assertEqual(self.backend.pick_mail_folder(), ("Account/CAC", ("store", "folder")))
        folder.DefaultItemType = 1
        with self.assertRaises(ValueError):
            self.backend.pick_mail_folder()
        self.backend._ns.PickFolder = lambda: None
        self.assertIsNone(self.backend.pick_mail_folder())
        from aimem.email.outlook_com import FolderIdentityChanged
        with self.assertRaises(FolderIdentityChanged):
            self.backend.search("", "Account/CAC", expected_identity=("store", "old"))

    def resolve(self, entry_id):
        self.lookups.append(entry_id)
        return next(x for x in self.items if x.Class == 43 and x.EntryID == entry_id)

    def test_enumeration_fills_mail_limit_and_counts_only_inspected_non_mail(self):
        self.items.extend([Meeting()])
        scan = self.backend.recent_with_report(folder="Account/CAC", limit=2)
        self.assertEqual([h.entry_id for h in scan.hits], ["one", "two"])
        self.assertEqual((scan.skipped_non_mail, scan.errors), (1, 0))
        self.assertEqual([h.entry_id for h in self.backend.recent(folder="Account/CAC", limit=1)], ["one"])
        self.assertEqual([h.entry_id for h in self.backend.search("synthetic", folder="Account/CAC")],
                         ["one", "two"])

    def test_direct_read_never_accesses_non_mail_body(self):
        self.backend._ns.GetItemFromID = lambda _: Meeting()
        with self.assertRaises(NotMailItem):
            self.backend.read("meeting")

    def test_sync_replay_does_not_open_existing_mail_or_report_partial(self):
        with TemporaryDirectory() as d:
            cfg = Config(home=Path(d), email={"sync_folder": "Account/CAC"})
            with closing(connect(cfg.db_path)) as conn:
                init_db(conn)
                store = MemoryStore(conn)
                cache = self.backend._ns

                def factory():
                    self.backend._ns = cache
                    return self.backend

                first = _sync_email(cfg, store, factory)
                self.assertEqual((first["status"], first["new"], first["errors"],
                                  first["skipped_non_mail"]), ("ok", 2, 0, 1))
                second = _sync_email(cfg, store, factory)
                self.assertEqual((second["status"], second["new"], second["seen"],
                                  second["skipped_non_mail"]), ("ok", 0, 2, 1))
                self.assertEqual(self.lookups, ["one", "two"])
                self.assertEqual(conn.execute("SELECT count(*) FROM evidence WHERE kind='email_index'").fetchone()[0], 2)

    def test_scoped_read_checks_store_and_parent_before_opening_body(self):
        folder = SimpleNamespace(Name="Projects", EntryID="selected", StoreID="store", Folders=[])
        account = SimpleNamespace(Name="Account", Folders=[folder])
        outside = SimpleNamespace(EntryID="other", StoreID="store")

        class Unselected:
            Parent = outside

            @property
            def Body(self):
                raise AssertionError("Unselected body was accessed")

        def get_item(entry, store):
            self.assertEqual(store, "store")
            if entry == "moved":
                return Unselected()
            item = mail(entry)
            item.Parent = folder
            return item

        self.backend._ns = SimpleNamespace(Folders=[account], GetItemFromID=get_item)
        self.assertEqual(self.backend.read_in_folder("one", "Account/Projects").entry_id, "one")
        with self.assertRaisesRegex(ValueError, "outside the selected folder"):
            self.backend.read_in_folder("moved", "Account/Projects")
        self.backend._ns.Folders.append(account)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.backend.read_in_folder("one", "Account/Projects")

    def test_outlook_folder_paths_require_exact_account_and_components(self):
        from aimem.email.scope import exact_folder_path
        self.assertTrue(exact_folder_path("Mailbox/Inbox/Projects"))
        for path in (None, "Inbox", "Mailbox/*", "Mailbox/../Projects", "Mailbox//Projects", "Mailbox/ Projects"):
            self.assertFalse(exact_folder_path(path), path)

    def test_multiple_selected_folders_continue_after_failure_and_deduplicate(self):
        from aimem.email.backend import EmailFull, EmailHit

        scanned, opened = [], []

        class Backend:
            def recent_with_report(self, *, folder, strict_window=False, **kwargs):
                from aimem.email.backend import RecentEmailScan
                if not strict_window:
                    raise AssertionError("Missing strict date window")
                scanned.append(folder)
                if folder == "Account/Missing":
                    raise ValueError("private folder detail")
                return RecentEmailScan([EmailHit(entry_id=folder.rsplit("/", 1)[-1])])

            def read_in_folder(self, entry, folder, **kwargs):
                opened.append(folder)
                return EmailFull(entry, subject="Synthetic mail", body="Synthetic paragraph")

            def close(self):
                pass

        paths = ["Account/Projects", "Account/Missing", "Other/Finance", "Account/Projects"]
        with TemporaryDirectory() as d:
            cfg = Config(home=Path(d), email={"scoped_folders": paths})
            with closing(connect(cfg.db_path)) as conn:
                init_db(conn)
                store = MemoryStore(conn)
                first = _sync_email(cfg, store, Backend)
                second = _sync_email(cfg, store, Backend)
                self.assertEqual((first["status"], first["folders"], first["folders_failed"],
                                  first["new"]), ("partial", 3, 1, 2))
                self.assertEqual((second["status"], second["new"], second["seen"]), ("partial", 0, 2))
                self.assertEqual(scanned, paths[:3] * 2)
                self.assertEqual(opened, [paths[0], paths[2]])
                self.assertNotIn("Account", str(first))
                self.assertNotIn("private folder detail", str(first))
                cfg.email["scoped_folders"] = [paths[0], "Other/*"]
                self.assertEqual(_sync_email(cfg, store, Backend)["status"], "failed")
                self.assertEqual(scanned, paths[:3] * 2)

    def test_scoped_filter_failure_does_not_scan_unfiltered_collection(self):
        class Unfiltered(Items):
            def Restrict(self, _):
                raise ValueError("Outlook rejected the date filter")

            def __iter__(self):
                raise AssertionError("Unfiltered collection was enumerated")

        self.backend._ns.Folders[0].Folders[0].Items = Unfiltered(self.items)
        with TemporaryDirectory() as d:
            cfg = Config(home=Path(d), email={"scoped_folders": ["Account/CAC"]})
            with closing(connect(cfg.db_path)) as conn:
                init_db(conn)
                result = _sync_email(cfg, MemoryStore(conn), lambda: self.backend)
                self.assertEqual((result["status"], result["errors"], result["folders_failed"],
                                  result["new"]), ("failed", 1, 1, 0))
                self.assertFalse(self.lookups)

    def test_exact_utc_window_reports_cap_and_rejects_wrong_identity(self):
        from datetime import datetime, timedelta, timezone
        from aimem.email.progress import Window

        start = datetime(2026, 11, 26, 3, tzinfo=timezone.utc)
        end = start + timedelta(minutes=1)
        expected = ("store", "folder")
        folder = self.backend._ns.Folders[0].Folders[0]
        folder.StoreID, folder.EntryID = expected
        items = self.items
        items.clear()
        for i in range(3):
            # No subject or body on purpose: only IDs and times are scanned.
            items.append(SimpleNamespace(Class=43, EntryID=str(i),
                         ReceivedTime=start + timedelta(hours=8),
                         PropertyAccessor=SimpleNamespace(GetProperty=lambda _: start.replace(tzinfo=None))))
        queries = []
        items.Restrict = lambda query: queries.append(query) or items
        window = Window(start, end)
        self.assertEqual(self.backend.folder_identity("Account/CAC"), expected)
        self.assertFalse(queries)
        capped = self.backend.scan_window("Account/CAC", window, expected_identity=expected, limit=2)
        self.assertTrue(capped.truncated)
        self.assertEqual([h.entry_id for h in capped.hits], ["0", "1"])
        full = self.backend.scan_window("Account/CAC", window, expected_identity=expected, limit=3)
        self.assertFalse(full.truncated)
        self.assertTrue(all(" >= '2026-11-26 03:00'" in q and " < '2026-11-26 03:01'" in q for q in queries))
        items[-1].PropertyAccessor.GetProperty = lambda _: end
        rejected = self.backend.scan_window("Account/CAC", window, expected_identity=expected)
        self.assertEqual((len(rejected.hits), rejected.errors), (2, 1))
        with self.assertRaisesRegex(ValueError, "identity changed"):
            self.backend.scan_window("Account/CAC", window, expected_identity=("store", "replaced"))
        self.assertEqual(len(queries), 3)

    def test_unreadable_class_is_error_and_not_non_mail(self):
        self.items.insert(0, Broken())
        scan = self.backend.recent_with_report(folder="Account/CAC")
        self.assertEqual((len(scan.hits), scan.skipped_non_mail, scan.errors), (2, 1, 1))

    def test_non_mail_discovered_during_read_is_still_a_skip(self):
        self.backend._ns.GetItemFromID = lambda _: Meeting()
        with TemporaryDirectory() as d:
            cfg = Config(home=Path(d), email={"sync_folder": "Account/CAC"})
            with closing(connect(cfg.db_path)) as conn:
                init_db(conn)
                result = _sync_email(cfg, MemoryStore(conn), lambda: self.backend)
                self.assertEqual((result["status"], result["new"], result["errors"],
                                  result["skipped_non_mail"]), ("ok", 0, 0, 3))
