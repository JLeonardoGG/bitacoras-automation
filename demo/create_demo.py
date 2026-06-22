from __future__ import annotations

from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill


ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "BITACORAS CRUDAS"
SERVICE_DIR = ROOT / "DT SEMANAL"


def create_bitacora(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Formato"

    sheet["B2"] = "FOLIO"
    sheet["C2"] = 9001
    sheet["B4"] = "ODOMETRO INICIAL"
    sheet["C4"] = 1200
    sheet["B5"] = "ODOMETRO FINAL"
    sheet["C5"] = 1287
    sheet["B6"] = "KILOMETRAJE FINAL"
    sheet["C6"] = 0
    sheet["B7"] = "KM TOTAL"
    sheet["C7"] = 0
    sheet["B9"] = "DATOS DEL SERVICIO"
    sheet["B13"] = "SEGUIMIENTO"

    headers = ["HORA", "UBICACION", "ESTATUS", "COMENTARIOS"]
    for column, value in enumerate(headers, start=2):
        cell = sheet.cell(14, column, value)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DCE6F1")

    rows = [
        ("08:00", "Base demo", "Inicio", "INICIO DE RUTA"),
        ("09:15", "Carretera demo", "En ruta", "EN COMPRA DE INSUMOS"),
        ("11:30", "Destino demo", "Cierre", "ARRIBO A DESTINO Y LIBERACION DE TRANSPORTE"),
    ]
    for row_index, values in enumerate(rows, start=15):
        for column, value in enumerate(values, start=2):
            sheet.cell(row_index, column, value)

    sheet.column_dimensions["B"].width = 18
    sheet.column_dimensions["C"].width = 24
    sheet.column_dimensions["D"].width = 18
    sheet.column_dimensions["E"].width = 48
    workbook.save(path)


def create_service_file(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Correos"
    sheet.append(["No.", "DT", "Destino", "Cita"])
    sheet.append([1, 9001, "Destino demo", datetime(2026, 6, 1, 8, 0)])
    green = PatternFill("solid", fgColor="FF92D050")
    for cell in sheet[2]:
        cell.fill = green
    workbook.save(path)


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    SERVICE_DIR.mkdir(parents=True, exist_ok=True)
    bitacora = RAW_DIR / "Operacion_Demo_2026-06-01_PATRULLA_101_FOLIO_9001.xlsx"
    service = SERVICE_DIR / "solicitudes_demo.xlsx"
    create_bitacora(bitacora)
    create_service_file(service)
    print(f"Bitacora demo: {bitacora}")
    print(f"Servicios demo: {service}")


if __name__ == "__main__":
    main()
