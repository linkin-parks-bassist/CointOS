"""Multi-tier RAM/disk snapshot storage manager with LRU spilling and orphan cleanup."""
from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
import shutil


class SnapshotManager:
    """Manage snapshot files across a fast RAM tier and a persistent disk tier."""

    def __init__(
        self,
        ram_dir: str | Path,
        disk_dir: str | Path,
        budget_bytes: int,
        suffix: str = '.snap',
    ):
        self.ram_dir = Path(ram_dir)
        self.disk_dir = Path(disk_dir)
        self.budget_bytes = max(0, int(budget_bytes))
        self.suffix = suffix

        self.ram_dir.mkdir(parents=True, exist_ok=True)
        self.disk_dir.mkdir(parents=True, exist_ok=True)

        self._ram: OrderedDict[str, Path] = OrderedDict()
        self._disk: dict[str, Path] = {}
        self._scan_existing()

    def _validate_key(self, key: str) -> str:
        if not isinstance(key, str) or not key or '/' in key or '\\' in key or key in ('.', '..'):
            raise ValueError(f'Invalid snapshot key: {key!r}')
        return key

    def _filename(self, key: str) -> str:
        key = self._validate_key(key)
        if self.suffix and not key.endswith(self.suffix):
            return f'{key}{self.suffix}'
        return key

    def _key_from_path(self, path: Path) -> str:
        name = path.name
        if self.suffix and name.endswith(self.suffix):
            return name[: -len(self.suffix)]
        return name

    def _scan_existing(self) -> None:
        ram_files = [p for p in self.ram_dir.iterdir() if p.is_file() and not p.name.startswith('.')]
        ram_files.sort(key=lambda p: p.stat().st_mtime_ns)
        for path in ram_files:
            self._ram[self._key_from_path(path)] = path

        for path in self.disk_dir.iterdir():
            if path.is_file() and not path.name.startswith('.'):
                key = self._key_from_path(path)
                if key not in self._ram:
                    self._disk[key] = path

    def _file_size(self, path: Path) -> int:
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    def _move_file(self, src: Path, dst: Path) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / f'.{dst.name}.{os.getpid()}.tmp'
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        try:
            src.unlink()
        except FileNotFoundError:
            pass
        return dst

    def put(self, key: str, data: bytes | bytearray | Path, tier: str = 'ram') -> Path:
        """Store a snapshot in the requested tier and enforce the RAM budget."""
        key = self._validate_key(key)
        if tier not in ('ram', 'disk'):
            raise ValueError(f'Unknown snapshot tier: {tier!r}')

        target_dir = self.ram_dir if tier == 'ram' else self.disk_dir
        target = target_dir / self._filename(key)
        tmp = target_dir / f'.{target.name}.{os.getpid()}.tmp'

        if isinstance(data, (bytes, bytearray)):
            tmp.write_bytes(data)
        else:
            shutil.copy2(Path(data), tmp)
        os.replace(tmp, target)

        if tier == 'ram':
            old_disk = self._disk.pop(key, None)
            if old_disk is not None and old_disk.exists():
                old_disk.unlink()
            self._ram[key] = target
            self._ram.move_to_end(key)
            self.spill_to_budget(exclude={key})
        else:
            old_ram = self._ram.pop(key, None)
            if old_ram is not None and old_ram.exists():
                old_ram.unlink()
            self._disk[key] = target

        return target

    def locate(self, key: str) -> tuple[str, Path] | None:
        """Return (tier, path) for a tracked snapshot, updating RAM LRU order on hit."""
        key = self._validate_key(key)
        ram_path = self._ram.get(key)
        if ram_path is not None and ram_path.is_file():
            self._ram.move_to_end(key)
            return ('ram', ram_path)
        self._ram.pop(key, None)

        disk_path = self._disk.get(key)
        if disk_path is not None and disk_path.is_file():
            return ('disk', disk_path)
        self._disk.pop(key, None)
        return None

    def touch(self, key: str) -> bool:
        """Mark a RAM snapshot as most-recently-used."""
        key = self._validate_key(key)
        if key in self._ram and self._ram[key].is_file():
            self._ram.move_to_end(key)
            return True
        return False

    def spill_to_budget(self, exclude: set[str] | None = None) -> list[str]:
        """Spill LRU RAM snapshots to disk until RAM usage fits within budget_bytes."""
        excluded = set(exclude or ())
        spilled: list[str] = []

        # Drop stale entries whose files vanished.
        for key in list(self._ram):
            if not self._ram[key].is_file():
                del self._ram[key]

        ram_bytes = sum(self._file_size(path) for path in self._ram.values())
        if ram_bytes <= self.budget_bytes:
            return spilled

        for key in list(self._ram):
            if ram_bytes <= self.budget_bytes:
                break
            if key in excluded:
                continue
            src = self._ram.pop(key)
            size = self._file_size(src)
            dst = self.disk_dir / src.name
            self._move_file(src, dst)
            self._disk[key] = dst
            ram_bytes -= size
            spilled.append(key)

        return spilled

    def get(self, key: str) -> bytes | None:
        """Return snapshot bytes, promoting a disk snapshot back into RAM for reuse."""
        key = self._validate_key(key)
        ram_path = self._ram.get(key)
        if ram_path is not None and ram_path.is_file():
            self._ram.move_to_end(key)
            return ram_path.read_bytes()
        self._ram.pop(key, None)

        disk_path = self._disk.get(key)
        if disk_path is None or not disk_path.is_file():
            self._disk.pop(key, None)
            return None
        promoted = self.promote(key)
        if promoted is None:
            return None
        return promoted.read_bytes()

    def promote(self, key: str) -> Path | None:
        """Promote a disk snapshot back into RAM, spilling older LRU entries if needed."""
        key = self._validate_key(key)
        if key in self._ram and self._ram[key].is_file():
            self._ram.move_to_end(key)
            return self._ram[key]

        src = self._disk.pop(key, None)
        if src is None or not src.is_file():
            return None

        dst = self.ram_dir / src.name
        self._move_file(src, dst)
        self._ram[key] = dst
        self._ram.move_to_end(key)
        self.spill_to_budget(exclude={key})
        return dst

    def remove(self, key: str) -> bool:
        """Delete a snapshot from whichever tier holds it."""
        key = self._validate_key(key)
        removed = False
        for mapping in (self._ram, self._disk):
            path = mapping.pop(key, None)
            if path is not None and path.exists():
                path.unlink()
                removed = True
        return removed

    def cleanup_orphans(self, active_keys) -> dict:
        """Delete files in RAM and disk tiers whose keys are not in active_keys."""
        active = {self._validate_key(k) for k in active_keys}
        removed_ram: list[str] = []
        removed_disk: list[str] = []
        removed_bytes = 0

        for tier_name, directory, mapping, bucket in (
            ('ram', self.ram_dir, self._ram, removed_ram),
            ('disk', self.disk_dir, self._disk, removed_disk),
        ):
            for path in list(directory.iterdir()):
                if not path.is_file():
                    continue
                if path.name.startswith('.'):
                    continue
                key = self._key_from_path(path)
                if key not in active:
                    removed_bytes += self._file_size(path)
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
                    mapping.pop(key, None)
                    bucket.append(key)

            for key in list(mapping):
                if key not in active or not mapping[key].is_file():
                    mapping.pop(key, None)

        return {
            'removed_ram': removed_ram,
            'removed_disk': removed_disk,
            'removed_bytes': removed_bytes,
        }

    def telemetry(self) -> dict[str, int]:
        """Return current RAM/disk byte usage, counts, and budget."""
        for key in list(self._ram):
            if not self._ram[key].is_file():
                del self._ram[key]
        for key in list(self._disk):
            if not self._disk[key].is_file():
                del self._disk[key]

        ram_bytes = sum(self._file_size(p) for p in self._ram.values())
        disk_bytes = sum(self._file_size(p) for p in self._disk.values())
        return {
            'ram_bytes': ram_bytes,
            'disk_bytes': disk_bytes,
            'budget_bytes': self.budget_bytes,
            'ram_count': len(self._ram),
            'disk_count': len(self._disk),
        }
