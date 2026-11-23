from io import BytesIO
import openpyxl
import requests


class SheetsClient:
    """Read-only Google Sheets client using public XLSX export."""

    def __init__(self, spreadsheet_id: str, timeout: int = 30):
        url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=xlsx"
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        self.workbook = openpyxl.load_workbook(BytesIO(response.content), data_only=True)

    def list_tab_names(self, ignored_tabs: set[str] | None = None) -> list[str]:
        """Return all worksheet titles excluding ignored tabs."""
        ignored = {t.strip().upper() for t in (ignored_tabs or set())}
        return [
            name
            for name in self.workbook.sheetnames
            if name.strip().upper() not in ignored
        ]

    def get_tab_records(self, tab_name: str) -> list[dict]:
        """Return all non-empty rows from a worksheet as a list of dicts."""
        if tab_name not in self.workbook.sheetnames:
            raise ValueError(f"Aba '{tab_name}' não encontrada na planilha.")
        ws = self.workbook[tab_name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []

        headers = [str(h).strip() if h is not None else "" for h in rows[0]]
        records = []
        for row in rows[1:]:
            if not any(cell is not None and str(cell).strip() != "" for cell in row):
                continue
            record = {
                headers[i]: row[i]
                for i in range(min(len(headers), len(row)))
                if headers[i]
            }
            records.append(record)
        return records
