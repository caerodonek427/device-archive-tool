"""
iOS adapter — scan iPhone/iPad over USB via pymobiledevice3's AFC service.

Requires:
  - pymobiledevice3 (pip install)
  - Apple Mobile Device Support / iTunes on Windows (provides usbmuxd)
  - Device paired + "Trust This Computer" accepted

Scope:
  - Only DCIM photos/videos (/DCIM/...) — that's what AFC without
    com.apple.mobile.house_arrest sandbox entitlement can reach.
  - Metadata from AFC file_info: size + mtime. EXIF would require
    pulling the bytes; we skip that for Phase 2 (add later if needed).

Design notes:
  - pymobiledevice3 9.x is async. We wrap an asyncio loop internally so
    the Scanner interface stays sync.
  - ConnectionFailedToUsbmuxdError on probe() -> no usbmuxd running.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import posixpath
from typing import Iterator, Optional

from core.index import FileRecord
from core.scanner import Scanner, ScanFilter, kind_of


IOS_MEDIA_ROOTS = ["/DCIM"]  # add "/PhotoData" if AFC2 (jailbroken) later


def _afc_mtime_to_iso(mtime) -> Optional[str]:
    """AFC returns datetime or int ns; normalize to ISO-8601."""
    if mtime is None:
        return None
    if isinstance(mtime, dt.datetime):
        return mtime.isoformat(timespec="seconds")
    if isinstance(mtime, (int, float)):
        try:
            return dt.datetime.fromtimestamp(mtime / 1e9).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            return None
    return None


class IOSScanner(Scanner):
    device_type = "ios"

    def __init__(self, device_id: Optional[str] = None, label: str = "",
                 udid: Optional[str] = None):
        self.udid = udid
        super().__init__(
            device_id=device_id or f"ios:{udid or 'auto'}",
            label=label,
        )
        self._lockdown = None

    def probe(self) -> bool:
        try:
            from pymobiledevice3 import usbmux
            from pymobiledevice3.exceptions import ConnectionFailedToUsbmuxdError
        except Exception:
            return False
        try:
            loop = asyncio.new_event_loop()
            try:
                devs = loop.run_until_complete(usbmux.list_devices())
            finally:
                loop.close()
            if not devs:
                return False
            if self.udid is None:
                self.udid = devs[0].serial
                self.device_id = f"ios:{self.udid}"
            return True
        except ConnectionFailedToUsbmuxdError:
            return False
        except Exception:
            return False

    def iter_records(self, flt: ScanFilter) -> Iterator[FileRecord]:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService

        # pymobiledevice3 9.x: create_using_usbmux is async in recent builds.
        # Wrap everything in one loop to keep the generator interface sync.
        loop = asyncio.new_event_loop()
        try:
            records = loop.run_until_complete(
                self._collect(flt, create_using_usbmux, AfcService)
            )
        finally:
            loop.close()
        yield from records

    async def _collect(self, flt: ScanFilter, create_using_usbmux, AfcService) -> list[FileRecord]:
        out: list[FileRecord] = []
        lockdown = await create_using_usbmux(serial=self.udid)
        try:
            if not self.label:
                try:
                    self.label = str(lockdown.all_values.get("DeviceName", ""))
                except Exception:
                    pass
            afc = AfcService(lockdown=lockdown)
            for root in IOS_MEDIA_ROOTS:
                await self._walk(afc, root, flt, out)
        finally:
            try:
                await lockdown.close()
            except Exception:
                pass
        return out

    async def _walk(self, afc, path: str, flt: ScanFilter, out: list[FileRecord]) -> None:
        try:
            entries = await afc.listdir(path)
        except Exception:
            return
        for name in entries:
            if name in (".", ".."):
                continue
            full = posixpath.join(path, name)
            try:
                info = await afc.stat(full)
            except Exception:
                continue
            ftype = info.get("st_ifmt") or info.get("ifmt") or ""
            if "S_IFDIR" in str(ftype):
                await self._walk(afc, full, flt, out)
                continue
            # file
            ext = posixpath.splitext(name)[1].lower()
            kind = kind_of(ext)
            if not flt.accept_kind(kind):
                continue
            if not flt.accept_ext(ext):
                continue
            size = int(info.get("st_size", 0) or 0)
            mtime_iso = _afc_mtime_to_iso(
                info.get("st_mtime") or info.get("mtime")
            )
            ctime_iso = _afc_mtime_to_iso(
                info.get("st_birthtime") or info.get("st_ctime") or info.get("ctime")
            )
            eff = mtime_iso  # no EXIF in Phase 2; mtime is best we have
            if not flt.accept_time(eff):
                continue
            out.append(FileRecord(
                device_id=self.device_id,
                source_path=full,
                file_name=name,
                ext=ext,
                size_bytes=size,
                exif_time=None,
                mtime=mtime_iso,
                ctime=ctime_iso,
                effective_time=eff,
                kind=kind,
            ))
