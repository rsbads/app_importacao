import time
from typing import Any
import requests


class BitrixClient:
    """Minimal Bitrix24 REST client using an inbound webhook."""

    def __init__(self, webhook_url: str, timeout: int = 30):
        cleaned = webhook_url.strip().rstrip("/") + "/"
        if not cleaned.startswith("https://"):
            raise ValueError("BITRIX_WEBHOOK_URL deve usar HTTPS.")
        self.webhook_url = cleaned
        self.timeout = timeout

    def call(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a Bitrix24 REST method with basic rate-limit retry and sanitized errors."""
        url = f"{self.webhook_url}{method}.json"
        for attempt in range(3):
            try:
                response = requests.post(url, json=payload or {}, timeout=self.timeout)
                if response.status_code in (429, 503) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                response.raise_for_status()
            except requests.RequestException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                raise RuntimeError(f"Falha na requisição Bitrix24 ({method}, status={status}).") from None

            data = response.json()
            if "error" in data:
                raise RuntimeError(
                    f"Bitrix24 API error ({method}): {data.get('error_description', data['error'])}"
                )
            return data
        raise RuntimeError(f"Falha na requisição Bitrix24 ({method}) após tentativas.")

    def get_deal_fields(self) -> dict[str, Any]:
        """Return all deal fields metadata."""
        return self.call("crm.deal.fields").get("result", {})

    def get_categories(self) -> list[dict[str, Any]]:
        """Return deal pipelines/categories."""
        return self.call("crm.category.list", {"entityTypeId": 2}).get("result", {}).get("categories", [])

    def find_contacts_by_phone(self, phone_variants: list[str]) -> list[dict[str, Any]]:
        """Find all matching contacts across all phone variants (deduplicated by ID)."""
        found: dict[str, dict[str, Any]] = {}
        for phone in phone_variants:
            result = self.call(
                "crm.contact.list",
                {
                    "filter": {"PHONE": phone},
                    "select": ["ID", "NAME", "LAST_NAME", "PHONE"],
                },
            ).get("result", [])
            for contact in result:
                found[str(contact["ID"])] = contact
        return list(found.values())

    def find_contact_by_phone(self, phone_variants: list[str]) -> dict[str, Any] | None:
        """Find the first matching contact by any phone variant."""
        contacts = self.find_contacts_by_phone(phone_variants)
        return contacts[0] if contacts else None

    def find_contacts_by_email(self, email: str) -> list[dict[str, Any]]:
        """Find all matching contacts by email."""
        if not email:
            return []
        return self.call(
            "crm.contact.list",
            {
                "filter": {"EMAIL": email.strip().lower()},
                "select": ["ID", "NAME", "LAST_NAME", "EMAIL"],
            },
        ).get("result", [])

    def find_contact_by_email(self, email: str) -> dict[str, Any] | None:
        """Find the first matching contact by email."""
        contacts = self.find_contacts_by_email(email)
        return contacts[0] if contacts else None

    def find_deals_by_contact(self, contact_id: str | int) -> list[dict[str, Any]]:
        """Return existing deals linked to a contact."""
        return self.call(
            "crm.deal.list",
            {
                "filter": {"CONTACT_ID": contact_id},
                "select": ["ID", "TITLE", "STAGE_ID", "CATEGORY_ID"],
            },
        ).get("result", [])

    def find_deals_by_field(self, field_name: str, values: list[str]) -> list[dict[str, Any]]:
        """Return existing deals matching a custom phone/WhatsApp field."""
        for val in values:
            result = self.call(
                "crm.deal.list",
                {
                    "filter": {field_name: val},
                    "select": ["ID", "TITLE", "STAGE_ID", "CATEGORY_ID"],
                },
            ).get("result", [])
            if result:
                return result
        return []

    def create_contact(
        self,
        name: str,
        phone: str,
        email: str | None = None,
        assigned_by_id: int = 125,
    ) -> int:
        """Create a new contact and return its ID."""
        fields: dict[str, Any] = {
            "NAME": name or "Lead",
            "PHONE": [{"VALUE": phone, "VALUE_TYPE": "WORK"}],
            "ASSIGNED_BY_ID": assigned_by_id,
        }
        if email:
            fields["EMAIL"] = [{"VALUE": email, "VALUE_TYPE": "WORK"}]
        return int(self.call("crm.contact.add", {"fields": fields})["result"])

    def create_deal(self, fields: dict[str, Any]) -> int:
        """Create a new deal and return its ID."""
        return int(self.call("crm.deal.add", {"fields": fields})["result"])
