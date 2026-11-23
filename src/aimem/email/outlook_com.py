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
from datetime import datetime, timedelta

from ..util import clip
from .backend import EmailBackend, EmailFull, EmailHit, OUTLOOK_HINT

_RETRYABLE = (0x8001010A, 0x80010105, 0x8001010B)   # busy / rejected call 等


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
                if _hresult(e) not in _RETRYABLE or attempt == 3:
                    raise
                time.sleep(delay)
                delay *= 2

    def _folder(self, ns, name):
        name = (name or "Inbox").strip()
        if "/" in name:
            acc, sub = [x.strip() for x in name.split("/", 1)]
            base = next((f for f in ns.Folders if f.Name == acc), None)
            if base is None:
                raise ValueError("账户不存在: %s（可用 folders() 查看账户列表）" % acc)
            folder = next((f for f in base.Folders if f.Name == sub), None)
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

    def search(self, query, folder="Inbox", days=30, limit=10) -> list:
        def work():
            ns = self._connect()
            f = self._folder(ns, folder)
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
                    subj = str(item.Subject or "")
                    body = str(item.Body or "")
                except Exception:
                    continue   # 会议请求等非邮件条目
                if q and q not in subj.lower() and q not in body.lower():
                    continue
                hits.append(EmailHit(
                    entry_id=str(item.EntryID), subject=clip(subj, 200),
                    sender=str(item.SenderName or ""),
                    received=str(item.ReceivedTime or ""),
                    excerpt=clip(body, 150), folder=str(folder)))
            return hits
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=180)

    def recent(self, folder="Inbox", days=3, limit=50) -> list:
        """增量收件：按时间窗列最近邮件（不做关键词过滤），供定时 sync 用。"""
        def work():
            ns = self._connect()
            f = self._folder(ns, folder)
            since = (datetime.now() - timedelta(days=max(1, int(days)))
                     ).strftime("%m/%d/%Y %H:%M")
            items = f.Items
            items.Sort("[ReceivedTime]", True)
            try:
                items = items.Restrict("[ReceivedTime] >= '%s'" % since)
            except Exception:
                pass
            hits: list = []
            for item in items:
                if len(hits) >= max(1, min(int(limit), 100)):
                    break
                try:
                    subj = str(item.Subject or "")
                    entry = str(item.EntryID)
                except Exception:
                    continue
                hits.append(EmailHit(entry_id=entry, subject=clip(subj, 200),
                                     sender=str(item.SenderName or ""),
                                     received=str(item.ReceivedTime or ""),
                                     excerpt="", folder=str(folder)))
            return hits
        return self._runner.submit(
            lambda: self._retry(work)).result(timeout=180)

    def read(self, entry_id, max_chars=8000) -> EmailFull:
        def work():
            ns = self._connect()
            item = ns.GetItemFromID(str(entry_id))
            body = str(item.Body or "")
            return EmailFull(
                entry_id=str(entry_id), subject=str(item.Subject or ""),
                sender=str(item.SenderName or item.SenderEmailAddress or ""),
                to=str(item.To or ""), received=str(item.ReceivedTime or ""),
                body=body[:max(1, int(max_chars))], folder="")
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
