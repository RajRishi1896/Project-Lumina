"""Request and response schemas for remote access and pairing."""

from pydantic import BaseModel, Field


class PairRequest(BaseModel):
    """A student device redeems a short code shown by an administrator."""

    code: str = Field(
        ..., min_length=4, max_length=16,
        description="Pairing code displayed on the hub admin screen.",
        json_schema_extra={"example": "7KQ2M9"},
    )
    device_name: str = Field(
        default="", max_length=80,
        description="Human-readable label stored with the paired device.",
        json_schema_extra={"example": "Aarav's phone"},
    )


class PairDeviceRequest(BaseModel):
    """A logged-in device on the hub LAN asks to pair automatically."""

    device_name: str = Field(
        default="", max_length=80,
        description="Human-readable label stored with the paired device.",
        json_schema_extra={"example": "Aarav's phone"},
    )


class PairResponse(BaseModel):
    """Credentials the device stores to sign later remote requests."""

    school_id: str = Field(..., description="Stable public hub identifier.")
    device_id: str = Field(..., description="Paired device identifier.")
    device_key: str = Field(..., description="HMAC key used to sign request tokens.")
    rendezvous_url: str | None = Field(
        default=None,
        description="Worker origin used to resolve the hub's current remote URL.",
    )


class PairingCodeResponse(BaseModel):
    """Short-lived code an administrator reads to the student."""

    school_id: str = Field(..., description="Stable public hub identifier.")
    code: str = Field(..., description="Six-character pairing code.")
    expires_in: int = Field(..., description="Seconds until the code expires.")
    enabled: bool = Field(..., description="Whether remote access is currently on.")


class RemoteStatus(BaseModel):
    """Current remote-access endpoints and capabilities."""

    school_id: str
    enabled: bool
    tunnel_url: str | None = None
    wan_url: str | None = None
    wan_usable: bool = False
    rendezvous_configured: bool = False
    p2p_available: bool = False


class RemoteActionResponse(BaseModel):
    """Result of enabling, disabling, or re-publishing remote access."""

    status: RemoteStatus
    published: bool = Field(
        default=False,
        description="Whether the rendezvous Worker accepted the endpoints.",
    )


class ClearRevokedDevicesResponse(BaseModel):
    """Result of permanently removing revoked paired-device rows."""

    status: str = Field(
        ...,
        description="Result status.",
        json_schema_extra={"example": "cleared"},
    )
    removed: int = Field(
        ...,
        description="Number of revoked device rows deleted.",
        json_schema_extra={"example": 2},
    )


class SignalRoomResponse(BaseModel):
    """One-use signaling room for the WebRTC offer/answer exchange."""

    room: str = Field(..., description="Room identifier.")
    path: str = Field(..., description="WebSocket path to open.")
    expires_in: int = Field(..., description="Seconds until the room expires.")
