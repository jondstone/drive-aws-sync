import mimetypes
import boto3
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from os.path import commonprefix
from threading import Event
from boto3.s3.transfer import TransferConfig
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError
from synctool.models import FileEntry, ScanResult
from synctool.config import is_ignored

MB = 1024 * 1024

class S3Dest:
    """
    List objects without per-key requests and permanently purge approved deletes.
    """

    kind = "s3"

    def __init__(self, bucket: str, prefix: str = "", workers: int = 16,
                 ignore_patterns: tuple[str, ...] = ()):
        """
        Create the S3 client and configure upload concurrency and ignore patterns.
        """
        prefix = prefix.strip("/")
        self.bucket = bucket
        self.workers = max(1, workers)
        self.ignore_patterns = ignore_patterns
        self.prefix = prefix + "/" if prefix else ""
        self.client = boto3.client(
            "s3",
            config=BotoConfig(
                retries={"max_attempts": 10, "mode": "adaptive"},
                max_pool_connections=max(32, workers * 4),
            ),
        )
        self.transfer = TransferConfig(
            multipart_threshold=64 * MB, multipart_chunksize=16 * MB, max_concurrency=8
        )

    @property
    def label(self) -> str:
        """
        Return the display label for this storage endpoint.
        """
        return f"s3://{self.bucket}/{self.prefix}"

    def abs(self, rel: str) -> str:  # not a local path; kept for interface symmetry
        """
        Resolve a relative file path for this storage endpoint.
        """
        return self.prefix + rel

    def check(self) -> None:
        """
        Validate that this storage endpoint can be accessed.
        """
        response = self.client.head_bucket(Bucket=self.bucket)
        # Use the bucket's region returned by AWS, never an application setting.
        region = response.get("BucketRegion")
        if region and region != self.client.meta.region_name:
            previous_client = self.client
            self.client = boto3.client("s3", region_name=region, config=previous_client.meta.config)
            previous_client.close()

    def scan(self) -> ScanResult:
        """
        Return a listing of files and any scan errors.
        """
        res = ScanResult()
        entries = res.entries
        frontier, levels = [self.prefix], 0
        # expand a few levels with a delimiter to get enough prefixes to list in parallel
        while frontier and len(frontier) < 16 and levels < 3:
            nxt = []
            for p in frontier:
                for page in self._pages(p, "/"):
                    for o in page.get("Contents", []):
                        self._add(entries, o)
                    nxt += [
                        c["Prefix"] for c in page.get("CommonPrefixes", [])
                        if not is_ignored(c["Prefix"][len(self.prefix):], self.ignore_patterns)
                    ]
            frontier, levels = nxt, levels + 1

        def _work(p: str) -> dict:
            """
            Collect object metadata for one S3 prefix.
            """
            local: dict = {}
            for page in self._pages(p):
                for o in page.get("Contents", []):
                    self._add(local, o)
            return local

        if frontier:
            with ThreadPoolExecutor(min(16, len(frontier))) as ex:
                for part in ex.map(_work, frontier):
                    entries.update(part)
        return res

    # transfer
    def put(self, src_abs: str, rel: str, progress_cb=None) -> FileEntry:
        """
        Copy or upload one file while reporting transferred bytes.
        """
        key = self.prefix + rel
        extra = {}
        ctype = mimetypes.guess_type(rel)[0]
        if ctype:
            extra["ContentType"] = ctype
        self.client.upload_file(
            src_abs,
            self.bucket,
            key,
            Config=self.transfer,
            Callback=progress_cb,
            ExtraArgs=extra or None,
        )
        h = self.client.head_object(Bucket=self.bucket, Key=key)
        return FileEntry(
            rel, h["ContentLength"], int(h["LastModified"].timestamp()), h["ETag"].strip('"')
        )

    def delete(self, rel: str) -> None:
        """
        Permanently delete one key using the same version-aware batch path.
        """
        errors = []
        self.delete_many([rel], lambda path, error: errors.append(error) if error else None)
        if errors:
            raise errors[0]

    def delete_many(
        self,
        rel_paths: list[str],
        on_done: Callable[[str, Exception | None], None],
        cancel: Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        """
        List versions once, then purge selected keys in batches of up to 1,000.
        Complete enumeration before deleting so pagination remains stable. Exact
        key matching protects unselected files and prefix siblings. A file succeeds
        only after all its versions and delete markers have been removed.
        """
        cancel = cancel if cancel is not None else Event()
        keys = {self.prefix + rel: rel for rel in rel_paths}
        if not keys or cancel.is_set():
            return
        remaining = Counter({key: 0 for key in keys})
        targets = []
        if on_status:
            on_status("Listing S3 versions to delete…")
        pages = self.client.get_paginator("list_object_versions").paginate(
            Bucket=self.bucket, Prefix=commonprefix(list(keys))
        )
        for page in pages:
            if cancel.is_set():
                return
            for version in page.get("Versions", []) + page.get("DeleteMarkers", []):
                key = version["Key"]
                if key in keys:
                    targets.append({"Key": key, "VersionId": version["VersionId"]})
                    remaining[key] += 1
            if on_status:
                on_status(f"Listed {len(targets):,} S3 versions and delete markers to delete")

        if cancel.is_set():
            return
        for key in list(remaining):
            if not remaining[key]:
                # An absent key is already deleted; do not create a new delete marker.
                del remaining[key]
                on_done(keys[key], None)
        if not targets:
            return

        def _remove_batch(batch):
            """
            Delete one group of S3 versions unless cancellation was requested.
            """
            if cancel.is_set():
                return None
            return self.client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True}
            )

        errors = {}
        batches = [targets[offset:offset + 1000] for offset in range(0, len(targets), 1000)]
        if on_status:
            on_status("Deleting S3 files…")
        with ThreadPoolExecutor(min(self.workers, len(batches))) as pool:
            futures = {pool.submit(_remove_batch, batch): batch for batch in batches}
            for future in as_completed(futures):
                batch = futures[future]
                try:
                    response = future.result()
                    if response is None:
                        continue
                    for error in response.get("Errors", []):
                        errors[error["Key"]] = ClientError(
                            {"Error": {"Code": error.get("Code", "Unknown"),
                                       "Message": error.get("Message", "S3 deletion failed")}},
                            "DeleteObjects",
                        )
                except Exception as error:
                    for target in batch:
                        errors[target["Key"]] = error
                for key, count in Counter(target["Key"] for target in batch).items():
                    remaining[key] -= count
                    if remaining[key] == 0:
                        del remaining[key]
                        on_done(keys[key], errors.get(key))
        # Preserve known failures even when cancellation skipped other versions.
        for key in remaining:
            if key in errors:
                on_done(keys[key], errors[key])

    # scan: listing only, never per-object calls
    def _pages(self, prefix: str, delimiter: str | None = None):
        """
        Yield paginated S3 listings for a prefix and optional delimiter.
        """
        kw = {"Bucket": self.bucket, "Prefix": prefix}
        if delimiter:
            kw["Delimiter"] = delimiter
        yield from self.client.get_paginator("list_objects_v2").paginate(**kw)

    def _add(self, out: dict, obj: dict) -> None:
        """
        Add a listed S3 object unless its path is ignored.
        """
        key = obj["Key"]
        if key.endswith("/"):
            return
        rel = key[len(self.prefix) :]
        if is_ignored(rel, self.ignore_patterns):
            return
        out[rel] = FileEntry(
            rel, obj["Size"], int(obj["LastModified"].timestamp()), obj["ETag"].strip('"')
        )