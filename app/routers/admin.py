"""
Endpoints for managing the Panoptes system as a whole.
"""

from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError
from app.dependencies import MainDbDep, admin_domain, ElasticsearchDep
from app.models import Dataset, DetailProperty, Facet, ResultProperty, Tenant
from app.models import FacetType
from app.services.authentication.authentication import is_admin

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(admin_domain), Depends(is_admin)],
)

def _tenant_document(tenant: Tenant) -> dict:
    """
    Convert a tenant to a MongoDB document.
    """
    return {
        "name": tenant.name,
        "domain": tenant.domain.strip().lower()
    }

def _duplicate_tenant() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Tenant name or domain already exists",
    )


def _tenant_not_found(name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Tenant '{name}' not found",
    )


@router.get("/tenants")
async def list_tenants(db: MainDbDep) -> dict[str, list[Tenant]]:
    """
    Get all tenants.
    """
    tenants = await db["tenants"].find().sort("name").to_list()
    return {"tenants": [Tenant(**tenant) for tenant in tenants]}


@router.get("/tenants/{name}")
async def get_tenant(db: MainDbDep, name: str) -> Tenant:
    """
    Get a single tenant by name.
    """
    tenant = await db["tenants"].find_one({"name": name})
    if tenant is None:
        raise _tenant_not_found(name)
    return Tenant(**tenant)


@router.post("/tenants", status_code=status.HTTP_201_CREATED)
async def create_tenant(db: MainDbDep, tenant: Tenant) -> Tenant:
    """
    Create a new tenant.
    """
    document = _tenant_document(tenant)
    try:
        result = await db["tenants"].insert_one(document)
    except DuplicateKeyError as e:
        raise _duplicate_tenant() from e
    # insert_one also adds `_id` to `document`, so merge rather than pass it twice
    return Tenant(**(document | {"_id": result.inserted_id}))


@router.put("/tenants/{name}")
async def update_tenant(db: MainDbDep, name: str, tenant: Tenant) -> Tenant:
    """
    Update a tenant. The name cannot be changed, because it is also the name of the
    tenant's database.
    """
    if tenant.name != name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant name cannot be changed",
        )
    try:
        updated = await db["tenants"].find_one_and_update(
            {"name": name},
            {"$set": _tenant_document(tenant)},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError as e:
        raise _duplicate_tenant() from e
    if updated is None:
        raise _tenant_not_found(name)
    return Tenant(**updated)


@router.delete("/tenants/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tenant(db: MainDbDep, name: str) -> Response:
    """
    Delete a tenant. This only removes the tenant registration; the tenant's own
    database (datasets, facets, etc.) is left intact.
    """
    result = await db["tenants"].delete_one({"name": name})
    if result.deleted_count == 0:
        raise _tenant_not_found(name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def get_admin_tenant_db(db: MainDbDep, tenant_name: str):
    """
    Get the database of the tenant named in the path, or 404 if the tenant does not exist.
    """
    if await db["tenants"].find_one({"name": tenant_name}) is None:
        raise _tenant_not_found(tenant_name)
    return db.client.get_database(tenant_name)


AdminTenantDbDep = Annotated[AsyncDatabase, Depends(get_admin_tenant_db)]


def _dataset_document(dataset: Dataset, tenant_name: str) -> dict:
    """
    Convert a dataset to a MongoDB document, without the MongoDB-managed `_id`.
    """
    return dataset.model_dump(exclude={"id"}) | {"tenant_name": tenant_name}


def _dataset_not_found(name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Dataset '{name}' not found",
    )


@router.get("/tenants/{tenant_name}/datasets")
async def list_datasets(db: AdminTenantDbDep) -> dict[str, list[Dataset]]:
    """
    Get all datasets of a tenant.
    """
    datasets = await db["datasets"].find().sort("name").to_list()
    return {"datasets": [Dataset(**dataset) for dataset in datasets]}


@router.get("/tenants/{tenant_name}/datasets/{name}")
async def get_dataset(db: AdminTenantDbDep, name: str) -> Dataset:
    """
    Get a single dataset of a tenant.
    """
    dataset = await db["datasets"].find_one({"name": name})
    if dataset is None:
        raise _dataset_not_found(name)
    return Dataset(**dataset)


@router.post("/tenants/{tenant_name}/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(db: AdminTenantDbDep, tenant_name: str, dataset: Dataset) -> Dataset:
    """
    Add a dataset to a tenant.
    """
    if await db["datasets"].find_one({"name": dataset.name}) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Dataset '{dataset.name}' already exists",
        )
    document = _dataset_document(dataset, tenant_name)
    result = await db["datasets"].insert_one(document)
    # insert_one also adds `_id` to `document`, so merge rather than pass it twice
    return Dataset(**(document | {"_id": result.inserted_id}))


@router.put("/tenants/{tenant_name}/datasets/{name}")
async def update_dataset(db: AdminTenantDbDep, tenant_name: str, name: str,
                         dataset: Dataset) -> Dataset:
    """
    Update a dataset of a tenant. The name cannot be changed, because the dataset's
    facet and property configuration refer to it.
    """
    if dataset.name != name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dataset name cannot be changed",
        )
    updated = await db["datasets"].find_one_and_update(
        {"name": name},
        {"$set": _dataset_document(dataset, tenant_name)},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise _dataset_not_found(name)
    return Dataset(**updated)


@router.delete("/tenants/{tenant_name}/datasets/{name}",
               status_code=status.HTTP_204_NO_CONTENT)
async def delete_dataset(db: AdminTenantDbDep, name: str) -> Response:
    """
    Delete a dataset of a tenant. Its facet and property configuration is left intact.
    """
    result = await db["datasets"].delete_one({"name": name})
    if result.deleted_count == 0:
        raise _dataset_not_found(name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def get_admin_dataset(db: AdminTenantDbDep, dataset_name: str) -> Dataset:
    """
    Get the dataset named in the path, or 404 if it does not exist in the tenant.
    """
    dataset = await db["datasets"].find_one({"name": dataset_name})
    if dataset is None:
        raise _dataset_not_found(dataset_name)
    return Dataset(**dataset)


AdminDatasetDep = Annotated[Dataset, Depends(get_admin_dataset)]


def _add_dataset_config_routes(path: str, collection: str, model: type[BaseModel]) -> None:
    """
    Register GET (list) and PUT (replace all) endpoints for a per-dataset configuration
    collection, such as facets or result properties.
    """
    route = f"/tenants/{{tenant_name}}/datasets/{{dataset_name}}/{path}"

    async def list_items(db: AdminTenantDbDep,
                         dataset: AdminDatasetDep) -> dict[str, list[model]]:
        items = await db[collection].find({"dataset_name": dataset.name}).sort("order").to_list()
        return { collection: [model(**item) for item in items] }

    async def replace_items(db: AdminTenantDbDep, dataset: AdminDatasetDep,
                            items: list[model]) -> dict[str, list[model]]:
        documents = [
            item.model_dump(exclude={"id"}) | { "dataset_name": dataset.name } for item in items
        ]
        await db[collection].delete_many({"dataset_name": dataset.name})
        if documents:
            await db[collection].insert_many(documents)
        return { collection: [ model(**document) for document in documents ] }

    router.add_api_route(route, list_items, methods=["GET"],
                         summary=f"List {path.replace('-', ' ')} of a dataset")
    router.add_api_route(route, replace_items, methods=["PUT"],
                         summary=f"Replace all {path.replace('-', ' ')} of a dataset")

_add_dataset_config_routes("facets", "facets", Facet)
_add_dataset_config_routes("result-properties", "result_properties", ResultProperty)
_add_dataset_config_routes("detail-properties", "detail_properties", DetailProperty)


@router.get("/indices")
async def get_indices(elasticsearch: ElasticsearchDep):
    """
    Get all available ES indices in this configuration.
    :return:
    """
    indices = elasticsearch.indices.get_alias(index="*", expand_wildcards="open").keys()

    return {
        "indices": sorted(list(indices))
    }


@router.get("/facettypes")
async def get_facet_types():
    """
    Get available types for facets
    :return:
    """
    return {
        "facetTypes": list(FacetType)
    }
