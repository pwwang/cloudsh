"""Offline smoke tests for the optional cloud backends.

CI used to install only the GCS extra, so regressions in the S3/Azure
entry points went unnoticed. Constructing the async client is cheap and
does not perform any network I/O.
"""

import pytest

from panpath import CloudPath, PanPath


@pytest.mark.parametrize(
    "uri,client_module,client_class",
    [
        ("gs://bucket/key", "panpath.gs_async_client", "AsyncGSClient"),
        ("s3://bucket/key", "panpath.s3_async_client", "AsyncS3Client"),
        ("az://bucket/key", "panpath.azure_async_client", "AsyncAzureBlobClient"),
    ],
)
def test_backend_extra_is_usable(uri, client_module, client_class):
    module = pytest.importorskip(client_module)
    client_type = getattr(module, client_class)

    path = PanPath(uri)
    assert isinstance(path, CloudPath)
    assert isinstance(path.async_client, client_type)
