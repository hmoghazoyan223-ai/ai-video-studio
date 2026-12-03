"""Загрузка готового ролика: Cloudflare R2 (S3 API) или локальная папка для тестов."""
import logging
import shutil
import time
from pathlib import Path

from . import config

log = logging.getLogger("storage")


class StorageError(RuntimeError):
    pass


def upload(path: Path, key: str) -> dict:
    """Возвращает {"key": ..., "url": ...}; url — публичная ссылка (если задан R2_PUBLIC_BASE_URL)."""
    last = None
    for attempt in range(1, 4):
        try:
            return _upload_r2(path, key) if config.STORAGE == "r2" else _upload_local(path, key)
        except Exception as e:  # сеть, временная ошибка R2
            last = e
            log.warning("загрузка не удалась (попытка %d): %s", attempt, e)
            time.sleep(5 * attempt)
    raise StorageError(f"не удалось загрузить {key}: {last}")


def _s3():
    import boto3
    from botocore.config import Config

    for name in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        if not getattr(config, name):
            raise StorageError(f"не задан {name}")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{config.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=config.R2_ACCESS_KEY_ID,
        aws_secret_access_key=config.R2_SECRET_ACCESS_KEY,
        region_name="auto",
        config=Config(retries={"max_attempts": 5, "mode": "standard"}),
    )


def download(key: str, dst: Path) -> Path:
    """Скачивает объект из хранилища (папка истории: job.json, картинки)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(1, 4):
        try:
            if config.STORAGE == "r2":
                _s3().download_file(config.R2_BUCKET, key, str(dst))
            else:
                shutil.copyfile(config.LOCAL_STORAGE_DIR / key, dst)
            return dst
        except Exception as e:
            last = e
            if "404" in str(e) or "Not Found" in str(e) or isinstance(e, FileNotFoundError):
                break
            time.sleep(3 * attempt)
    raise StorageError(f"не удалось скачать {key}: {last}")


def put_text(key: str, text: str, content_type="application/json") -> None:
    """Пишет небольшой текстовый объект (result.json)."""
    if config.STORAGE == "r2":
        _s3().put_object(Bucket=config.R2_BUCKET, Key=key, Body=text.encode("utf-8"), ContentType=content_type)
    else:
        dst = config.LOCAL_STORAGE_DIR / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")


def _upload_r2(path: Path, key: str) -> dict:
    s3 = _s3()
    s3.upload_file(str(path), config.R2_BUCKET, key, ExtraArgs={"ContentType": "video/mp4"})
    log.info("загружено в R2: %s/%s", config.R2_BUCKET, key)
    if config.R2_PUBLIC_BASE_URL:
        return {"key": key, "bucket": config.R2_BUCKET, "url": f"{config.R2_PUBLIC_BASE_URL}/{key}", "url_expires": None}
    # без публичного домена — подписанная ссылка (R2 допускает до 7 дней)
    ttl = min(config.R2_URL_TTL, 604800)
    url = s3.generate_presigned_url("get_object", Params={"Bucket": config.R2_BUCKET, "Key": key}, ExpiresIn=ttl)
    return {"key": key, "bucket": config.R2_BUCKET, "url": url, "url_expires": int(time.time()) + ttl}


def _upload_local(path: Path, key: str) -> dict:
    dst = config.LOCAL_STORAGE_DIR / key
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dst)
    return {"key": key, "bucket": "local", "url": dst.as_uri(), "url_expires": None}
