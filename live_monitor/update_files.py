"""Verified update file writes with bounded sharing/access retries."""

import errno
import hashlib
import logging
import time

log = logging.getLogger(__name__)


class UpdateError(RuntimeError):
    pass


class UpdateFileError(UpdateError):
    def __init__(self, relative, stage, error, retries):
        self.details = {
            "file": relative,
            "stage": stage,
            "error_type": type(error).__name__,
            "errno": error.errno,
            "winerror": getattr(error, "winerror", None),
            "retry_count": retries,
            "code": (
                "update_file_busy"
                if getattr(error, "winerror", None) in {32, 33}
                else "update_access_denied"
                if getattr(error, "winerror", None) == 5
                else "update_write_denied"
                if isinstance(error, PermissionError)
                else "update_disk_full"
                if error.errno == errno.ENOSPC
                or getattr(error, "winerror", None) == 112
                else "update_io_error"
            ),
        }
        number = getattr(error, "winerror", None)
        label = (
            f"Windows 错误 {number}" if number is not None else f"错误码 {error.errno}"
        )
        super().__init__(
            f"无法写入更新文件：{relative}（{label}）。原程序和统计尚未替换；"
            "请稍后重试，持续失败时检查程序目录的写入权限或文件占用。"
        )


def write_update_file(
    target, relative, source_factory, metadata, stage, retry_seconds=5
):
    """Each retry opens the source at byte zero and truncates only the staged file.

    Callers validate the relative path and stage into a new, private job directory.
    No file is executed until the entire release has passed verification.
    """
    deadline = time.monotonic() + retry_seconds
    retries = 0
    while True:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            size = 0
            with source_factory() as source, target.open("wb") as output:
                for block in iter(lambda: source.read(1024**2), b""):
                    output.write(block)
                    digest.update(block)
                    size += len(block)
            if size != metadata["bytes"] or digest.hexdigest() != metadata["sha256"]:
                raise UpdateError("更新包文件校验失败，请重新获取原始发布包")
            if retries:
                log.info(
                    "Update staged file recovered: stage=%s file=%s retries=%d",
                    stage,
                    relative,
                    retries,
                )
            return
        except OSError as error:
            winerror = getattr(error, "winerror", None)
            transient = winerror in {5, 32, 33} or (
                winerror is None and error.errno in {errno.EACCES, errno.EPERM}
            )
            remaining = deadline - time.monotonic()
            if not transient or remaining <= 0:
                raise UpdateFileError(relative, stage, error, retries) from error
            if not retries:
                log.warning(
                    "Update staged file retry: stage=%s file=%s errno=%s winerror=%s",
                    stage,
                    relative,
                    error.errno,
                    winerror,
                )
            time.sleep(min(0.15 * 2 ** min(retries, 3), 1, remaining))
            retries += 1
