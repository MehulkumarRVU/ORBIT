from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models.entities import PairedDevice
from app.schemas.schemas import PairedDeviceCreate
from app.security.authority import SecurityAuthority


class PairingService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.security = SecurityAuthority(db)

    def list_devices(self) -> list[PairedDevice]:
        return list(self.db.scalars(select(PairedDevice).order_by(desc(PairedDevice.created_at))).all())

    def create_device(self, payload: PairedDeviceCreate) -> tuple[PairedDevice, str]:
        device_name = payload.device_name.strip()
        platform = payload.platform.strip().lower()
        permissions = payload.permissions.strip()
        decision = self.security.authorize(
            "pairing_device_create",
            resource_summary="paired_device:new",
            payload={
                "device_name": device_name,
                "platform": platform,
                "permissions": permissions,
            },
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        code = f"ORB-{secrets.randbelow(900000) + 100000}"
        raw_token = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        device = PairedDevice(
            device_name=device_name,
            platform=platform,
            pairing_code=code,
            token_preview=f"sha256:{token_hash[:12]}...",
            token_hash=token_hash,
            permissions=permissions,
            is_active=True,
        )
        self.db.add(device)
        self.db.commit()
        self.db.refresh(device)
        return device, raw_token

    def verify_token(self, raw_token: str) -> PairedDevice | None:
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        device = self.db.scalar(
            select(PairedDevice).where(
                PairedDevice.token_hash == token_hash,
                PairedDevice.is_active.is_(True),
            )
        )
        if device is None or device.token_hash is None:
            return None
        if not hmac.compare_digest(device.token_hash, token_hash):
            return None
        device.last_seen_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(device)
        return device

    def revoke_device(self, device_id: str, approval_id: str | None = None) -> bool:
        device = self.db.get(PairedDevice, device_id)
        if not device:
            return False
        decision = self.security.authorize_delete("paired_device", device_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(device)
        self.db.commit()
        return True
