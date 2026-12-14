"""经典 Outlook COM 后端（Windows + pywin32）。

工程要点（调研确认的坑）：
- 只支持经典 Outlook / M365 classic；新版 Outlook(olk.exe) 不支持 COM；
- 用 Dispatch 动态代理，不用 EnsureDispatch/gencache（静态代理缓存易损坏）；
- 先 GetActiveObject 连运行中的实例，失败再 Dispatch 冷启动
  （MK_E_UNAVAILABLE=Outlook 没开；CO_E_SERVER_EXEC_FAILURE=权限级别不一致）；
- RPC_E_SERVERCALL_RETRYLATER（application busy）指数退避重试；
- 所有 COM 调用收敛到专用 STA 线程（pythoncom.CoInitialize），
  MCP 异步侧直接调用本类方法（内部阻塞在 STA 线程），不跨线程持有 COM 对象；
- 过滤用 Items.Restrict（时间窗口在前），不做逐条 Items.Find；
- 读 Body 可能触发对象模型防护提示 —— 这是安全特性，文档引导放行，代码不绕过。
"""
from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone

from ..util import clip
from .backend import (EmailBackend, EmailFull, EmailHit, FolderIdentityChanged, NotMailItem,
                      OUTLOOK_HINT,
                      RecentEmailScan)

_RETRYABLE = (0x8001010A, 0x80010105, 0x8001010B)   # busy / rejected call 等
_OL_MAIL = 43  # OlObjectClass.olMail: not MeetingItem, ReportItem, etc.
_RECEIVED_PROP = 'http://schemas.microsoft.com/mapi/proptag/0x0E060040'


def _received_utc(item):
    # PropertyAccessor returns this PT_SYSTIME property as UTC. COM VT_DATE
    # carries no timezone; pywin32 can label the local ReceivedTime as UTC.
    value = item.PropertyAccessor.GetProperty(_RECEIVED_PROP)
    if not isinstance(value, datetime):
        raise ValueError("Outlook mail is missing its MAPI received timestamp")
    return value.replace(tzinfo=timezone.utc)


def _safe_received_utc(item) -> datetime | None:
    """Return UTC datetime via MAPI PT_SYSTIME, or convert local ReceivedTime cleanly."""
    try:
        return _received_utc(item)
    except Exception:
        received = getattr(item, "ReceivedTime", None)
        if received is None:
            return None
        if isinstance(received, datetime):
            # Strip any bogus COM tzinfo (pywin32 often tags local wall-clock as UTC).
            naive = datetime(
                received.year, received.month, received.day,
                received.hour, received.minute, received.second, received.microsecond,
            )
            return naive.astimezone().astimezone(timezone.utc)
        return None


def _retryable(exc):
    return _hresult(exc) & 0xffffffff in _RETRYABLE


class _StaRunner:
    """单线程 STA 执行器：COM 对象只在Owner线程创建与使用。"""

    def __init__(self):
        self._tasks: "queue.Queue" = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="aimem-com", daemon=True)
        self._started = False
        self._lock = threading.Lock()

    def _ensure(self):
        with self._lock:
            if not self._started:
                self._thread.start()
                self._started = True

    def _loop(self):
        import pythoncom
        pythoncom.CoInitialize()
        while True:
            fn, fut = self._tasks.get()
            if fn is None:
                break
            try:
                fut.set_result(fn())
            except BaseException as e:  # noqa: BLE001
                fut.set_exception(e)
        pythoncom.CoUninitialize()

    def submit(self, fn) -> Future:
        self._ensure()
        fut: Future = Future()
        self._tasks.put((fn, fut))
        return fut

    def stop(self):
        self._tasks.put((None, None))


def _hresult(e) -> int:
    hr = getattr(e, "hresult", None)
    if hr is None:
        args = getattr(e, "args", ())
        if args and isinstance(args[0], int):
            hr = args[0]
    return hr or 0


class OutlookCOMBackend(EmailBackend):
    def __init__(self, runner: _StaRunner = None):
        self._runner = runner or _StaRunner()
        self._ns = None

    # ---------- 内部（全部在 STA 线程里跑） ----------
    def _connect(self):
        if self._ns is not None:
            return self._ns
        import win32com.client as win32

        app = None
        try:
            app = win32.GetActiveObject("Outlook.Application")
        except Exception:
            app = win32.Dispatch("Outlook.Application")
        ns = app.GetNamespace("MAPI")
        self._ns = ns
        return ns

    def _retry(self, fn):
        delay = 0.2
        for attempt in range(4):
            try:
                return fn()
            except Exception as e:
                if not _retryable(e) or attempt == 3:
                    raise
                time.sleep(delay)
                delay *= 2

    def _folder(self, ns, name):
        name = (name or "Inbox").strip()
        if "/" in name:
            parts = [x.strip() for x in name.split("/")]
            if any(not x for x in parts):
                raise ValueError("Outlook folder path contains an empty component")
            folder = None
            folders = ns.Folders
            for part in parts:
                matches = [f for f in folders if f.Name == part]
                if len(matches) != 1:
                    raise ValueError("Outlook folder path is missing or ambiguous")
                folder = matches[0]
                folders = folder.Folders
        else:
            folder = None
            for acc in ns.Folders:
                folder = next((f for f in acc.Folders if f.Name == name), None)
                if folder is not None:
                    break
        if folder is None:
            raise ValueError("文件夹不存在: %s（可用 folders() 查看）" % name)
        return folder

    # ---------- 公共接口（线程安全，阻塞等 STA 结果） ----------
    def folders(self) -> list:
        def work():
            ns = self._connect()
            return [f.Name for f in ns.Folders]
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=90)

    def folder_children(self, parent=None, *, limit=200):
        """List one level of folder paths (or account names), never items."""
        from .scope import exact_folder_path
        if parent is not None and not exact_folder_path(parent):
            # A single validated account name is also a browseable parent.
            if not isinstance(parent, str) or '/' in parent or not exact_folder_path(parent + '/folder'):
                raise ValueError("Invalid Outlook parent path")
        if not 1 <= limit <= 1000:
            raise ValueError("Invalid folder listing limit")

        def work():
            ns = self._connect()
            if parent is None:
                collection = ns.Folders
            elif '/' not in parent:
                matches = [f for f in ns.Folders if f.Name == parent]
                if len(matches) != 1:
                    raise ValueError("Outlook account is missing or ambiguous")
                collection = matches[0].Folders
            else:
                collection = self._folder(ns, parent).Folders
            paths = []
            for index, item in enumerate(collection):
                if index >= limit:
                    return {"paths": sorted(paths), "truncated": True}
                name = str(item.Name)
                if '/' not in name and exact_folder_path((parent + '/' + name) if parent else (name + '/folder')):
                    paths.append(parent + '/' + name if parent else name)
            return {"paths": sorted(paths), "truncated": False}
        return self._runner.submit(lambda: self._retry(work)).result(timeout=90)

    def search(self, query, folder="Inbox", days=30, limit=10, *, expected_identity=None) -> list:
        def work():
            ns = self._connect()
            f = self._folder(ns, folder)
            if expected_identity is not None and (str(f.StoreID), str(f.EntryID)) != expected_identity:
                raise FolderIdentityChanged("Outlook folder identity changed before search")
            since = (datetime.now() - timedelta(days=max(1, int(days)))
                     ).strftime("%m/%d/%Y %H:%M")
            items = f.Items
            items.Sort("[ReceivedTime]", True)
            try:
                items = items.Restrict("[ReceivedTime] >= '%s'" % since)
            except Exception:
                pass
            q = (query or "").strip().lower()
            hits: list = []
            for item in items:
                if len(hits) >= max(1, min(int(limit), 50)):
                    break
                try:
                    if item.Class != _OL_MAIL:
                        continue
                    subj = str(item.Subject or "")
                    body = str(item.Body or "")
                except Exception:
                    continue   # 会议请求等非邮件条目
                if q and q not in subj.lower() and q not in body.lower():
                    continue
                rec = _safe_received_utc(item)
                hits.append(EmailHit(
                    entry_id=str(item.EntryID), subject=clip(subj, 200),
                    sender=str(item.SenderName or ""),
                    received=rec.isoformat() if rec is not None else str(item.ReceivedTime or ""),
                    excerpt=clip(body, 150), folder=str(folder)))
            return hits
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=180)

    def recent(self, folder="Inbox", days=3, limit=50) -> list:
        """List recent mail hits (compatibility API)."""
        return self.recent_with_report(folder=folder, days=days, limit=limit).hits

    def recent_with_report(self, folder="Inbox", days=3, limit=50, *, strict_window=False, expected_identity=None) -> RecentEmailScan:
        """Enumerate MailItems; count inspected non-mail and failed classifications separately."""
        def work():
            ns = self._connect()
            f = self._folder(ns, folder)
            if expected_identity is not None and (str(f.StoreID), str(f.EntryID)) != expected_identity:
                raise FolderIdentityChanged("Outlook folder identity changed")
            since = (datetime.now() - timedelta(days=max(1, int(days)))
                     ).strftime("%m/%d/%Y %H:%M")
            items = f.Items
            items.Sort("[ReceivedTime]", True)
            try:
                items = items.Restrict("[ReceivedTime] >= '%s'" % since)
            except Exception:
                if strict_window:
                    raise
            scan = RecentEmailScan(hits=[])
            bound = max(1, min(int(limit), 100))
            for item in items:
                try:
                    if item.Class != _OL_MAIL:
                        scan.skipped_non_mail += 1
                        continue
                    rec = _safe_received_utc(item)
                    hit = EmailHit(entry_id=str(item.EntryID or ""),
                                   subject=clip(str(item.Subject or ""), 200),
                                   sender=str(item.SenderName or ""),
                                   received=rec.isoformat() if rec is not None else str(item.ReceivedTime or ""),
                                   folder=str(folder))
                    if not hit.entry_id:
                        raise ValueError("Outlook mail EntryID is missing")
                except Exception as exc:
                    if _retryable(exc):
                        raise
                    scan.errors += 1
                    continue
                scan.hits.append(hit)
                if len(scan.hits) >= bound:
                    break
            return scan
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=180)

    def pick_mail_folder(self):
        """Interactive only. Never retry the dialog or return a COM object."""
        from .scope import exact_folder_path, valid_folder_identity

        def work():
            selected = self._connect().PickFolder()
            if selected is None:
                return None
            path = selected.FolderPath.lstrip("\\").replace("\\", "/")
            identity = (selected.StoreID, selected.EntryID)
            if (selected.DefaultItemType != 0 or not exact_folder_path(path)
                    or not valid_folder_identity(identity)):
                raise ValueError("Select an exact mail folder")
            return path, identity

        return self._runner.submit(work).result(timeout=120)

    def folder_identity(self, folder) -> tuple[str, str]:
        """Resolve a selected path without enumerating any items."""
        from .scope import exact_folder_path
        if not exact_folder_path(folder):
            raise ValueError("Exact account-qualified Outlook path required")

        def work():
            selected = self._folder(self._connect(), folder)
            identity = (str(selected.StoreID or ""), str(selected.EntryID or ""))
            if not all(identity):
                raise ValueError("Outlook folder identity is incomplete")
            return identity
        return self._runner.submit(lambda: self._retry(work)).result(timeout=90)

    def scan_window(self, folder, window, *, expected_identity, limit=100) -> RecentEmailScan:
        """Scan an exact folder and half-open UTC window; no unfiltered fallback."""
        from .scope import exact_folder_path
        start, end = window.start, window.end
        if (not exact_folder_path(folder) or not 1 <= limit <= 1000
                or any(t.utcoffset() is None or t.second or t.microsecond for t in (start, end))
                or not timedelta(0) < end - start <= timedelta(days=33)):
            raise ValueError("Invalid Outlook scan window")
        start, end = (t.astimezone(timezone.utc) for t in (start, end))
        prop = f'"{_RECEIVED_PROP}"'
        lo, hi = (t.strftime("%Y-%m-%d %H:%M") for t in (start, end))
        restriction = f"@SQL={prop} >= '{lo}' AND {prop} < '{hi}'"

        def work():
            selected = self._folder(self._connect(), folder)
            if (str(selected.StoreID), str(selected.EntryID)) != expected_identity:
                raise FolderIdentityChanged("Outlook folder identity changed")
            items = selected.Items.Restrict(restriction)
            result = RecentEmailScan(hits=[])
            for index, item in enumerate(items):
                if index >= limit:
                    result.truncated = True
                    break
                try:
                    if item.Class != _OL_MAIL:
                        result.skipped_non_mail += 1
                        continue
                    received = _received_utc(item)
                    if not start <= received < end:
                        raise ValueError("Outlook returned mail outside the authorized window")
                    entry = str(item.EntryID or "")
                    if not entry:
                        raise ValueError("Missing Outlook mail identity")
                    # The scan needs identifiers, not message content.
                    result.hits.append(EmailHit(entry_id=entry, received=received.isoformat(), folder=folder))
                except Exception as exc:
                    if _retryable(exc):
                        raise
                    result.errors += 1
            return result
        return self._runner.submit(lambda: self._retry(work)).result(timeout=180)

    def read_in_folder(self, entry_id, folder, max_chars=8000, *, expected_identity=None, window=None) -> EmailFull:
        from .scope import exact_folder_path
        if not exact_folder_path(folder):
            raise ValueError("Exact account-qualified Outlook path required")
        return self.read(entry_id, max_chars=max_chars, _folder_path=folder,
                         _expected_identity=expected_identity, _window=window)

    def read(self, entry_id, max_chars=8000, *, _folder_path=None, _expected_identity=None,
             _window=None) -> EmailFull:
        def work():
            ns = self._connect()
            if _folder_path:
                folder = self._folder(ns, _folder_path)
                if _expected_identity is not None and (str(folder.StoreID), str(folder.EntryID)) != _expected_identity:
                    raise FolderIdentityChanged("Outlook folder identity changed before reading")
                item = ns.GetItemFromID(str(entry_id), folder.StoreID)
                parent = item.Parent
                if (str(parent.EntryID), str(parent.StoreID)) != (str(folder.EntryID), str(folder.StoreID)):
                    raise ValueError("Outlook entry is outside the selected folder")
            else:
                item = ns.GetItemFromID(str(entry_id))
            if item.Class != _OL_MAIL:
                raise NotMailItem("Outlook entry is not a MailItem")
            received = _received_utc(item) if _window is not None else _safe_received_utc(item)
            if _window is not None and not _window.start <= received < _window.end:
                raise ValueError("Outlook mail is outside the authorized time window")
            body = str(item.Body or "")
            bound = max(1, int(max_chars))
            directory_sender = smtp_sender = ""
            try:
                if item.SenderEmailType == "SMTP":
                    smtp_sender = str(item.SenderEmailAddress or "")
                elif item.SenderEmailType == "EX":
                    exchange_user = item.Sender.GetExchangeUser()
                    if exchange_user is not None:
                        directory_sender = str(exchange_user.PrimarySmtpAddress or "")
            except Exception:
                pass  # display name and generic SMTP From are never authority
            return EmailFull(
                entry_id=str(entry_id), subject=str(item.Subject or ""),
                sender=str(item.SenderName or item.SenderEmailAddress or ""),
                to=str(item.To or ""),
                received=received.isoformat() if received is not None else str(item.ReceivedTime or ""),
                body=body[:bound], folder="",
                directory_sender=directory_sender, smtp_sender=smtp_sender, body_truncated=len(body) > bound)
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=180)

    def close(self):
        self._ns = None
        try:
            self._runner.stop()
        except Exception:
            pass


def check_available() -> dict:
    """doctor 用：只测依赖与 COM 可达性，不读内容。"""
    try:
        import win32com.client  # noqa: F401
        import pythoncom  # noqa: F401
    except ImportError:
        return {"ok": False, "hint": "pywin32 未安装: pip install pywin32"}
    try:
        backend = OutlookCOMBackend()
        accounts = backend.folders()
        backend.close()
        return {"ok": True, "accounts": accounts, "hint": OUTLOOK_HINT}
    except Exception as e:
        return {"ok": False, "hint": "%s | %s" % (str(e)[:200], OUTLOOK_HINT)}
