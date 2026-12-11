import errno
import re

def explain(exc: BaseException) -> tuple[str, str, str]:
    """
    Returns (error_type, message, plain-English reason).
    """
    etype, msg = type(exc).__name__, str(exc)

    winerr = getattr(exc, "winerror", None)
    if isinstance(exc, FileNotFoundError):
        return etype, msg, "File vanished between scan and sync"
    if isinstance(exc, PermissionError):
        if winerr == 32:
            return etype, msg, "File is open in another program"
        return etype, msg, "Access denied (permissions or file locked)"
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC or winerr == 112:
            return etype, msg, "Destination is full"
        if exc.errno == errno.ENAMETOOLONG or winerr == 206:
            return etype, msg, "Path too long"

    try:
        from boto3.exceptions import S3UploadFailedError
        from botocore.exceptions import (
            ClientError,
            ConnectTimeoutError,
            EndpointConnectionError,
            NoCredentialsError,
            ReadTimeoutError,
        )
    except ImportError:  # pragma: no cover
        return etype, msg, "Unexpected error"

    code = None
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code")
    elif isinstance(exc, S3UploadFailedError):
        m = re.search(r"\((\w+)\)", msg)
        code = m.group(1) if m else None
    if code:
        table = {
            "AccessDenied": "AWS permission missing for this action",
            "SlowDown": "AWS throttled the request (retries exhausted)",
            "RequestLimitExceeded": "AWS throttled the request (retries exhausted)",
            "Throttling": "AWS throttled the request (retries exhausted)",
            "NoSuchBucket": "Bucket does not exist",
            "ExpiredToken": "AWS credentials expired",
            "InvalidAccessKeyId": "AWS access key is invalid",
            "SignatureDoesNotMatch": "AWS secret key is wrong",
        }
        return etype, msg, table.get(code, f"AWS error {code}")
    if isinstance(exc, NoCredentialsError):
        return etype, msg, "No AWS credentials found (check .env)"
    if isinstance(exc, (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError)):
        return etype, msg, "Network problem or timeout talking to AWS"
    return etype, msg, "Unexpected error"