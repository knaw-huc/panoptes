"""
Datasets router tests
"""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.dependencies import get_dataset as get_dataset_dependency
from app.dependencies import get_es_index, get_main_db, get_tenant_db
from app.main import app
from app.models import Dataset
from app.routers.datasets import (SECRET_CONFIG_KEYS, ResolveRequestBody, get_dataset,
                                  list_datasets, resolve)


@asynccontextmanager
async def _no_lifespan(_):
    yield

app.router.lifespan_context = _no_lifespan


def make_dataset():
    """A dataset document as stored in MongoDB, including credentials."""
    return {
        "_id": ObjectId(),
        "name": "letters",
        "es_index": "letters",
        "data_type": "cmdi",
        "detail_id": "id",
        "metadata": {"title": "Letters"},
        "data_configuration": {
            "id_property": "id",
            "base_url": "https://example.org/api",
            "s3_key_id": "AKIA-SECRET",
            "s3_secret": "s3-secret",
            "s3_endpoint": "https://s3.example.org",
            "auth": {"username": "user", "password": "password"},
        },
    }


def make_db(document):
    """Build a mock tenant database with one dataset."""
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value=document)
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[document])
    collection.find.return_value = cursor
    db = MagicMock()
    db.__getitem__.return_value = collection
    return db


@pytest.mark.asyncio
async def test_get_dataset_does_not_return_credentials():
    """Return the dataset without the credentials in its data configuration."""
    dataset = await get_dataset(make_db(make_dataset()), "letters")

    assert not SECRET_CONFIG_KEYS & dataset["data_configuration"].keys()
    assert dataset["data_configuration"] == {
        "id_property": "id",
        "base_url": "https://example.org/api",
    }
    assert dataset["detail_id"] == "id"


@pytest.mark.asyncio
async def test_list_datasets_does_not_return_credentials():
    """Return the datasets without the credentials in their data configuration."""
    datasets = await list_datasets(make_db(make_dataset()))

    assert not SECRET_CONFIG_KEYS & datasets[0].data_configuration.keys()


def make_s3_dataset(**config):
    """A dataset with S3 configuration for resolving resources."""
    data_configuration = {
        "s3_key_id": "key-id",
        "s3_secret": "secret",
        "s3_endpoint": "https://s3.example.org",
        "s3_bucket": "letters-bucket",
    } | config
    return Dataset(name="letters", es_index="letters", data_type="elasticsearch",
                   data_configuration=data_configuration, metadata={}, detail_id="id")


class TestResolve:
    """Resolving S3 resources to signed URLs."""
    @pytest.mark.asyncio
    async def test_resource_in_dataset_bucket_is_signed(self):
        """Return a signed URL for a resource in the dataset's bucket."""
        response = await resolve(make_s3_dataset(),
                                 ResolveRequestBody(resource="s3://letters-bucket/a/b.jpg"))
        assert response["url"].startswith("https://s3.example.org/letters-bucket/a/b.jpg?")

    @pytest.mark.asyncio
    async def test_resource_in_other_bucket_is_rejected(self):
        """Refuse to sign resources in buckets other than the dataset's."""
        with pytest.raises(HTTPException) as exc:
            await resolve(make_s3_dataset(),
                          ResolveRequestBody(resource="s3://other-bucket/private.pdf"))

        assert exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_dataset_without_bucket_is_rejected(self):
        """Refuse to sign anything when the dataset has no bucket configured."""
        with pytest.raises(HTTPException) as exc:
            await resolve(make_s3_dataset(s3_bucket=""),
                          ResolveRequestBody(resource="s3://letters-bucket/a/b.jpg"))
        assert exc.value.status_code == 500

    @pytest.mark.asyncio
    async def test_resource_without_path_is_rejected(self):
        """Refuse to sign a reference to a bucket without an object."""
        with pytest.raises(HTTPException) as exc:
            await resolve(make_s3_dataset(), ResolveRequestBody(resource="s3://letters-bucket/"))
        assert exc.value.status_code == 400


# pylint: disable=unnecessary-lambda
def test_rebuild_requires_authentication():
    """Refuse to rebuild a tree facet without credentials."""
    app.dependency_overrides[get_main_db] = lambda: MagicMock()
    app.dependency_overrides[get_tenant_db] = lambda: MagicMock()
    app.dependency_overrides[get_dataset_dependency] = lambda: make_s3_dataset()
    app.dependency_overrides[get_es_index] = lambda: MagicMock()
    try:
        with patch("app.routers.datasets.construct_tree") as construct_tree:
            response = TestClient(app).post("/api/datasets/letters/facet/places/rebuild")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 401
    construct_tree.assert_not_called()
