import argparse
from contextlib import contextmanager
import os
import sys
import tempfile

from bitrix_client import BitrixClient
from config import (
    BITRIX_WEBHOOK_URL,
    DEFAULT_TAB,
    GOOGLE_SHEET_ID,
    IGNORED_TABS,
)
from phone_utils import format_bitrix_phone, phone_search_variants
from sheets_client import SheetsClient


@contextmanager
def single_instance_lock(lock_name: str = "app_importacao.lock"):
    """Prevent concurrent executions using an OS-level non-blocking file lock."""
    lock_path = os.path.join(tempfile.gettempdir(), lock_name)
    lock_file = open(lock_path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        raise RuntimeError("Outra instância do importador já está em execução. Encerrando.")
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


def inspect_bitrix(bitrix: BitrixClient) -> None:
    """Print Bitrix24 pipelines and custom deal fields."""
    print("=== Funis (Pipelines) no Bitrix24 ===")
    for cat in bitrix.get_categories():
        print(f"  ID: {cat.get('id')} | Nome: {cat.get('name')}")

    print("\n=== Campos personalizados de Negócio (UF_CRM_*) ===")
    fields = bitrix.get_deal_fields()
    for key, meta in fields.items():
        if key.startswith("UF_CRM_"):
            label = meta.get("formLabel") or meta.get("listLabel") or meta.get("title") or ""
            print(f"  {key} -> {label} ({meta.get('type')})")


def inspect_sheets(sheets: SheetsClient) -> None:
    """Print Google Sheets tabs (excluding META) and their column headers."""
    tabs = sheets.list_tab_names(IGNORED_TABS)
    print("=== Abas encontradas (excluindo META) ===")
    for tab in tabs:
        rows = sheets.get_tab_records(tab)
        headers = list(rows[0].keys()) if rows else []
        print(f"  - {tab} ({len(rows)} linhas) | Colunas: {headers}")


def extract_field(row: dict, candidates: list[str]) -> str:
    """Return the first non-empty value matching any candidate column name (case-insensitive)."""
    lowered = {str(k).strip().lower(): v for k, v in row.items()}
    for name in candidates:
        val = lowered.get(name.lower())
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def process_tab(
    tab_name: str,
    sheets: SheetsClient,
    bitrix: BitrixClient,
    dry_run: bool = False,
    start_row: int = 2,
) -> tuple[int, int, int]:
    """Process a single sheet tab and return (created, skipped_duplicate, skipped_invalid)."""
    rows = sheets.get_tab_records(tab_name)
    created = 0
    skipped_dup = 0
    skipped_invalid = 0

    seen_phones: set[str] = set()
    seen_emails: set[str] = set()
    seen_lead_ids: set[str] = set()

    print(f"\nProcessando aba: {tab_name} ({len(rows)} linhas, a partir da linha {start_row})")
    for idx, row in enumerate(rows, start=2):
        raw_phone = extract_field(
            row,
            ["whatsapp_number", "número_do_whatsapp", "whatsapp", "telefone", "celular", "phone", "fone"],
        )
        name = (
            extract_field(row, ["full_name", "nome_completo", "nome", "name", "cliente", "lead"])
            or "Lead Planilha"
        )
        email = extract_field(row, ["email", "e-mail"]).lower()
        meta_id = extract_field(row, ["id"])

        variants = phone_search_variants(raw_phone)
        formatted_phone = format_bitrix_phone(raw_phone) if variants else ""

        # Always record seen keys even for rows before start_row, to block later duplicates in-sheet
        is_in_sheet_dup = (
            (formatted_phone and formatted_phone in seen_phones)
            or (email and email in seen_emails)
            or (meta_id and meta_id in seen_lead_ids)
        )
        if formatted_phone:
            seen_phones.add(formatted_phone)
        if email:
            seen_emails.add(email)
        if meta_id:
            seen_lead_ids.add(meta_id)

        if idx < start_row:
            continue

        if not variants:
            skipped_invalid += 1
            continue

        if is_in_sheet_dup:
            skipped_dup += 1
            print(f"  [Linha {idx}] Duplicado na própria planilha ({formatted_phone or email or meta_id}) — ignorado")
            continue

        if meta_id:
            existing_by_meta = bitrix.find_deals_by_field("UF_CRM_META_LEAD_ID", [meta_id])
            if existing_by_meta:
                skipped_dup += 1
                print(f"  [Linha {idx}] Duplicado (Meta ID {meta_id} já tem negócio ID {existing_by_meta[0]['ID']})")
                continue

        contacts = bitrix.find_contacts_by_phone(variants)
        matched_by = f"WhatsApp {raw_phone}"
        if email:
            email_contacts = bitrix.find_contacts_by_email(email)
            existing_ids = {str(c["ID"]) for c in contacts}
            for ec in email_contacts:
                if str(ec["ID"]) not in existing_ids:
                    contacts.append(ec)
                    if not existing_ids:
                        matched_by = f"E-mail {email}"

        existing_deal_id = None
        for c in contacts:
            existing_deals = bitrix.find_deals_by_contact(c["ID"])
            if existing_deals:
                existing_deal_id = existing_deals[0]["ID"]
                break

        if existing_deal_id:
            skipped_dup += 1
            print(f"  [Linha {idx}] Duplicado ({matched_by} já tem negócio ID {existing_deal_id})")
            continue

        contact = contacts[0] if contacts else None

        deal_title = f"{name} - {tab_name}"
        if dry_run:
            print(f"  [Linha {idx}] [DRY-RUN] Criaria negócio: '{deal_title}' | WhatsApp: {formatted_phone}")
            created += 1
            continue

        contact_id = int(contact["ID"]) if contact else bitrix.create_contact(name, formatted_phone, email or None)
        deal_fields: dict = {
            "TITLE": deal_title,
            "CATEGORY_ID": 0,
            "ASSIGNED_BY_ID": 125,
            "SOURCE_ID": "UC_HNRV8S",
            "CONTACT_ID": contact_id,
        }

        ad_id = extract_field(row, ["ad_id"])
        ad_name = extract_field(row, ["ad_name"])
        platform = extract_field(row, ["platform"])
        if meta_id:
            deal_fields["UF_CRM_META_LEAD_ID"] = meta_id
        if ad_id:
            deal_fields["UF_CRM_AD_SRC_ID"] = ad_id
        if ad_name:
            deal_fields["UF_CRM_AD_TITLE"] = ad_name
        if platform:
            deal_fields["UF_CRM_AD_SRC_APP"] = platform

        comments_lines = [
            f"{k}: {v}"
            for k, v in row.items()
            if v is not None and str(v).strip() != ""
        ]
        if comments_lines:
            deal_fields["COMMENTS"] = "\n".join(comments_lines)

        deal_id = bitrix.create_deal(deal_fields)
        created += 1
        print(f"  [Linha {idx}] Criado negócio ID {deal_id} para {name} ({formatted_phone})")

    return created, skipped_dup, skipped_invalid


def main() -> int:
    parser = argparse.ArgumentParser(description="Importador Google Sheets -> Bitrix24")
    parser.add_argument("--all", action="store_true", help="Ler todas as abas (exceto META) para carga inicial")
    parser.add_argument("--dry-run", action="store_true", help="Simular sem criar registros no Bitrix24")
    parser.add_argument("--start-row", type=int, default=2, help="Linha inicial da planilha (padrão: 2)")
    parser.add_argument("--inspect-bitrix", action="store_true", help="Listar funis e campos personalizados do Bitrix24")
    parser.add_argument("--inspect-sheets", action="store_true", help="Listar abas e colunas da planilha")
    args = parser.parse_args()

    if not BITRIX_WEBHOOK_URL or BITRIX_WEBHOOK_URL == "/":
        print("Erro: BITRIX_WEBHOOK_URL não configurado no .env")
        return 1

    bitrix = BitrixClient(BITRIX_WEBHOOK_URL)

    if args.inspect_bitrix:
        inspect_bitrix(bitrix)
        return 0

    sheets = SheetsClient(GOOGLE_SHEET_ID)

    if args.inspect_sheets:
        inspect_sheets(sheets)
        return 0

    try:
        with single_instance_lock():
            tabs = sheets.list_tab_names(IGNORED_TABS) if args.all else [DEFAULT_TAB]
            total_created = 0
            total_dup = 0
            total_invalid = 0

            for tab in tabs:
                c, d, i = process_tab(tab, sheets, bitrix, dry_run=args.dry_run, start_row=args.start_row)
                total_created += c
                total_dup += d
                total_invalid += i

            print(
                f"\nResumo: {total_created} criados | {total_dup} duplicados ignorados | {total_invalid} sem WhatsApp válido"
            )
            return 0
    except RuntimeError as exc:
        print(f"Aviso: {exc}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
