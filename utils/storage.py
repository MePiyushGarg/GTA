"""Temporary public storage for rendered MP4s (Cloudflare R2 / S3 compatible).
STORAGE_BUCKET_KEYS is one JSON secret:
{"endpoint_url": "...", "access_key_id": "...", "secret_access_key": "...",
 "bucket": "...", "public_base_url": "https://pub-xxxx.r2.dev", "region": "auto"}
"""
import json

import boto3

from utils.common import env, retry


def _cfg():
    return json.loads(env("STORAGE_BUCKET_KEYS"))


def _client(c):
    return boto3.client(
        "s3",
        endpoint_url=c["endpoint_url"],
        aws_access_key_id=c["access_key_id"],
        aws_secret_access_key=c["secret_access_key"],
        region_name=c.get("region", "auto"),
    )


@retry(tries=3)
def upload(file_path, key):
    c = _cfg()
    _client(c).upload_file(file_path, c["bucket"], key, ExtraArgs={"ContentType": "video/mp4"})
    return f"{c['public_base_url'].rstrip('/')}/{key}"


def delete(key):
    try:
        c = _cfg()
        _client(c).delete_object(Bucket=c["bucket"], Key=key)
    except Exception as e:  # cleanup is best effort
        print("storage delete failed:", e)
