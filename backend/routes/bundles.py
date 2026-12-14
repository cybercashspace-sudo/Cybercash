import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.core.transaction_types import TransactionType
from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.models import BundleCatalog, Transaction, User, Wallet
from backend.schemas.bundle import BundleCatalogResponse, DataBundlePurchaseRequest
from backend.schemas.transaction import TransactionResponse
from backend.services.idata_service import IDataApiError, IDataService
from backend.services.notification import NotificationService
from utils.network import normalize_ghana_number


router = APIRouter(prefix="/api/bundles", tags=["Bundles"])
idata_service = IDataService()
notification_service = NotificationService()


SUPPORTED_NETWORKS_IDATA = {"mtn", "telecel", "airteltigo"}
NETWORK_LABEL_TO_IDATA = {
    "MTN": "mtn",
    "TELECEL": "telecel",
    "VODAFONE": "telecel",
    "AIRTELTIGO": "airteltigo",
    "AIRTEL TIGO": "airteltigo",
    "AT": "airteltigo",
}


def _safe_json_load(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_idata_package_id(bundle: BundleCatalog) -> int | None:
    metadata = _safe_json_load(getattr(bundle, "metadata_json", None))
    for key in (
        "idata_package_id",
        "idata_bundle_id",
        "idata_bundle_package_id",
        "provider_package_id",
    ):
        if key in metadata and metadata[key] is not None:
            try:
                return int(str(metadata[key]).strip())
            except Exception:
                continue

    bundle_code = str(getattr(bundle, "bundle_code", "") or "").strip()
    if bundle_code.isdigit():
        try:
            return int(bundle_code)
        except Exception:
            return None

    return None


def _normalize_idata_network(network: str) -> str:
    raw = str(network or "").strip()
    if not raw:
        return ""
    lowered = raw.lower()
    if lowered in SUPPORTED_NETWORKS_IDATA:
        return lowered
    upper = raw.upper()
    return NETWORK_LABEL_TO_IDATA.get(upper, "")


def _bundle_network_filters(network: str) -> list[str]:
    net = str(network or "").strip().upper()
    if not net:
        return []
    if net in {"VODAFONE", "TELECEL"}:
        return ["VODAFONE", "TELECEL"]
    return [net]


def _system_network_for_idata(idata_network: str) -> str:
    value = str(idata_network or "").strip().lower()
    if value == "mtn":
        return "MTN"
    if value == "telecel":
        return "TELECEL"
    if value == "airteltigo":
        return "AIRTELTIGO"
    return ""


def _first_package_value(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in item and item.get(key) not in (None, ""):
            return item.get(key)
    return None


def _parse_package_amount(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except Exception:
        cleaned = "".join(ch for ch in str(value) if ch.isdigit() or ch == ".")
        try:
            return float(cleaned) if cleaned else None
        except Exception:
            return None


def _app_price_from_idata_cost(provider_cost: float) -> float:
    markup_rate = max(float(getattr(settings, "IDATA_USER_MARKUP_PERCENTAGE", 0.10) or 0.0), 0.0)
    markup_fixed = max(float(getattr(settings, "IDATA_USER_MARKUP_GHS", 0.0) or 0.0), 0.0)
    return round(float(provider_cost) * (1.0 + markup_rate) + markup_fixed, 2)


def _extract_provider_package_id(item: dict[str, Any]) -> int | None:
    value = _first_package_value(
        item,
        (
            "package_id",
            "bundle_id",
            "data_bundle_id",
            "packageId",
            "pa_data-bundle-packages",
            "pa_data_bundle_packages",
            "id",
            "package",
            "value",
        ),
    )
    try:
        return int(str(value).strip()) if value is not None else None
    except Exception:
        return None


def _extract_package_label(item: dict[str, Any], provider_package_id: int | None) -> str:
    value = _first_package_value(
        item,
        (
            "bundle_code",
            "code",
            "name",
            "bundle_name",
            "package_name",
            "packageName",
            "title",
            "data",
            "data_bundle",
            "dataBundle",
            "size",
            "volume",
            "label",
        ),
    )
    label = str(value or "").strip()
    data_size = _first_package_value(item, ("data_size", "bundle_size", "volume"))
    if not label and data_size is not None:
        label = str(data_size).strip()
    # iData uses numeric labels for capacities; normalize every returned
    # package dynamically rather than relying on a short hardcoded size list.
    if label and label.replace(".", "", 1).isdigit():
        number = label.rstrip("0").rstrip(".") if "." in label else label
        label = f"{number}GB"
    if not label and provider_package_id is not None:
        label = str(provider_package_id)
    return label[:64]


def _extract_provider_order_id(*sources: Any) -> str:
    for source in sources:
        if isinstance(source, str):
            value = source.strip()
            if value:
                return value
            continue
        if not isinstance(source, dict):
            continue
        for key in ("order_id", "transaction_id", "reference", "id"):
            value = source.get(key)
            if value not in (None, ""):
                return str(value).strip()
    return ""


def _user_transaction_response(transaction: Transaction) -> TransactionResponse:
    """Return transaction details needed by the app without provider internals."""
    metadata = _safe_json_load(getattr(transaction, "metadata_json", None))
    receipt = metadata.get("provider_response") if isinstance(metadata.get("provider_response"), dict) else {}
    safe_metadata = {
        key: metadata[key]
        for key in ("network", "bundle_code", "phone", "provider")
        if metadata.get(key) not in (None, "")
    }
    order_id = _extract_provider_order_id(receipt)
    if order_id:
        safe_metadata["provider_order_id"] = order_id
    return TransactionResponse.model_validate(transaction).model_copy(
        update={"metadata_json": json.dumps(safe_metadata)}
    )


async def _find_matching_pending_idata_order(
    db: AsyncSession,
    *,
    user_id: int,
    network_filters: list[str],
    bundle_code: str,
    phone: str,
) -> Transaction | None:
    result = await db.execute(
        select(Transaction).filter(
            Transaction.user_id == user_id,
            Transaction.type == TransactionType.DATA,
            Transaction.provider == "idata",
            Transaction.status == "pending",
        )
    )
    network_set = {value.upper() for value in network_filters}
    for transaction in result.scalars().all():
        metadata = _safe_json_load(getattr(transaction, "metadata_json", None))
        if (
            str(metadata.get("phone") or "") == phone
            and str(metadata.get("bundle_code") or "").upper() == bundle_code.upper()
            and str(metadata.get("network") or "").upper() in network_set
        ):
            return transaction
    return None


async def _sync_idata_catalog(db: AsyncSession, *, network: str) -> list[BundleCatalog]:
    idata_network = _normalize_idata_network(network)
    if idata_network not in SUPPORTED_NETWORKS_IDATA:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported network for iData bundles. Use MTN, Telecel, or AirtelTigo.",
        )
    if not idata_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live data bundles are temporarily unavailable. Please try again shortly.",
        )

    packages = await idata_service.fetch_packages(network=idata_network)
    system_network = _system_network_for_idata(idata_network)
    synced: list[BundleCatalog] = []
    used_codes: set[str] = set()

    for item in packages:
        provider_package_id = _extract_provider_package_id(item)
        provider_cost = _parse_package_amount(
            _first_package_value(
                item,
                (
                    "price",
                    "amount",
                    "cost",
                    "package_price",
                    "package_amount",
                    "selling_price",
                    "sellingPrice",
                    "value_amount",
                ),
            )
        )
        if provider_package_id is None or provider_cost is None or provider_cost <= 0:
            continue
        app_price = _app_price_from_idata_cost(provider_cost)

        base_code = _extract_package_label(item, provider_package_id).upper()
        bundle_code = base_code or str(provider_package_id)
        if bundle_code in used_codes:
            bundle_code = f"{bundle_code}-{provider_package_id}"
        used_codes.add(bundle_code)

        result = await db.execute(
            select(BundleCatalog).filter(
                BundleCatalog.network == system_network,
                BundleCatalog.bundle_code == bundle_code,
            )
        )
        code_owner = result.scalars().first()
        if code_owner and str(getattr(code_owner, "provider", "") or "").lower() != "idata":
            bundle_code = f"{bundle_code}-{provider_package_id}"
            used_codes.add(bundle_code)

        metadata = {
            "idata_package_id": provider_package_id,
            "idata_network": idata_network,
            "idata_provider_cost": round(float(provider_cost), 2),
            "app_price": app_price,
            "markup_percentage": float(getattr(settings, "IDATA_USER_MARKUP_PERCENTAGE", 0.10) or 0.0),
            "markup_ghs": float(getattr(settings, "IDATA_USER_MARKUP_GHS", 0.0) or 0.0),
            "idata_raw_package": item,
        }

        result = await db.execute(
            select(BundleCatalog).filter(
                BundleCatalog.network == system_network,
                BundleCatalog.provider == "idata",
                BundleCatalog.bundle_code == bundle_code,
            )
        )
        bundle = result.scalars().first()
        if not bundle:
            result = await db.execute(
                select(BundleCatalog).filter(
                    BundleCatalog.network == system_network,
                    BundleCatalog.provider == "idata",
                )
            )
            for candidate in result.scalars().all():
                if _extract_idata_package_id(candidate) == provider_package_id:
                    bundle = candidate
                    break

        if bundle:
            bundle.bundle_code = bundle_code
            bundle.amount = app_price
            bundle.currency = "GHS"
            bundle.provider = "idata"
            bundle.is_active = True
            bundle.metadata_json = json.dumps(metadata)
        else:
            bundle = BundleCatalog(
                network=system_network,
                bundle_code=bundle_code,
                amount=app_price,
                currency="GHS",
                provider="idata",
                is_active=True,
                metadata_json=json.dumps(metadata),
            )
        db.add(bundle)
        synced.append(bundle)

    # Keep the app catalog aligned with the provider. Only retire stale rows
    # after receiving at least one usable package, so a malformed/empty
    # provider response cannot accidentally disable the whole catalog.
    if synced:
        active_provider_ids = {
            _extract_idata_package_id(bundle)
            for bundle in synced
            if _extract_idata_package_id(bundle) is not None
        }
        result = await db.execute(
            select(BundleCatalog).filter(
                BundleCatalog.network == system_network,
                BundleCatalog.provider == "idata",
                BundleCatalog.is_active.is_(True),
            )
        )
        for existing in result.scalars().all():
            package_id = _extract_idata_package_id(existing)
            if package_id is not None and package_id not in active_provider_ids:
                existing.is_active = False
                db.add(existing)

    await db.flush()
    return synced


@router.get("/catalog", response_model=List[BundleCatalogResponse])
async def list_active_bundle_catalog(
    network: Optional[str] = Query(default=None, min_length=2, max_length=20),
    provider: Optional[str] = Query(default=None, min_length=2, max_length=20),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        provider_value = str(provider or "").strip().lower()
        should_sync_idata = bool(network and (provider_value == "idata" or (not provider_value and idata_service.is_configured())))
        if should_sync_idata:
            try:
                await _sync_idata_catalog(db, network=network)
                await db.commit()
            except IDataApiError as exc:
                await db.rollback()
                if provider_value == "idata":
                    raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        query = select(BundleCatalog).filter(BundleCatalog.is_active.is_(True))
        if network:
            network_filters = _bundle_network_filters(network)
            if network_filters:
                query = query.filter(BundleCatalog.network.in_(network_filters))
        if provider_value:
            query = query.filter(BundleCatalog.provider == provider_value)
        query = query.order_by(BundleCatalog.network, BundleCatalog.amount, BundleCatalog.bundle_code)

        result = await db.execute(query)
        return result.scalars().all()
    finally:
        await db.close()


@router.get("/order-status/{transaction_id}")
async def get_data_bundle_order_status(
    transaction_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        result = await db.execute(
            select(Transaction).filter(
                Transaction.id == transaction_id,
                Transaction.user_id == current_user.id,
                Transaction.provider == "idata",
            ).with_for_update()
        )
        transaction = result.scalars().first()
        if not transaction:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="iData transaction not found.")

        metadata = _safe_json_load(getattr(transaction, "metadata_json", None))
        provider_response = metadata.get("provider_response") if isinstance(metadata.get("provider_response"), dict) else {}
        order_id = _extract_provider_order_id(provider_response, getattr(transaction, "provider_reference", ""))
        if not order_id:
            return {
                "transaction_id": transaction.id,
                "status": str(transaction.status or "pending").lower(),
                "provider_order_id": None,
                "message": (
                    "The provider is still confirming this order. Please check again shortly."
                    if str(transaction.status or "").lower() == "pending"
                    else "This order has no provider status reference."
                ),
            }
        if not idata_service.is_configured():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live data bundles are temporarily unavailable. Please try again shortly.",
            )

        provider_status = await idata_service.order_status(order_id=order_id)
        raw_status = str(provider_status.get("order_status") or provider_status.get("status") or "").strip().lower()
        previous_status = str(transaction.status or "").strip().lower()
        if raw_status in {"completed", "complete", "successful", "success", "ok", "done"}:
            transaction.status = "completed"
        elif raw_status in {"cancelled", "canceled", "failed", "rejected", "abandoned", "error", "refunded"}:
            transaction.status = "failed"
        else:
            transaction.status = "pending"
        if transaction.status == "failed" and previous_status != "failed":
            wallet_result = await db.execute(
                select(Wallet).filter(Wallet.id == transaction.wallet_id).with_for_update()
            )
            wallet = wallet_result.scalars().first()
            if wallet:
                wallet.balance = Decimal(str(wallet.balance or 0)) + Decimal(str(transaction.amount or 0))
                db.add(wallet)
        metadata["latest_order_status"] = idata_service.order_receipt(provider_status)
        transaction.metadata_json = json.dumps(metadata)
        db.add(transaction)
        await db.commit()

        return {
            "transaction_id": transaction.id,
            "status": transaction.status,
            "provider_order_id": order_id,
            "provider_response": idata_service.order_receipt(provider_status),
        }
    except IDataApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        await db.close()


@router.post("/purchase", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def purchase_data_bundle(
    request: DataBundlePurchaseRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
):
    try:
        phone = normalize_ghana_number(request.phone)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter a valid 10-digit phone number.")

        # Resolve bundle pricing from admin-managed catalog.
        network_filters = _bundle_network_filters(request.network)
        if not network_filters:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Select a valid network.")
        client_key = str(idempotency_header or "").strip()
        if len(client_key) > 200:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid order request key.")
        idempotency_key = (
            hashlib.sha256(f"data-bundle:{current_user.id}:{client_key}".encode("utf-8")).hexdigest()
            if client_key
            else uuid.uuid4().hex
        )

        async def replay_existing_order() -> Transaction | None:
            existing_result = await db.execute(
                select(Transaction).filter(Transaction.idempotency_key == idempotency_key)
            )
            existing = existing_result.scalars().first()
            if existing is None:
                return None
            existing_metadata = _safe_json_load(existing.metadata_json)
            if (
                existing.user_id != current_user.id
                or str(existing_metadata.get("phone") or "") != phone
                or str(existing_metadata.get("bundle_code") or "").upper() != request.bundle_code.upper()
                or str(existing_metadata.get("network") or "").upper() not in {item.upper() for item in network_filters}
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This order key was already used for different bundle details.",
                )
            return existing

        existing_order = await replay_existing_order()
        if existing_order is not None:
            return _user_transaction_response(existing_order)
        if not idata_service.is_configured():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live data bundles are temporarily unavailable. Please try again shortly.",
            )
        try:
            await _sync_idata_catalog(db, network=request.network)
            await db.flush()
        except IDataApiError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        query = select(BundleCatalog).filter(
            BundleCatalog.network.in_(network_filters),
            BundleCatalog.bundle_code == request.bundle_code.upper(),
            BundleCatalog.is_active.is_(True),
        )
        query = query.filter(BundleCatalog.provider == "idata")

        result = await db.execute(query)
        bundle = result.scalars().first()
        if not bundle:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bundle not found or inactive.")
        amount = Decimal(str(bundle.amount)).quantize(Decimal("0.01"))
        provider = str(getattr(bundle, "provider", "") or "").strip().lower()
        if provider != "idata":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="This data package is not connected to live delivery yet. Refresh the catalog and try again.",
            )

        idata_network = _normalize_idata_network(getattr(bundle, "network", "") or request.network)
        if not idata_network:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported network for iData bundles. Use MTN, Telecel, or AirtelTigo.",
            )
        idata_package_id = _extract_idata_package_id(bundle)
        if idata_package_id is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Bundle is missing iData package id. Refresh the live catalog or contact support.",
            )

        # Validate wallet and deduct balance before provider API call.
        # Serialize purchases for this wallet. The pending-order check must run
        # after acquiring the lock, otherwise two simultaneous taps can both
        # pass the check and submit duplicate provider orders.
        result = await db.execute(
            select(Wallet).filter(Wallet.user_id == current_user.id).with_for_update()
        )
        wallet = result.scalars().first()
        if not wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        # Another request with the same key may have completed while this one
        # waited for the wallet lock. Replay it before the broader pending-order
        # guard so the original response remains stable on a network retry.
        existing_order = await replay_existing_order()
        if existing_order is not None:
            return _user_transaction_response(existing_order)
        pending_order = await _find_matching_pending_idata_order(
            db,
            user_id=current_user.id,
            network_filters=network_filters,
            bundle_code=request.bundle_code,
            phone=phone,
        )
        if pending_order:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A matching data bundle order is still processing. Check its status before placing it again.",
            )
        if wallet.balance < amount:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Insufficient wallet balance.")

        wallet.balance = Decimal(str(wallet.balance or 0)) - amount

        transaction = Transaction(
            user_id=current_user.id,
            wallet_id=wallet.id,
            type=TransactionType.DATA,
            entry_type="debit",
            amount=amount,
            currency=bundle.currency,
            status="pending",
            provider=provider,
            idempotency_key=idempotency_key,
            metadata_json=json.dumps(
                {
                    "network": bundle.network,
                    "bundle_code": bundle.bundle_code,
                    "phone": phone,
                    "bundle_catalog_id": bundle.id,
                    "provider": provider,
                    "idata_network": idata_network,
                    "idata_package_id": int(idata_package_id),
                }
            ),
        )
        db.add(wallet)
        db.add(transaction)
        await db.flush()

        provider_response: dict = {}
        provider_status = ""
        provider_ref = ""
        idata_provider_cost = 0.0
        cybercash_profit = 0.0

        try:
            provider_cost = float(_safe_json_load(getattr(bundle, "metadata_json", None)).get("idata_provider_cost") or amount)
            idata_provider_cost = round(provider_cost, 2)
            cybercash_profit = round(max(float(amount) - idata_provider_cost, 0.0), 2)
            provider_response = await idata_service.place_order(
                network=idata_network,
                beneficiary=phone,
                bundle_package_id=int(idata_package_id),
            )
        except IDataApiError as exc:
            if exc.outcome_unknown:
                # Keep the reservation and require the client to retry with the
                # same idempotency key; refunding could make a delivered bundle free.
                provider_response = {"status": "pending"}
            else:
                wallet.balance = Decimal(str(wallet.balance or 0)) + amount
                db.add(wallet)

                transaction.status = "failed"
                transaction.provider_reference = f"IDATA_{uuid.uuid4().hex}"
                transaction.metadata_json = json.dumps(
                    {
                        "network": bundle.network,
                        "bundle_code": bundle.bundle_code,
                        "phone": phone,
                        "bundle_catalog_id": bundle.id,
                        "provider": provider,
                        "idata_network": idata_network,
                        "idata_package_id": int(idata_package_id),
                        "idata_provider_cost": idata_provider_cost,
                        "cybercash_profit": cybercash_profit,
                        "provider_error": "Data provider order request failed.",
                    }
                )
                db.add(transaction)
                await db.commit()
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=exc.public_order_rejection(refunded=True),
                ) from exc

        provider_status = str(provider_response.get("status", "") or "").strip().lower()
        provider_receipt = idata_service.order_receipt(provider_response)
        success_statuses = {"success", "successful", "completed", "ok"}
        pending_statuses = {"pending", "processing", "queued", "ordered", "submitted", "received"}
        for key in ("transaction_id", "order_id", "reference", "id"):
            value = provider_response.get(key) if isinstance(provider_response, dict) else None
            if value:
                provider_ref = str(value)
                break
        if provider_status in success_statuses and not provider_ref:
            provider_status = "pending"
            provider_receipt["status"] = "pending"
        if not provider_ref and provider_status not in pending_statuses:
            provider_ref = f"IDATA_{uuid.uuid4().hex}"

        if provider_status not in success_statuses | pending_statuses:
            wallet.balance = Decimal(str(wallet.balance or 0)) + amount
            db.add(wallet)
            transaction.status = "failed"
            transaction.provider_reference = provider_ref
            transaction.metadata_json = json.dumps(
                {
                    "network": bundle.network,
                    "bundle_code": bundle.bundle_code,
                    "phone": phone,
                    "bundle_catalog_id": bundle.id,
                    "provider": provider,
                    "idata_network": idata_network,
                    "idata_package_id": int(idata_package_id),
                    "idata_provider_cost": idata_provider_cost,
                    "cybercash_profit": cybercash_profit,
                    "provider_response": provider_receipt,
                }
            )
            db.add(transaction)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="The provider couldn't confirm this data order. Your wallet has been refunded. Please try again later.",
            )
        # Confirm and finalize transaction.
        transaction.provider_reference = provider_ref
        transaction.metadata_json = json.dumps(
            {
                "network": bundle.network,
                "bundle_code": bundle.bundle_code,
                "phone": phone,
                "bundle_catalog_id": bundle.id,
                "provider": provider,
                "idata_network": idata_network,
                "idata_package_id": int(idata_package_id),
                "idata_provider_cost": idata_provider_cost,
                "cybercash_profit": cybercash_profit,
                "provider_response": idata_service.order_receipt(provider_response),
            }
        )

        if provider_status in {"success", "successful", "completed", "ok"}:
            transaction.status = "completed"
            await db.commit()
            await db.refresh(transaction)

            return _user_transaction_response(transaction)

        if provider_status in {"pending", "processing", "queued", "ordered", "submitted", "received"}:
            transaction.status = "pending"
            await db.commit()
            await db.refresh(transaction)
            await notification_service.send_to_user(
                current_user,
                "CyberCash: Your data bundle order is processing. Check the app for its latest status.",
                subject="Data bundle order processing",
                idempotency_key=f"transaction:{transaction.id}:user:{current_user.id}:processing",
            )
            return _user_transaction_response(transaction)

    finally:
        await db.close()
