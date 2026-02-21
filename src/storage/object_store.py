import os
from typing import Optional, Dict
from src.common.config import env_bool

BASE="runtime/object_store"
os.makedirs(BASE, exist_ok=True)

def pick_bucket(security_level: str) -> str:
    lvl = (security_level or "low").lower()
    if lvl == "critical":
        return os.getenv("OS_BUCKET_CRITICAL","bucket-critical")
    if lvl in ("confidential-high","confidential"):
        return os.getenv("OS_BUCKET_CONF_HIGH","bucket-confidential-high")
    if lvl == "public":
        return os.getenv("OS_BUCKET_PUBLIC","bucket-public")
    return os.getenv("OS_BUCKET_LOW","bucket-low")

def _backend() -> str:
    return os.getenv("OS_BACKEND","local").strip().lower()

def _s3_client():
    import boto3
    from botocore.config import Config

    endpoint = os.getenv("S3_ENDPOINT_URL")
    region = os.getenv("S3_REGION","ap-northeast-2")
    ak = os.getenv("S3_ACCESS_KEY")
    sk = os.getenv("S3_SECRET_KEY")
    force_path = env_bool("S3_FORCE_PATH_STYLE","true")

    cfg = Config(
        region_name=region,
        s3={"addressing_style": "path" if force_path else "virtual"}
    )
    session = boto3.session.Session(aws_access_key_id=ak, aws_secret_access_key=sk, region_name=region)
    return session.client("s3", endpoint_url=endpoint, config=cfg)

def put_object(bucket: str, key: str, data: bytes, content_type: Optional[str]=None, metadata: Optional[Dict[str,str]]=None) -> str:
    """Put object into storage. Returns URI.
    - backend=local: file://...
    - backend=s3: s3://bucket/key
    """
    safe_key = key.replace("..","_")
    backend = _backend()

    if backend == "local":
        path = os.path.join(BASE, bucket, safe_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return "file://" + os.path.abspath(path)

    if backend == "s3":
        ct = content_type or "application/octet-stream"
        md = metadata or {}
        sse = os.getenv("S3_SSE","").strip()
        kms = os.getenv("S3_KMS_KEY_ID","").strip()

        args = {
            "Bucket": bucket,
            "Key": safe_key,
            "Body": data,
            "ContentType": ct,
            "Metadata": {str(k): str(v) for k,v in md.items()}
        }
        if sse:
            args["ServerSideEncryption"] = sse
            if sse.lower() == "aws:kms" and kms:
                args["SSEKMSKeyId"] = kms

        c = _s3_client()
        c.put_object(**args)
        return f"s3://{bucket}/{safe_key}"

    raise RuntimeError(f"Unknown OS_BACKEND: {backend}")

def presign_get(bucket: str, key: str, expires_sec: int = 600) -> Optional[str]:
    """Return a presigned GET URL if backend is s3. For local returns file:// path."""
    safe_key = key.replace("..","_")
    backend = _backend()
    if backend == "local":
        path = os.path.join(BASE, bucket, safe_key)
        return "file://" + os.path.abspath(path)
    if backend == "s3":
        c = _s3_client()
        return c.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": safe_key},
            ExpiresIn=expires_sec
        )
    return None

def get_object(uri: str) -> bytes:
    """Read object bytes from a storage URI returned by put_object().
    Supports:
    - file://abs/path
    - s3://bucket/key
    """
    if not uri:
        raise ValueError("uri is empty")
    if uri.startswith("file://"):
        path = uri[len("file://"):]
        with open(path, "rb") as f:
            return f.read()
    if uri.startswith("s3://"):
        # s3://bucket/key
        rest = uri[len("s3://"):]
        parts = rest.split("/", 1)
        if len(parts) != 2:
            raise ValueError(f"invalid s3 uri: {uri}")
        bucket, key = parts
        c = _s3_client()
        resp = c.get_object(Bucket=bucket, Key=key)
        return resp["Body"].read()
    raise ValueError(f"unsupported uri: {uri}")
