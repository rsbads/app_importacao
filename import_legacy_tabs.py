import argparse
import re
import sys

from bitrix_client import BitrixClient
from config import BITRIX_WEBHOOK_URL, GOOGLE_SHEET_ID
from phone_utils import format_bitrix_phone, phone_search_variants
from sheets_client import SheetsClient

LEGACY_TABS = [
    "Leads Inbound - Forms balança ",
    "formulário - 2026 TOTEM",
]

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?\d[\d\s\-()]{8,}$")
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def extract_from_raw_row(row: tuple) -> tuple[str, str, str, str, dict]:
    """Extract (name, phone, email, date_str, raw_dict) from a headerless/mixed worksheet row."""
    cells = [str(c).strip() if c is not None else "" for c in row]
    phone = ""
    email = ""
    name = ""
    date_str = ""

    for val in cells:
        if not val:
            continue
        if not date_str:
            m = DATE_RE.search(val)
            if m:
                date_str = m.group(1)
        if not email and EMAIL_RE.match(val):
            email = val
        elif not phone and PHONE_RE.match(val):
            phone = val

    # In balança/TOTEM tabs, full_name is at index 14 when row 1 is data
    if len(cells) > 14 and cells[14] and not PHONE_RE.match(cells[14]) and not EMAIL_RE.match(cells[14]):
        name = cells[14]

    raw_dict = {f"col_{i+1}": val for i, val in enumerate(cells) if val}
    return name or "Lead Planilha", phone, email, date_str, raw_dict


def main() -> int:
    parser = argparse.ArgumentParser(description="Importador único para abas legadas sem cabeçalho padrão")
    parser.add_argument("--dry-run", action="store_true", help="Simular sem criar registros no Bitrix24")
    parser.add_argument("--limit", type=int, default=20, help="Máximo de cards criados por execução (padrão: 20, 0 = sem limite)")
    parser.add_argument("--since", type=str, default="2026-11-01", help="Data mínima YYYY-MM-DD (padrão: 2026-11-01)")
    parser.add_argument("--start-row", type=int, default=1, help="Linha inicial da aba (padrão: 1)")
    args = parser.parse_args()

    bitrix = BitrixClient(BITRIX_WEBHOOK_URL)
    sheets = SheetsClient(GOOGLE_SHEET_ID)

    total_created = 0
    total_dup = 0
    total_invalid = 0
    seen_phones: set[str] = set()
    seen_emails: set[str] = set()

    for tab_name in LEGACY_TABS:
        if tab_name not in sheets.workbook.sheetnames:
            print(f"Aba '{tab_name}' não encontrada, pulando.")
            continue

        ws = sheets.workbook[tab_name]
        rows = list(ws.iter_rows(values_only=True))
        print(f"\nProcessando aba legada: {tab_name} ({len(rows)} linhas, a partir da linha {args.start_row})")

        for idx, row in enumerate(rows, start=1):
            if args.limit and total_created >= args.limit:
                print(f"\nLimite de {args.limit} cards atingido. Encerrando.")
                print(f"\nResumo: {total_created} criados | {total_dup} duplicados ignorados | {total_invalid} sem WhatsApp válido")
                return 0

            if not any(c is not None and str(c).strip() != "" for c in row):
                continue

            name, raw_phone, email, date_str, raw_dict = extract_from_raw_row(row)
            email_norm = email.strip().lower()
            variants = phone_search_variants(raw_phone)
            formatted_phone = format_bitrix_phone(raw_phone) if variants else ""

            is_in_sheet_dup = (
                (formatted_phone and formatted_phone in seen_phones)
                or (email_norm and email_norm in seen_emails)
            )
            if formatted_phone:
                seen_phones.add(formatted_phone)
            if email_norm:
                seen_emails.add(email_norm)

            if idx < args.start_row:
                continue

            if args.since and date_str and date_str < args.since:
                continue
            if not variants:
                total_invalid += 1
                continue

            if is_in_sheet_dup:
                total_dup += 1
                print(f"  [Linha {idx}] Duplicado na própria planilha ({formatted_phone or email_norm}) — ignorado")
                continue

            contacts = bitrix.find_contacts_by_phone(variants)
            matched_by = f"WhatsApp {raw_phone}"
            if email_norm:
                email_contacts = bitrix.find_contacts_by_email(email_norm)
                existing_ids = {str(c["ID"]) for c in contacts}
                for ec in email_contacts:
                    if str(ec["ID"]) not in existing_ids:
                        contacts.append(ec)
                        if not existing_ids:
                            matched_by = f"E-mail {email_norm}"

            existing_deal_id = None
            for c in contacts:
                existing_deals = bitrix.find_deals_by_contact(c["ID"])
                if existing_deals:
                    existing_deal_id = existing_deals[0]["ID"]
                    break

            if existing_deal_id:
                total_dup += 1
                print(f"  [Linha {idx}] Duplicado ({matched_by} já tem negócio ID {existing_deal_id})")
                continue

            contact = contacts[0] if contacts else None

            formatted_phone = format_bitrix_phone(raw_phone)
            deal_title = f"{name} - {tab_name.strip()}"

            if args.dry_run:
                print(f"  [Linha {idx}] [DRY-RUN] Criaria negócio: '{deal_title}' | WhatsApp: {formatted_phone}")
                total_created += 1
                continue

            contact_id = (
                int(contact["ID"])
                if contact
                else bitrix.create_contact(name, formatted_phone, email or None)
            )
            deal_fields = {
                "TITLE": deal_title,
                "CATEGORY_ID": 0,
                "ASSIGNED_BY_ID": 125,
                "SOURCE_ID": "UC_HNRV8S",
                "CONTACT_ID": contact_id,
                "COMMENTS": "\n".join(f"{k}: {v}" for k, v in raw_dict.items()),
            }
            deal_id = bitrix.create_deal(deal_fields)
            total_created += 1
            print(f"  [Linha {idx}] Criado negócio ID {deal_id} para {name} ({formatted_phone})")

    print(f"\nResumo: {total_created} criados | {total_dup} duplicados ignorados | {total_invalid} sem WhatsApp válido")
    return 0


if __name__ == "__main__":
    sys.exit(main())
