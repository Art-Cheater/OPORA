"""Тестовый аутентификатор. Подпись проверяет библиотека WebAuthn, не сервер."""

from __future__ import annotations

import hashlib
import json
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url, encode_cbor


class SoftPasskey:
    def __init__(
        self,
        *,
        origin: str = "http://localhost",
        rp_id: str = "localhost",
        user_verified: bool = True,
        attachment: str = "platform",
    ) -> None:
        self.origin = origin
        self.rp_id = rp_id
        self.user_verified = user_verified
        self.attachment = attachment
        self.cross_origin = False
        self.sign_count = 0
        self.credential_id = secrets.token_bytes(32)
        self.aaguid = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
        self._key = ec.generate_private_key(ec.SECP256R1())

    def cose_public_key(self) -> bytes:
        numbers = self._key.public_key().public_numbers()
        return encode_cbor(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )

    def _flags(self, *, attested: bool) -> int:
        flags = 0x01
        if self.user_verified:
            flags |= 0x04
        if attested:
            flags |= 0x40
        return flags

    def authenticator_data(self, *, attested: bool) -> bytes:
        body = hashlib.sha256(self.rp_id.encode("utf-8")).digest()
        body += bytes([self._flags(attested=attested)])
        body += self.sign_count.to_bytes(4, "big")
        if not attested:
            return body
        return body + self.aaguid + len(self.credential_id).to_bytes(2, "big") + self.credential_id + self.cose_public_key()

    def _client_data(self, ceremony: str, challenge: bytes) -> bytes:
        payload = {
            "type": ceremony,
            "challenge": bytes_to_base64url(challenge),
            "origin": self.origin,
            "crossOrigin": self.cross_origin,
        }
        return json.dumps(payload, separators=(",", ":")).encode("utf-8")

    def registration(self, challenge: bytes) -> dict:
        client_data = self._client_data("webauthn.create", challenge)
        attestation = encode_cbor(
            {"fmt": "none", "attStmt": {}, "authData": self.authenticator_data(attested=True)}
        )
        return {
            "id": bytes_to_base64url(self.credential_id),
            "rawId": bytes_to_base64url(self.credential_id),
            "type": "public-key",
            "authenticatorAttachment": self.attachment,
            "response": {
                "clientDataJSON": bytes_to_base64url(client_data),
                "attestationObject": bytes_to_base64url(attestation),
                "transports": ["internal"] if self.attachment == "platform" else ["usb"],
            },
        }

    def authentication(self, challenge: bytes, *, user_handle: bytes | None = None, bump: bool = True) -> dict:
        if bump:
            self.sign_count += 1
        authenticator_data = self.authenticator_data(attested=False)
        client_data = self._client_data("webauthn.get", challenge)
        signature = self._key.sign(
            authenticator_data + hashlib.sha256(client_data).digest(),
            ec.ECDSA(hashes.SHA256()),
        )
        response = {
            "clientDataJSON": bytes_to_base64url(client_data),
            "authenticatorData": bytes_to_base64url(authenticator_data),
            "signature": bytes_to_base64url(signature),
        }
        if user_handle is not None:
            response["userHandle"] = bytes_to_base64url(user_handle)
        return {
            "id": bytes_to_base64url(self.credential_id),
            "rawId": bytes_to_base64url(self.credential_id),
            "type": "public-key",
            "authenticatorAttachment": self.attachment,
            "response": response,
        }

    def corrupt_signature(self, credential: dict) -> dict:
        raw = credential["response"]["signature"]
        credential["response"]["signature"] = ("A" if not raw.startswith("A") else "B") + raw[1:]
        return credential
